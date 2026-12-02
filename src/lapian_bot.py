"""独立「文案拉片」飞书机器人（纯文案 8 维深度拆解、零视频留存、支持 Gemini + DeepSeek 双引擎）：

核心特性：
1. 彻底不下载留存视频：仅流式提取极小临时音频用于高保真转写，用完立刻清理，零硬盘视频占用；
2. 按「账号维度 / 视频合集维度」自动合并写入飞书知识库（如《📝 文案拉片库》）：
   - 属于合集的视频 -> 合并进 `📚 [合集] 《合集名》（@作者名）`
   - 普通账号作品 -> 合并进 `👤 [账号] @作者名 — 文案拆解集`
   后续新发同账号/同合集视频自动增量追加进同一份云文档；
3. 编导级 8 维深度文案拆解（核心议题与受众 / 黄金前3秒开头钩子 / 文案结构与推进骨架 / 情绪曲线与金句 / 结尾钩子与互动设计 / 仿写公式 / 完整逐字稿），
   统一中文首字缩进 + 重点原生加粗；
4. 精确记录保存时刻的点赞、收藏、评论、分享量与采集时间；
5. 全局按抖音作品唯一 ID 永久去重：重复视频直接跳过绝不重复拆解（加「重做」可强制重跑）；
6. 支持单条消息一次发 1 条或多条链接，内置持久化待定队列、30 秒离线补录与休眠自愈看门狗。
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import lark_oapi as lark
from lark_oapi.api.docx.v1 import (
    Block,
    CreateDocumentBlockChildrenRequest,
    CreateDocumentBlockChildrenRequestBody,
    Image,
    PatchDocumentBlockRequest,
    ReplaceImageRequest,
    UpdateBlockRequest,
)
from lark_oapi.api.drive.v1 import (
    UploadAllMediaRequest,
    UploadAllMediaRequestBody,
)
from lark_oapi.api.im.v1 import (
    P2ImMessageReceiveV1,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)
from lark_oapi.api.wiki.v2 import (
    CreateSpaceNodeRequest,
    GetNodeSpaceRequest,
    Node,
)
from pydantic import BaseModel, Field

from .config import DATA_DIR, Settings, parse_feishu_url
from .douyin_parser import (
    DouyinMedia,
    extract_all_douyin_urls,
    fetch_douyin_media,
    resolve_douyin_item_id,
)
from .feishu_client import (
    CHINESE_INDENT,
    _block_divider,
    _block_heading2,
    _block_heading3,
    _block_paragraph,
    _make_text_run,
    _multiline_to_blocks,
    _parse_bold_runs,
    strip_markdown_bold,
)
from .llm_analyzer import UnifiedAnalyzer
from .offline_sync import (
    OfflineSyncTracker,
    is_transient_error,
    start_reliable_worker_loop,
    start_ws_health_watchdog,
)
from .pipeline import is_force_redo

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------------------
# 编导级 8 维文案拆解结构化模型
# ------------------------------------------------------------------------------


class CopywritingBreakdown(BaseModel):
    """纯文案拉片 8 维深度拆解结构化输出。"""

    title: str = Field(description="18 字以内、清晰可检索的单篇文案标题（去掉标题党情绪废话）。")
    one_line_summary: str = Field(description="30~60 字一句话点出这篇文案最核心的爆点与价值。")
    core_topic_and_audience: str = Field(
        description=(
            "【核心议题与目标受众】拆解：1) 这篇文案真正讨论的核心命题/底层冲突是什么；"
            "2) 精准狙击了哪类人群的什么痛点、渴望或情绪共鸣（2~4 行，用 **重点** 标出核心词）。"
        )
    )
    hook_3s: str = Field(
        description=(
            "【黄金前 3 秒开头钩子】逐字摘录开头原话，点明所用的钩子类型（反差/痛点/悬念/数字利益/反常识/人群筛选等），"
            "并拆解它为什么能在前 3 秒瞬间锁住划屏注意力（用 **重点** 标注关键机制）。"
        )
    )
    copy_structure: str = Field(
        description=(
            "【文案结构与推进骨架】按逻辑段落拆解全文起承转合（如：引入→痛点放大→转折反转→核心论点/案例→收束），"
            "点出每一段承担的留存作用与衔接转场句（分条换行，用 **重点** 标注结构名）。"
        )
    )
    emotion_and_style: str = Field(
        description=(
            "【情绪曲线、表达风格与高传播金句】拆解：1) 整篇情绪如何起伏递进；2) 账号人设口吻与句式节奏特点（短句/排比/反问/降维类比）；"
            "3) 摘录 2~4 句最具传播力或可复用的金句原话（分条换行，用 **重点** 标注）。"
        )
    )
    ending_hook: str = Field(
        description=(
            "【结尾钩子与互动转化设计】逐字分析结尾收口方式：如何触发点赞/收藏/评论区争论/关注追更或私信引流；"
            "如果结尾留白或升华，拆解其心理余韵设计。"
        )
    )
    reusable_formula: str = Field(
        description=(
            "【可直接套用的仿写结构公式】把这篇文案抽象成 1 套带填空位的通用脚本骨架模板（例如：`[反常识结论] + [3个具体痛点场景] + [核心解决方案] + [结尾互动钩子]`），"
            "方便后续换选题直接套用仿写。"
        )
    )
    clean_transcript: str = Field(
        description="高保真、一字不漏还原完整口播逐字稿（或图文全部文字），合理分段、标点清晰，保留原汁原味的口语节奏、反转词与关键数字。"
    )


COPYWRITING_SYSTEM_PROMPT = """你是一位千万粉爆款短视频总编导兼顶级文案拆解专家。
用户发来一条想要「纯文案深度拉片」的短视频（音频口播或图文内容），请你专注于**文字与表达底层逻辑**，完成编导级 8 维深度拆解：
1. 【高保真完整逐字稿】：一字不漏准确听写出全部口播内容，按语义自然分段、标点规范，保留口语停顿、转折词、数字与金句；
2. 【8 维深度拉片】：严禁泛泛而谈说空话，每一项都必须紧扣原话举证拆解：
   - 核心议题与目标受众（底层命题 + 情绪/痛点靶心）
   - 黄金前 3 秒开头钩子（摘录原话 + 钩子类型 + 留人机理）
   - 文案结构与推进骨架（逐段起承转合 + 留存转折点）
   - 情绪曲线、表达风格与高传播金句（节奏特征 + 金句摘录）
   - 结尾钩子与互动转化设计（赞/评/藏/关/转化的触发设计）
   - 可直接套用的爆款仿写公式模板（抽象出可替换槽位）
