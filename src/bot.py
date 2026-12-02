"""飞书官方长连接（WebSocket）知识助理服务：支持持久化待定队列、合盖自动续跑、定期内化与冲突裁决。"""

from __future__ import annotations

import json
import logging
import threading
import time

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from .config import Settings
from .douyin_parser import extract_douyin_url
from .feishu_client import strip_markdown_bold
from .knowledge_synthesizer import (
    ALL_DOMAINS,
    DOMAIN_LOCAL_META,
    KnowledgeSynthesizer,
    format_conflict_card_text,
    format_synthesis_report_text,
)
from .offline_sync import (
    OfflineSyncTracker,
    is_network_online,
    is_transient_error,
    start_reliable_worker_loop,
    start_ws_health_watchdog,
)
from .pipeline import DouyinToFeishuPipeline, format_duplicate_reply, format_feishu_reply

logger = logging.getLogger(__name__)

# 显式交互指令集合（精确匹配，避免误触发日常聊天）
STATUS_COMMANDS = {"ping", "测试", "状态"}
SYNTHESIZE_COMMANDS = {"/内化", "/总结", "/复盘", "立即内化", "知识内化"}
CONFLICT_COMMANDS = {"/冲突", "查看冲突", "待裁决"}
PLAYBOOK_COMMANDS = {"/手册", "/总纲", "认知库", "方法论"}


