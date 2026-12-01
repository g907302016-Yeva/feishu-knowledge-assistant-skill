"""专属拉片机器人（拉片助理）：支持 Gemini 多模态与 DeepSeek(+ASR) 双引擎导出无水印视频 + 拉片文稿。"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateFileRequest,
    CreateFileRequestBody,
    CreateMessageRequest,
    CreateMessageRequestBody,
    P2ImMessageReceiveV1,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

from .config import Settings
from .douyin_parser import DouyinMedia, extract_douyin_url, fetch_douyin_media
from .llm_analyzer import LapianScript, UnifiedAnalyzer
from .offline_sync import OfflineSyncTracker, is_transient_error, start_reliable_worker_loop

logger = logging.getLogger(__name__)

# 飞书 IM 单文件上传大小限制为 30MB，预留安全阈值 29MB
FEISHU_MAX_FILE_MB = 29.0


def _sanitize_name(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (text or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("._ ")
    return (cleaned or "未命名")[:max_len]


class FeishuLapianBot:
    """专门负责拉片的飞书长连接机器人：发链接 -> 导出高清无水印原视频 + 逐字稿拉片文稿。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.analyzer = UnifiedAnalyzer(settings)
        self.feishu = (
            lark.Client.builder()
            .app_id(settings.lapian_feishu_app_id)
            .app_secret(settings.lapian_feishu_app_secret)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        self.tracker = OfflineSyncTracker("lapian")

    def _reply_text(self, message_id: str, text: str) -> None:
        req = (
            ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                ReplyMessageRequestBody.builder()
                .msg_type("text")
                .content(json.dumps({"text": text}, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self.feishu.im.v1.message.reply(req)
        if not resp.success():
            logger.error("拉片助理回复文本失败 (code=%s, msg=%s)", resp.code, resp.msg)

    def _safe_reply(self, message_id: str, text: str) -> None:
        try:
            self._reply_text(message_id, text)
        except Exception as exc:
            logger.warning("拉片助理回复飞书消息失败（可能正处于休眠/断网）: %s", exc)

    def _send_file_to_chat(self, chat_id: str, file_path: Path, file_type: str = "stream") -> bool:
        """上传本地文件并作为飞书文件消息直接发到聊天窗口。"""
        if not file_path.exists():
            return False
        size_mb = file_path.stat().st_size / (1024 * 1024)
        if size_mb > FEISHU_MAX_FILE_MB:
            logger.info("文件超过飞书 29MB 直传阈值 (%.1fMB)，跳过直传: %s", size_mb, file_path)
            return False

        try:
            with file_path.open("rb") as fp:
                up_req = (
                    CreateFileRequest.builder()
                    .request_body(
                        CreateFileRequestBody.builder()
                        .file_type(file_type)
                        .file_name(file_path.name)
                        .file(fp)
                        .build()
                    )
                    .build()
                )
                up_resp = self.feishu.im.v1.file.create(up_req)
            if not up_resp.success() or not up_resp.data or not up_resp.data.file_key:
                logger.warning("上传文件到飞书失败 (code=%s, msg=%s)", up_resp.code, up_resp.msg)
                return False

            send_req = (
                CreateMessageRequest.builder()
                .receive_id_type("chat_id")
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(chat_id)
                    .msg_type("file")
                    .content(json.dumps({"file_key": up_resp.data.file_key}, ensure_ascii=False))
                    .build()
                )
                .build()
            )
            send_resp = self.feishu.im.v1.message.create(send_req)
            if not send_resp.success():
                logger.warning("发送飞书文件消息失败 (code=%s, msg=%s)", send_resp.code, send_resp.msg)
                return False
            return True
        except Exception as exc:
            logger.warning("发送文件到飞书出现异常: %s", exc)
            return False

    def _extract_text(self, raw_content: str) -> str:
        try:
            payload = json.loads(raw_content or "{}")
        except json.JSONDecodeError:
            return (raw_content or "").strip()
        if isinstance(payload.get("text"), str):
            return payload["text"].strip()
        return ""

    def _save_bundle(
        self,
        media: DouyinMedia,
        script: LapianScript,
        source_url: str,
    ) -> tuple[Path, Optional[Path], Path]:
        """在 LAPIAN_SAVE_DIR 下创建专属拉片目录并导出无水印原视频 + 文稿 .md。"""
        base_dir = self.settings.lapian_save_dir
        base_dir.mkdir(parents=True, exist_ok=True)
        date_str = datetime.now().strftime("%Y%m%d")
        folder_name = f"{date_str}_{_sanitize_name(media.author or '未知作者', 14)}_{_sanitize_name(script.title, 28)}"
        out_dir = base_dir / folder_name
        if out_dir.exists():
            out_dir = base_dir / f"{folder_name}_{datetime.now().strftime('%H%M%S')}"
        out_dir.mkdir(parents=True, exist_ok=True)

        saved_video: Optional[Path] = None
        if media.media_type == "video" and media.raw_video_path and media.raw_video_path.exists():
            saved_video = out_dir / f"{_sanitize_name(script.title, 30)}_无水印.mp4"
            shutil.copy2(media.raw_video_path, saved_video)
        elif media.media_type == "images" and media.image_paths:
            img_dir = out_dir / "无水印图文原图"
            img_dir.mkdir(exist_ok=True)
            for p in media.image_paths:
                if p.exists():
                    shutil.copy2(p, img_dir / p.name)

        md_content = "\n".join(
            [
                f"# 🎬 {script.title}",
                "",
                f"- **作者**：@{media.author or '未知'}",
                f"- **热度**：👍 {media.digg_count} / ⭐ {media.collect_count} / 💬 {media.comment_count}",
                f"- **原链接**：{source_url}",
                f"- **导出时间**：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
                "",
                "---",
                "",
                "## 🔥 黄金前 3 秒钩子",
                "",
                script.hook_3s.strip(),
                "",
                "## 🎞️ 分段节奏拉片",
                "",
                script.structure_beats.strip(),
                "",
                "## 🧩 可复用爆款结构公式",
                "",
                script.script_formula.strip(),
                "",
                "---",
                "",
                "## 🗣️ 完整口播逐字稿",
                "",
                script.clean_transcript.strip(),
                "",
            ]
        )
        md_path = out_dir / f"{_sanitize_name(script.title, 30)}_拉片文稿.md"
        md_path.write_text(md_content, encoding="utf-8")
        return out_dir, saved_video, md_path

    def _execute_task(
        self,
        message_id: str,
        chat_id: str,
        raw_content: str,
        is_retry: bool = False,
    ) -> None:
        """执行一条拉片待定任务：成功则标完成；遇合盖休眠/断网/超时则自动挂起待开盖续跑。"""
        media: Optional[DouyinMedia] = None
        try:
            text = self._extract_text(raw_content)
            if not text:
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text.lower() in {"ping", "测试", "状态"}:
                self._safe_reply(
                    message_id,
                    f"🟢 拉片助理在线运行中（当前引擎：{self.settings.llm_provider.upper()}）！把想拉片的视频链接发给我，我会自动导出高清无水印视频 + 完整逐字稿与拉片文稿（合盖断网或关机均会自动挂起，开盖联网后 20 秒内自动续跑）。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            url = extract_douyin_url(text)
            if not url:
                self._safe_reply(
                    message_id,
                    "📎 我只处理你分享的视频链接，日常说话/提问不会导出哦。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if is_retry:
                self._safe_reply(message_id, "🔄 电脑已恢复联网，正在自动续跑刚才挂起的拉片导出任务...")

            media = fetch_douyin_media(url, max_video_mb=self.settings.max_video_mb)
            script = self.analyzer.analyze_lapian(media)
            out_dir, saved_video, md_path = self._save_bundle(media, script, url)

            transcript_preview = script.clean_transcript.strip()
            if len(transcript_preview) > 1800:
                transcript_preview = transcript_preview[:1800] + "\n...(完整逐字稿请查看下方发送的 .md 文稿文件)"

            video_size_note = ""
            if saved_video and saved_video.exists():
                size_mb = saved_video.stat().st_size / (1024 * 1024)
                if size_mb <= FEISHU_MAX_FILE_MB:
                    sent_video = self._send_file_to_chat(chat_id, saved_video, file_type="mp4")
                    video_size_note = (
                        f"🎥 无水印高清视频（{size_mb:.1f}MB）已直接发到本聊天窗口，同时保存在本机！"
                        if sent_video
                        else f"🎥 无水印高清视频（{size_mb:.1f}MB）已保存至本机。"
                    )
                else:
                    video_size_note = (
                        f"🎥 无水印高清视频为 {size_mb:.1f}MB（超过飞书 30MB 直传限制），已原画完整保存到本机！"
                    )

            self._send_file_to_chat(chat_id, md_path, file_type="stream")

            summary_lines = [
                "✅ 拉片素材与文稿导出完成！",
                f"🎬 标题：{script.title}",
                f"👤 作者：@{media.author or '未知'}（👍 {media.digg_count} / ⭐ {media.collect_count}）",
                "",
                f"🔥 【黄金前3秒】\n{script.hook_3s.strip()}",
                "",
                f"🧩 【爆款结构公式】\n{script.script_formula.strip()}",
                "",
                f"🗣️ 【口播逐字稿】\n{transcript_preview}",
                "",
                video_size_note,
                f"📁 本机保存目录：{out_dir}",
            ]
            self._safe_reply(message_id, "\n".join(line for line in summary_lines if line is not None))
            self.tracker.mark_completed(message_id, chat_id=chat_id)
        except Exception as exc:
            logger.exception("拉片助理处理任务 %s 出现异常", message_id)
            if is_transient_error(exc):
                kept, should_notify = self.tracker.postpone_task(message_id, str(exc))
                if kept:
                    logger.warning("拉片任务 %s 因休眠/断网/超时已挂起待续跑。", message_id)
                    if should_notify:
                        self._safe_reply(
                            message_id,
                            "⏸️ 检测到电脑休眠或网络中断，拉片任务已自动加入「待定队列」挂起！\n"
                            "电脑开盖恢复联网后我会自动继续导出无水印视频和文稿，无需你重新发送。",
                        )
                    return

            self.tracker.mark_completed(message_id, chat_id=chat_id)
            self._safe_reply(message_id, f"❌ 拉片导出失败：{exc}\n\n请确认链接有效后重试。")
        finally:
            self.tracker.release_in_flight(message_id)
            if media:
                media.cleanup()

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

            text = self._extract_text(raw_content)
            if text and extract_douyin_url(text):
                self._safe_reply(
                    message_id,
                    f"🎬 收到拉片需求！已加入任务队列，正在下载高清无水印视频并交由 {self.settings.llm_provider.upper()} 提取逐字稿（若中途合盖休眠，开盖联网后会自动续跑）...",
                )

            if self.tracker.try_claim_in_flight(message_id):
                threading.Thread(
                    target=self._execute_task,
                    args=(message_id, chat_id, raw_content, False),
                    daemon=True,
                ).start()
        except Exception:
            logger.exception("拉片助理事件回调异常")

    def start(self) -> None:
        start_reliable_worker_loop(
            tracker=self.tracker,
            feishu_client=self.feishu,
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
            app_id=self.settings.lapian_feishu_app_id,
            app_secret=self.settings.lapian_feishu_app_secret,
            event_handler=event_handler,
            log_level=lark.LogLevel.INFO,
        )
        logger.info("🎬 正在启动飞书「拉片助理」长连接机器人（引擎：%s）...", self.settings.llm_provider)
        ws_client.start()