3. 【重点加粗规范】：在各拆解字段中，主动用 Markdown 双星号 `**重点**` 标出 1~3 处最关键的钩子词、结构名或核心规律，切忌整段全加粗。
4. 全程使用地道、锋利、干练的简体中文，严格按 JSON Schema 输出。"""


class CopywritingAnalyzer:
    """双引擎纯文案拉片分析器（Gemini 直听音频/读图文，DeepSeek 走 ASR 转写+结构化推理）。"""

    def __init__(self, settings: Settings, analyzer: Optional[UnifiedAnalyzer] = None) -> None:
        self.settings = settings
        self.analyzer = analyzer or UnifiedAnalyzer(settings)

    def analyze(self, media: DouyinMedia) -> CopywritingBreakdown:
        """分析轻量音频或图文，输出 8 维文案深度拆解与完整逐字稿。"""
        mix_line = f"所属合集：《{media.mix_name}》\n" if media.mix_name else ""
        pub_line = f"发布日期：{media.publish_time}\n" if media.publish_time else ""
        meta_prompt = (
            f"抖音作者：@{media.author or '未知'}\n"
            f"{mix_line}{pub_line}"
            f"原视频文案/简介：{media.raw_desc or '无'}\n"
            f"实时互动数据：👍 点赞 {media.digg_count} / ⭐ 收藏 {media.collect_count} / "
            f"💬 评论 {media.comment_count} / ↗️ 分享 {media.share_count}\n\n"
            "请仔细听完完整口播音频（或读完所有图文页），按 JSON Schema 输出高保真逐字稿与编导级 8 维文案拆解。"
        )
        raw_json, asr_transcript = self.analyzer.run_media_json(
            media=media,
            system_prompt=COPYWRITING_SYSTEM_PROMPT,
            meta_prompt=meta_prompt,
            schema_model=CopywritingBreakdown,
            audio_only=True,
        )
        parsed = CopywritingBreakdown.model_validate_json(raw_json)
        if asr_transcript and not parsed.clean_transcript.strip():
            parsed.clean_transcript = asr_transcript
        return parsed


# ------------------------------------------------------------------------------
# 按账号/合集维度合并写入飞书知识库 + 永久作品 ID 防重索引
# ------------------------------------------------------------------------------


@dataclass
class MergedDocInfo:
    """一次文案拉片合并归档后的结果定位。"""

    group_key: str
    group_kind: str  # "mix" | "user"
    group_label: str
    doc_title: str
    doc_url: str
    entry_index: int
    is_new_doc: bool


class CopywritingWikiStore:
    """管理飞书知识库《📝 文案拉片库》下的账号/合集合并云文档及永久去重索引。"""

    def __init__(self, settings: Settings, feishu_client: lark.Client) -> None:
        self.settings = settings
        self.client = feishu_client
        self.store_path: Path = DATA_DIR / "copywriting_store.json"
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()
        self._space_id: Optional[str] = None
        self._parent_node_token: Optional[str] = None
        self._base_domain: str = self._detect_base_domain()

    def _detect_base_domain(self) -> str:
        for cand in (self.settings.lapian_wiki_parent_url, self.settings.feishu_wiki_parent_url):
            if cand.startswith("http"):
                parsed = urlparse(cand)
                if parsed.scheme and parsed.netloc:
                    return f"{parsed.scheme}://{parsed.netloc}"
        return "https://feishu.cn"

    def _load(self) -> dict[str, Any]:
        if self.store_path.exists():
            try:
                raw = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("by_item_id", {})
                    raw.setdefault("by_url", {})
                    raw.setdefault("groups", {})
                    return raw
            except Exception as exc:
                logger.warning("读取文案拉片索引失败，将重建: %s", exc)
        return {"by_item_id": {}, "by_url": {}, "groups": {}}

    def _save(self) -> None:
        self.store_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def find_duplicate_by_url(self, url: str) -> Optional[dict[str, Any]]:
        norm = (url or "").strip().rstrip("/")
        if not norm:
            return None
        with self._lock:
            iid = self._data["by_url"].get(norm)
            if iid and iid in self._data["by_item_id"]:
                return dict(self._data["by_item_id"][iid])
            return None

    def find_duplicate_by_item_id(self, item_id: str) -> Optional[dict[str, Any]]:
        if not item_id:
            return None
        with self._lock:
            hit = self._data["by_item_id"].get(item_id)
            return dict(hit) if hit else None

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            groups = list(self._data.get("groups", {}).values())
            total_items = len(self._data.get("by_item_id", {}))
        return {
            "total_items": total_items,
            "total_groups": len(groups),
            "groups": sorted(groups, key=lambda g: g.get("updated_at", ""), reverse=True),
            "parent_url": self.settings.lapian_wiki_parent_url or self.settings.feishu_wiki_parent_url,
        }

    def _ensure_wiki_parent(self) -> tuple[str, str]:
        if self._space_id and self._parent_node_token:
            return self._space_id, self._parent_node_token
        parent_url = self.settings.lapian_wiki_parent_url or self.settings.feishu_wiki_parent_url
        ref = parse_feishu_url(parent_url)
        if not ref.token:
            raise ValueError("LAPIAN_WIKI_PARENT_URL 未配置或无效，请填写「📝 文案拉片库」飞书知识库节点链接。")
        resp = self.client.wiki.v2.space.get_node(GetNodeSpaceRequest.builder().token(ref.token).build())
        if not resp.success() or not resp.data or not resp.data.node:
            raise RuntimeError(
                f"读取飞书知识库节点失败 (code={resp.code}, msg={resp.msg})。"
                "请确认「文案拉片」已开通 wiki:wiki / docx:document 权限，并已加入目标知识库可编辑成员。"
            )
        self._space_id = resp.data.node.space_id
        self._parent_node_token = resp.data.node.node_token
        return self._space_id, self._parent_node_token

    def _create_wiki_doc(self, title: str) -> tuple[str, str, str]:
        space_id, parent_token = self._ensure_wiki_parent()
        node_body = (
            Node.builder()
            .obj_type("docx")
            .node_type("origin")
            .parent_node_token(parent_token)
            .title(title)
            .build()
        )
        resp = self.client.wiki.v2.space_node.create(
            CreateSpaceNodeRequest.builder().space_id(space_id).request_body(node_body).build()
        )
        if not resp.success() or not resp.data or not resp.data.node:
            raise RuntimeError(f"在文案拉片库创建云文档失败 (code={resp.code}, msg={resp.msg})")
        created = resp.data.node
        wiki_url = f"{self._base_domain}/wiki/{created.node_token}"
        return created.obj_token, created.node_token, wiki_url

    def _append_blocks(self, doc_token: str, blocks: list[Block]) -> None:
        if not blocks:
            return
        for i in range(0, len(blocks), 40):
            batch = blocks[i : i + 40]
            req = (
                CreateDocumentBlockChildrenRequest.builder()
                .document_id(doc_token)
                .block_id(doc_token)
                .request_body(
                    CreateDocumentBlockChildrenRequestBody.builder()
                    .children(batch)
                    .index(-1)
                    .build()
                )
                .build()
            )
            resp = self.client.docx.v1.document_block_children.create(req)
            if not resp.success():
                raise RuntimeError(f"写入飞书文案拉片文档失败 (code={resp.code}, msg={resp.msg})")

    def _insert_centered_avatar(self, doc_token: str, avatar_path: Optional[Path]) -> None:
        if not avatar_path or not avatar_path.exists():
            return
        try:
            img_block = Block.builder().block_type(27).image(Image.builder().align(2).build()).build()
            c_resp = self.client.docx.v1.document_block_children.create(
                CreateDocumentBlockChildrenRequest.builder()
                .document_id(doc_token)
                .block_id(doc_token)
                .request_body(CreateDocumentBlockChildrenRequestBody.builder().children([img_block]).index(-1).build())
                .build()
            )
            if not c_resp.success() or not c_resp.data or not c_resp.data.children:
                return
            img_block_id = c_resp.data.children[0].block_id
            with avatar_path.open("rb") as fp:
                u_resp = self.client.drive.v1.media.upload_all(
                    UploadAllMediaRequest.builder()
                    .request_body(
                        UploadAllMediaRequestBody.builder()
                        .file_name(avatar_path.name)
                        .parent_type("docx_image")
                        .parent_node(img_block_id)
                        .size(avatar_path.stat().st_size)
                        .file(fp)
                        .build()
                    )
                    .build()
                )
            if not u_resp.success() or not u_resp.data or not u_resp.data.file_token:
                return
            self.client.docx.v1.document_block.patch(
                PatchDocumentBlockRequest.builder()
                .document_id(doc_token)
                .block_id(img_block_id)
                .request_body(
                    UpdateBlockRequest.builder()
                    .replace_image(
                        ReplaceImageRequest.builder()
                        .token(u_resp.data.file_token)
                        .width(88)
                        .height(88)
                        .align(2)
                        .build()
                    )
                    .build()
                )
                .build()
            )
        except Exception as exc:
            logger.debug("插入文案拉片作者头像跳过: %s", exc)

    @staticmethod
    def _resolve_group(media: DouyinMedia) -> tuple[str, str, str, str]:
        """按合集优先、否则按账号维度确定归属分组：(group_key, group_kind, group_label, doc_title)。"""
        author = media.author or "未知作者"
        if media.mix_id and media.mix_name:
            gkey = f"mix:{media.mix_id}"
            label = f"合集《{media.mix_name}》（@{author}）"
            title = f"📚 [合集] 《{media.mix_name}》（@{author}）"
            return gkey, "mix", label, title
        user_id_part = media.author_sec_uid or author
        gkey = f"user:{user_id_part}"
        label = f"账号 @{author}"
        title = f"👤 [账号] @{author} — 文案拆解集"
        return gkey, "user", label, title

    def append_breakdown(self, media: DouyinMedia, breakdown: CopywritingBreakdown) -> MergedDocInfo:
        """按账号/合集维度查找或新建合并文档，并将本次 8 维文案拆解与互动数据快照追加写入。"""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        gkey, gkind, glabel, doc_title = self._resolve_group(media)

        with self._lock:
            group = self._data["groups"].get(gkey)
            is_new_doc = False
            if not group or not group.get("doc_token"):
                doc_token, node_token, doc_url = self._create_wiki_doc(doc_title)
                is_new_doc = True
                self._insert_centered_avatar(doc_token, media.avatar_path)
                header_blocks: list[Block] = [
                    _block_paragraph([_make_text_run(glabel, bold=True)], align=2),
                    _block_paragraph(
                        [
                            _make_text_run(
                                f"由「文案拉片」按{'合集' if gkind == 'mix' else '账号'}维度自动合并维护｜纯文案 8 维深度拆解，永久去重不下载视频",
                            )
                        ],
                        align=2,
                    ),
                    _block_divider(),
                ]
                self._append_blocks(doc_token, header_blocks)
                group = {
                    "group_key": gkey,
                    "group_kind": gkind,
                    "group_label": glabel,
                    "author": media.author or "未知作者",
                    "mix_name": media.mix_name or "",
                    "doc_title": doc_title,
                    "doc_token": doc_token,
                    "node_token": node_token,
                    "doc_url": doc_url,
                    "count": 0,
                    "created_at": now_str,
                    "updated_at": now_str,
                }
                self._data["groups"][gkey] = group
            else:
                doc_token = group["doc_token"]
                doc_url = group["doc_url"]
                doc_title = group["doc_title"]

            entry_index = int(group.get("count", 0)) + 1

            pub_part = f"   |   发布日期：{media.publish_time}" if media.publish_time else ""
            stats_line = (
                f"👍 点赞 {media.digg_count}  ·  ⭐ 收藏 {media.collect_count}  ·  "
                f"💬 评论 {media.comment_count}  ·  ↗️ 分享 {media.share_count}"
            )
            entry_blocks: list[Block] = [
                _block_heading2(f"第 {entry_index} 篇｜{breakdown.title}"),
                _block_paragraph(
                    [
                        _make_text_run("📊 保存时互动数据：", bold=True),
                        _make_text_run(stats_line),
                    ]
                ),
                _block_paragraph(
                    [
                        _make_text_run("🕒 记录时间：", bold=True),
                        _make_text_run(f"{now_str}{pub_part}   |   "),
                        _make_text_run("🔗 查看原视频 →", bold=True, link_url=media.source_url),
                    ]
                ),
                _block_paragraph(
                    [_make_text_run(f"{CHINESE_INDENT}💡 一句话亮点：", bold=True)]
                    + _parse_bold_runs(breakdown.one_line_summary)
                ),
                _block_heading3("🎯 1. 核心议题与目标受众"),
                *_multiline_to_blocks(breakdown.core_topic_and_audience, as_bullets=True, indent_first_line=True),
                _block_heading3("⚡ 2. 黄金前 3 秒开头钩子"),
                *_multiline_to_blocks(breakdown.hook_3s, as_bullets=False, indent_first_line=True),
                _block_heading3("🧩 3. 文案结构与推进骨架"),
                *_multiline_to_blocks(breakdown.copy_structure, as_bullets=True, indent_first_line=True),
                _block_heading3("🎭 4. 情绪曲线、表达风格与高传播金句"),
                *_multiline_to_blocks(breakdown.emotion_and_style, as_bullets=True, indent_first_line=True),
                _block_heading3("🪝 5. 结尾钩子与互动转化设计"),
                *_multiline_to_blocks(breakdown.ending_hook, as_bullets=False, indent_first_line=True),
                _block_heading3("📐 6. 可直接套用的爆款仿写公式"),
                *_multiline_to_blocks(breakdown.reusable_formula, as_bullets=False, indent_first_line=True),
                _block_heading3("🗣️ 7. 高保真完整口播逐字稿"),
                *_multiline_to_blocks(breakdown.clean_transcript, as_bullets=False, indent_first_line=True),
                _block_divider(),
            ]
            self._append_blocks(doc_token, entry_blocks)

            group["count"] = entry_index
            group["updated_at"] = now_str
            item_record = {
                "item_id": media.item_id,
                "source_url": media.source_url,
                "title": breakdown.title,
                "author": media.author or "未知作者",
                "mix_name": media.mix_name or "",
                "group_key": gkey,
                "group_label": glabel,
                "doc_url": doc_url,
                "entry_index": entry_index,
                "stats": {
                    "digg_count": media.digg_count,
                    "collect_count": media.collect_count,
                    "comment_count": media.comment_count,
                    "share_count": media.share_count,
                },
                "archived_at": now_str,
            }
            if media.item_id:
                self._data["by_item_id"][media.item_id] = item_record
            norm_url = (media.source_url or "").strip().rstrip("/")
            if norm_url and media.item_id:
                self._data["by_url"][norm_url] = media.item_id
            self._save()

            logger.info(
                "✅ 文案拉片已合并写入 [%s] 第 %d 篇: %s -> %s",
                glabel,
                entry_index,
                breakdown.title,
                doc_url,
            )
            return MergedDocInfo(
                group_key=gkey,
                group_kind=gkind,
                group_label=glabel,
                doc_title=doc_title,
                doc_url=doc_url,
                entry_index=entry_index,
                is_new_doc=is_new_doc,
            )


# ------------------------------------------------------------------------------
# 独立「文案拉片」长连接机器人
# ------------------------------------------------------------------------------


class FeishuLapianBot:
    """飞书「文案拉片」长连接机器人（纯文案 8 维拆解、按账号/合集自动合并、永久去重不下载视频、双引擎兼容）。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.feishu = (
            lark.Client.builder()
            .app_id(settings.lapian_feishu_app_id)
            .app_secret(settings.lapian_feishu_app_secret)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        self.analyzer = CopywritingAnalyzer(settings)
        self.store = CopywritingWikiStore(settings, self.feishu)
        self.tracker = OfflineSyncTracker("lapian")

    def _extract_text(self, raw_content: str) -> str:
        try:
            payload = json.loads(raw_content or "{}")
        except json.JSONDecodeError:
            return (raw_content or "").strip()
        if "text" in payload and isinstance(payload["text"], str):
            return payload["text"].strip()
        parts: list[str] = []
        for v in payload.values():
            if isinstance(v, dict):
                if v.get("title"):
                    parts.append(str(v["title"]))
                for row in v.get("content") or []:
                    for el in row:
                        if el.get("text"):
                            parts.append(str(el["text"]))
                        if el.get("href"):
                            parts.append(str(el["href"]))
        return "\n".join(parts).strip()

    def _safe_reply(self, message_id: str, text: str) -> None:
        try:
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
                logger.error("文案拉片回复文本失败 (code=%s, msg=%s)", resp.code, resp.msg)
        except Exception as exc:
            logger.warning("文案拉片回复消息失败（可能正处于断网/休眠中）: %s", exc)

    def _format_duplicate_reply(self, dup: dict[str, Any]) -> str:
        st = dup.get("stats") or {}
        stats_str = (
            f"👍 {st.get('digg_count', 0)} · ⭐ {st.get('collect_count', 0)} · "
            f"💬 {st.get('comment_count', 0)} · ↗️ {st.get('share_count', 0)}"
        )
        return (
            "⏭️ 这条视频之前已经拉片拆解过啦（已自动跳过，不重复拆解）！\n"
            f"📌 原标题：{dup.get('title', '')}\n"
            f"📂 已合并至：{dup.get('group_label', '')}（第 {dup.get('entry_index', 1)} 篇）\n"
            f"📊 当时互动：{stats_str}\n"
            f"📅 归档时间：{dup.get('archived_at', '')}\n"
            f"📄 飞书文档：{dup.get('doc_url', '')}\n\n"
            "💡 如确实想重新拆解，请在链接前加「重做」再发给我。"
        )

    def _format_success_reply(
        self,
        media: DouyinMedia,
        breakdown: CopywritingBreakdown,
        merged: MergedDocInfo,
    ) -> str:
        hook_lines = [l for l in breakdown.hook_3s.strip().splitlines() if l.strip()]
        formula_lines = [l for l in breakdown.reusable_formula.strip().splitlines() if l.strip()]
        hook_preview = strip_markdown_bold(hook_lines[0])[:90] if hook_lines else ""
        formula_preview = strip_markdown_bold(formula_lines[0])[:90] if formula_lines else ""
        action_word = "已新建合并文档" if merged.is_new_doc else f"已自动追加为第 {merged.entry_index} 篇"
        return (
            f"✍️ 文案拉片完成（纯文案拆解，未留存视频）！\n"
            f"📌 标题：{breakdown.title}\n"
            f"📂 归属维度：{merged.group_label}（{action_word}）\n"
            f"📊 保存时互动：👍 {media.digg_count} · ⭐ {media.collect_count} · 💬 {media.comment_count} · ↗️ {media.share_count}\n"
            f"⚡ 开头钩子：{hook_preview}...\n"
            f"📐 仿写公式：{formula_preview}...\n"
            f"📄 飞书合并文档：{merged.doc_url}"
        )

    def _process_single_url(self, url: str, force_redo: bool) -> tuple[str, Optional[str]]:
        """处理单个视频链接，返回 (status: 'ok'|'dup'|'err', 面向用户的简报文本)。"""
        if not force_redo:
            dup = self.store.find_duplicate_by_url(url)
            if not dup:
                item_id = resolve_douyin_item_id(url)
                if item_id:
                    dup = self.store.find_duplicate_by_item_id(item_id)
            if dup:
                return "dup", self._format_duplicate_reply(dup)

        media: Optional[DouyinMedia] = None
        try:
            # 纯文案拉片：audio_only=True，不下载留存视频
            media = fetch_douyin_media(url, max_video_mb=self.settings.max_video_mb, audio_only=True)
            if not force_redo and media.item_id:
                dup = self.store.find_duplicate_by_item_id(media.item_id)
                if dup:
                    return "dup", self._format_duplicate_reply(dup)

            breakdown = self.analyzer.analyze(media)
            merged = self.store.append_breakdown(media, breakdown)
            return "ok", self._format_success_reply(media, breakdown, merged)
        finally:
            if media:
                media.cleanup()

    def _execute_task(
        self,
        message_id: str,
        chat_id: str,
        raw_content: str,
        is_retry: bool = False,
    ) -> None:
        try:
            text = self._extract_text(raw_content)
            if not text:
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text.lower() in {"ping", "测试", "状态"}:
                st = self.store.get_stats()
                self._safe_reply(
                    message_id,
                    f"🟢 文案拉片在线运行中（当前引擎：{self.settings.llm_provider.upper()}）！\n"
                    f"📝 累计已拆解文案：{st['total_items']} 篇｜已合并账号/合集文档：{st['total_groups']} 份\n"
                    "✨ 功能：发我视频链接（单条或一次发多条均可），按【账号 / 合集】自动合并写入飞书知识库《📝 文案拉片库》，做 8 维文案拆解 + 记录实时赞评藏享量，自动永久去重且不下载视频。\n"
                    f"📚 文案拉片库直达：{st['parent_url']}\n"
                    "💡 发 /列表 可一键查看所有已建档账号与合集文档链接。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text in {"/列表", "账号列表", "合集列表", "列表"}:
                st = self.store.get_stats()
                if not st["groups"]:
                    self._safe_reply(
                        message_id,
                        f"📂 目前还没有合并的账号/合集文案文档，发一条视频链接给我即可自动建档！\n📚 目录直达：{st['parent_url']}",
                    )
                else:
                    lines = [f"📚 已合并归档的账号 / 合集文案文档（共 {st['total_groups']} 份 / {st['total_items']} 篇）："]
                    for g in st["groups"][:25]:
                        lines.append(f"• {g['doc_title']}（{g['count']} 篇）\n  🔗 {g['doc_url']}")
                    self._safe_reply(message_id, "\n".join(lines))
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            urls = extract_all_douyin_urls(text)
            if not urls:
                self._safe_reply(
                    message_id,
                    "✍️ 我只对视频链接做纯文案拉片，日常说话/提问不会处理哦。\n💡 发 /列表 或 状态 可查看已合并的账号/合集文档。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            force_redo = is_force_redo(text)
            if is_retry:
                self._safe_reply(
                    message_id,
                    "🔄 电脑已开机/恢复联网，已自动补拉你离线期间发来的视频链接并排队进行文案拉片...",
                )

            if len(urls) == 1:
                _, reply_text = self._process_single_url(urls[0], force_redo=force_redo)
                if reply_text:
                    self._safe_reply(message_id, reply_text)
            else:
                ok_lines: list[str] = []
                dup_count = 0
                err_lines: list[str] = []
                for idx, u in enumerate(urls, 1):
                    try:
                        status, msg = self._process_single_url(u, force_redo=force_redo)
                        if status == "ok" and msg:
                            ok_lines.append(f"【{idx}/{len(urls)}】\n{msg}")
                        elif status == "dup":
                            dup_count += 1
                    except Exception as sub_exc:
                        if is_transient_error(sub_exc):
                            raise
                        err_lines.append(f"• 第 {idx} 条失败：{sub_exc}")

                summary_parts = [
                    f"📦 批量文案拉片完成（共 {len(urls)} 条：新拆解 {len(ok_lines)} 条｜重复跳过 {dup_count} 条｜失败 {len(err_lines)} 条）"
                ]
                if ok_lines:
                    summary_parts.append("\n\n".join(ok_lines))
                if err_lines:
                    summary_parts.append("❌ 失败明细：\n" + "\n".join(err_lines))
                self._safe_reply(message_id, "\n\n".join(summary_parts))

            self.tracker.mark_completed(message_id, chat_id=chat_id)
        except Exception as exc:
            logger.exception("文案拉片处理任务 %s 出现异常", message_id)
            if is_transient_error(exc):
                kept, should_notify = self.tracker.postpone_task(message_id, str(exc))
                if kept:
                    logger.warning("检测到休眠/断网/超时，文案拉片任务 %s 已挂起等待续跑。", message_id)
                    if should_notify:
                        self._safe_reply(
                            message_id,
                            "⏸️ 检测到电脑休眠或网络中断，这条文案拉片任务已自动加入「待定队列」挂起！\n"
                            "电脑开盖恢复联网后会自动继续完成拆解与合并，无需重发。",
                        )
                    return
            self.tracker.mark_completed(message_id, chat_id=chat_id)
            self._safe_reply(message_id, f"❌ 文案拉片失败：{exc}")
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

            text = self._extract_text(raw_content)
            if text and text.lower() not in {"ping", "测试", "状态"} and text not in {"/列表", "账号列表", "合集列表", "列表"}:
                urls = extract_all_douyin_urls(text)
                if urls:
                    if len(urls) > 1 or is_force_redo(text) or not self.store.find_duplicate_by_url(urls[0]):
                        tip = f"共 {len(urls)} 条链接，正在逐条" if len(urls) > 1 else "正在"
                        self._safe_reply(
                            message_id,
                            f"✍️ 收到！{tip}调用 {self.settings.llm_provider.upper()} 做 8 维文案拉片并按【账号/合集】合并写入飞书知识库（纯文案不下载视频，已拆过的会自动跳过）...",
                        )

            if self.tracker.try_claim_in_flight(message_id):
                threading.Thread(
                    target=self._execute_task,
                    args=(message_id, chat_id, raw_content, False),
                    daemon=True,
                ).start()
        except Exception:
            logger.exception("文案拉片事件回调异常")

    def start(self) -> None:
        start_reliable_worker_loop(
            tracker=self.tracker,
            feishu_client=self.feishu,
            execute_task=self._execute_task,
            poll_interval_sec=10,
            history_sync_every_sec=30,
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
        start_ws_health_watchdog(ws_client=ws_client, tracker=self.tracker, bot_key="lapian")
        logger.info(
            "✍️ 正在启动飞书「文案拉片」长连接机器人（引擎=%s，账号/合集合并 + 8维拆解 + 永久去重 + 零视频留存）...",
            self.settings.llm_provider,
        )
        ws_client.start()
