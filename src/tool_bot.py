"""独立「工具灵感」飞书机器人（权限隔离多维表格 + 联网实测核验 + 演示 GIF + 夯/拉实测打分）：
- 现成工具：提取完整字幕 -> 联网核实 + HTTP/GitHub API 实测（零假链接）-> 输出使用说明、能帮你做什么、演示效果GIF与思路扩展；
- 网友创意案例（搜不到网址/无教程）：自动截取核心演示效果 GIF 动图 -> 配文字功能解说与原理反推 -> 输出延伸功能与跨界应用思路扩展；
- 全部自动写入独立权限隔离的飞书《工具灵感表》（含 18 个结构化字段与实测打分列），并在聊天窗口同步发回 GIF 动图与图文卡片。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import lark_oapi as lark
from lark_oapi.api.bitable.v1 import (
    AppTableCreateHeader,
    AppTableField,
    AppTableFieldProperty,
    AppTableFieldPropertyOption,
    AppTableRecord,
    CreateAppTableFieldRequest,
    CreateAppTableRecordRequest,
    CreateAppTableRequest,
    CreateAppTableRequestBody,
    ListAppTableFieldRequest,
    ListAppTableRequest,
    PatchAppTableRequest,
    PatchAppTableRequestBody,
    ReqTable,
    UpdateAppTableFieldRequest,
)
from lark_oapi.api.drive.v1 import (
    UploadAllMediaRequest,
    UploadAllMediaRequestBody,
)
from lark_oapi.api.im.v1 import (
    CreateImageRequest,
    CreateImageRequestBody,
    CreateMessageRequest,
    CreateMessageRequestBody,
    P2ImMessageReceiveV1,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

from .config import DATA_DIR, Settings, parse_feishu_url
from .douyin_parser import extract_douyin_url, fetch_douyin_media, resolve_douyin_item_id
from .offline_sync import (
    OfflineSyncTracker,
    is_transient_error,
    start_reliable_worker_loop,
    start_ws_health_watchdog,
)
from .pipeline import is_force_redo
from .tool_analyzer import (
    INSPIRATION_TYPE_CASE,
    INSPIRATION_TYPES,
    PRICING_OPTIONS,
    RATING_OPTIONS,
    TOOL_CATEGORIES,
    TRIAL_OPTIONS,
    VERIFY_OPTIONS,
    ToolAnalyzer,
    ToolVideoResult,
)

logger = logging.getLogger(__name__)

TOOL_TABLE_NAME = "工具灵感表"

# 《工具灵感表》完整 18 字段定义：(字段名, 飞书字段类型, 单选/多选选项列表)
# 飞书类型：1=多行文本, 3=单选, 4=多选, 15=超链接, 17=附件（支持 GIF 动图直接预览）
TOOL_TABLE_SCHEMA: list[tuple[str, int, list[str]]] = [
    ("工具名称", 1, []),
    ("灵感类型", 3, INSPIRATION_TYPES),
    ("工具分类", 4, TOOL_CATEGORIES),
    ("核实状态", 3, VERIFY_OPTIONS),
    ("演示效果GIF", 17, []),
    ("功能与效果解说", 1, []),
    ("思路扩展与跨界方向", 1, []),
    ("官方网址", 15, []),
    ("GitHub仓库", 15, []),
    ("开源热度与协议", 1, []),
    ("付费与部署", 3, PRICING_OPTIONS),
    ("能帮我做什么", 1, []),
    ("使用说明", 1, []),
    ("实测打分", 3, RATING_OPTIONS),
    ("试用状态", 3, TRIAL_OPTIONS),
    ("原视频链接", 15, []),
    ("来源视频信息", 1, []),
    ("视频字幕", 1, []),
]


class ToolArchiveIndex:
    """线程安全的工具灵感防重索引（同时按短链 URL 与抖音唯一作品 ID 查重）。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (DATA_DIR / "tool_archive_index.json")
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
                logger.warning("读取工具灵感防重索引失败，将重建: %s", exc)
        return {"by_item_id": {}, "by_url": {}}

    def _save(self) -> None:
        self.path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")

    def find_by_url(self, url: str) -> Optional[dict[str, Any]]:
        norm = (url or "").strip().rstrip("/")
        if not norm:
            return None
        with self._lock:
            item_id = self._data["by_url"].get(norm)
            if item_id and item_id in self._data["by_item_id"]:
                return dict(self._data["by_item_id"][item_id])
            return None

    def find_by_item_id(self, item_id: str) -> Optional[dict[str, Any]]:
        if not item_id:
            return None
        with self._lock:
            hit = self._data["by_item_id"].get(item_id)
            return dict(hit) if hit else None

    def record(
        self,
        item_id: str,
        source_url: str,
        video_title: str,
        tool_names: list[str],
        table_url: str,
    ) -> None:
        with self._lock:
            payload = {
                "item_id": item_id,
                "source_url": source_url,
                "video_title": video_title,
                "tool_names": tool_names,
                "table_url": table_url,
                "archived_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
            if item_id:
                self._data["by_item_id"][item_id] = payload
            norm_url = (source_url or "").strip().rstrip("/")
            if norm_url and item_id:
                self._data["by_url"][norm_url] = item_id
            self._save()


class ToolBitableClient:
    """封装《工具灵感表》的自动创建、字段/选项补齐、GIF 附件上传、记录写入与 IM 动图回复。"""

    def __init__(
        self,
        settings: Settings,
        app_id: Optional[str] = None,
        app_secret: Optional[str] = None,
    ) -> None:
        self.settings = settings
        chosen_id = app_id or settings.tool_feishu_app_id or settings.feishu_app_id
        chosen_secret = app_secret or settings.tool_feishu_app_secret or settings.feishu_app_secret
        self.client = (
            lark.Client.builder()
            .app_id(chosen_id)
            .app_secret(chosen_secret)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        self.state_path = DATA_DIR / "tool_state.json"
        self.state: dict[str, Any] = self._load_state()
        self._app_token: Optional[str] = None
        self._table_id: Optional[str] = None
        self._base_domain = self._detect_base_domain()

    def _detect_base_domain(self) -> str:
        raw = self.settings.tool_bitable_url or self.settings.feishu_bitable_url or self.settings.feishu_wiki_parent_url
        if raw.startswith("http"):
            parsed = urlparse(raw)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
        return "https://feishu.cn"

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_state(self) -> None:
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def _resolve_app_token(self) -> str:
        if self._app_token:
            return self._app_token
        target_url = self.settings.tool_bitable_url or self.settings.feishu_bitable_url
        ref = parse_feishu_url(target_url)
        if not ref.token:
            raise ValueError("TOOL_BITABLE_URL / FEISHU_BITABLE_URL 未配置或无效。")
        self._app_token = ref.token
        return self._app_token

    def get_table_url(self, table_id: str) -> str:
        if self.settings.tool_bitable_wiki_url:
            base = self.settings.tool_bitable_wiki_url.split("?")[0].rstrip("/")
            return f"{base}?table={table_id}"
        app_token = self._resolve_app_token()
        return f"{self._base_domain}/base/{app_token}?table={table_id}"

    def ensure_tool_table(self) -> tuple[str, str, str]:
        """查找或自动创建《工具灵感表》并确保全部 18 个字段与选项完整，返回 (app_token, table_id, table_url)。"""
        app_token = self._resolve_app_token()

        table_id = self.settings.tool_bitable_table_id or str(self.state.get("tool_table_id") or "")
        list_resp = self.client.bitable.v1.app_table.list(
            ListAppTableRequest.builder().app_token(app_token).page_size(50).build()
        )
        if not list_resp.success():
            raise RuntimeError(
                f"读取多维表格数据表列表失败 (code={list_resp.code}, msg={list_resp.msg})。"
                "请确认「工具灵感」应用已开通 bitable:app 权限，并已添加为《工具灵感管理系统》多维表格文档应用（可编辑）。"
            )
        tables = (list_resp.data.items or []) if list_resp.data else []
        tables_by_id = {t.table_id: t for t in tables}

        if table_id and table_id in tables_by_id:
            if (tables_by_id[table_id].name or "").strip() != TOOL_TABLE_NAME:
                self.client.bitable.v1.app_table.patch(
                    PatchAppTableRequest.builder()
                    .app_token(app_token)
                    .table_id(table_id)
                    .request_body(PatchAppTableRequestBody.builder().name(TOOL_TABLE_NAME).build())
                    .build()
                )
        else:
            matched = next(
                (t for t in tables if (t.name or "").strip() in {TOOL_TABLE_NAME, "工具收纳表"}),
                None,
            )
            if matched:
                table_id = matched.table_id
                if (matched.name or "").strip() != TOOL_TABLE_NAME:
                    self.client.bitable.v1.app_table.patch(
                        PatchAppTableRequest.builder()
                        .app_token(app_token)
                        .table_id(table_id)
                        .request_body(PatchAppTableRequestBody.builder().name(TOOL_TABLE_NAME).build())
                        .build()
                    )
            else:
                logger.info("正在飞书多维表格中创建新工作表【%s】...", TOOL_TABLE_NAME)
                headers: list[AppTableCreateHeader] = []
                for fname, ftype, opts in TOOL_TABLE_SCHEMA:
                    hb = AppTableCreateHeader.builder().field_name(fname).type(ftype)
                    if opts:
                        opt_objs = [AppTableFieldPropertyOption.builder().name(o).build() for o in opts]
                        hb.property(AppTableFieldProperty.builder().options(opt_objs).build())
                    headers.append(hb.build())

                create_req = (
                    CreateAppTableRequest.builder()
                    .app_token(app_token)
                    .request_body(
                        CreateAppTableRequestBody.builder()
                        .table(
                            ReqTable.builder()
                            .name(TOOL_TABLE_NAME)
                            .default_view_name("全部工具与灵感")
                            .fields(headers)
                            .build()
                        )
                        .build()
                    )
                    .build()
                )
                c_resp = self.client.bitable.v1.app_table.create(create_req)
                if not c_resp.success() or not c_resp.data or not c_resp.data.table_id:
                    raise RuntimeError(
                        f"创建《{TOOL_TABLE_NAME}》失败 (code={c_resp.code}, msg={c_resp.msg})"
                    )
                table_id = c_resp.data.table_id
                logger.info("✅ 已成功创建《%s》: table_id=%s", TOOL_TABLE_NAME, table_id)

        self._ensure_schema_fields_and_options(app_token, table_id)

        self._table_id = table_id
        self.state["tool_table_id"] = table_id
        self.state["tool_table_url"] = self.get_table_url(table_id)
        self._save_state()
        return app_token, table_id, self.state["tool_table_url"]

    def _ensure_schema_fields_and_options(self, app_token: str, table_id: str) -> None:
        resp = self.client.bitable.v1.app_table_field.list(
            ListAppTableFieldRequest.builder().app_token(app_token).table_id(table_id).build()
        )
        if not resp.success() or not resp.data:
            return
        existing_map = {f.field_name: f for f in (resp.data.items or [])}

        for fname, ftype, opts in TOOL_TABLE_SCHEMA:
            if fname in existing_map:
                if opts and ftype in (3, 4):
                    ex_field = existing_map[fname]
                    ex_opts = (
                        [o.name for o in (ex_field.property.options or [])]
                        if ex_field.property and ex_field.property.options
                        else []
                    )
                    missing = [o for o in opts if o not in ex_opts]
                    if missing:
                        merged = [AppTableFieldPropertyOption.builder().name(o).build() for o in (ex_opts + missing)]
                        u_resp = self.client.bitable.v1.app_table_field.update(
                            UpdateAppTableFieldRequest.builder()
                            .app_token(app_token)
                            .table_id(table_id)
                            .field_id(ex_field.field_id)
                            .request_body(
                                AppTableField.builder()
                                .field_name(fname)
                                .type(ftype)
                                .property(AppTableFieldProperty.builder().options(merged).build())
                                .build()
                            )
                            .build()
                        )
                        if u_resp.success():
                            logger.info("✅ 已补齐《%s》字段【%s】新选项：%s", TOOL_TABLE_NAME, fname, "/".join(missing))
                continue

            fb = AppTableField.builder().field_name(fname).type(ftype)
            if opts:
                opt_objs = [AppTableFieldPropertyOption.builder().name(o).build() for o in opts]
                fb.property(AppTableFieldProperty.builder().options(opt_objs).build())
            c_resp = self.client.bitable.v1.app_table_field.create(
                CreateAppTableFieldRequest.builder()
                .app_token(app_token)
                .table_id(table_id)
                .request_body(fb.build())
                .build()
            )
            if c_resp.success():
                logger.info("✅ 已在《%s》新增字段：【%s】", TOOL_TABLE_NAME, fname)
            else:
                logger.warning("新增字段【%s】失败 (code=%s, msg=%s)", fname, c_resp.code, c_resp.msg)

    def upload_bitable_gif(self, app_token: str, gif_path: Optional[Path]) -> str:
        """上传 GIF 动图到飞书多维表格素材库，返回可直接写入附件列的 file_token。"""
        if not gif_path or not gif_path.exists():
            return ""
        try:
            file_size = gif_path.stat().st_size
            with gif_path.open("rb") as fp:
                req = (
                    UploadAllMediaRequest.builder()
                    .request_body(
                        UploadAllMediaRequestBody.builder()
                        .file_name(gif_path.name)
                        .parent_type("bitable_file")
                        .parent_node(app_token)
                        .size(file_size)
                        .file(fp)
                        .build()
                    )
                    .build()
                )
                resp = self.client.drive.v1.media.upload_all(req)
            if resp.success() and resp.data and resp.data.file_token:
                logger.info("🎞️ GIF 已上传至飞书多维表格附件: %s -> %s", gif_path.name, resp.data.file_token)
                return resp.data.file_token
            logger.warning("上传 GIF 至多维表格失败 (code=%s, msg=%s)", resp.code, resp.msg)
        except Exception as exc:
            logger.warning("上传 GIF 至多维表格异常（不影响文字入表）: %s", exc)
        return ""

    def send_gif_to_chat(self, chat_id: str, gif_path: Optional[Path]) -> bool:
        """将演示效果 GIF 作为动态图片直接发回飞书私聊窗口（需 im:resource 权限，失败自动静默降级）。"""
        if not chat_id or not gif_path or not gif_path.exists():
            return False
        if gif_path.stat().st_size > 9.8 * 1024 * 1024:
            logger.info("GIF 超过 9.8MB，跳过 IM 聊天直传，已在多维表格附件中保存: %s", gif_path.name)
            return False
        try:
            with gif_path.open("rb") as fp:
                up_resp = self.client.im.v1.image.create(
                    CreateImageRequest.builder()
                    .request_body(
                        CreateImageRequestBody.builder()
                        .image_type("message")
                        .image(fp)
                        .build()
                    )
                    .build()
                )
            if not up_resp.success() or not up_resp.data or not up_resp.data.image_key:
                logger.warning("上传聊天 GIF 失败 (code=%s, msg=%s)", up_resp.code, up_resp.msg)
                return False

            send_resp = self.client.im.v1.message.create(
                CreateMessageRequest.builder()
                .receive_id_type("chat_id")
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(chat_id)
                    .msg_type("image")
                    .content(json.dumps({"image_key": up_resp.data.image_key}))
                    .build()
                )
                .build()
            )
            if not send_resp.success():
                logger.warning("发送聊天 GIF 失败 (code=%s, msg=%s)", send_resp.code, send_resp.msg)
                return False
            return True
        except Exception as exc:
            logger.warning("发送聊天 GIF 异常（不影响表格记录）: %s", exc)
            return False

    def insert_tools(self, result: ToolVideoResult) -> tuple[list[str], str]:
        """将一条视频中核实与拆解出的 N 个工具/灵感分别写入《工具灵感表》，返回 (record_ids, table_url)。"""
        app_token, table_id, table_url = self.ensure_tool_table()
        record_ids: list[str] = []
        source_info = f"@{result.author}｜{result.video_title}"

        for tool in result.tools:
            gif_token = self.upload_bitable_gif(app_token, tool.demo_gif_path)
            default_trial = "已收录做灵感" if tool.inspiration_type == INSPIRATION_TYPE_CASE else "待试用"
            effect_text = tool.effect_explanation
            if tool.demo_time_range:
                effect_text = f"【GIF 高光片段：{tool.demo_time_range}】\n{effect_text}"

            fields: dict[str, Any] = {
                "工具名称": tool.official_name,
                "灵感类型": tool.inspiration_type,
                "工具分类": tool.categories,
                "核实状态": tool.verification_status,
                "功能与效果解说": effect_text,
                "思路扩展与跨界方向": tool.idea_expansion,
                "开源热度与协议": tool.github_stats
                or ("网友案例/无公开仓库" if tool.inspiration_type == INSPIRATION_TYPE_CASE else "非开源/闭源工具"),
                "付费与部署": tool.pricing_deploy,
                "能帮我做什么": tool.how_it_helps_me,
                "使用说明": tool.usage_guide,
                "试用状态": default_trial,
                "来源视频信息": source_info,
                "视频字幕": result.transcript[:45000],
            }
            if gif_token:
                fields["演示效果GIF"] = [{"file_token": gif_token}]
            if tool.official_url:
                fields["官方网址"] = {"text": f"{tool.official_name} 官网", "link": tool.official_url}
            if tool.github_url:
                fields["GitHub仓库"] = {
                    "text": tool.github_url.replace("https://github.com/", ""),
                    "link": tool.github_url,
                }
            if result.source_url:
                fields["原视频链接"] = {"text": "查看原视频", "link": result.source_url}

            req = (
                CreateAppTableRecordRequest.builder()
                .app_token(app_token)
                .table_id(table_id)
                .request_body(AppTableRecord.builder().fields(fields).build())
                .build()
            )
            resp = self.client.bitable.v1.app_table_record.create(req)
            if not resp.success():
                raise RuntimeError(
                    f"写入【{tool.official_name}】到《{TOOL_TABLE_NAME}》失败 (code={resp.code}, msg={resp.msg})"
                )
            rid = resp.data.record.record_id if resp.data and resp.data.record else ""
            record_ids.append(rid)
            logger.info("✅ 已写入《%s》: %s [%s] (record_id=%s)", TOOL_TABLE_NAME, tool.official_name, tool.inspiration_type, rid)

        return record_ids, table_url

    def reply_text(self, message_id: str, text: str) -> None:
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
            logger.error("工具灵感回复飞书消息失败 (code=%s, msg=%s)", resp.code, resp.msg)


def format_tool_reply(result: ToolVideoResult, table_url: str) -> str:
    """格式化发回飞书聊天的工具与案例灵感拆解卡片。"""
    lines = [
        f"💡 已收录 {len(result.tools)} 条内容到《{TOOL_TABLE_NAME}》！",
        f"🎬 来源视频：@{result.author}｜{result.video_title}",
    ]
    for idx, t in enumerate(result.tools, 1):
        cats = " / ".join(t.categories)
        lines.append(f"\n━━━━━━━━━━━━━━\n{idx}. 【{t.official_name}】 {t.inspiration_type} · {t.verification_status}")
        lines.append(f"🏷️ 分类：{cats}  |  💰 {t.pricing_deploy}")
        if t.official_url:
            lines.append(f"🌐 官网：{t.official_url}")
        if t.github_url:
            stats_part = f"（{t.github_stats}）" if t.github_stats else ""
            lines.append(f"💻 GitHub：{t.github_url} {stats_part}")
        if t.demo_gif_path and t.demo_gif_path.exists():
            lines.append(f"🎞️ 演示动图 GIF：已截取高光片段（{t.demo_time_range}）并上传至表格附件")
        lines.append(f"🔎 功能与演示效果解说：\n   {t.effect_explanation.replace(chr(10), chr(10) + '   ')[:460]}")
        lines.append(f"🚀 思路扩展（可延伸功能 & 其他方向）：\n   {t.idea_expansion.replace(chr(10), chr(10) + '   ')[:560]}")
        lines.append(f"🎯 能帮你做什么：{t.how_it_helps_me}")
        lines.append(f"🛠️ 使用/复刻说明：\n   {t.usage_guide.replace(chr(10), chr(10) + '   ')[:360]}")

    lines.append(f"\n📝 完整视频字幕已存入表格（共 {len(result.transcript)} 字）")
    lines.append(f"📊 查看《{TOOL_TABLE_NAME}》：{table_url}")
    return "\n".join(lines)


class FeishuToolBot:
    """独立的飞书「工具灵感」长连接机器人（含双引擎、持久化待定队列、休眠自愈看门狗与 GIF 动图回传）。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.bitable = ToolBitableClient(settings)
        self.analyzer = ToolAnalyzer(settings)
        self.index = ToolArchiveIndex()
        self.tracker = OfflineSyncTracker("tool")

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
        try:
            self.bitable.reply_text(message_id, text)
        except Exception as exc:
            logger.warning("工具灵感回复消息失败（可能处于断网/休眠中）: %s", exc)

    def _format_dup_reply(self, entry: dict[str, Any]) -> str:
        tools_str = "、".join(entry.get("tool_names") or []) or "已收录"
        lines = [
            "⚠️ 这条工具灵感视频你之前已经收录过啦（已自动拦截避免重复建行）！",
            f"💡 原收录内容：{tools_str}",
            f"🎬 来源标题：{entry.get('video_title', '')}",
            f"📅 收录时间：{entry.get('archived_at', '')}",
        ]
        if entry.get("table_url"):
            lines.append(f"📊 查看《{TOOL_TABLE_NAME}》：{entry['table_url']}")
        lines.append("\n💡 如确实想重新拆解生成 GIF 并入表，请在链接前加上「重做」再发给我。")
        return "\n".join(lines)

    def _execute_task(
        self,
        message_id: str,
        chat_id: str,
        raw_content: str,
        is_retry: bool = False,
    ) -> None:
        media = None
        result: Optional[ToolVideoResult] = None
        try:
            text = self._extract_message_text(raw_content)
            if not text:
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            if text.lower() in {"ping", "测试", "状态"}:
                _, _, table_url = self.bitable.ensure_tool_table()
                self._safe_reply(
                    message_id,
                    f"🟢 工具灵感在线运行中（当前引擎：{self.settings.llm_provider.upper()}）！\n"
                    f"发我工具介绍或网友创意案例视频链接，我会：\n"
                    f"1️⃣ 提取完整字幕 + 联网/HTTP/GitHub 实测核验官网与开源仓库（杜绝假链接）；\n"
                    f"2️⃣ 自动截取核心演示效果 GIF 动图 + 文字功能解说（网友无教程案例也能轻松看懂）；\n"
                    f"3️⃣ 输出【可补充延伸功能 + 可迁移其他方向】思路扩展，写入《{TOOL_TABLE_NAME}》！\n"
                    f"📊 表格直达：{table_url}",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            douyin_url = extract_douyin_url(text)
            if not douyin_url:
                self._safe_reply(
                    message_id,
                    "💡 我只收录你分享的视频链接，日常说话/提问不会分析也不会入表哦。",
                )
                self.tracker.mark_completed(message_id, chat_id=chat_id)
                return

            force_redo = is_force_redo(text)
            if not force_redo:
                dup = self.index.find_by_url(douyin_url)
                if not dup:
                    item_id = resolve_douyin_item_id(douyin_url)
                    if item_id:
                        dup = self.index.find_by_item_id(item_id)
                if dup:
                    self._safe_reply(message_id, self._format_dup_reply(dup))
                    self.tracker.mark_completed(message_id, chat_id=chat_id)
                    return

            if is_retry:
                self._safe_reply(message_id, "🔄 电脑已开机/恢复联网，已自动补拉你离线期间发来的工具灵感链接并排队处理中...")

            media = fetch_douyin_media(douyin_url, max_video_mb=self.settings.max_video_mb)
            if not force_redo and media.item_id:
                dup = self.index.find_by_item_id(media.item_id)
                if dup:
                    self._safe_reply(message_id, self._format_dup_reply(dup))
                    self.tracker.mark_completed(message_id, chat_id=chat_id)
                    return

            result = self.analyzer.analyze_tool_video(media, source_url=douyin_url)
            _, table_url = self.bitable.insert_tools(result)

            if media.item_id:
                self.index.record(
                    item_id=media.item_id,
                    source_url=douyin_url,
                    video_title=result.video_title,
                    tool_names=[t.official_name for t in result.tools],
                    table_url=table_url,
                )

            self._safe_reply(message_id, format_tool_reply(result, table_url))
            sent_gifs = 0
            for item in result.tools:
                if item.demo_gif_path and item.demo_gif_path.exists() and sent_gifs < 3:
                    if self.bitable.send_gif_to_chat(chat_id, item.demo_gif_path):
                        sent_gifs += 1

            self.tracker.mark_completed(message_id, chat_id=chat_id)
        except Exception as exc:
            logger.exception("工具灵感处理任务 %s 出现异常", message_id)
            if is_transient_error(exc):
                kept, should_notify = self.tracker.postpone_task(message_id, str(exc))
                if kept:
                    logger.warning("检测到休眠/断网/超时，工具灵感任务 %s 已挂起待续跑。", message_id)
                    if should_notify:
                        self._safe_reply(
                            message_id,
                            "⏸️ 检测到电脑休眠或网络中断，这条工具灵感任务已自动挂起！\n"
                            "电脑开盖恢复联网后我会自动继续提取 GIF、核实信息并入表，无需重新发送。",
                        )
                    return
            self.tracker.mark_completed(message_id, chat_id=chat_id)
            self._safe_reply(message_id, f"❌ 工具灵感处理失败：{exc}")
        finally:
            if result:
                result.cleanup_gifs()
            if media:
                media.cleanup()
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
            if text and text.lower() not in {"ping", "测试", "状态"}:
                douyin_url = extract_douyin_url(text)
                if douyin_url and (is_force_redo(text) or not self.index.find_by_url(douyin_url)):
                    self._safe_reply(
                        message_id,
                        f"💡 收到！正在调用 {self.settings.llm_provider.upper()} 提取字幕、截取演示效果 GIF，并核实工具网址 / 输出功能解说与思路扩展，预计 25~45 秒完成（合盖断网会自动挂起续跑）...",
                    )

            if self.tracker.try_claim_in_flight(message_id):
                threading.Thread(
                    target=self._execute_task,
                    args=(message_id, chat_id, raw_content, False),
                    daemon=True,
                ).start()
        except Exception:
            logger.exception("工具灵感事件回调异常")

    def start(self) -> None:
        start_reliable_worker_loop(
            tracker=self.tracker,
            feishu_client=self.bitable.client,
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
            app_id=self.settings.tool_feishu_app_id,
            app_secret=self.settings.tool_feishu_app_secret,
            event_handler=event_handler,
            log_level=lark.LogLevel.INFO,
        )
        start_ws_health_watchdog(ws_client=ws_client, tracker=self.tracker, bot_key="tool")
        logger.info(
            "🚀 正在启动飞书「工具灵感」长连接机器人（引擎=%s，休眠自愈看门狗 + 30秒离线补录 + GIF动图拆解）...",
            self.settings.llm_provider,
        )
        ws_client.start()
