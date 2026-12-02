"""持久化待定任务队列 + 离线消息开机秒级补录 + WebSocket 断连/休眠假死自愈看门狗。

核心保障：
1. 收到任何任务先落盘到 pending_tasks（待定队列），只有真正执行成功才移入 completed_ids；
2. 遇到笔记本合盖休眠、断网、ReadTimeout、Broken pipe 等异常时，自动挂起留在待定队列（最多重试 30 次）；
3. 后台守护线程每 10 秒检查待定队列、每 30 秒（开机 3 秒内首次）补拉关机/离线期间的历史消息；
4. in-flight 超时看门狗（300 秒）：防止底层网络半死导致任务永久卡死；
5. WebSocket 健康看门狗：检测到 macOS 休眠唤醒后长连接未恢复，或联网状态下长连接断连超 40 秒卡死，
   自动安全退出并由 macOS launchd (KeepAlive) 在 1 秒内秒级重建全新干净连接，彻底杜绝假死。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable

import lark_oapi as lark
from lark_oapi.api.im.v1 import ListMessageRequest

from .config import DATA_DIR

logger = logging.getLogger(__name__)

# 判定为“合盖休眠 / 断网 / 网络抖动”的可自动续跑异常关键词
TRANSIENT_ERROR_KEYWORDS = (
    "timed out",
    "timeout",
    "disconnected",
    "connection",
    "network",
    "temporary failure",
    "nodename nor servname",
    "name or service not known",
    "broken pipe",
    "reset by peer",
    "eof occurred",
    "ssl",
    "proxy",
    "502",
    "503",
    "504",
    "429",
)


def is_transient_error(exc: Exception) -> bool:
    """判断异常是否由休眠断网、读超时或上游瞬时抖动引起（应自动挂起待续跑）。"""
    err_name = type(exc).__name__.lower()
    err_msg = str(exc).lower()
    combined = f"{err_name} {err_msg}"
    return any(kw in combined for kw in TRANSIENT_ERROR_KEYWORDS)


def is_network_online(timeout: float = 2.5) -> bool:
    """快速探测本机当前是否已恢复外网连接（笔记本开盖后通常需 2~5 秒重连 Wi-Fi）。"""
    for host, port in (("open.feishu.cn", 443), ("www.baidu.com", 443)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


class OfflineSyncTracker:
    """持久化管理：已完成消息 + 待定重试队列 + 离线历史消息游标 + 卡死任务自动解锁。"""

    def __init__(self, bot_key: str) -> None:
        self.bot_key = bot_key
        self.path: Path = DATA_DIR / f"sync_cursor_{bot_key}.json"
        self._lock = threading.Lock()
        # message_id -> 开始执行时间戳（用于检测底层卡死超过 300 秒的僵尸任务）
        self._in_flight: dict[str, float] = {}
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("chats", {})
                    completed = list(raw.get("completed_ids") or raw.get("processed_ids") or [])
                    raw["completed_ids"] = completed
                    raw.setdefault("pending_tasks", {})
                    return raw
            except Exception as exc:
                logger.warning("读取持久化队列失败 (%s)，将重建: %s", self.bot_key, exc)
        return {"chats": {}, "completed_ids": [], "pending_tasks": {}}

    def _save(self) -> None:
        if len(self._data["completed_ids"]) > 1500:
            self._data["completed_ids"] = self._data["completed_ids"][-1500:]
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _update_chat_cursor_locked(self, chat_id: str, create_time_ms: str = "") -> None:
        if not chat_id:
            return
        ts_sec = int(time.time())
        if create_time_ms:
            try:
                val = int(create_time_ms)
                ts_sec = val // 1000 if val > 10_000_000_000 else val
            except ValueError:
                pass
        prev = int(self._data["chats"].get(chat_id, 0))
        if ts_sec > prev:
            self._data["chats"][chat_id] = ts_sec

    def enqueue_task(
        self,
        message_id: str,
        chat_id: str,
        raw_content: str,
        create_time_ms: str = "",
        from_offline_sync: bool = False,
    ) -> bool:
        """将新消息写入持久化待定队列。若已完成或已在队列中则返回 False。"""
        with self._lock:
            self._update_chat_cursor_locked(chat_id, create_time_ms)
            if message_id in self._data["completed_ids"]:
                self._save()
                return False
            if message_id in self._data["pending_tasks"]:
                self._save()
                return False
            self._data["pending_tasks"][message_id] = {
                "message_id": message_id,
                "chat_id": chat_id,
                "raw_content": raw_content,
                "retries": 0,
                "next_retry_at": 0,
                "notified_paused": False,
                "from_offline_sync": from_offline_sync,
                "created_at": int(time.time()),
                "last_error": "",
            }
            self._save()
            return True

    def mark_completed(self, message_id: str, chat_id: str = "", create_time_ms: str = "") -> None:
        """任务真正成功（或无需重试的轻消息）后，从待定队列移出并标记已完成。"""
        with self._lock:
            self._update_chat_cursor_locked(chat_id, create_time_ms)
            self._data["pending_tasks"].pop(message_id, None)
            if message_id and message_id not in self._data["completed_ids"]:
                self._data["completed_ids"].append(message_id)
            self._in_flight.pop(message_id, None)
            self._save()

    def postpone_task(self, message_id: str, error_msg: str, max_retries: int = 30) -> tuple[bool, bool]:
        """将因休眠/断网中断的任务挂起留在待定队列等待自动续跑（最多重试 30 次）。"""
        with self._lock:
            self._in_flight.pop(message_id, None)
            task = self._data["pending_tasks"].get(message_id)
            if not task:
                return False, False

            retries = int(task.get("retries", 0)) + 1
            if retries > max_retries:
                self._data["pending_tasks"].pop(message_id, None)
                if message_id not in self._data["completed_ids"]:
                    self._data["completed_ids"].append(message_id)
                self._save()
                return False, False

            delays = [10, 20, 30, 45, 60]
            wait_sec = delays[min(retries - 1, len(delays) - 1)]
            should_notify = not bool(task.get("notified_paused"))

            task["retries"] = retries
            task["next_retry_at"] = int(time.time()) + wait_sec
            task["notified_paused"] = True
            task["last_error"] = error_msg[:300]
            self._save()
            return True, should_notify

    def try_claim_in_flight(self, message_id: str) -> bool:
        """防止同一条待定任务被并发线程重复拉起，并记录开始时间。"""
        with self._lock:
            if message_id in self._in_flight:
                return False
            self._in_flight[message_id] = time.time()
            return True

    def release_in_flight(self, message_id: str) -> None:
        with self._lock:
            self._in_flight.pop(message_id, None)

    def active_in_flight_count(self) -> int:
        with self._lock:
            return len(self._in_flight)

    def evict_stale_in_flight(self, max_age_sec: int = 300) -> list[str]:
        """释放执行超过 5 分钟无响应的僵尸任务，允许巡检线程重新拉起续跑。"""
        now = time.time()
        evicted: list[str] = []
        with self._lock:
            for mid, started_at in list(self._in_flight.items()):
                if now - started_at >= max_age_sec:
                    self._in_flight.pop(mid, None)
                    evicted.append(mid)
        if evicted:
            logger.warning(
                "[%s] 检测到 %d 条卡死超 %ds 的任务，已释放重新排队: %s",
                self.bot_key,
                len(evicted),
                max_age_sec,
                evicted,
            )
        return evicted

    def get_due_pending_tasks(self) -> list[dict[str, Any]]:
        """获取当前已到重试时间、且未在执行中的待定任务列表。"""
        now_sec = int(time.time())
        due: list[dict[str, Any]] = []
        with self._lock:
            for mid, task in self._data["pending_tasks"].items():
                if mid in self._in_flight:
                    continue
                if int(task.get("next_retry_at", 0)) <= now_sec:
                    due.append(dict(task))
        due.sort(key=lambda x: int(x.get("created_at", 0)))
        return due

    def is_known(self, message_id: str) -> bool:
        with self._lock:
            return (
                message_id in self._data["completed_ids"]
                or message_id in self._data["pending_tasks"]
            )

    def get_tracked_chats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._data.get("chats") or {})

    def catch_up_missed_messages(self, feishu_client: lark.Client) -> int:
        """主动拉取电脑关机/休眠期间用户在私聊中发来的历史消息，全部加入 pending_tasks 待定队列。"""
        chats = self.get_tracked_chats()
        if not chats:
            return 0

        added = 0
        now_sec = int(time.time())
        for chat_id, last_ts in chats.items():
            # 往前多回溯 10 分钟（且最多回溯 7 天），防时钟漂移漏消息
            start_ts = max(last_ts - 600, now_sec - 7 * 86400)
            req = (
                ListMessageRequest.builder()
                .container_id_type("chat")
                .container_id(chat_id)
                .start_time(str(start_ts))
                .end_time(str(now_sec))
                .sort_type("ByCreateTimeAsc")
                .page_size(50)
                .build()
            )
            try:
                resp = feishu_client.im.v1.message.list(req)
            except Exception as exc:
                logger.warning("[%s] 补拉离线历史消息网络异常 (chat=%s): %s", self.bot_key, chat_id, exc)
                continue

            if not resp.success():
                logger.warning(
                    "[%s] 补拉离线历史消息接口返回失败 (chat=%s, code=%s, msg=%s)",
                    self.bot_key,
                    chat_id,
                    resp.code,
                    resp.msg,
                )
                continue
            if not resp.data or not resp.data.items:
                continue

            for item in resp.data.items:
                sender = item.sender
                if not sender or sender.sender_type != "user":
                    continue
                if getattr(item, "deleted", False):
                    continue
                msg_id = item.message_id or ""
                if not msg_id or self.is_known(msg_id):
                    continue
                raw_content = item.body.content if item.body and item.body.content else ""
                if not raw_content:
                    continue

                if self.enqueue_task(
                    message_id=msg_id,
                    chat_id=chat_id,
                    raw_content=raw_content,
                    create_time_ms=str(item.create_time or ""),
                    from_offline_sync=True,
                ):
                    logger.info("[%s] 发现离线历史消息，已加入待定队列: %s", self.bot_key, msg_id)
                    added += 1

        return added


def start_reliable_worker_loop(
    tracker: OfflineSyncTracker,
    feishu_client: lark.Client,
    execute_task: Callable[[str, str, str, bool], None],
    poll_interval_sec: int = 10,
    history_sync_every_sec: int = 30,
) -> None:
    """后台常驻巡检线程：
    - 开机 3 秒后立刻补拉关机期间离线消息，之后每 30 秒补拉一次；
    - 每 10 秒检查待定队列自动续跑，并自动解救卡死超 5 分钟的僵尸任务。
    """

    def _loop() -> None:
        time.sleep(3)
        last_history_sync = 0.0
        while True:
            try:
                tracker.evict_stale_in_flight(max_age_sec=300)
                if is_network_online():
                    now = time.time()
                    if now - last_history_sync >= history_sync_every_sec:
                        tracker.catch_up_missed_messages(feishu_client)
                        last_history_sync = now

                    due_tasks = tracker.get_due_pending_tasks()
                    for task in due_tasks:
                        mid = task["message_id"]
                        if not tracker.try_claim_in_flight(mid):
                            continue
                        is_retry = int(task.get("retries", 0)) > 0 or bool(task.get("from_offline_sync"))
                        logger.info(
                            "[%s] 自动续跑/补跑待定任务: %s (retry=%d, offline=%s)",
                            tracker.bot_key,
                            mid,
                            int(task.get("retries", 0)),
                            bool(task.get("from_offline_sync")),
                        )
                        threading.Thread(
                            target=execute_task,
                            args=(mid, task["chat_id"], task["raw_content"], is_retry),
                            daemon=True,
                        ).start()
            except Exception:
                logger.exception("[%s] 待定队列巡检线程异常", tracker.bot_key)
            time.sleep(poll_interval_sec)

    threading.Thread(target=_loop, daemon=True, name=f"reliable-queue-{tracker.bot_key}").start()


def _is_ws_connected(ws_client: Any) -> bool:
    """检查 lark.ws.Client 当前底层 WebSocket 是否处于真实连通状态。"""
    conn = getattr(ws_client, "_conn", None)
    if conn is None:
        return False
    if getattr(conn, "closed", False):
        return False
    state = getattr(conn, "state", None)
    if state is not None and str(state).upper().endswith("CLOSED"):
        return False
    return True


def start_ws_health_watchdog(
    ws_client: Any,
    tracker: OfflineSyncTracker,
    bot_key: str,
    check_interval_sec: int = 10,
    max_disconnected_sec: int = 40,
) -> None:
    """WebSocket 健康看门狗 + 休眠唤醒自愈：

    解决 lark-oapi 在笔记本合盖休眠/网络切换后偶发重连协程卡死的问题：
    - 检测到系统休眠唤醒（墙钟跳变 > 45s）且联网后长连接未恢复 -> 优雅退出交由守护进程（launchd）秒级重建；
    - 检测到本机已联网但长连接连续断开超 40 秒未恢复 -> 优雅退出重建；
    - 所有未完成任务均已持久化在 pending_tasks 中，重建后 3 秒内自动续跑，零丢单。
    """

    def _watchdog() -> None:
        time.sleep(25)
        last_wall_ts = time.time()
        disconnected_since: float | None = None

        while True:
            time.sleep(check_interval_sec)
            now = time.time()
            wall_jump = now - last_wall_ts
            last_wall_ts = now

            if wall_jump > check_interval_sec + 35:
                logger.info("[%s] ⏰ 检测到电脑从休眠唤醒（跨度 %.0fs），等待网络与长连接校验...", bot_key, wall_jump)
                time.sleep(6)
                if is_network_online() and not _is_ws_connected(ws_client):
                    logger.warning("[%s] 🔄 休眠唤醒后长连接未自动恢复，触发进程重建！", bot_key)
                    os._exit(1)
                disconnected_since = None if _is_ws_connected(ws_client) else time.time()
                continue

            if _is_ws_connected(ws_client):
                disconnected_since = None
                continue

            if not is_network_online():
                disconnected_since = None
                continue

            if disconnected_since is None:
                disconnected_since = now
                continue

            dead_for = now - disconnected_since
            effective_limit = 90 if tracker.active_in_flight_count() > 0 else max_disconnected_sec
            if dead_for >= effective_limit:
                logger.warning(
                    "[%s] 🚨 本机已联网但飞书长连接连续断连 %.0fs 未恢复（判定为重连卡死），触发进程重建！",
                    bot_key,
                    dead_for,
                )
                os._exit(1)

    threading.Thread(target=_watchdog, daemon=True, name=f"ws-watchdog-{bot_key}").start()
