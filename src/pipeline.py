"""核心处理流水线：双层防重 -> 抖音解析 -> Gemini 多模态三维拆解 -> 飞书归档 + 无水印视频留存。"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import DATA_DIR, Settings
from .douyin_parser import (
    DouyinMedia,
    extract_douyin_url,
    fetch_douyin_media,
    resolve_douyin_item_id,
)
from .feishu_client import ArchiveResult, FeishuKnowledgeClient, strip_markdown_bold
from .llm_analyzer import DouyinAnalysis, UnifiedAnalyzer

logger = logging.getLogger(__name__)


@dataclass
class ArchivedEntry:
    """本地去重索引中保存的已归档记录。"""

    item_id: str
    source_url: str
    title: str
    categories: list[str]
    doc_url: str
    archived_at: str
    saved_media_path: str = ""


@dataclass
class PipelineOutcome:
    """一次完整流水线的执行产物。"""

    source_url: str
    analysis: Optional[DouyinAnalysis] = None
    archive: Optional[ArchiveResult] = None
    saved_media_path: str = ""
    duplicate_entry: Optional[ArchivedEntry] = None


class ArchiveIndex:
    """线程安全的本地归档防重索引（同时按抖音 item_id 与短链 URL 双重查重）。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (DATA_DIR / "archive_index.json")
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("by_item_id", {})
                    raw.setdefault("by_url", {})
                    return raw
            except Exception as exc:
                logger.warning("读取防重索引失败，将重建索引: %s", exc)
        return {"by_item_id": {}, "by_url": {}}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _to_entry(self, d: dict[str, Any]) -> ArchivedEntry:
        return ArchivedEntry(
            item_id=str(d.get("item_id", "")),
            source_url=str(d.get("source_url", "")),
            title=str(d.get("title", "")),
            categories=list(d.get("categories") or []),
            doc_url=str(d.get("doc_url", "")),
            archived_at=str(d.get("archived_at", "")),
            saved_media_path=str(d.get("saved_media_path", "")),
        )

    def find_by_url(self, url: str) -> Optional[ArchivedEntry]:
        """按原始分享链接秒级查重。"""
        norm = (url or "").strip().rstrip("/")
        if not norm:
            return None
        with self._lock:
            item_id = self._data["by_url"].get(norm)
            if item_id and item_id in self._data["by_item_id"]:
                return self._to_entry(self._data["by_item_id"][item_id])
            return None

    def find_by_item_id(self, item_id: str) -> Optional[ArchivedEntry]:
        """按抖音唯一作品 ID 查重（即使用户重新复制生成了新短链也能精准识别）。"""
        if not item_id:
            return None
        with self._lock:
            hit = self._data["by_item_id"].get(item_id)
            return self._to_entry(hit) if hit else None

    def record(self, entry: ArchivedEntry) -> None:
        """登记一条新归档的作品，便于后续防重。"""
        with self._lock:
            payload = {
                "item_id": entry.item_id,
                "source_url": entry.source_url,
                "title": entry.title,
                "categories": entry.categories,
                "doc_url": entry.doc_url,
                "archived_at": entry.archived_at,
                "saved_media_path": entry.saved_media_path,
            }
            if entry.item_id:
                self._data["by_item_id"][entry.item_id] = payload
            norm_url = (entry.source_url or "").strip().rstrip("/")
            if norm_url and entry.item_id:
                self._data["by_url"][norm_url] = entry.item_id
            self._save()


