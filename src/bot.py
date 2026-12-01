"""飞书官方长连接（WebSocket）知识助理服务：支持持久化待定队列与合盖/关机自动续跑。"""

from __future__ import annotations

import json
import logging
import threading

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from .config import Settings
from .douyin_parser import extract_douyin_url
from .offline_sync import OfflineSyncTracker, is_transient_error, start_reliable_worker_loop
from .pipeline import DouyinToFeishuPipeline, format_duplicate_reply, format_feishu_reply

logger = logging.getLogger(__name__)


class FeishuDouyinBot:
    """监听飞书单聊/群聊消息并异步触发四维拆解归档（内置待定队列防合盖/断网丢单）。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pipeline = DouyinToFeishuPipeline(settings, enable_feishu=True)
        self.tracker = OfflineSyncTracker("knowledge")

    def _extract_message_text(self, raw_content: str) -> str:
        """从飞书事件消息体 JSON 中提取纯文本内容。"""
        try:
            payload = json.loads(raw_content or "{}")
        except json.JSONDecodeError:
            return (raw_content or "").strip()

        if "text" in payload and isinstance(payload["text"], str):
            return payload["text"].strip()

        texts: list[str] = []
        for lang_val in payload.values():
            if not isinstance(lang_val, dict):
                continue
            if lang_val.get("title"):
                texts.append(str(lang_val["title"]))
            for row in lang_val.get("content") or []:
                for elem in row:
                    if elem.get("text"):
                        texts.append(str(elem["text"]))
                    if elem.get("href"):
                        texts.append(str(elem["href"]))
        return "\n".join(texts).strip()

    def _safe_reply(self, message_id: str, text: str) -> None:
        """安全回复消息（若此刻恰逢合盖断网不抛出异常中断队列状态）。"""
        assert self.pipeline.feishu is not None
        try:
            self.pipeline.feishu.reply_text(message_id, text)
        except Exception as exc:
            logger.warning("回复飞书消息失败（可能正处于断网/休眠中）: %s", exc)

    def _execute_task(
        self,
        message_id: str,
        chat_id: str,
        raw_content: str,
        is_retry: bool = False,
    ) -> None:
        """执行一条待定任务：成功则标记完成；遇休眠/断网/超时则自动挂起等待联网续跑。"""
        try:
            text = self._extract_message_text(raw_content)
            if not text:
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            # 健康检查指令
            if text.lower() in {"ping", "测试", "状态"}:
                engine_label = self.settings.llm_provider.upper()
                self._safe_reply(
                    message_id,
                    f"🟢 知识助理在线运行中（当前引擎：{engine_label}）！发我视频链接即可自动按【AI知识点 / 自媒体提升帮助 / 投资理财 / 爆款内容脚本拆解】归档入库（合盖断网或关机均会自动挂起，开盖联网后 20 秒内自动续跑）。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            has_douyin = extract_douyin_url(text) is not None
            # 铁律：只归档分享的链接，用户发的普通说话/提问一律不分析、不归档
            if not has_douyin:
                self._safe_reply(
                    message_id,
                    "📎 我只归档你分享的链接，日常说话/提问不会分析也不会入库哦。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            # 零耗时短链查重
            fast_dup = self.pipeline.check_duplicate_fast(text)
            if fast_dup:
                self._safe_reply(message_id, format_duplicate_reply(fast_dup))
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if is_retry:
                self._safe_reply(
                    message_id,
                    "🔄 电脑已恢复联网，正在自动续跑刚才挂起的归档任务...",
                )

            outcome = self.pipeline.run(text, write_feishu=True)
            reply = format_feishu_reply(outcome)
            self._safe_reply(message_id, reply)
            # 只有真正跑通归档（或确认重复）才标为完成
            self.tracker.mark_completed(message_id, chat_id=chat_id)
        except Exception as exc:
            logger.exception("知识助理处理任务 %s 出现异常", message_id)
            if is_transient_error(exc):
                kept, should_notify = self.tracker.postpone_task(message_id, str(exc))
                if kept:
                    logger.warning("检测到休眠/断网/超时，任务 %s 已保留在待定队列，开盖联网后自动续跑。", message_id)
                    if should_notify:
                        self._safe_reply(
                            message_id,
                            "⏸️ 检测到电脑休眠或网络中断，这条任务已自动加入「待定队列」挂起！\n"
                            "电脑开盖恢复联网后我会自动继续完成归档，无需你重新发送。",
                        )
                    return

            # 不可恢复的业务错误或重试次数耗尽
            self.tracker.mark_completed(message_id, chat_id=chat_id)
            self._safe_reply(
                message_id,
                f"❌ 处理失败：{exc}\n\n提示：如果该作品已被删除或受限，可把视频简介/口播文字发给我同样能自动归档。",
            )
        finally:
            self.tracker.release_in_flight(message_id)

    def _on_message_receive(self, data: P2ImMessageReceiveV1) -> None:
        """飞书 im.message.receive_v1 事件回调入口：先落盘待定队列，再后台执行。"""
        try:
            event = data.event
            if not event or not event.message:
                return
            msg = event.message
            message_id = msg.message_id or ""
            chat_id = msg.chat_id or ""
            raw_content = msg.content or ""
            create_time = str(getattr(msg, "create_time", "") or "")
            if not message_id:
                return

            # 先持久化入待定队列（绝不提前标记完成）
            if not self.tracker.enqueue_task(message_id, chat_id, raw_content, create_time):
                return

            text = self._extract_message_text(raw_content)
            # 仅对包含有效分享链接（且未命中秒级防重）的消息发送即时“收到”回执
            if text and text.lower() not in {"ping", "测试", "状态"}:
                if extract_douyin_url(text) is not None and not self.pipeline.check_duplicate_fast(text):
                    self._safe_reply(
                        message_id,
                        f"⏳ 收到！已加入任务队列，正在交由 {self.settings.llm_provider.upper()} 四维拆解，预计 15~30 秒完成（若中途合盖休眠，开盖联网后会自动续跑）...",
                    )

            if self.tracker.try_claim_in_flight(message_id):
                threading.Thread(
                    target=self._execute_task,
                    args=(message_id, chat_id, raw_content, False),
                    daemon=True,
                ).start()
        except Exception:
            logger.exception("知识助理事件回调异常")

    def start(self) -> None:
        """启动飞书 WebSocket 长连接并开启待定队列 + 离线消息巡检线程。"""
        assert self.pipeline.feishu is not None
        start_reliable_worker_loop(
            tracker=self.tracker,
            feishu_client=self.pipeline.feishu.client,
            execute_task=self._execute_task,
            poll_interval_sec=20,
            history_sync_every_sec=120,
        )
        event_handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._on_message_receive)
            .build()
        )
        ws_client = lark.ws.Client(
            app_id=self.settings.feishu_app_id,
            app_secret=self.settings.feishu_app_secret,
            event_handler=event_handler,
            log_level=lark.LogLevel.INFO,
        )
        logger.info("🚀 正在启动飞书「知识助理」长连接机器人（含待定队列与合盖自动续跑）...")
        ws_client.start()
