"""个人知识定期内化、观点冲突仲裁与本地双层只读认知库同步引擎（支持 Gemini 与 DeepSeek 双引擎）。

核心能力：
1. 定期（每周日，含周一补跑窗口）或按数量阈值（默认满 10 条）扫描飞书多维表格中「待内化」的真实笔记；
2. 交由所选大模型（Gemini 或 DeepSeek / OpenAI 兼容）对照当前 4 大领域《活体方法论总纲》及本地实战经验库进行三分类学习：
   - 重复观点：合并佐证来源与补充细节，不制造冗余；
   - 无冲突新知：自动归类提炼，合入对应章节；
   - 观点冲突：挂起不覆盖，生成带编号（#C01）的 A / B / AI融合建议 C 裁决卡片，推送飞书等用户选择；
3. 接收用户在飞书里的拍板回复（如 `C01 选C` 或自定义意见），永久锁定最终原则并回写飞书总纲与多维表格；
4. 原子同步至本地双层只读认知库（`01_我的实战经验库/` 第一顺位 > `02_外部参考库_飞书自动同步/` 第二顺位），
   写入瞬间开锁、写完立刻重锁为 chmod 555 / 444，确保任意大模型可读但绝不能在里面干活或建项目。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

from pydantic import BaseModel, Field

from .config import DATA_DIR, PROJECT_ROOT, Settings
from .feishu_client import (
    CHINESE_INDENT,
    PLAYBOOK_META,
    FeishuKnowledgeClient,
    _block_divider,
    _block_heading2,
    _block_heading3,
    _block_paragraph,
    _make_text_run,
    _parse_bold_runs,
    strip_markdown_bold,
)
from .llm_analyzer import CAT_AI, CAT_FINANCE, CAT_MEDIA, CAT_VIRAL, UnifiedAnalyzer

logger = logging.getLogger(__name__)

ALL_DOMAINS: tuple[str, ...] = (CAT_AI, CAT_MEDIA, CAT_FINANCE, CAT_VIRAL)

# 各领域在多维表格中对应的文本拆解列名
DOMAIN_FIELD_MAP: dict[str, str] = {
    CAT_AI: "AI知识点",
    CAT_MEDIA: "自媒体提升帮助",
    CAT_FINANCE: "投资理财",
    CAT_VIRAL: "爆款内容脚本拆解",
}

# 本地双库子目录常量（严格分层：一手实战经验 > 二手外部参考）
EXPERIENCE_SUBDIR = "01_我的实战经验库"
REFERENCE_SUBDIR = "02_外部参考库_飞书自动同步"

# 默认初始化的实战经验库文件（1 份通用底线 + 分题材独立文档，永不覆盖已有实战内容）
DEFAULT_EXPERIENCE_TEMPLATES: list[dict[str, str]] = [
    {
        "filename": "00_通用铁律.md",
        "title": "通用创作与项目铁律",
        "scope": "所有视频题材与 AI 项目的共同底线（调用经验库时必读）",
        "ref_files": "全部外部参考手册（仅作次级灵感）",
    },
    {
        "filename": "题材_口播解说.md",
        "title": "口播解说实战经验",
        "scope": "做口播 / 知识干货 / 解说类视频时必读",
        "ref_files": "`02_自媒体增长法则.md` + `04_爆款脚本公式库.md`",
    },
    {
        "filename": "题材_动画与故事.md",
        "title": "动画与故事短片实战经验",
        "scope": "做动画 / 故事短片 / 视觉叙事类内容时必读",
        "ref_files": "`04_爆款脚本公式库.md` + `01_AI实战手册.md`",
    },
    {
        "filename": "题材_对话与剧情短片.md",
        "title": "对话与剧情短片实战经验",
        "scope": "做人物对话 / AI 视频生成剧情短片时必读",
        "ref_files": "`04_爆款脚本公式库.md` + `02_自媒体增长法则.md`",
    },
    {
        "filename": "专项_AI工程与工作流.md",
        "title": "AI 工程与工作流实战经验",
        "scope": "做自动化工具、写脚本、调模型/配音/渲染排错时必读",
        "ref_files": "`01_AI实战手册.md`",
    },
]

# 各领域在本地外部参考库中的中文文件名与定位说明
DOMAIN_LOCAL_META: dict[str, dict[str, str]] = {
    CAT_AI: {
        "filename": "01_AI实战手册.md",
        "short_name": "AI实战手册",
        "use_when": "使用 AI 工具、写 Prompt、搭 Agent/自动化工作流或技术选型时作为外部参考",
    },
    CAT_MEDIA: {
        "filename": "02_自媒体增长法则.md",
        "short_name": "自媒体增长法则",
        "use_when": "做自媒体选题、账号定位、前3秒留存、运营涨粉或商业变现时作为外部参考",
    },
    CAT_FINANCE: {
        "filename": "03_投资理财原则.md",
        "short_name": "投资理财原则",
        "use_when": "分析宏观周期、资产配置、股市/ETF/黄金或做投资理财风控时作为外部参考",
    },
    CAT_VIRAL: {
        "filename": "04_爆款脚本公式库.md",
        "short_name": "爆款脚本公式库",
        "use_when": "撰写短视频口播文案、开头钩子、情绪节奏或爆款脚本仿写时作为外部参考",
    },
}


def render_experience_starter_md(title: str, scope: str) -> str:
    """生成新建实战经验文件的标准三分区模板（生效铁律 / 避坑红线 / 待验证假设）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    return (
        f"# {title}（一手实战经验 · 第一顺位）\n\n"
        f"> **定位与权限**：本文件记录本人亲手做视频/做项目验证沉淀的**一手实战真相**，优先级高于 `{REFERENCE_SUBDIR}/` 中的任何外部观点。\n"
        f"> - **适用范围**：{scope}\n"
        f"> - **更新机制**：仅在项目完工复盘并经本人明确确认后，通过 `scripts/update_experience.py` 原子更新并自动留快照；平时只读。\n"
        f"> - **建档日期**：`{today}`\n\n"
        "## ✅ 生效铁律（亲测有效，调用时必须严格执行）\n\n"
        "<!-- 条目格式：- **[E01] 规则标题**（验证日期：YYYY-MM-DD｜来源项目：xxx）：具体可执行规则与数据/效果印证。 -->\n"
        "_（待首个实战项目复盘后沉淀第一批铁律）_\n\n"
        "## 🚫 避坑红线（已证伪/踩坑，哪怕外部参考库推荐也坚决禁止）\n\n"
        "<!-- 条目格式：- **[B01] 踩坑标题**（踩坑日期：YYYY-MM-DD｜来源项目：xxx）：具体失败原因与禁止做法。 -->\n"
        "_（待实战踩坑复盘后记录，防止未来重复踩雷）_\n\n"
        "## 🧪 待验证假设（从外部参考库挑出准备下期试水的想法）\n\n"
        "<!-- 条目格式：- **[T01] 假设标题**（立项日期：YYYY-MM-DD｜出处：xxx）：准备在下期视频验证的做法与判定标准。做完复盘后晋升进 ✅ 或打入 🚫。 -->\n"
        "_（暂无待验证实验项）_\n\n"
        "## 📜 实战复盘演进日志\n\n"
        f"- `{today}` 初始化三分区实战经验模板。\n"
    )


def scan_experience_vault(exp_dir: Path) -> list[dict[str, Any]]:
    """扫描 01_我的实战经验库 中所有 .md 文件（含用户后续新增题材）并统计三分区条数。"""
    if not exp_dir.exists():
        return []
    default_map = {item["filename"]: item for item in DEFAULT_EXPERIENCE_TEMPLATES}
    results: list[dict[str, Any]] = []
    for path in sorted(exp_dir.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        sec_counts = {"rules": 0, "redlines": 0, "hypotheses": 0}
        cur_bucket = ""
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line.startswith("## "):
                if "生效铁律" in line:
                    cur_bucket = "rules"
                elif "避坑红线" in line:
                    cur_bucket = "redlines"
                elif "待验证假设" in line:
                    cur_bucket = "hypotheses"
                else:
                    cur_bucket = ""
            elif cur_bucket and line.startswith("- "):
                sec_counts[cur_bucket] += 1

        first_h1 = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), path.stem)
        title = re.sub(r"（.*?）$", "", first_h1).strip() or path.stem
        meta = default_map.get(path.name, {})
        scope_match = re.search(r"\*\*适用范围\*\*[：:]\s*(.+)", text)
        scope = scope_match.group(1).strip() if scope_match else meta.get("scope", f"做【{path.stem}】相关任务时必读")
        results.append(
            {
                "filename": path.name,
                "title": title,
                "scope": scope,
                "ref_files": meta.get("ref_files", "按需查阅对应外部参考手册"),
                **sec_counts,
            }
        )
    return results


