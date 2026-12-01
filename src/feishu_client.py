"""飞书知识库（Wiki）、云文档（Docx）、三本专题总册与多维表格（Bitable）集成模块。"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import lark_oapi as lark
from lark_oapi.api.bitable.v1 import (
    AppTableField,
    AppTableFieldProperty,
    AppTableFieldPropertyOption,
    AppTableRecord,
    CreateAppTableFieldRequest,
    CreateAppTableRecordRequest,
    ListAppTableFieldRequest,
    ListAppTableRecordRequest,
    ListAppTableRequest,
    UpdateAppTableFieldRequest,
    UpdateAppTableRecordRequest,
)
from lark_oapi.api.docx.v1 import (
    BatchDeleteDocumentBlockChildrenRequest,
    BatchDeleteDocumentBlockChildrenRequestBody,
    Block,
    CreateDocumentBlockChildrenRequest,
    CreateDocumentBlockChildrenRequestBody,
    Divider,
    GetDocumentBlockChildrenRequest,
    Image,
    Link,
    PatchDocumentBlockRequest,
    ReplaceImageRequest,
    Text,
    TextElement,
    TextElementStyle,
    TextRun,
    TextStyle,
    UpdateBlockRequest,
)
from lark_oapi.api.drive.v1 import (
    UploadAllMediaRequest,
    UploadAllMediaRequestBody,
)
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)
from lark_oapi.api.wiki.v2 import (
    CreateSpaceNodeRequest,
    GetNodeSpaceRequest,
    Node,
)

from .config import DATA_DIR, Settings, parse_feishu_url
from .douyin_parser import DouyinMedia
from .llm_analyzer import CAT_AI, CAT_FINANCE, CAT_MEDIA, CAT_VIRAL, DouyinAnalysis

logger = logging.getLogger(__name__)

# 四本专题总册元数据定义
COMPENDIUM_META: dict[str, dict[str, str]] = {
    CAT_AI: {
        "state_key": "ai_compendium",
        "env_attr": "feishu_doc_ai_url",
        "title": "🤖 AI 知识点总册（自动归档）",
        "intro": "本总册由知识助理自动持续追加，汇集所有收藏内容中提炼出的 AI 工具、Prompt、工作流与核心技术知识点。",
    },
    CAT_MEDIA: {
        "state_key": "media_compendium",
        "env_attr": "feishu_doc_media_url",
        "title": "🎬 自媒体提升总册（自动归档）",
        "intro": "本总册由知识助理自动持续追加，汇集所有对自媒体选题、涨粉、流量机制、表达与变现有帮助的实战干货。",
    },
    CAT_FINANCE: {
        "state_key": "finance_compendium",
        "env_attr": "feishu_doc_finance_url",
        "title": "💰 投资理财总册（自动归档）",
        "intro": "本总册由知识助理自动持续追加，汇集所有投资理财、宏观财经、资产配置、商业周期与风控避坑核心知识点。",
    },
    CAT_VIRAL: {
        "state_key": "viral_compendium",
        "env_attr": "feishu_doc_viral_url",
        "title": "🔥 爆款内容脚本拆解总册（自动归档）",
        "intro": "本总册由知识助理自动持续追加，专门拆解高赞爆款视频的黄金前3秒开头钩子、情绪节奏与可套用脚本结构。",
    },
}

# 四本《活体方法论总纲》元数据（定期跨笔记归纳内化、去重提炼、支持人类冲突拍板）
PLAYBOOK_META: dict[str, dict[str, str]] = {
    CAT_AI: {
        "state_key": "playbook_ai",
        "title": "🧠 AI实战手册（活体总纲）",
        "local_filename": "01_AI实战手册.md",
        "intro": "本手册由知识助理定期跨笔记学习内化生成：自动融合无冲突新知、合并重复佐证，并在观点冲突时经用户拍板锁定，同步镜像至本地双层只读认知库。",
    },
    CAT_MEDIA: {
        "state_key": "playbook_media",
        "title": "🧠 自媒体增长法则（活体总纲）",
        "local_filename": "02_自媒体增长法则.md",
        "intro": "本手册由知识助理定期跨笔记学习内化生成：持续迭代选题、黄金前3秒、留存、账号定位与变现的核心法则，遇观点冲突自动提醒用户选择。",
    },
    CAT_FINANCE: {
        "state_key": "playbook_finance",
        "title": "🧠 投资理财原则（活体总纲）",
        "local_filename": "03_投资理财原则.md",
        "intro": "本手册由知识助理定期跨笔记学习内化生成：沉淀宏观周期、资产配置、估值判断与风控避坑的可执行原则，遇策略冲突由用户拍板锁定。",
    },
    CAT_VIRAL: {
        "state_key": "playbook_viral",
        "title": "🧠 爆款脚本公式库（活体总纲）",
        "local_filename": "04_爆款脚本公式库.md",
        "intro": "本手册由知识助理定期跨笔记学习内化生成：提炼可复用的开头钩子模板、情绪节奏骨架与爆款结构公式，可直接供 AI 写稿与脚本创作参考。",
    },
}


@dataclass
class ArchiveResult:
    """一次完整飞书归档后的链接回执。"""

    doc_url: str
    doc_token: str
    appended_compendiums: dict[str, str]  # 分类名 -> 总册链接
    bitable_record_id: str


# 中文标准首行缩进（两个全角空格）
CHINESE_INDENT = "\u3000\u3000"
BOLD_PATTERN = re.compile(r"\*\*([^*]+)\*\*")


def strip_markdown_bold(text: str) -> str:
    """去除文本中的 ** 加粗标记，用于多维表格纯文本字段和聊天预览。"""
    return BOLD_PATTERN.sub(r"\1", text or "")


def _make_text_run(
    content: str,
    bold: bool = False,
    link_url: Optional[str] = None,
) -> TextElement:
    """构造飞书 Docx 文本元素（支持加粗与超链接）。"""
    style_builder = TextElementStyle.builder()
    if bold:
        style_builder.bold(True)
    if link_url:
        style_builder.link(Link.builder().url(link_url).build())

    run_builder = TextRun.builder().content(content)
    if bold or link_url:
        run_builder.text_element_style(style_builder.build())
    return TextElement.builder().text_run(run_builder.build()).build()


def _parse_bold_runs(text: str, prefix: str = "") -> list[TextElement]:
    """将含 **重点** 标记的中文文本解析为飞书原生加粗 TextElement 列表。"""
    full_text = f"{prefix}{text}" if prefix else text
    elements: list[TextElement] = []
    last_end = 0
    for m in BOLD_PATTERN.finditer(full_text):
        if m.start() > last_end:
            elements.append(_make_text_run(full_text[last_end : m.start()], bold=False))
        elements.append(_make_text_run(m.group(1), bold=True))
        last_end = m.end()
    if last_end < len(full_text):
        elements.append(_make_text_run(full_text[last_end:], bold=False))
    return elements or [_make_text_run(full_text, bold=False)]


def _block_heading2(text: str) -> Block:
    """构造二级标题 Block（block_type=4）。"""
    return (
        Block.builder()
        .block_type(4)
        .heading2(Text.builder().elements([_make_text_run(text)]).build())
        .build()
    )


def _block_heading3(text: str) -> Block:
    """构造三级标题 Block（block_type=5）。"""
    return (
        Block.builder()
        .block_type(5)
        .heading3(Text.builder().elements([_make_text_run(text)]).build())
        .build()
    )


def _block_paragraph(elements: list[TextElement], align: Optional[int] = None) -> Block:
    """构造正文段落 Block（block_type=2，支持 align=2 居中对齐）。"""
    text_builder = Text.builder().elements(elements)
    if align is not None:
        text_builder.style(TextStyle.builder().align(align).build())
    return Block.builder().block_type(2).text(text_builder.build()).build()


def _block_bullet(text: str) -> Block:
    """构造无序列表 Block（block_type=12，支持内部 **重点** 自动加粗）。"""
    return (
        Block.builder()
        .block_type(12)
        .bullet(Text.builder().elements(_parse_bold_runs(text)).build())
        .build()
    )


def _block_divider() -> Block:
    """构造分割线 Block（block_type=22）。"""
    return Block.builder().block_type(22).divider(Divider.builder().build()).build()


def _multiline_to_blocks(
    content: str,
    as_bullets: bool = False,
    indent_first_line: bool = True,
) -> list[Block]:
    """将多行中文文本切分为合规的飞书 Block 列表（支持首字缩进与 **重点** 自动加粗）。"""
    blocks: list[Block] = []
    for raw_line in (content or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # 去掉 Markdown 列表符号前缀
        cleaned = line.lstrip("-•*· ").strip() if as_bullets else line
        # 飞书单个段落建议控制在 1500 字以内
        for i in range(0, len(cleaned), 1500):
            chunk = cleaned[i : i + 1500]
            if as_bullets and i == 0:
                # 若要求首字缩进，使用带两个全角空格 + 圆点的精美缩进段，否则用飞书原生列表
                if indent_first_line:
                    blocks.append(_block_paragraph(_parse_bold_runs(chunk, prefix=f"{CHINESE_INDENT}• ")))
                else:
                    blocks.append(_block_bullet(chunk))
            else:
                prefix = CHINESE_INDENT if (indent_first_line and i == 0) else ""
                blocks.append(_block_paragraph(_parse_bold_runs(chunk, prefix=prefix)))
    return blocks


class FeishuKnowledgeClient:
    """封装飞书知识库云文档、三本总册追加、多维表格与机器人回复。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = (
            lark.Client.builder()
            .app_id(settings.feishu_app_id)
            .app_secret(settings.feishu_app_secret)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        self.state_path: Path = DATA_DIR / "state.json"
        self.state: dict[str, Any] = self._load_state()
        self._base_domain: str = self._detect_base_domain()

        # 运行时缓存解析出的 space_id / parent_node_token / bitable app_token / table_id
        self._space_id: Optional[str] = None
        self._parent_node_token: Optional[str] = None
        self._bitable_app_token: Optional[str] = None
        self._bitable_table_id: Optional[str] = None

    def _detect_base_domain(self) -> str:
        """从用户配置的飞书链接中提取租户域名（如 https://xxx.feishu.cn）。"""
        for candidate in (
            self.settings.feishu_wiki_parent_url,
            self.settings.feishu_bitable_url,
        ):
            if candidate.startswith("http"):
                parsed = urlparse(candidate)
                if parsed.scheme and parsed.netloc:
                    return f"{parsed.scheme}://{parsed.netloc}"
        return "https://feishu.cn"

    def _load_state(self) -> dict[str, Any]:
        """读取本地缓存状态（如自动创建的专题总册节点信息）。"""
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_state(self) -> None:
        """持久化状态文件。"""
        self.state_path.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _get_wiki_node(self, token: str) -> Node:
        """根据知识库 node_token 获取节点详情（含 space_id、obj_token、obj_type）。"""
        req = GetNodeSpaceRequest.builder().token(token).build()
        resp = self.client.wiki.v2.space.get_node(req)
        if not resp.success() or not resp.data or not resp.data.node:
            raise RuntimeError(
                f"读取飞书知识库节点失败 (code={resp.code}, msg={resp.msg})。"
                "请确认已开通 wiki:wiki 权限，并已将机器人添加为知识库成员（可编辑）。"
            )
        return resp.data.node

    def _ensure_wiki_parent(self) -> tuple[str, str]:
        """解析并缓存归档目录所在的知识库 space_id 与 parent_node_token。"""
        if self._space_id and self._parent_node_token:
            return self._space_id, self._parent_node_token

        ref = parse_feishu_url(self.settings.feishu_wiki_parent_url)
        if not ref.token:
            raise ValueError("FEISHU_WIKI_PARENT_URL 无效，请填写知识库目录页面链接。")
        node = self._get_wiki_node(ref.token)
        self._space_id = node.space_id
        self._parent_node_token = node.node_token
        return self._space_id, self._parent_node_token

    def _ensure_bitable_target(self) -> tuple[str, str]:
        """解析并缓存多维表格的 app_token 与 table_id。"""
        if self._bitable_app_token and self._bitable_table_id:
            return self._bitable_app_token, self._bitable_table_id

        ref = parse_feishu_url(self.settings.feishu_bitable_url)
        if not ref.token:
            raise ValueError("FEISHU_BITABLE_URL 无效，请填写飞书多维表格链接。")

        if ref.kind == "wiki":
            node = self._get_wiki_node(ref.token)
            if node.obj_type != "bitable":
                raise RuntimeError(f"FEISHU_BITABLE_URL 指向的不是多维表格，而是：{node.obj_type}")
            app_token = node.obj_token
        else:
            app_token = ref.token

        table_id = ref.table_id
        if not table_id:
            # 未携带 ?table= 参数时，自动获取该多维表格的第一张数据表
            list_req = ListAppTableRequest.builder().app_token(app_token).build()
            list_resp = self.client.bitable.v1.app_table.list(list_req)
            if not list_resp.success() or not list_resp.data or not list_resp.data.items:
                raise RuntimeError(
                    f"获取多维表格数据表列表失败 (code={list_resp.code}, msg={list_resp.msg})。"
                    "请确认已开通 bitable:app 权限，并将机器人添加为文档应用（可编辑）。"
                )
            table_id = list_resp.data.items[0].table_id

        self._bitable_app_token = app_token
        self._bitable_table_id = table_id
        return app_token, table_id

    def _create_wiki_doc(self, title: str) -> tuple[str, str, str]:
        """在指定知识库父节点下创建一篇新的云文档，返回 (doc_token, node_token, wiki_url)。"""
        space_id, parent_token = self._ensure_wiki_parent()
        node_body = (
            Node.builder()
            .obj_type("docx")
            .node_type("origin")
            .parent_node_token(parent_token)
            .title(title)
            .build()
        )
        req = CreateSpaceNodeRequest.builder().space_id(space_id).request_body(node_body).build()
        resp = self.client.wiki.v2.space_node.create(req)
        if not resp.success() or not resp.data or not resp.data.node:
            raise RuntimeError(
                f"在知识库创建云文档失败 (code={resp.code}, msg={resp.msg})。"
                "请确认已开通 docx:document 与 wiki:wiki 权限，且机器人是该知识库的可编辑成员。"
            )
        created = resp.data.node
        wiki_url = f"{self._base_domain}/wiki/{created.node_token}"
        return created.obj_token, created.node_token, wiki_url

    def _append_blocks(self, doc_token: str, blocks: list[Block]) -> None:
        """分批向云文档根块末尾追加 Block 列表（单批上限 40 个，规避飞书 50 上限）。"""
        if not blocks:
            return
        batch_size = 40
        for i in range(0, len(blocks), batch_size):
            batch = blocks[i : i + batch_size]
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
                raise RuntimeError(f"写入飞书云文档内容失败 (code={resp.code}, msg={resp.msg})")

    def _insert_centered_avatar(self, doc_token: str, avatar_path: Path) -> bool:
        """在飞书云文档中插入一张 88x88 居中显示的作者圆形头像，失败时安全降级。"""
        if not avatar_path or not avatar_path.exists():
            return False
        try:
            # 1. 先插入空的 Image Block（block_type=27）拿到 image_block_id
            img_block = Block.builder().block_type(27).image(Image.builder().align(2).build()).build()
            create_req = (
                CreateDocumentBlockChildrenRequest.builder()
                .document_id(doc_token)
                .block_id(doc_token)
                .request_body(
                    CreateDocumentBlockChildrenRequestBody.builder()
                    .children([img_block])
                    .index(-1)
                    .build()
                )
                .build()
            )
            create_resp = self.client.docx.v1.document_block_children.create(create_req)
            if not create_resp.success() or not create_resp.data or not create_resp.data.children:
                logger.warning("创建图片占位块失败 (code=%s, msg=%s)", create_resp.code, create_resp.msg)
                return False

            image_block_id = create_resp.data.children[0].block_id

            # 2. 通过云空间素材接口上传头像图片到该 Image Block
            file_size = avatar_path.stat().st_size
            with avatar_path.open("rb") as fp:
                upload_req = (
                    UploadAllMediaRequest.builder()
                    .request_body(
                        UploadAllMediaRequestBody.builder()
                        .file_name(avatar_path.name)
                        .parent_type("docx_image")
                        .parent_node(image_block_id)
                        .size(file_size)
                        .file(fp)
                        .build()
                    )
                    .build()
                )
                upload_resp = self.client.drive.v1.media.upload_all(upload_req)
            if not upload_resp.success() or not upload_resp.data or not upload_resp.data.file_token:
                logger.warning(
                    "上传作者头像到飞书失败 (code=%s, msg=%s)。如需显示头像，请在飞书开放平台开通 drive:drive 权限。",
                    upload_resp.code,
                    upload_resp.msg,
                )
                return False

            file_token = upload_resp.data.file_token

            # 3. 将图片绑定到 Image Block 并设为 88x88 居中展示（align=2）
            patch_req = (
                PatchDocumentBlockRequest.builder()
                .document_id(doc_token)
                .block_id(image_block_id)
                .request_body(
                    UpdateBlockRequest.builder()
                    .replace_image(
                        ReplaceImageRequest.builder()
                        .token(file_token)
                        .width(88)
                        .height(88)
                        .align(2)
                        .build()
                    )
                    .build()
                )
                .build()
            )
            patch_resp = self.client.docx.v1.document_block.patch(patch_req)
            if not patch_resp.success():
                logger.warning("绑定作者头像图片失败 (code=%s, msg=%s)", patch_resp.code, patch_resp.msg)
                return False
            return True
        except Exception as exc:
            logger.warning("插入作者居中头像出现异常（不影响正文归档）: %s", exc)
            return False

    def ensure_compendium_doc(self, category: str) -> tuple[str, str]:
        """获取或自动创建某专题总册文档，返回 (doc_token, doc_url)。"""
        meta = COMPENDIUM_META[category]
        env_url = getattr(self.settings, meta["env_attr"], "")

        # 1. 优先使用 .env 中显式指定的总册链接
        if env_url:
            ref = parse_feishu_url(env_url)
            if ref.kind == "wiki" and ref.token:
                node = self._get_wiki_node(ref.token)
                return node.obj_token, env_url
            if ref.kind == "docx" and ref.token:
                return ref.token, env_url

        # 2. 其次读取本地缓存中已自动创建的总册
        cached = self.state.get(meta["state_key"])
        if isinstance(cached, dict) and cached.get("doc_token") and cached.get("url"):
            return cached["doc_token"], cached["url"]

        # 3. 若均未配置，自动在知识库归档目录下新建专题总册并缓存
        logger.info("未配置【%s】总册，正在飞书知识库自动创建...", category)
        doc_token, node_token, wiki_url = self._create_wiki_doc(meta["title"])
        intro_blocks = [
            _block_paragraph([_make_text_run(meta["intro"])]),
            _block_divider(),
        ]
        self._append_blocks(doc_token, intro_blocks)
        self.state[meta["state_key"]] = {
            "doc_token": doc_token,
            "node_token": node_token,
            "url": wiki_url,
        }
        self._save_state()
        return doc_token, wiki_url

    def ensure_playbook_doc(self, category: str) -> tuple[str, str]:
        """获取或自动创建某领域的《活体方法论总纲》文档，返回 (doc_token, doc_url)。"""
        meta = PLAYBOOK_META[category]
        cached = self.state.get(meta["state_key"])
        if isinstance(cached, dict) and cached.get("doc_token") and cached.get("url"):
            return cached["doc_token"], cached["url"]

        logger.info("正在飞书知识库创建【%s】活体方法论总纲...", category)
        doc_token, node_token, wiki_url = self._create_wiki_doc(meta["title"])
        intro_blocks = [
            _block_paragraph([_make_text_run(f"{CHINESE_INDENT}{meta['intro']}")]),
            _block_divider(),
        ]
        self._append_blocks(doc_token, intro_blocks)
        self.state[meta["state_key"]] = {
            "doc_token": doc_token,
            "node_token": node_token,
            "url": wiki_url,
        }
        self._save_state()
        return doc_token, wiki_url

    def replace_doc_content(self, doc_token: str, blocks: list[Block]) -> None:
        """清空云文档根块下全部现有内容并干净写入新版排版内容（用于更新《活体方法论总纲》）。"""
        while True:
            get_req = (
                GetDocumentBlockChildrenRequest.builder()
                .document_id(doc_token)
                .block_id(doc_token)
                .page_size(200)
                .build()
            )
            get_resp = self.client.docx.v1.document_block_children.get(get_req)
            if not get_resp.success():
                raise RuntimeError(f"读取飞书云文档子块失败 (code={get_resp.code}, msg={get_resp.msg})")
            items = (get_resp.data.items or []) if get_resp.data else []
            if not items:
                break
            del_req = (
                BatchDeleteDocumentBlockChildrenRequest.builder()
                .document_id(doc_token)
                .block_id(doc_token)
                .request_body(
                    BatchDeleteDocumentBlockChildrenRequestBody.builder()
                    .start_index(0)
                    .end_index(len(items))
                    .build()
                )
                .build()
            )
            del_resp = self.client.docx.v1.document_block_children.batch_delete(del_req)
            if not del_resp.success():
                raise RuntimeError(f"清空飞书云文档旧内容失败 (code={del_resp.code}, msg={del_resp.msg})")
            if not (get_resp.data and getattr(get_resp.data, "has_more", False)):
                break

        self._append_blocks(doc_token, blocks)

    def list_bitable_records(self, page_size: int = 100) -> list[dict[str, Any]]:
        """分页拉取多维表格全部记录，返回 [{record_id, fields}, ...]。"""
        app_token, table_id = self._ensure_bitable_target()
        records: list[dict[str, Any]] = []
        page_token: str = ""
        while True:
            req_builder = (
                ListAppTableRecordRequest.builder()
                .app_token(app_token)
                .table_id(table_id)
                .page_size(page_size)
            )
            if page_token:
                req_builder.page_token(page_token)
            resp = self.client.bitable.v1.app_table_record.list(req_builder.build())
            if not resp.success():
                raise RuntimeError(f"读取多维表格记录失败 (code={resp.code}, msg={resp.msg})")
            if resp.data and resp.data.items:
                for item in resp.data.items:
                    records.append({"record_id": item.record_id, "fields": dict(item.fields or {})})
            if resp.data and resp.data.has_more and resp.data.page_token:
                page_token = resp.data.page_token
            else:
                break
        return records

    def update_bitable_record_fields(self, record_id: str, fields: dict[str, Any]) -> bool:
        """更新多维表格指定记录的部分字段（例如将「内化状态」标记为已内化/待裁决）。"""
        if not record_id or not fields:
            return False
        app_token, table_id = self._ensure_bitable_target()
        req = (
            UpdateAppTableRecordRequest.builder()
            .app_token(app_token)
            .table_id(table_id)
            .record_id(record_id)
            .request_body(AppTableRecord.builder().fields(fields).build())
            .build()
        )
        resp = self.client.bitable.v1.app_table_record.update(req)
        if not resp.success():
            logger.warning("更新多维表格记录 %s 失败 (code=%s, msg=%s)", record_id, resp.code, resp.msg)
            return False
        return True

    def init_feishu_schema(self) -> dict[str, Any]:
        """一键初始化/自检飞书多维表格字段与三本专题总册。"""
        app_token, table_id = self._ensure_bitable_target()
        list_req = ListAppTableFieldRequest.builder().app_token(app_token).table_id(table_id).build()
        list_resp = self.client.bitable.v1.app_table_field.list(list_req)
        if not list_resp.success():
            raise RuntimeError(f"读取多维表格字段失败 (code={list_resp.code}, msg={list_resp.msg})")

        existing_fields_map = {f.field_name: f for f in (list_resp.data.items or [])}

        # 定义需要的目标字段规格（与用户《抖音知识表》完全对齐，含新增的「投资理财」类目）
        desired_fields: list[tuple[str, int, list[str]]] = [
            ("知识标题", 1, []),
            ("所属方向", 4, [CAT_AI, CAT_MEDIA, CAT_FINANCE, CAT_VIRAL]),
            ("作者与热度", 1, []),
            ("核心要点", 1, []),
            ("AI知识点", 1, []),
            ("自媒体提升帮助", 1, []),
            ("投资理财", 1, []),
            ("爆款内容脚本拆解", 1, []),
            ("行动项", 1, []),
            ("飞书文档链接", 15, []),
            ("抖音视频链接", 15, []),
            ("消化状态", 3, ["未消化", "已消化", "精华归档"]),
            ("内化状态", 3, ["待内化", "已内化", "待裁决"]),
        ]

        created_fields: list[str] = []
        for field_name, field_type, options in desired_fields:
            if field_name in existing_fields_map:
                # 若是单选/多选字段且缺少新增选项（如“投资理财”），自动原地补齐选项
                if options and field_type in (3, 4):
                    ex_field = existing_fields_map[field_name]
                    ex_opts = (
                        [o.name for o in (ex_field.property.options or [])]
                        if ex_field.property and ex_field.property.options
                        else []
                    )
                    missing_opts = [o for o in options if o not in ex_opts]
                    if missing_opts:
                        merged = ex_opts + missing_opts
                        opt_objs = [AppTableFieldPropertyOption.builder().name(o).build() for o in merged]
                        upd_req = (
                            UpdateAppTableFieldRequest.builder()
                            .app_token(app_token)
                            .table_id(table_id)
                            .field_id(ex_field.field_id)
                            .request_body(
                                AppTableField.builder()
                                .field_name(field_name)
                                .type(field_type)
                                .property(AppTableFieldProperty.builder().options(opt_objs).build())
                                .build()
                            )
                            .build()
                        )
                        u_resp = self.client.bitable.v1.app_table_field.update(upd_req)
                        if u_resp.success():
                            created_fields.append(f"{field_name}(补齐选项:{'/'.join(missing_opts)})")
                        else:
                            logger.warning(
                                "更新字段【%s】选项失败 (code=%s, msg=%s)",
                                field_name,
                                u_resp.code,
                                u_resp.msg,
                            )
                continue
            field_builder = AppTableField.builder().field_name(field_name).type(field_type)
            if options:
                opt_objs = [AppTableFieldPropertyOption.builder().name(o).build() for o in options]
                field_builder.property(AppTableFieldProperty.builder().options(opt_objs).build())

            create_req = (
                CreateAppTableFieldRequest.builder()
                .app_token(app_token)
                .table_id(table_id)
                .request_body(field_builder.build())
                .build()
            )
            c_resp = self.client.bitable.v1.app_table_field.create(create_req)
            if c_resp.success():
                created_fields.append(field_name)
            else:
                logger.warning("自动创建字段【%s】失败 (code=%s, msg=%s)", field_name, c_resp.code, c_resp.msg)

        # 同时确保四本专题总册与四本活体方法论总纲已就绪
        compendiums: dict[str, str] = {}
        playbooks: dict[str, str] = {}
        for cat in (CAT_AI, CAT_MEDIA, CAT_FINANCE, CAT_VIRAL):
            _, url = self.ensure_compendium_doc(cat)
            compendiums[cat] = url
            _, pb_url = self.ensure_playbook_doc(cat)
            playbooks[cat] = pb_url

        return {
            "app_token": app_token,
            "table_id": table_id,
            "created_fields": created_fields,
            "compendiums": compendiums,
            "playbooks": playbooks,
        }

    def archive_analysis(
        self,
        analysis: DouyinAnalysis,
        media: Optional[DouyinMedia],
        source_url: str,
    ) -> ArchiveResult:
        """执行完整归档：1) 建独立云文档；2) 追加到命中的专题总册；3) 写入总控多维表格。"""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        date_prefix = datetime.now().strftime("%Y%m%d")
        tag_str = " / ".join(analysis.categories)

        # ----------------------------------------------------------------------
        # 1. 创建独立的飞书知识库云文档并写入完整拆解内容
        # ----------------------------------------------------------------------
        doc_title = f"[{date_prefix}] {analysis.title}"
        doc_token, _, doc_url = self._create_wiki_doc(doc_title)

        # 1.1 文档最开头：作者圆形头像 + 作者账号名 + 热度（全部居中展示）
        if media and media.avatar_path:
            self._insert_centered_avatar(doc_token, media.avatar_path)

        doc_blocks: list[Block] = []
        if media and (media.author or media.digg_count):
            author_label = f"@{media.author}" if media.author else "抖音作者"
            doc_blocks.append(
                _block_paragraph([_make_text_run(author_label, bold=True)], align=2)
            )
            doc_blocks.append(
                _block_paragraph(
                    [
                        _make_text_run(
                            f"👍 {media.digg_count}  ·  ⭐ {media.collect_count}  ·  💬 {media.comment_count}"
                        )
                    ],
                    align=2,
                )
            )
            doc_blocks.append(_block_divider())

        # 1.2 元信息与一句话摘要（摘要自动首字缩进 + 重点加粗）
        doc_blocks.append(
            _block_paragraph(
                [
                    _make_text_run("🏷️ 自动归类方向：", bold=True),
                    _make_text_run(tag_str),
                    _make_text_run(f"   |   归档时间：{now_str}"),
                ]
            )
        )
        if source_url:
            doc_blocks.append(
                _block_paragraph(
                    [
                        _make_text_run("🔗 原抖音链接：", bold=True),
                        _make_text_run(source_url, link_url=source_url),
                    ]
                )
            )

        doc_blocks.append(_block_heading2("📌 一句话核心价值"))
        doc_blocks.extend(_multiline_to_blocks(analysis.summary, as_bullets=False, indent_first_line=True))
        doc_blocks.append(_block_divider())

        # 1.3 按命中的维度分段输出定向拆解（首字缩进 + 重点自动加粗）
        if analysis.ai_knowledge.strip():
            doc_blocks.append(_block_heading2("🤖 AI 知识点拆解"))
            doc_blocks.extend(_multiline_to_blocks(analysis.ai_knowledge, as_bullets=True, indent_first_line=True))

        if analysis.media_growth.strip():
            doc_blocks.append(_block_heading2("🎬 对自媒体的提升帮助"))
            doc_blocks.extend(_multiline_to_blocks(analysis.media_growth, as_bullets=True, indent_first_line=True))

        if analysis.finance_knowledge.strip():
            doc_blocks.append(_block_heading2("💰 投资理财与财经知识点"))
            doc_blocks.extend(_multiline_to_blocks(analysis.finance_knowledge, as_bullets=True, indent_first_line=True))

        if analysis.viral_script.strip():
            doc_blocks.append(_block_heading2("🔥 爆款内容脚本拆解"))
            doc_blocks.extend(_multiline_to_blocks(analysis.viral_script, as_bullets=True, indent_first_line=True))

        if analysis.action_items:
            doc_blocks.append(_block_heading2("✅ 立刻可落地的行动项"))
            for item in analysis.action_items:
                if item.strip():
                    doc_blocks.append(
                        _block_paragraph(_parse_bold_runs(item.strip(), prefix=f"{CHINESE_INDENT}• "))
                    )

        doc_blocks.append(_block_heading2("📝 完整结构化干货笔记"))
        doc_blocks.extend(_multiline_to_blocks(analysis.full_notes, as_bullets=False, indent_first_line=True))

        if analysis.transcript.strip():
            doc_blocks.append(_block_divider())
            doc_blocks.append(_block_heading2("🗣️ 原始口播逐字稿 / 图文还原"))
            doc_blocks.extend(_multiline_to_blocks(analysis.transcript, as_bullets=False, indent_first_line=True))

        self._append_blocks(doc_token, doc_blocks)
        logger.info("独立归档云文档写入成功: %s", doc_url)

        # ----------------------------------------------------------------------
        # 2. 按命中维度自动追加到对应专题总册（首字缩进 + 重点自动加粗）
        # ----------------------------------------------------------------------
        appended_compendiums: dict[str, str] = {}
        section_map = {
            CAT_AI: analysis.ai_knowledge.strip(),
            CAT_MEDIA: analysis.media_growth.strip(),
            CAT_FINANCE: analysis.finance_knowledge.strip(),
            CAT_VIRAL: analysis.viral_script.strip(),
        }
        author_tag = f"（作者：@{media.author}）" if (media and media.author) else ""
        for cat, content_text in section_map.items():
            if not content_text:
                continue
            comp_doc_token, comp_url = self.ensure_compendium_doc(cat)
            comp_blocks: list[Block] = [
                _block_heading3(f"[{now_str[:10]}] {analysis.title}{author_tag}"),
                _block_paragraph(
                    [_make_text_run(f"{CHINESE_INDENT}摘要：", bold=True)]
                    + _parse_bold_runs(analysis.summary)
                    + [_make_text_run("   "), _make_text_run("查看完整笔记 →", bold=True, link_url=doc_url)]
                ),
            ]
            comp_blocks.extend(_multiline_to_blocks(content_text, as_bullets=True, indent_first_line=True))
            comp_blocks.append(_block_divider())
            self._append_blocks(comp_doc_token, comp_blocks)
            appended_compendiums[cat] = comp_url
            logger.info("已自动追加至【%s】总册: %s", cat, comp_url)

        # ----------------------------------------------------------------------
        # 3. 写入知识库总控多维表格（纯文本字段自动去除 ** 标记，保持整洁）
        # ----------------------------------------------------------------------
        app_token, table_id = self._ensure_bitable_target()
        field_list_resp = self.client.bitable.v1.app_table_field.list(
            ListAppTableFieldRequest.builder().app_token(app_token).table_id(table_id).build()
        )
        field_types: dict[str, int] = {}
        if field_list_resp.success() and field_list_resp.data and field_list_resp.data.items:
            for f in field_list_resp.data.items:
                field_types[f.field_name] = f.type

        action_str = "\n".join(f"- {strip_markdown_bold(a)}" for a in analysis.action_items if a.strip())
        author_heat = ""
        if media and (media.author or media.digg_count or media.collect_count):
            author_heat = (
                f"{media.author or '未知'}｜👍 {media.digg_count} / "
                f"⭐ {media.collect_count} / 💬 {media.comment_count}"
            )
        clean_summary = strip_markdown_bold(analysis.summary)
        clean_notes = strip_markdown_bold(analysis.full_notes)
        core_points_str = f"【一句话摘要】{clean_summary}\n\n{clean_notes}".strip()

        def _format_link(field_name: str, link_val: str, text_label: str) -> Any:
            # 飞书多维表格超链接字段 type=15 需要 {"text": ..., "link": ...}；文本字段 type=1 传字符串
            if field_types.get(field_name) == 15:
                return {"text": text_label, "link": link_val}
            return link_val

        candidate_fields: dict[str, Any] = {
            "知识标题": analysis.title,
            "标题": analysis.title,
            "所属方向": list(analysis.categories),
            "作者与热度": author_heat,
            "核心要点": core_points_str,
            "AI知识点": strip_markdown_bold(analysis.ai_knowledge.strip()),
            "自媒体提升帮助": strip_markdown_bold(analysis.media_growth.strip()),
            "投资理财": strip_markdown_bold(analysis.finance_knowledge.strip()),
            "爆款内容脚本拆解": strip_markdown_bold(analysis.viral_script.strip()),
            "一句话摘要": clean_summary,
            "行动项": action_str,
            "飞书文档链接": _format_link("飞书文档链接", doc_url, analysis.title),
            "消化状态": "未消化",
            "内化状态": "待内化",
        }
        if source_url:
            candidate_fields["抖音视频链接"] = _format_link("抖音视频链接", source_url, "打开原视频")
            candidate_fields["原抖音链接"] = _format_link("原抖音链接", source_url, "打开原视频")

        # 过滤仅保留表格中存在的字段；如果第一列仍保留默认名“多行文本”，也自动填入标题
        final_fields = {k: v for k, v in candidate_fields.items() if k in field_types}
        if "知识标题" not in final_fields and "标题" not in final_fields and "多行文本" in field_types:
            final_fields["多行文本"] = analysis.title

        record_req = (
            CreateAppTableRecordRequest.builder()
            .app_token(app_token)
            .table_id(table_id)
            .request_body(AppTableRecord.builder().fields(final_fields).build())
            .build()
        )
        rec_resp = self.client.bitable.v1.app_table_record.create(record_req)
        if not rec_resp.success():
            raise RuntimeError(f"写入飞书多维表格失败 (code={rec_resp.code}, msg={rec_resp.msg})")

        record_id = rec_resp.data.record.record_id if rec_resp.data and rec_resp.data.record else ""
        logger.info("多维表格记录写入成功: record_id=%s", record_id)

        return ArchiveResult(
            doc_url=doc_url,
            doc_token=doc_token,
            appended_compendiums=appended_compendiums,
            bitable_record_id=record_id,
        )

    def reply_text(self, message_id: str, text: str) -> None:
        """在飞书中直接回复指定消息。"""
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
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            logger.error("回复飞书消息失败 (code=%s, msg=%s)", resp.code, resp.msg)

    def send_text_to_chat(self, chat_id: str, text: str) -> None:
        """主动向指定会话发送文本消息。"""
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("text")
                .content(json.dumps({"text": text}, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            logger.error("发送飞书消息失败 (code=%s, msg=%s)", resp.code, resp.msg)