class FeishuDouyinBot:
    """监听飞书单聊/群聊消息：链接四维归档 + 每周日/满10条自动内化 + 冲突仲裁拍板。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pipeline = DouyinToFeishuPipeline(settings, enable_feishu=True)
        assert self.pipeline.feishu is not None
        self.synthesizer = KnowledgeSynthesizer(
            settings=settings,
            feishu=self.pipeline.feishu,
            analyzer=self.pipeline.analyzer,
        )
        self.tracker = OfflineSyncTracker("knowledge")
        self._synth_running_lock = threading.Lock()

    def _extract_message_text(self, raw_content: str) -> str:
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
        assert self.pipeline.feishu is not None
        try:
            self.pipeline.feishu.reply_text(message_id, text)
        except Exception as exc:
            logger.warning("回复飞书消息失败（可能正处于断网/休眠中）: %s", exc)

    def _safe_send_to_chat(self, chat_id: str, text: str) -> None:
        assert self.pipeline.feishu is not None
        if not chat_id:
            return
        try:
            self.pipeline.feishu.send_text_to_chat(chat_id, text)
        except Exception as exc:
            logger.warning("主动发送飞书消息失败 (chat=%s): %s", chat_id, exc)

    def _get_primary_chat_id(self) -> str:
        chats = self.tracker.get_tracked_chats()
        if not chats:
            return ""
        return max(chats.items(), key=lambda kv: int(kv[1]))[0]

    def _trigger_auto_synthesis_if_threshold(self, chat_id: str) -> None:
        threshold = self.settings.synthesize_batch_threshold
        if threshold <= 0:
            return
        count = self.synthesizer.get_unsynthesized_count()
        if count < threshold:
            logger.info("当前待内化笔记 %d/%d 条，未达批量自动内化阈值。", count, threshold)
            return

        if not self._synth_running_lock.acquire(blocking=False):
            return

        def _run_batch() -> None:
            try:
                self._safe_send_to_chat(
                    chat_id,
                    f"🧠 待内化新笔记已满 {count} 条（达到 {threshold} 条自动阈值），正在为你扫描归纳 4 大领域总纲并检测观点冲突...",
                )
                report = self.synthesizer.run_synthesis(trigger_reason=f"满 {threshold} 条自动触发")
                self._safe_send_to_chat(chat_id, format_synthesis_report_text(report))
            except Exception as exc:
                logger.exception("满 %d 条自动内化失败", threshold)
                self._safe_send_to_chat(chat_id, f"⚠️ 自动知识内化出现异常：{exc}（可稍后发 /内化 手动重试）")
            finally:
                self._synth_running_lock.release()

        threading.Thread(target=_run_batch, daemon=True, name="auto-synth-batch").start()

    def _start_weekly_synthesis_loop(self) -> None:
        def _loop() -> None:
            time.sleep(30)
            while True:
                try:
                    week_key = self.synthesizer.get_due_weekly_run_key()
                    if week_key and is_network_online():
                        if self._synth_running_lock.acquire(blocking=False):
                            try:
                                logger.info("⏰ 触发每周定期知识内化: %s", week_key)
                                report = self.synthesizer.run_synthesis(
                                    trigger_reason=f"每周日定期内化 ({week_key})",
                                    weekly_run_key=week_key,
                                )
                                target_chat = self._get_primary_chat_id()
                                if target_chat and (not report.skipped_reason or report.all_pending_conflicts):
                                    self._safe_send_to_chat(target_chat, format_synthesis_report_text(report))
                            finally:
                                self._synth_running_lock.release()
                except Exception:
                    logger.exception("每周定期知识内化巡检异常")
                time.sleep(300)

        threading.Thread(target=_loop, daemon=True, name="weekly-synthesis-scheduler").start()

    def _is_recognized_command(self, text: str) -> bool:
        t = (text or "").strip()
        if t.lower() in STATUS_COMMANDS or t in SYNTHESIZE_COMMANDS or t in CONFLICT_COMMANDS or t in PLAYBOOK_COMMANDS:
            return True
        if self.synthesizer.parse_conflict_reply(t) is not None:
            return True
        return False

    def _execute_task(
        self,
        message_id: str,
        chat_id: str,
        raw_content: str,
        is_retry: bool = False,
    ) -> None:
        try:
            text = self._extract_message_text(raw_content)
            if not text:
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text.lower() in STATUS_COMMANDS:
                st = self.synthesizer.get_status_summary()
                engine_label = self.settings.llm_provider.upper()
                self._safe_reply(
                    message_id,
                    f"🟢 知识助理在线运行中（当前引擎：{engine_label}）！\n"
                    f"🧠 已内化外部参考原则：{st['total_principles']} 条（其中亲拍锁定 {st['locked_principles']} 条）\n"
                    f"📥 当前待内化笔记：{st['unsynthesized_count']} / {st['batch_threshold']} 条（满 {st['batch_threshold']} 条或每周日 21:00 自动内化）\n"
                    f"⚠️ 待裁决观点冲突：{st['pending_conflicts']} 项\n"
                    f"🔒 本地双层只读认知库：{st['local_vault_dir']}\n\n"
                    "💡 常用指令：发视频链接自动归档｜/内化｜/冲突｜/手册",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text in PLAYBOOK_COMMANDS:
                urls = self.synthesizer.get_playbook_urls()
                lines = ["📚 你的四大飞书《外部参考活体总纲》（随收藏笔记持续进化）："]
                for dom in ALL_DOMAINS:
                    short_name = DOMAIN_LOCAL_META[dom]["short_name"]
                    lines.append(f"• 【{short_name}】{urls.get(dom, '')}")
                lines.append(f"\n🔒 本地全AI双层只读认知库：{self.settings.local_vault_dir}")
                lines.append("   • 01_我的实战经验库（第一顺位 · 一手实证）")
                lines.append("   • 02_外部参考库_飞书自动同步（第二顺位 · 自动同步）")
                self._safe_reply(message_id, "\n".join(lines))
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text in CONFLICT_COMMANDS:
                pending = self.synthesizer.get_pending_conflicts()
                self._safe_reply(message_id, format_conflict_card_text(pending))
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text in SYNTHESIZE_COMMANDS:
                if not self._synth_running_lock.acquire(blocking=False):
                    self._safe_reply(message_id, "⏳ 正在执行知识内化中，请稍候完成后查看结果。")
                    self.tracker.mark_completed(message_id, chat_id=chat_id)
                    return
                try:
                    self._safe_reply(
                        message_id,
                        f"🧠 收到！正在调用 {self.settings.llm_provider.upper()} 扫描待内化笔记，对照 4 大总纲归纳提炼并检测观点冲突...",
                    )
                    report = self.synthesizer.run_synthesis(trigger_reason="手动指令触发")
                    self._safe_reply(message_id, format_synthesis_report_text(report))
                finally:
                    self._synth_running_lock.release()
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            parsed_conflict = self.synthesizer.parse_conflict_reply(text)
            if parsed_conflict is not None:
                cid, decision = parsed_conflict
                try:
                    res = self.synthesizer.resolve_conflict(cid, decision)
                    msg_lines = [
                        f"✅ 冲突 #{res['conflict_id']} 已按你的拍板永久锁定！",
                        f"🏷️ 领域：【{res['domain']}】",
                        f"📌 最终原则：[{res['principle_id']}] {res['title']} 🔒",
                        f"📝 定案内容：{strip_markdown_bold(res['rule'])}",
                        f"🎯 适用场景：{res['when_to_use']}",
                        f"🔗 飞书活体总纲已更新：{res['playbook_url']}",
                        f"🔒 本地双层只读认知库已同步刷新并重新加锁：{self.settings.local_vault_dir}",
                    ]
                    if res["remaining_pending"] > 0:
                        msg_lines.append(
                            f"\n⚠️ 还有 {res['remaining_pending']} 项冲突待你裁决，发 /冲突 查看下一条。"
                        )
                    self._safe_reply(message_id, "\n".join(msg_lines))
                except ValueError as val_err:
                    self._safe_reply(message_id, f"ℹ️ {val_err}")
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            has_douyin = extract_douyin_url(text) is not None
            if not has_douyin:
                self._safe_reply(
                    message_id,
                    "📎 我只归档你分享的链接，日常说话/提问不会分析也不会入库哦。\n"
                    "💡 如需内化复盘或处理冲突，可发：/内化、/冲突、/手册 或 状态",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            fast_dup = self.pipeline.check_duplicate_fast(text)
            if fast_dup:
                self._safe_reply(message_id, format_duplicate_reply(fast_dup))
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if is_retry:
                self._safe_reply(message_id, "🔄 电脑已恢复联网，正在自动续跑刚才挂起的归档任务...")

            outcome = self.pipeline.run(text, write_feishu=True)
            reply = format_feishu_reply(outcome)
            self._safe_reply(message_id, reply)
            self.tracker.mark_completed(message_id, chat_id=chat_id)

            if outcome.archive and not outcome.duplicate_entry:
                self._trigger_auto_synthesis_if_threshold(chat_id)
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

            self.tracker.mark_completed(message_id, chat_id=chat_id)
            self._safe_reply(message_id, f"❌ 处理失败：{exc}\n\n提示：若网络偶发抖动，可稍后重发链接再试。")
        finally:
            self.tracker.release_in_flight(message_id)

    def _on_message_receive(self, data: P2ImMessageReceiveV1) -> None:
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

            if not self.tracker.enqueue_task(message_id, chat_id, raw_content, create_time):
                return

            text = self._extract_message_text(raw_content)
            if text and not self._is_recognized_command(text):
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
        assert self.pipeline.feishu is not None
        start_reliable_worker_loop(
            tracker=self.tracker,
            feishu_client=self.pipeline.feishu.client,
            execute_task=self._execute_task,
            poll_interval_sec=10,
            history_sync_every_sec=30,
        )
        self._start_weekly_synthesis_loop()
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
        start_ws_health_watchdog(ws_client=ws_client, tracker=self.tracker, bot_key="knowledge")
        logger.info(
            "🚀 正在启动飞书「知识助理」长连接机器人（引擎=%s，休眠自愈看门狗 + 30秒离线补录 + 每周日/满%d条自动内化）...",
            self.settings.llm_provider,
            self.settings.synthesize_batch_threshold,
        )
        ws_client.start()