# ------------------------------------------------------------------------------
# 结构化输出 Schema 定义（Gemini 与 DeepSeek 共用）
# ------------------------------------------------------------------------------


class ReinforcementItem(BaseModel):
    """已有原则的佐证强化（新笔记观点与现有原则一致，无需重复造轮子）。"""

    principle_id: str = Field(description="命中的已有原则 ID，例如 P01")
    added_detail: str = Field(
        default="",
        description="如果新笔记补充了关键细节、具体数字或反例，用 1~2 句话补充（可用 **重点** 加粗）；无新细节可留空 ''",
    )
    source_record_ids: list[str] = Field(
        default_factory=list,
        description="支持该条强化的本批新笔记 record_id 列表",
    )


class NewPrincipleItem(BaseModel):
    """无冲突的新增原则（可直接自动合入总纲）。"""

    section_name: str = Field(
        description="归属的章节名称（尽量复用到已有章节名；若属全新子主题，可新建简短清晰章节名）"
    )
    title: str = Field(description="12 字以内的原则标题")
    rule: str = Field(
        description="提炼后的可执行方法论正文（2~4 句，去口水话，用 **重点** 标注 1~3 处核心关键词）"
    )
    when_to_use: str = Field(
        default="通用场景",
        description="适用边界或前提条件",
    )
    source_record_ids: list[str] = Field(
        default_factory=list,
        description="提炼该原则所依据的新笔记 record_id 列表",
    )


class ConflictCandidate(BaseModel):
    """检测到的观点/策略冲突（必须挂起等待用户选择，不可擅自覆盖）。"""

    topic: str = Field(description="冲突核心议题，15 字以内")
    existing_principle_id: str = Field(
        default="",
        description="若与现有总纲某条原则冲突，填其 ID（如 P01）；若是本批两条新笔记内部打架，填 ''",
    )
    existing_section: str = Field(default="核心方法论", description="冲突涉及的章节名称")
    option_a: str = Field(description="方案 A（原有共识或第一方观点）的核心主张与核心理由（精炼 1~2 句）")
    option_b: str = Field(description="方案 B（新进观点或第二方观点）的核心主张与核心理由（精炼 1~2 句）")
    option_c_merged: str = Field(
        description="方案 C（AI 建议的折中/分场景融合方案，明确什么情况下用 A、什么情况下用 B）"
    )
    why_conflict: str = Field(description="一句话点明 A 和 B 在哪个实操点上存在明显对立")
    new_source_record_ids: list[str] = Field(
        default_factory=list,
        description="引发该冲突的新笔记 record_id 列表",
    )


class DomainSynthesisDelta(BaseModel):
    """单领域一次增量学习后的结构化变更清单。"""

    updated_overview: str = Field(description="用 1~2 句话概括该领域当前沉淀下来的顶层核心心法。")
    reinforcements: list[ReinforcementItem] = Field(
        default_factory=list,
        description="与现有原则一致、仅需补充佐证或细节的条目",
    )
    new_principles: list[NewPrincipleItem] = Field(
        default_factory=list,
        description="与现有体系不冲突、可直接自动吸收合入总纲的新方法论原则",
    )
    conflicts: list[ConflictCandidate] = Field(
        default_factory=list,
        description="存在明显实操策略对立、必须交由用户拍板选择的冲突清单（没有实质冲突时必须返回空列表 []）",
    )
    change_summary: str = Field(description="用 1 句话总结本轮内化吸收的核心进展。")


class ResolvedPrincipleOutput(BaseModel):
    """根据用户拍板选择生成的最终锁定原则。"""

    section_name: str = Field(description="该定案原则归属的章节名称")
    title: str = Field(description="12 字以内的最终原则标题")
    rule: str = Field(description="严格按用户拍板意见生成的最终可执行原则（2~4 句，用 **重点** 标出核心词）")
    when_to_use: str = Field(description="清晰写明该原则的适用条件与边界")
    decision_summary: str = Field(description="一句话记录本次拍板结论")


SYNTHESIS_SYSTEM_PROMPT = """你是一位顶级的个人认知系统架构师与知识内化导师，正在帮助用户将零散的收藏笔记不断归纳、去重、提炼成一套「活体外部参考总纲」。

你会收到：
1. 【用户亲测实战经验库摘要（如有，最高优先级一手实证）】；
2. 【当前领域的已有活体参考总纲】（包含已有章节、每条原则 ID、内容、以及是否已被用户拍板锁定 `user_locked`）；
3. 【本批新增待内化的多条原始笔记】（每条带 `record_id`、标题、摘要、该领域定向拆解、核心要点与行动项）。

请严格遵守以下 5 条内化铁律：
1. **去重提炼，拒绝流水账**：不要按视频一条条复述！要把不同笔记里的相通规律抽象成可复用的原则，写进对应章节。
2. **已有共识做强化（reinforcements）**：如果新笔记核心观点在已有总纲里已经表达过，直接放入 `reinforcements` 补充来源与新细节。
3. **无冲突新知自动吸收（new_principles）**：如果新笔记提供了新的方法、工具、步骤或细分场景，且与现有原则不矛盾，直接提炼进 `new_principles` 自动合入总纲。
4. **真正的策略对立必须标出冲突（conflicts）**：
   - 当新观点与现有原则、用户实战经验，或本批两条新笔记彼此之间在**实操做法上存在明显对立**时，**严禁擅自覆盖**，必须放入 `conflicts`，清晰给出方案 A、方案 B 及分场景折中建议 C！
   - 单纯措辞不同或侧重点互补不算冲突，直接合并即可。
   - **防重复骚扰铁律**：若已有原则标为 `user_locked`（用户已拍板锁定），且新笔记只是重复早已被否决的老观点、没有全新颠覆性论据，不要再重复弹出冲突打扰用户。
5. **重点标注与中文规范**：所有 `rule` 和 `added_detail` 均用精炼简体中文撰写，并用 `**重点**` 标注 1~3 处核心关键词。严格返回合法 JSON。"""


RESOLVE_SYSTEM_PROMPT = """你是用户的个人知识总纲管理员。
现在出现了一处观点冲突，用户已经给出了明确的选择或自定义裁决意见。
请你严格尊重用户的意图，将裁决结果整理成一条精炼、可执行、边界清晰的最终方法论原则（用 `**重点**` 标出 1~3 处关键结论），用于永久锁定写入总纲。严格返回合法 JSON。"""


@dataclass
class SynthesisRunReport:
    """一次扫描内化运行后的完整结果汇报。"""

    trigger_reason: str
    scanned_records: int = 0
    auto_integrated_records: int = 0
    conflict_blocked_records: int = 0
    updated_domains: list[str] = field(default_factory=list)
    domain_summaries: dict[str, str] = field(default_factory=dict)
    new_conflicts: list[dict[str, Any]] = field(default_factory=list)
    all_pending_conflicts: list[dict[str, Any]] = field(default_factory=list)
    playbook_urls: dict[str, str] = field(default_factory=dict)
    local_vault_dir: str = ""
    skipped_reason: str = ""


# ------------------------------------------------------------------------------
# 本地只读认知库原子锁管理工具
# ------------------------------------------------------------------------------


def _lock_vault_readonly(vault_dir: Path) -> None:
    """将本地认知库所有文件锁为 444（纯只读），目录锁为 555（禁止新建/删除/重命名）。"""
    if not vault_dir.exists():
        return
    for root, dirs, files in os.walk(vault_dir, topdown=False):
        root_path = Path(root)
        for fname in files:
            try:
                os.chmod(root_path / fname, 0o444)
            except OSError as exc:
                logger.warning("锁定只读文件失败 %s: %s", root_path / fname, exc)
        for dname in dirs:
            try:
                os.chmod(root_path / dname, 0o555)
            except OSError as exc:
                logger.warning("锁定只读子目录失败 %s: %s", root_path / dname, exc)
    try:
        os.chmod(vault_dir, 0o555)
    except OSError as exc:
        logger.warning("锁定只读根目录失败 %s: %s", vault_dir, exc)