def _sanitize_filename(name: str, max_len: int = 40) -> str:
    """清理文件名中的非法字符，确保 macOS 路径安全。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("._ ")
    return (cleaned or "未命名")[:max_len]


def _persist_no_watermark_media(
    media: DouyinMedia,
    analysis: DouyinAnalysis,
    save_dir: Path,
) -> str:
    """将下载的高清无水印原视频或图文原图永久保存到指定目录。"""
    save_dir.mkdir(parents=True, exist_ok=True)
    date_prefix = datetime.now().strftime("%Y%m%d")
    author_part = _sanitize_filename(media.author or "未知作者", max_len=16)
    title_part = _sanitize_filename(analysis.title or media.item_id, max_len=36)
    base_name = f"{date_prefix}_{author_part}_{title_part}"

    if media.media_type == "video" and media.raw_video_path and media.raw_video_path.exists():
        target = save_dir / f"{base_name}.mp4"
        if target.exists():
            target = save_dir / f"{base_name}_{media.item_id[-6:]}.mp4"
        shutil.copy2(media.raw_video_path, target)
        logger.info("高清无水印视频已留存: %s", target)
        return str(target)

    if media.media_type == "images" and media.image_paths:
        target_dir = save_dir / base_name
        if target_dir.exists():
            target_dir = save_dir / f"{base_name}_{media.item_id[-6:]}"
        target_dir.mkdir(parents=True, exist_ok=True)
        for img_path in media.image_paths:
            if img_path.exists():
                shutil.copy2(img_path, target_dir / img_path.name)
        logger.info("高清无水印图文已留存: %s", target_dir)
        return str(target_dir)

    return ""


def is_force_redo(raw_input: str) -> bool:
    """检查用户消息是否包含“重做 / 强制”指令，用于显式跳过防重检查。"""
    return bool(re.search(r"(?:重做|强制|重新归档|重新拆解)", raw_input or ""))


class DouyinToFeishuPipeline:
    """将用户输入（抖音口令/链接或纯文本）自动转化为飞书知识库沉淀。"""

    def __init__(self, settings: Settings, enable_feishu: bool = True) -> None:
        self.settings = settings
        self.analyzer = UnifiedAnalyzer(settings)
        self.feishu = FeishuKnowledgeClient(settings) if enable_feishu else None
        self.index = ArchiveIndex()

    def check_duplicate_fast(self, raw_input: str) -> Optional[ArchivedEntry]:
        """仅按原始短链做 0 耗时查重（用于在发“处理中”前立刻拦截相同复制）。"""
        if is_force_redo(raw_input):
            return None
        url = extract_douyin_url(raw_input)
        if not url:
            return None
        return self.index.find_by_url(url)

    def check_duplicate_deep(self, url: str) -> Optional[ArchivedEntry]:
        """跟随短链跳转提取唯一作品 ID 后查重（拦截重新复制生成的新短链）。"""
        hit = self.index.find_by_url(url)
        if hit:
            return hit
        item_id = resolve_douyin_item_id(url)
        if item_id:
            return self.index.find_by_item_id(item_id)
        return None

    def run(
        self,
        raw_input: str,
        write_feishu: bool = True,
        force: bool = False,
    ) -> PipelineOutcome:
        """执行端到端归档流水线。"""
        douyin_url = extract_douyin_url(raw_input)
        force_flag = force or is_force_redo(raw_input)
        media: Optional[DouyinMedia] = None

        try:
            if douyin_url:
                # 1. 双层防重校验（短链 + 真实作品 ID）
                if not force_flag:
                    dup = self.check_duplicate_deep(douyin_url)
                    if dup:
                        logger.info("检测到重复抖音作品，已拦截: item_id=%s, title=%s", dup.item_id, dup.title)
                        return PipelineOutcome(source_url=douyin_url, duplicate_entry=dup)

                logger.info("识别到抖音链接: %s，开始解析与下载媒体...", douyin_url)
                media = fetch_douyin_media(douyin_url, max_video_mb=self.settings.max_video_mb)
                # 若上面轻量解析未拿到 ID，拿到真实 item_id 后再做一次兜底查重
                if not force_flag and media.item_id:
                    dup = self.index.find_by_item_id(media.item_id)
                    if dup:
                        logger.info("解析后命中重复作品 ID，已拦截: %s", media.item_id)
                        return PipelineOutcome(source_url=douyin_url, duplicate_entry=dup)

                logger.info(
                    "抖音解析成功: type=%s, author=%s, desc=%s",
                    media.media_type,
                    media.author,
                    (media.raw_desc or "")[:40],
                )
                analysis = self.analyzer.analyze_knowledge(media)
            else:
                raise ValueError("当前仅支持处理分享链接。")

            # 2. 按配置将高清无水印原视频/图文永久留存到本机
            saved_media_path = ""
            if media and self.settings.save_no_watermark_video:
                try:
                    saved_media_path = _persist_no_watermark_media(
                        media=media,
                        analysis=analysis,
                        save_dir=self.settings.video_save_dir,
                    )
                except Exception as exc:
                    logger.warning("保存无水印原视频到本地失败（不影响飞书归档）: %s", exc)

            # 3. 写入飞书知识库（独立云文档 + 专题总册 + 多维表格）
            archive_res: Optional[ArchiveResult] = None
            if write_feishu and self.feishu:
                archive_res = self.feishu.archive_analysis(
                    analysis=analysis,
                    media=media,
                    source_url=douyin_url or "",
                )

            # 4. 写入本地防重索引
            if media and media.item_id and archive_res:
                self.index.record(
                    ArchivedEntry(
                        item_id=media.item_id,
                        source_url=douyin_url or "",
                        title=analysis.title,
                        categories=list(analysis.categories),
                        doc_url=archive_res.doc_url,
                        archived_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
                        saved_media_path=saved_media_path,
                    )
                )

            return PipelineOutcome(
                source_url=douyin_url or "",
                analysis=analysis,
                archive=archive_res,
                saved_media_path=saved_media_path,
            )
        finally:
            if media:
                media.cleanup()


def format_duplicate_reply(entry: ArchivedEntry) -> str:
    """生成重复发送同一条抖音链接时的友好提示消息。"""
    tags = " | ".join(entry.categories) if entry.categories else "已归档"
    lines = [
        "⚠️ 这条抖音内容你之前已经归档过啦（已自动拦截，避免重复占用空间和 Token）！",
        f"📌 原归档标题：{entry.title}",
        f"🏷️ 原归类方向：{tags}",
        f"📅 归档时间：{entry.archived_at}",
    ]
    if entry.doc_url:
        lines.append(f"📄 飞书云文档：{entry.doc_url}")
    if entry.saved_media_path:
        lines.append(f"🎬 本机无水印视频：{entry.saved_media_path}")
    lines.append("\n💡 如果你确实想重新拆解并生成新版文档，请在链接前加上「重做」两个字再发给我。")
    return "\n".join(lines)


def format_feishu_reply(outcome: PipelineOutcome) -> str:
    """生成发回飞书聊天窗口的清爽结果汇总消息。"""
    if outcome.duplicate_entry:
        return format_duplicate_reply(outcome.duplicate_entry)

    assert outcome.analysis is not None
    a = outcome.analysis
    tags = " | ".join(a.categories)
    lines = [
        "✅ 已自动归档进飞书知识库！",
        f"📌 标题：{a.title}",
        f"🏷️ 归类：{tags}",
        f"💡 摘要：{strip_markdown_bold(a.summary)}",
    ]

    if a.ai_knowledge.strip():
        preview = strip_markdown_bold(a.ai_knowledge.strip().splitlines()[0])[:70]
        lines.append(f"🤖 AI知识点：{preview}...")
    if a.media_growth.strip():
        preview = strip_markdown_bold(a.media_growth.strip().splitlines()[0])[:70]
        lines.append(f"🎬 自媒体帮助：{preview}...")
    if a.finance_knowledge.strip():
        preview = strip_markdown_bold(a.finance_knowledge.strip().splitlines()[0])[:70]
        lines.append(f"💰 投资理财：{preview}...")
    if a.viral_script.strip():
        preview = strip_markdown_bold(a.viral_script.strip().splitlines()[0])[:70]
        lines.append(f"🔥 爆款脚本：{preview}...")

    if outcome.archive:
        lines.append(f"\n📄 独立云文档：{outcome.archive.doc_url}")
        if outcome.archive.appended_compendiums:
            comp_names = "、".join(f"《{k}总册》" for k in outcome.archive.appended_compendiums)
            lines.append(f"📚 已同步追加：{comp_names}")
        lines.append("📊 已同步写入知识库多维表格（状态：未消化）")

    if outcome.saved_media_path:
        lines.append(f"🎬 无水印素材已存本机：{outcome.saved_media_path}")

    return "\n".join(lines)