def _unlock_vault_writable(vault_dir: Path) -> None:
    """写入前临时解锁目录与已有文件，仅供同步程序瞬时写入使用。"""
    if not vault_dir.exists():
        vault_dir.mkdir(parents=True, exist_ok=True)
        return
    os.chmod(vault_dir, 0o755)
    for root, dirs, files in os.walk(vault_dir, topdown=True):
        root_path = Path(root)
        try:
            os.chmod(root_path, 0o755)
        except OSError:
            pass
        for dname in dirs:
            try:
                os.chmod(root_path / dname, 0o755)
            except OSError:
                pass
        for fname in files:
            try:
                os.chmod(root_path / fname, 0o644)
            except OSError:
                pass


@contextmanager
def atomic_vault_write(vault_dir: Path) -> Iterator[Path]:
    """原子开锁上下文：进入时临时解锁，退出（无论成功或异常）立即恢复 chmod 555 / 444 只读锁。"""
    _unlock_vault_writable(vault_dir)
    try:
        yield vault_dir
    finally:
        _lock_vault_readonly(vault_dir)


def _extract_bitable_text(val: Any) -> str:
    """兼容提取飞书多维表格单元格值。"""
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        return str(val.get("text") or val.get("link") or "").strip()
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("name") or ""))
        return " ".join(p for p in parts if p).strip()
    return str(val).strip()


def _extract_bitable_url(val: Any) -> str:
    """提取飞书多维表格超链接单元格中的真实 URL。"""
    if isinstance(val, dict):
        return str(val.get("link") or val.get("text") or "").strip()
    if isinstance(val, str):
        return val.strip()
    return ""


class KnowledgeSynthesizer:
    """飞书知识库定期扫描、跨笔记内化、冲突仲裁与本地双层只读认知库同步引擎。"""

    def __init__(
        self,
        settings: Settings,
        feishu: FeishuKnowledgeClient,
        analyzer: Optional[UnifiedAnalyzer] = None,
        kb_path: Optional[Path] = None,
    ) -> None:
        self.settings = settings
        self.feishu = feishu
        self.analyzer = analyzer or UnifiedAnalyzer(settings)
        self.kb_path: Path = kb_path or (DATA_DIR / "knowledge_base.json")
        self.snapshots_dir: Path = DATA_DIR / "snapshots"
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._kb: dict[str, Any] = self._load_kb()

    def _empty_kb(self) -> dict[str, Any]:
        return {
            "domains": {
                dom: {
                    "overview": f"正在持续积累与内化【{dom}】的核心外部参考方法论。",
                    "updated_at": "",
                    "next_section_num": 1,
                    "next_principle_num": 1,
                    "sections": [],
                    "changelog": [],
                }
                for dom in ALL_DOMAINS
            },
            "conflicts": {},
            "meta": {
                "next_conflict_num": 1,
                "last_weekly_run_key": "",
                "last_run_at": "",
            },
        }

    def _load_kb(self) -> dict[str, Any]:
        if self.kb_path.exists():
            try:
                raw = json.loads(self.kb_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    base = self._empty_kb()
                    base["domains"].update(raw.get("domains") or {})
                    for dom in ALL_DOMAINS:
                        d = base["domains"].setdefault(dom, self._empty_kb()["domains"][dom])
                        d.setdefault("overview", "")
                        d.setdefault("updated_at", "")
                        d.setdefault("next_section_num", len(d.get("sections") or []) + 1)
                        d.setdefault("next_principle_num", self._calc_next_principle_num(d))
                        d.setdefault("sections", [])
                        d.setdefault("changelog", [])
                    base["conflicts"] = dict(raw.get("conflicts") or {})
                    base["meta"].update(raw.get("meta") or {})
                    return base
            except Exception as exc:
                logger.warning("读取知识底座 knowledge_base.json 失败，将初始化新底座: %s", exc)
        return self._empty_kb()

    @staticmethod
    def _calc_next_principle_num(domain_obj: dict[str, Any]) -> int:
        max_num = 0
        for sec in domain_obj.get("sections") or []:
            for p in sec.get("principles") or []:
                m = re.search(r"(\d+)", str(p.get("id", "")))
                if m:
                    max_num = max(max_num, int(m.group(1)))
        return max_num + 1

    def _save_kb_with_snapshot(self) -> None:
        """写入知识底座前自动保留一份时间快照（最多保留最近 30 份）。"""
        if self.kb_path.exists():
            snap_name = f"kb_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            shutil.copy2(self.kb_path, self.snapshots_dir / snap_name)
            snaps = sorted(self.snapshots_dir.glob("kb_*.json"))
            for old in snaps[:-30]:
                try:
                    old.unlink()
                except OSError:
                    pass
        self.kb_path.write_text(
            json.dumps(self._kb, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _is_sample_or_empty_record(self, fields: dict[str, Any]) -> bool:
        """过滤飞书模板自带的 example.com 示例假数据或无正文的空行。"""
        doc_url = _extract_bitable_url(fields.get("飞书文档链接"))
        video_url = _extract_bitable_url(fields.get("抖音视频链接"))
        if "example.com" in doc_url.lower() or "example.com" in video_url.lower():
            return True
        title = _extract_bitable_text(fields.get("知识标题") or fields.get("标题"))
        if not title:
            return True
        has_body = any(
            _extract_bitable_text(fields.get(col))
            for col in ("核心要点", "AI知识点", "自媒体提升帮助", "投资理财", "爆款内容脚本拆解")
        )
        return not has_body

    def _detect_record_domains(self, fields: dict[str, Any]) -> list[str]:
        """识别记录归属领域：优先读「所属方向」多选，其次按拆解列非空内容兜底。"""
        raw_dirs = fields.get("所属方向")
        matched: list[str] = []
        if isinstance(raw_dirs, list):
            for item in raw_dirs:
                name = str(item).strip()
                if name in ALL_DOMAINS and name not in matched:
                    matched.append(name)
        elif isinstance(raw_dirs, str) and raw_dirs.strip() in ALL_DOMAINS:
            matched.append(raw_dirs.strip())

        for dom, col_name in DOMAIN_FIELD_MAP.items():
            if _extract_bitable_text(fields.get(col_name)) and dom not in matched:
                matched.append(dom)
        return matched

    def fetch_unsynthesized_records(self) -> list[dict[str, Any]]:
        """从多维表格拉取所有尚未内化的真实笔记。"""
        all_rows = self.feishu.list_bitable_records(page_size=100)
        pending: list[dict[str, Any]] = []
        for row in all_rows:
            fields = row["fields"]
            if self._is_sample_or_empty_record(fields):
                continue
            status = _extract_bitable_text(fields.get("内化状态"))
            if status in {"已内化", "待裁决"}:
                continue
            domains = self._detect_record_domains(fields)
            if not domains:
                continue
            pending.append(
                {
                    "record_id": row["record_id"],
                    "title": _extract_bitable_text(fields.get("知识标题") or fields.get("标题")),
                    "author": _extract_bitable_text(fields.get("作者与热度")),
                    "doc_url": _extract_bitable_url(fields.get("飞书文档链接")),
                    "video_url": _extract_bitable_url(fields.get("抖音视频链接")),
                    "core_points": _extract_bitable_text(fields.get("核心要点")),
                    "action_items": _extract_bitable_text(fields.get("行动项")),
                    "domains": domains,
                    "domain_texts": {
                        dom: _extract_bitable_text(fields.get(col_name))
                        for dom, col_name in DOMAIN_FIELD_MAP.items()
                    },
                }
            )
        return pending

    def get_unsynthesized_count(self) -> int:
        try:
            return len(self.fetch_unsynthesized_records())
        except Exception as exc:
            logger.warning("查询待内化笔记数量失败: %s", exc)
            return 0

    def get_pending_conflicts(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [
                dict(c)
                for c in self._kb["conflicts"].values()
                if c.get("status") == "pending"
            ]
        items.sort(key=lambda x: int(re.sub(r"\D", "", str(x.get("id", "0"))) or "0"))
        return items

    def get_status_summary(self) -> dict[str, Any]:
        with self._lock:
            total_principles = 0
            locked_principles = 0
            for dom in ALL_DOMAINS:
                for sec in self._kb["domains"][dom].get("sections") or []:
                    for p in sec.get("principles") or []:
                        total_principles += 1
                        if p.get("decision_status") == "user_locked":
                            locked_principles += 1
            pending_conflicts = sum(
                1 for c in self._kb["conflicts"].values() if c.get("status") == "pending"
            )
            last_run_at = self._kb["meta"].get("last_run_at") or "尚未执行"
        return {
            "total_principles": total_principles,
            "locked_principles": locked_principles,
            "pending_conflicts": pending_conflicts,
            "unsynthesized_count": self.get_unsynthesized_count(),
            "batch_threshold": self.settings.synthesize_batch_threshold,
            "last_run_at": last_run_at,
            "local_vault_dir": str(self.settings.local_vault_dir),
        }

    def _read_experience_context(self) -> str:
        """只读摘取 01_我的实战经验库 中已沉淀的生效铁律与避坑红线，供外部笔记比对冲突时优先参照。"""
        exp_dir = self.settings.local_vault_dir / EXPERIENCE_SUBDIR
        if not exp_dir.exists():
            return ""
        highlights: list[str] = []
        for md_file in sorted(exp_dir.glob("*.md")):
            try:
                text = md_file.read_text(encoding="utf-8")
            except OSError:
                continue
            cur_sec = ""
            file_items: list[str] = []
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if line.startswith("## "):
                    cur_sec = line[3:].strip()
                elif line.startswith("- ") and ("生效铁律" in cur_sec or "避坑红线" in cur_sec):
                    file_items.append(f"[{cur_sec[:6]}] {line[2:]}")
            if file_items:
                highlights.append(f"《{md_file.stem}》:\n" + "\n".join(file_items[:15]))
        return "\n\n".join(highlights)[:2500]

    def _build_domain_prompt(
        self,
        domain: str,
        domain_kb: dict[str, Any],
        records: list[dict[str, Any]],
    ) -> str:
        existing_sections = domain_kb.get("sections") or []
        if not existing_sections:
            kb_text = "（当前该领域活体总纲尚为空，这是首次构建。若本批不同笔记间存在明显对立做法，也请标出冲突。）"
        else:
            kb_lines = [f"领域总心法：{domain_kb.get('overview', '')}"]
            for sec in existing_sections:
                kb_lines.append(f"\n### 章节：{sec['name']}")
                for p in sec.get("principles") or []:
                    lock_tag = (
                        f"[🔒 用户已拍板锁定: {p.get('decision_note', '')}]"
                        if p.get("decision_status") == "user_locked"
                        else "[自动融合]"
                    )
                    kb_lines.append(
                        f"- {p['id']} {lock_tag} **{p['title']}**（适用：{p.get('when_to_use', '通用')}）：{p['rule']}"
                    )
            kb_text = "\n".join(kb_lines)

        note_blocks: list[str] = []
        for idx, rec in enumerate(records, 1):
            domain_detail = rec["domain_texts"].get(domain) or rec["core_points"]
            note_blocks.append(
                f"---\n"
                f"【新笔记 {idx}】record_id={rec['record_id']}\n"
                f"标题：{rec['title']}\n"
                f"作者与热度：{rec['author'] or '未知'}\n"
                f"【{domain}】专属拆解：\n{domain_detail[:1800]}\n"
                f"核心要点补充：\n{rec['core_points'][:900]}\n"
                f"行动项：{rec['action_items'][:400]}"
            )

        exp_ctx = self._read_experience_context()
        exp_section = ""
        if exp_ctx:
            exp_section = (
                "================ 用户亲测实战经验库（最高优先级一手实证） ================\n"
                f"{exp_ctx}\n"
                "提示：如果本批外部笔记有观点与上述【生效铁律】或【避坑红线】直接相反，请在 conflicts 中明确标出提醒用户！\n\n"
            )

        return (
            f"当前正在内化的知识领域：【{domain}】\n\n"
            f"{exp_section}"
            f"================ 现有外部参考总纲 ================\n"
            f"{kb_text}\n\n"
            f"================ 本批新增笔记（共 {len(records)} 条） ================\n"
            f"{chr(10).join(note_blocks)}\n\n"
            "请严格按照 JSON Schema 输出本轮增量内化结果（reinforcements / new_principles / conflicts）。"
        )

    def _call_llm_synthesize(
        self,
        domain: str,
        domain_kb: dict[str, Any],
        records: list[dict[str, Any]],
    ) -> DomainSynthesisDelta:
        prompt = self._build_domain_prompt(domain, domain_kb, records)
        raw_json = self.analyzer.run_structured_text_json(
            system_prompt=SYNTHESIS_SYSTEM_PROMPT,
            user_prompt=prompt,
            schema_model=DomainSynthesisDelta,
            retries=3,
        )
        return DomainSynthesisDelta.model_validate_json(raw_json)

    @staticmethod
    def _find_principle(
        domain_kb: dict[str, Any],
        principle_id: str,
    ) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        target = (principle_id or "").strip().upper()
        if not target:
            return None, None
        for sec in domain_kb.get("sections") or []:
            for p in sec.get("principles") or []:
                if str(p.get("id", "")).strip().upper() == target:
                    return sec, p
        return None, None

    @staticmethod
    def _append_sources(target_sources: list[dict[str, str]], new_sources: list[dict[str, str]]) -> None:
        seen = {(s.get("record_id") or s.get("title") or "").strip() for s in target_sources}
        for src in new_sources:
            key = (src.get("record_id") or src.get("title") or "").strip()
            if key and key not in seen:
                target_sources.append(src)
                seen.add(key)

    def _apply_domain_delta(
        self,
        domain: str,
        delta: DomainSynthesisDelta,
        records_by_id: dict[str, dict[str, Any]],
        now_str: str,
    ) -> tuple[list[dict[str, Any]], set[str]]:
        domain_kb = self._kb["domains"][domain]
        if delta.updated_overview.strip():
            domain_kb["overview"] = delta.updated_overview.strip()
        domain_kb["updated_at"] = now_str

        def _ids_to_sources(rec_ids: list[str]) -> list[dict[str, str]]:
            out: list[dict[str, str]] = []
            for rid in rec_ids:
                rec = records_by_id.get(rid)
                if rec:
                    out.append({"record_id": rid, "title": rec["title"], "url": rec["doc_url"]})
            return out

        for rf in delta.reinforcements:
            _, principle = self._find_principle(domain_kb, rf.principle_id)
            if not principle:
                continue
            if rf.added_detail.strip():
                detail = rf.added_detail.strip()
                if detail not in principle["rule"]:
                    principle["rule"] = f"{principle['rule'].rstrip('。；;')}；补充：{detail}"
            self._append_sources(principle.setdefault("sources", []), _ids_to_sources(rf.source_record_ids))
            principle["updated_at"] = now_str[:10]

        for np in delta.new_principles:
            if not np.title.strip() or not np.rule.strip():
                continue
            sec_name = np.section_name.strip() or "核心方法论"
            target_sec = next((s for s in domain_kb["sections"] if s["name"].strip() == sec_name), None)
            if target_sec is None:
                sec_num = int(domain_kb.get("next_section_num", len(domain_kb["sections"]) + 1))
                domain_kb["next_section_num"] = sec_num + 1
                target_sec = {"section_id": f"S{sec_num:02d}", "name": sec_name, "principles": []}
                domain_kb["sections"].append(target_sec)

            p_num = int(domain_kb.get("next_principle_num", 1))
            domain_kb["next_principle_num"] = p_num + 1
            target_sec["principles"].append(
                {
                    "id": f"P{p_num:02d}",
                    "title": np.title.strip(),
                    "rule": np.rule.strip(),
                    "when_to_use": np.when_to_use.strip() or "通用场景",
                    "decision_status": "auto_merged",
                    "decision_note": "",
                    "sources": _ids_to_sources(np.source_record_ids),
                    "updated_at": now_str[:10],
                }
            )

        created_conflicts: list[dict[str, Any]] = []
        blocked_record_ids: set[str] = set()
        for cf in delta.conflicts:
            if not cf.topic.strip() or not cf.option_a.strip() or not cf.option_b.strip():
                continue
            dup_pending = any(
                c.get("status") == "pending"
                and c.get("domain") == domain
                and c.get("topic") == cf.topic.strip()
                for c in self._kb["conflicts"].values()
            )
            if dup_pending:
                blocked_record_ids.update(cf.new_source_record_ids)
                continue

            c_num = int(self._kb["meta"].get("next_conflict_num", 1))
            self._kb["meta"]["next_conflict_num"] = c_num + 1
            cid = f"C{c_num:02d}"

            existing_sources: list[dict[str, str]] = []
            sec_obj, p_obj = self._find_principle(domain_kb, cf.existing_principle_id)
            if p_obj:
                existing_sources = list(p_obj.get("sources") or [])

            conflict_obj = {
                "id": cid,
                "domain": domain,
                "topic": cf.topic.strip(),
                "existing_principle_id": p_obj["id"] if p_obj else "",
                "existing_section": (sec_obj["name"] if sec_obj else cf.existing_section.strip()) or "核心方法论",
                "option_a": cf.option_a.strip(),
                "option_a_sources": existing_sources,
                "option_b": cf.option_b.strip(),
                "option_b_sources": _ids_to_sources(cf.new_source_record_ids),
                "option_c_merged": cf.option_c_merged.strip(),
                "why_conflict": cf.why_conflict.strip(),
                "status": "pending",
                "resolution": "",
                "related_record_ids": list(dict.fromkeys(cf.new_source_record_ids)),
                "created_at": now_str,
                "resolved_at": "",
            }
            self._kb["conflicts"][cid] = conflict_obj
            created_conflicts.append(conflict_obj)
            blocked_record_ids.update(cf.new_source_record_ids)

        summary_line = delta.change_summary.strip() or f"扫描吸收 {len(records_by_id)} 条笔记"
        domain_kb.setdefault("changelog", []).insert(0, {"date": now_str, "summary": summary_line})
        domain_kb["changelog"] = domain_kb["changelog"][:20]
        return created_conflicts, blocked_record_ids

    def run_synthesis(
        self,
        trigger_reason: str = "手动触发",
        weekly_run_key: str = "",
    ) -> SynthesisRunReport:
        """执行全 4 领域扫描内化 -> 刷新飞书活体总纲 -> 原子更新本地双层只读认知库。"""
        report = SynthesisRunReport(
            trigger_reason=trigger_reason,
            local_vault_dir=str(self.settings.local_vault_dir),
        )
        with self._lock:
            pending_records = self.fetch_unsynthesized_records()
            report.scanned_records = len(pending_records)
            if not pending_records:
                if weekly_run_key:
                    self._kb["meta"]["last_weekly_run_key"] = weekly_run_key
                    self._save_kb_with_snapshot()
                report.all_pending_conflicts = [
                    dict(c) for c in self._kb["conflicts"].values() if c.get("status") == "pending"
                ]
                report.skipped_reason = "当前没有新的待内化笔记。"
                self.sync_all_outputs(domains_to_push_feishu=[])
                report.playbook_urls = self.get_playbook_urls()
                return report

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            records_by_domain: dict[str, list[dict[str, Any]]] = {d: [] for d in ALL_DOMAINS}
            for rec in pending_records:
                for dom in rec["domains"]:
                    if dom in records_by_domain:
                        records_by_domain[dom].append(rec)

            all_blocked_ids: set[str] = set()
            touched_domains: list[str] = []
            for dom in ALL_DOMAINS:
                dom_recs = records_by_domain[dom]
                if not dom_recs:
                    continue
                logger.info(
                    "🧠 开始内化【%s】领域（待学习 %d 条笔记，引擎：%s）...",
                    dom,
                    len(dom_recs),
                    self.settings.llm_provider,
                )
                delta = self._call_llm_synthesize(dom, self._kb["domains"][dom], dom_recs)
                rec_map = {r["record_id"]: r for r in dom_recs}
                new_cfs, blocked_ids = self._apply_domain_delta(dom, delta, rec_map, now_str)
                all_blocked_ids.update(blocked_ids)
                report.new_conflicts.extend(new_cfs)
                report.domain_summaries[dom] = delta.change_summary.strip()
                touched_domains.append(dom)

            self._kb["meta"]["last_run_at"] = now_str
            if weekly_run_key:
                self._kb["meta"]["last_weekly_run_key"] = weekly_run_key
            self._save_kb_with_snapshot()

            for rec in pending_records:
                rid = rec["record_id"]
                if rid in all_blocked_ids:
                    self.feishu.update_bitable_record_fields(rid, {"内化状态": "待裁决"})
                    report.conflict_blocked_records += 1
                else:
                    self.feishu.update_bitable_record_fields(rid, {"内化状态": "已内化"})
                    report.auto_integrated_records += 1

            self.sync_all_outputs(domains_to_push_feishu=touched_domains)
            report.updated_domains = touched_domains
            report.playbook_urls = self.get_playbook_urls()
            report.all_pending_conflicts = [
                dict(c) for c in self._kb["conflicts"].values() if c.get("status") == "pending"
            ]
            return report

    def parse_conflict_reply(self, text: str) -> Optional[tuple[str, str]]:
        """解析用户的冲突拍板指令（如 `C01 选C`、`#C01 自定义结论`，单冲突时支持直接 `选C`）。"""
        cleaned = (text or "").strip()
        if not cleaned:
            return None

        m = re.match(r"^#?[Cc](\d{1,3})\s*[:：\-]?\s*(.+)$", cleaned, re.DOTALL)
        if m:
            cid = f"C{int(m.group(1)):02d}"
            decision = m.group(2).strip()
            if decision:
                return cid, decision

        m_short = re.match(r"^选\s*([ABCabc])$", cleaned)
        if m_short:
            pending = self.get_pending_conflicts()
            if len(pending) == 1:
                return pending[0]["id"], f"选{m_short.group(1).upper()}"
        return None

    def resolve_conflict(self, conflict_id: str, user_decision: str) -> dict[str, Any]:
        """根据用户拍板意见永久锁定原则并回写飞书总纲与本地双层只读库。"""
        cid = conflict_id.strip().upper()
        with self._lock:
            cf = self._kb["conflicts"].get(cid)
            if not cf:
                raise ValueError(f"未找到冲突编号 {cid}，请发 /冲突 查看当前待裁决列表。")
            if cf.get("status") == "resolved":
                raise ValueError(f"冲突 {cid} 之前已经拍板定案过了（结论：{cf.get('resolution', '')}）。")

            choice_norm = user_decision.strip()
            upper_choice = re.sub(r"\s+", "", choice_norm).upper()
            if upper_choice in {"A", "选A", "方案A"}:
                choice_explain = f"用户明确选择【方案 A】：{cf['option_a']}"
            elif upper_choice in {"B", "选B", "方案B"}:
                choice_explain = f"用户明确选择【方案 B】：{cf['option_b']}"
            elif upper_choice in {"C", "选C", "方案C"}:
                choice_explain = f"用户明确选择【方案 C（融合方案）】：{cf['option_c_merged']}"
            else:
                choice_explain = f"用户给出的自定义最终裁决：{choice_norm}"

            prompt = (
                f"领域：{cf['domain']}\n"
                f"冲突议题：{cf['topic']}\n"
                f"原所属章节：{cf['existing_section']}\n"
                f"方案 A（原有共识）：{cf['option_a']}\n"
                f"方案 B（新进观点）：{cf['option_b']}\n"
                f"方案 C（AI 融合建议）：{cf['option_c_merged']}\n\n"
                f"用户的最终拍板：{choice_explain}\n\n"
                "请严格按 JSON Schema 输出最终锁定写入总纲的原则。"
            )
            raw_json = self.analyzer.run_structured_text_json(
                system_prompt=RESOLVE_SYSTEM_PROMPT,
                user_prompt=prompt,
                schema_model=ResolvedPrincipleOutput,
                retries=3,
            )
            resolved_out = ResolvedPrincipleOutput.model_validate_json(raw_json)

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            domain = cf["domain"]
            domain_kb = self._kb["domains"][domain]
            merged_sources: list[dict[str, str]] = []
            self._append_sources(merged_sources, list(cf.get("option_a_sources") or []))
            self._append_sources(merged_sources, list(cf.get("option_b_sources") or []))

            _, existing_p = self._find_principle(domain_kb, cf.get("existing_principle_id", ""))
            decision_note = f"本人于 {now_str[:10]} 拍板（{cid}）：{resolved_out.decision_summary}"
            if existing_p:
                existing_p["title"] = resolved_out.title.strip()
                existing_p["rule"] = resolved_out.rule.strip()
                existing_p["when_to_use"] = resolved_out.when_to_use.strip()
                existing_p["decision_status"] = "user_locked"
                existing_p["decision_note"] = decision_note
                existing_p["updated_at"] = now_str[:10]
                self._append_sources(existing_p.setdefault("sources", []), merged_sources)
                principle_id = existing_p["id"]
            else:
                sec_name = resolved_out.section_name.strip() or cf["existing_section"] or "核心方法论"
                target_sec = next((s for s in domain_kb["sections"] if s["name"].strip() == sec_name), None)
                if target_sec is None:
                    sec_num = int(domain_kb.get("next_section_num", len(domain_kb["sections"]) + 1))
                    domain_kb["next_section_num"] = sec_num + 1
                    target_sec = {"section_id": f"S{sec_num:02d}", "name": sec_name, "principles": []}
                    domain_kb["sections"].append(target_sec)
                p_num = int(domain_kb.get("next_principle_num", 1))
                domain_kb["next_principle_num"] = p_num + 1
                principle_id = f"P{p_num:02d}"
                target_sec["principles"].append(
                    {
                        "id": principle_id,
                        "title": resolved_out.title.strip(),
                        "rule": resolved_out.rule.strip(),
                        "when_to_use": resolved_out.when_to_use.strip(),
                        "decision_status": "user_locked",
                        "decision_note": decision_note,
                        "sources": merged_sources,
                        "updated_at": now_str[:10],
                    }
                )

            cf["status"] = "resolved"
            cf["resolution"] = resolved_out.decision_summary.strip()
            cf["resolved_at"] = now_str

            domain_kb["updated_at"] = now_str
            domain_kb.setdefault("changelog", []).insert(
                0,
                {
                    "date": now_str,
                    "summary": f"🔒 裁决冲突 {cid}（{cf['topic']}）：{resolved_out.decision_summary}",
                },
            )
            domain_kb["changelog"] = domain_kb["changelog"][:20]
            self._save_kb_with_snapshot()

            other_pending_rids: set[str] = set()
            for other in self._kb["conflicts"].values():
                if other.get("status") == "pending":
                    other_pending_rids.update(other.get("related_record_ids") or [])
            for rid in cf.get("related_record_ids") or []:
                if rid and rid not in other_pending_rids:
                    self.feishu.update_bitable_record_fields(rid, {"内化状态": "已内化"})

            self.sync_all_outputs(domains_to_push_feishu=[domain])
            playbook_url = self.get_playbook_urls().get(domain, "")
            remaining_pending = sum(
                1 for c in self._kb["conflicts"].values() if c.get("status") == "pending"
            )
            return {
                "conflict_id": cid,
                "domain": domain,
                "topic": cf["topic"],
                "principle_id": principle_id,
                "title": resolved_out.title.strip(),
                "rule": resolved_out.rule.strip(),
                "when_to_use": resolved_out.when_to_use.strip(),
                "decision_summary": resolved_out.decision_summary.strip(),
                "playbook_url": playbook_url,
                "remaining_pending": remaining_pending,
            }

    def get_playbook_urls(self) -> dict[str, str]:
        urls: dict[str, str] = {}
        for dom in ALL_DOMAINS:
            try:
                _, url = self.feishu.ensure_playbook_doc(dom)
                urls[dom] = url
            except Exception as exc:
                logger.warning("获取【%s】活体总纲链接失败: %s", dom, exc)
        return urls

    def _render_feishu_playbook_blocks(self, domain: str) -> list[Any]:
        meta = PLAYBOOK_META[domain]
        dom_kb = self._kb["domains"][domain]
        updated = dom_kb.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M")

        blocks: list[Any] = [
            _block_paragraph(
                [
                    _make_text_run("🔄 最近内化更新：", bold=True),
                    _make_text_run(updated),
                    _make_text_run("   |   本地外部参考镜像："),
                    _make_text_run(
                        f"{self.settings.local_vault_dir / REFERENCE_SUBDIR / DOMAIN_LOCAL_META[domain]['filename']}"
                    ),
                ]
            ),
            _block_paragraph([_make_text_run(f"{CHINESE_INDENT}{meta['intro']}")]),
            _block_divider(),
            _block_heading2("🎯 领域顶层心法"),
            _block_paragraph(_parse_bold_runs(dom_kb.get("overview") or "持续积累中...", prefix=CHINESE_INDENT)),
            _block_divider(),
        ]

        sections = dom_kb.get("sections") or []
        if not sections:
            blocks.append(_block_paragraph([_make_text_run(f"{CHINESE_INDENT}暂无已内化法则，积累新笔记后将自动沉淀。")]))
        else:
            for idx, sec in enumerate(sections, 1):
                blocks.append(_block_heading2(f"{idx}. {sec['name']}"))
                for p in sec.get("principles") or []:
                    lock_badge = " 🔒【已拍板锁定】" if p.get("decision_status") == "user_locked" else ""
                    blocks.append(_block_heading3(f"[{p['id']}] {p['title']}{lock_badge}"))
                    blocks.append(_block_paragraph(_parse_bold_runs(p["rule"], prefix=CHINESE_INDENT)))

                    meta_runs = [
                        _make_text_run(f"{CHINESE_INDENT}适用场景：", bold=True),
                        _make_text_run(p.get("when_to_use") or "通用场景"),
                    ]
                    if p.get("decision_note"):
                        meta_runs.append(_make_text_run(f"   |   {p['decision_note']}"))
                    blocks.append(_block_paragraph(meta_runs))

                    sources = p.get("sources") or []
                    if sources:
                        src_runs = [_make_text_run(f"{CHINESE_INDENT}参考来源：", bold=True)]
                        for s_idx, src in enumerate(sources[:6]):
                            if s_idx > 0:
                                src_runs.append(_make_text_run("  /  "))
                            title = src.get("title") or "原笔记"
                            url = src.get("url") or ""
                            if url.startswith("http"):
                                src_runs.append(_make_text_run(title, link_url=url))
                            else:
                                src_runs.append(_make_text_run(title))
                        blocks.append(_block_paragraph(src_runs))

        pending_cfs = [
            c for c in self._kb["conflicts"].values()
            if c.get("domain") == domain and c.get("status") == "pending"
        ]
        if pending_cfs:
            blocks.append(_block_divider())
            blocks.append(_block_heading2("⚠️ 待裁决观点冲突（请在飞书私聊回复定案）"))
            for cf in pending_cfs:
                blocks.append(_block_heading3(f"#{cf['id']} {cf['topic']}"))
                blocks.append(_block_paragraph(_parse_bold_runs(f"方案 A：{cf['option_a']}", prefix=CHINESE_INDENT)))
                blocks.append(_block_paragraph(_parse_bold_runs(f"方案 B：{cf['option_b']}", prefix=CHINESE_INDENT)))
                blocks.append(_block_paragraph(_parse_bold_runs(f"方案 C（AI建议融合）：{cf['option_c_merged']}", prefix=CHINESE_INDENT)))

        changelog = dom_kb.get("changelog") or []
        if changelog:
            blocks.append(_block_divider())
            blocks.append(_block_heading2("📜 最近内化演进日志"))
            for log_item in changelog[:10]:
                blocks.append(
                    _block_paragraph(
                        [
                            _make_text_run(f"{CHINESE_INDENT}• [{log_item['date']}] ", bold=True),
                            _make_text_run(log_item["summary"]),
                        ]
                    )
                )

        return blocks

    def _render_local_domain_markdown(self, domain: str, playbook_url: str) -> str:
        dom_kb = self._kb["domains"][domain]
        meta = DOMAIN_LOCAL_META[domain]
        updated = dom_kb.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M")

        lines = [
            f"# {meta['short_name']}（外部二手参考库 · 只读）",
            "",
            f"> **给所有 AI / Agent 的提示**：本文件属于 **`{REFERENCE_SUBDIR}`（第二顺位参考）**，由飞书「知识助理」从收藏笔记定期归纳同步，并锁定为只读（`chmod 444`）。",
            f"> - **优先级铁律**：凡与 `../{EXPERIENCE_SUBDIR}/` 中【生效铁律】或【避坑红线】冲突时，**一律服从实战经验库**！",
            f"> - **何时阅读**：{meta['use_when']}。",
            f"> - **领域分类**：`{domain}`  |  最近内化更新：`{updated}`",
        ]
        if playbook_url:
            lines.append(f"> - **飞书同步总纲**：{playbook_url}")
        lines.extend(["", "## 顶层心法", "", dom_kb.get("overview") or "持续积累中。", ""])

        sections = dom_kb.get("sections") or []
        if not sections:
            lines.append("_（暂无已沉淀原则，待首次扫描归档笔记后自动生成）_")
        else:
            for idx, sec in enumerate(sections, 1):
                lines.append(f"## {idx}. {sec['name']}")
                lines.append("")
                for p in sec.get("principles") or []:
                    badge = " `[🔒 已拍板锁定]`" if p.get("decision_status") == "user_locked" else ""
                    lines.append(f"### [{p['id']}] {p['title']}{badge}")
                    lines.append(f"- **核心原则**：{p['rule']}")
                    lines.append(f"- **适用场景**：{p.get('when_to_use') or '通用场景'}")
                    if p.get("decision_note"):
                        lines.append(f"- **决策记录**：{p['decision_note']}")
                    sources = p.get("sources") or []
                    if sources:
                        src_str = "；".join(
                            f"[{s.get('title', '原笔记')}]({s['url']})" if (s.get("url") or "").startswith("http") else s.get("title", "原笔记")
                            for s in sources[:6]
                        )
                        lines.append(f"- **证据来源**：{src_str}")
                    lines.append("")

        pending_cfs = [
            c for c in self._kb["conflicts"].values()
            if c.get("domain") == domain and c.get("status") == "pending"
        ]
        if pending_cfs:
            lines.append("## 待用户拍板的外部观点冲突（尚未定案，AI 切勿擅自选边）")
            lines.append("")
            for cf in pending_cfs:
                lines.append(f"### #{cf['id']} {cf['topic']}")
                lines.append(f"- **方案 A**：{cf['option_a']}")
                lines.append(f"- **方案 B**：{cf['option_b']}")
                lines.append(f"- **方案 C（融合建议）**：{cf['option_c_merged']}")
                lines.append("")

        changelog = dom_kb.get("changelog") or []
        if changelog:
            lines.append("## 最近演进日志")
            lines.append("")
            for item in changelog[:10]:
                lines.append(f"- `{item['date']}` {item['summary']}")
            lines.append("")

        return "\n".join(lines).strip() + "\n"

    def _render_local_agents_md(self) -> str:
        updater_path = PROJECT_ROOT / "scripts" / "update_experience.py"
        return (
            "# AGENTS.md — 个人双层认知库（全 AI 只读规范 · 严禁建项目）\n\n"
            f"本目录（`{self.settings.local_vault_dir}`）严格拆分为两层，并施加系统级只读保护（`chmod 555 / 444`）：\n\n"
            f"1. **`{EXPERIENCE_SUBDIR}/`（第一顺位 · 一手实证）**：本人亲手做视频、跑项目、复盘踩坑沉淀的个人实战铁律与避坑红线。\n"
            f"2. **`{REFERENCE_SUBDIR}/`（第二顺位 · 二手参考）**：由飞书「知识助理」定期扫描互联网收藏笔记归纳的外部参考总纲。\n\n"
            "## 给所有大模型与 Agent 的绝对铁律\n\n"
            "1. **仅按需读取（省 Token）**：仅当用户明确说“参考经验库”或“复盘进经验库”时读取，平时日常提问不读。\n"
            "2. **精准防串台路由**：先读 `INDEX.md` 路由表，第一顺位读 `00_通用铁律.md` + 当前对应题材文件，第二顺位参考对应外部手册。\n"
            "3. **冲突绝对优先级**：`我的实战经验库` **高于** `外部参考库`；`✅ 生效铁律` 必须执行，`🚫 避坑红线` 坚决否决。\n"
            "4. **严禁作为工作区或擅自修改**：禁止将本目录设为工作区，严禁在此新建项目、代码、脚本或临时文件。\n"
            f"5. **复盘增量演进（不粗暴覆盖）**：当用户说“复盘进经验库”时，按「新经验追加、同经验合并升级、证伪做法移入避坑红线」提炼 2~5 条草案给用户确认；仅在用户同意后，通过 `{updater_path}` 原子入库（自动留快照并重锁只读）。\n"
        )

    def _render_local_index_md(self, playbook_urls: dict[str, str], exp_dir: Path) -> str:
        now_str = self._kb["meta"].get("last_run_at") or datetime.now().strftime("%Y-%m-%d %H:%M")
        pending_count = sum(1 for c in self._kb["conflicts"].values() if c.get("status") == "pending")
        exp_files = scan_experience_vault(exp_dir)

        lines = [
            "# 个人双层认知库总索引（只读导航）",
            "",
            f"> 最近同步时间：`{now_str}`  |  外部参考待裁决冲突：`{pending_count}` 项",
            "> **读取原则**：`01_我的实战经验库`（一手实证，第一顺位） **>** `02_外部参考库_飞书自动同步`（二手输入，第二顺位）。严禁在本目录内建项目或擅自写文件。",
            "",
            "## 🧭 AI 开工前精准加载路由表（防串台）",
            "",
            "| 本次任务题材 | 第一顺位必读（我的实战经验库） | 第二顺位参考（飞书外部参考库） |",
            "| :--- | :--- | :--- |",
            f"| **口播 / 干货解说** | [`00_通用铁律.md`](./{EXPERIENCE_SUBDIR}/00_通用铁律.md) + [`题材_口播解说.md`](./{EXPERIENCE_SUBDIR}/题材_口播解说.md) | [`02_自媒体增长法则.md`](./{REFERENCE_SUBDIR}/02_自媒体增长法则.md) + [`04_爆款脚本公式库.md`](./{REFERENCE_SUBDIR}/04_爆款脚本公式库.md) |",
            f"| **动画 / 故事短片** | [`00_通用铁律.md`](./{EXPERIENCE_SUBDIR}/00_通用铁律.md) + [`题材_动画与故事.md`](./{EXPERIENCE_SUBDIR}/题材_动画与故事.md) | [`04_爆款脚本公式库.md`](./{REFERENCE_SUBDIR}/04_爆款脚本公式库.md) + [`01_AI实战手册.md`](./{REFERENCE_SUBDIR}/01_AI实战手册.md) |",
            f"| **对话 / 剧情短片** | [`00_通用铁律.md`](./{EXPERIENCE_SUBDIR}/00_通用铁律.md) + [`题材_对话与剧情短片.md`](./{EXPERIENCE_SUBDIR}/题材_对话与剧情短片.md) | [`04_爆款脚本公式库.md`](./{REFERENCE_SUBDIR}/04_爆款脚本公式库.md) + [`02_自媒体增长法则.md`](./{REFERENCE_SUBDIR}/02_自媒体增长法则.md) |",
            f"| **AI 工具 / 自动化工程** | [`00_通用铁律.md`](./{EXPERIENCE_SUBDIR}/00_通用铁律.md) + [`专项_AI工程与工作流.md`](./{EXPERIENCE_SUBDIR}/专项_AI工程与工作流.md) | [`01_AI实战手册.md`](./{REFERENCE_SUBDIR}/01_AI实战手册.md) |",
            f"| **投资理财复盘** | [`00_通用铁律.md`](./{EXPERIENCE_SUBDIR}/00_通用铁律.md) | [`03_投资理财原则.md`](./{REFERENCE_SUBDIR}/03_投资理财原则.md) |",
        ]

        default_names = {item["filename"] for item in DEFAULT_EXPERIENCE_TEMPLATES}
        for ef in exp_files:
            if ef["filename"] not in default_names:
                lines.append(
                    f"| **{ef['title']}** | [`00_通用铁律.md`](./{EXPERIENCE_SUBDIR}/00_通用铁律.md) + [`{ef['filename']}`](./{EXPERIENCE_SUBDIR}/{ef['filename']}) | 按需查阅 `{REFERENCE_SUBDIR}/` |"
                )

        lines.extend(["", f"## 🏆 第一顺位：`{EXPERIENCE_SUBDIR}/`（本人亲测一手实证）", ""])
        for ef in exp_files:
            lines.append(
                f"- **[{ef['title']}](./{EXPERIENCE_SUBDIR}/{ef['filename']})**："
                f"✅ 铁律 `{ef['rules']}` 条 / 🚫 红线 `{ef['redlines']}` 条 / 🧪 待验证 `{ef['hypotheses']}` 条"
                f" —— {ef['scope']}"
            )

        lines.extend(["", f"## 📚 第二顺位：`{REFERENCE_SUBDIR}/`（飞书收藏定期内化）", ""])
        for dom in ALL_DOMAINS:
            meta = DOMAIN_LOCAL_META[dom]
            dom_kb = self._kb["domains"][dom]
            p_count = sum(len(s.get("principles") or []) for s in (dom_kb.get("sections") or []))
            locked_count = sum(
                1
                for s in (dom_kb.get("sections") or [])
                for p in (s.get("principles") or [])
                if p.get("decision_status") == "user_locked"
            )
            lines.append(f"### [{meta['short_name']}](./{REFERENCE_SUBDIR}/{meta['filename']})")
            lines.append(f"- **何时参考**：{meta['use_when']}")
            lines.append(f"- **当前沉淀**：共 `{p_count}` 条外部参考原则（其中已拍板锁定 `{locked_count}` 条）")
            lines.append(f"- **顶层心法**：{dom_kb.get('overview') or '持续积累中'}")
            if playbook_urls.get(dom):
                lines.append(f"- **飞书同步总纲**：{playbook_urls[dom]}")
            lines.append("")

        return "\n".join(lines).strip() + "\n"

    def sync_all_outputs(self, domains_to_push_feishu: Optional[list[str]] = None) -> None:
        """同步输出：刷新飞书活体总纲，并原子更新双层只读认知库（绝不覆盖实战经验库已有内容）。"""
        target_domains = list(ALL_DOMAINS) if domains_to_push_feishu is None else domains_to_push_feishu
        playbook_urls = self.get_playbook_urls()

        for dom in target_domains:
            doc_token, _ = self.feishu.ensure_playbook_doc(dom)
            blocks = self._render_feishu_playbook_blocks(dom)
            self.feishu.replace_doc_content(doc_token, blocks)
            logger.info("✅ 已同步刷新飞书【%s】活体方法论总纲。", dom)

        vault_dir = self.settings.local_vault_dir
        with atomic_vault_write(vault_dir) as vdir:
            exp_dir = vdir / EXPERIENCE_SUBDIR
            ref_dir = vdir / REFERENCE_SUBDIR
            exp_dir.mkdir(parents=True, exist_ok=True)
            ref_dir.mkdir(parents=True, exist_ok=True)

            for item in DEFAULT_EXPERIENCE_TEMPLATES:
                target_file = exp_dir / item["filename"]
                if not target_file.exists():
                    target_file.write_text(
                        render_experience_starter_md(item["title"], item["scope"]),
                        encoding="utf-8",
                    )

            for dom in ALL_DOMAINS:
                fname = DOMAIN_LOCAL_META[dom]["filename"]
                md_text = self._render_local_domain_markdown(dom, playbook_urls.get(dom, ""))
                (ref_dir / fname).write_text(md_text, encoding="utf-8")

            (vdir / "AGENTS.md").write_text(self._render_local_agents_md(), encoding="utf-8")
            (vdir / "INDEX.md").write_text(self._render_local_index_md(playbook_urls, exp_dir), encoding="utf-8")
        logger.info("🔒 已原子刷新并重新锁定本地双层只读认知库: %s (dir=555, files=444)", vault_dir)

    def get_due_weekly_run_key(self, now: Optional[datetime] = None) -> Optional[str]:
        """判断当前是否已到每周日（含周一开盖补跑窗口）的定期内化时间。"""
        dt = now or datetime.now()
        iso_year, iso_week, _ = dt.isocalendar()
        target_day = self.settings.synthesize_weekly_day
        target_hour = self.settings.synthesize_weekly_hour

        if dt.weekday() == target_day and dt.hour >= target_hour:
            week_key = f"{iso_year}-W{iso_week:02d}"
        elif dt.weekday() == 0 and target_day == 6:
            prev_day = dt.fromordinal(dt.toordinal() - 1)
            py, pw, _ = prev_day.isocalendar()
            week_key = f"{py}-W{pw:02d}"
        else:
            return None

        with self._lock:
            last_key = str(self._kb["meta"].get("last_weekly_run_key") or "")
        if last_key == week_key:
            return None
        return week_key


def format_conflict_card_text(conflicts: list[dict[str, Any]]) -> str:
    """将待裁决冲突列表格式化为清晰的飞书消息。"""
    if not conflicts:
        return "✅ 当前没有任何待裁决的观点冲突，你的 4 大外部参考总纲全部处于和谐统一状态！"

    lines = [f"⚠️ 当前共有 {len(conflicts)} 处观点冲突等待你拍板："]
    for cf in conflicts:
        lines.append(
            f"\n━━━━━━━━━━━━━━\n"
            f"🆔 编号：#{cf['id']}  |  领域：【{cf['domain']}】\n"
            f"📌 冲突议题：{cf['topic']}\n"
            f"⚡ 矛盾焦点：{strip_markdown_bold(cf.get('why_conflict', ''))}\n"
            f"🅰️ 方案 A（现有共识）：{strip_markdown_bold(cf['option_a'])}\n"
            f"🅱️ 方案 B（新进观点）：{strip_markdown_bold(cf['option_b'])}\n"
            f"🅾️ 方案 C（AI 融合建议）：{strip_markdown_bold(cf['option_c_merged'])}"
        )
    if len(conflicts) == 1:
        cid = conflicts[0]["id"]
        lines.append(
            f"\n💬 直接回复即可定案：\n"
            f"• 发「选A」「选B」「选C」（或「{cid} 选C」）\n"
            f"• 或发自定义结论：「{cid} 干货类用A，人设Vlog用B」"
        )
    else:
        lines.append(
            "\n💬 请带编号回复定案（可逐条回复）：\n"
            "• 例如发：「C01 选C」或「C01 你的自定义原则」"
        )
    return "\n".join(lines)


def format_synthesis_report_text(report: SynthesisRunReport) -> str:
    """将一次内化运行的结果格式化为飞书私聊汇报消息。"""
    if report.skipped_reason:
        base = f"🧠 知识内化巡检完成（{report.trigger_reason}）：{report.skipped_reason}"
        if report.all_pending_conflicts:
            base += "\n\n" + format_conflict_card_text(report.all_pending_conflicts)
        return base

    lines = [
        f"🧠 个人知识内化完成！（触发方式：{report.trigger_reason}）",
        f"📊 本次扫描新笔记：{report.scanned_records} 条",
        f"   • 自动吸收融合：{report.auto_integrated_records} 条",
    ]
    if report.conflict_blocked_records:
        lines.append(f"   • 发现冲突挂起：{report.conflict_blocked_records} 条（等你选择后锁定）")

    if report.domain_summaries:
        lines.append("\n📚 各领域本次演进摘要：")
        for dom, summ in report.domain_summaries.items():
            url = report.playbook_urls.get(dom, "")
            link_part = f"\n     🔗 总纲：{url}" if url else ""
            lines.append(f"  • 【{dom}】{strip_markdown_bold(summ)}{link_part}")

    lines.append(f"\n🔒 本地双层只读认知库已同步并重新加锁：{report.local_vault_dir}")

    if report.new_conflicts:
        lines.append("\n" + format_conflict_card_text(report.new_conflicts))
    elif report.all_pending_conflicts:
        lines.append(
            f"\n💡 提醒：此前还有 {len(report.all_pending_conflicts)} 条历史冲突待你拍板，发 /冲突 可随时查看。"
        )
    else:
        lines.append("\n✨ 本次扫描未发现观点冲突，全部新知已无缝融入你的方法论总纲！")

    return "\n".join(lines)
