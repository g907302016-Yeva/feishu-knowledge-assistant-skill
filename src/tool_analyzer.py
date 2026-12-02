"""工具灵感核心引擎（支持 Gemini 多模态+联网搜索 与 DeepSeek+ASR 双引擎）：
1. 提取完整视频字幕、识别现成工具或网友创意案例、精确定位最佳演示效果时间戳；
2. 现成工具：Gemini 开启 Google Search 联网核实（DeepSeek 走结构化推演），双方统一经过 HTTP + GitHub API 代码级真实核验（杜绝假链接）；
3. 网友创意案例 / 无教程 Demo：深度解说演示效果与核心功能原理，并输出【可补充延伸功能】+【可迁移的其他方向】思路扩展；
4. 用 ffmpeg 两遍调色板截取高质量流畅 GIF 动图（自动控体积 ≤ 8MB），同步上传飞书《工具灵感表》与聊天窗口。
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field

from .config import Settings
from .douyin_parser import DouyinMedia
from .llm_analyzer import UnifiedAnalyzer

logger = logging.getLogger(__name__)

# 《工具灵感表》固定选项枚举（与飞书多维表格严格对齐）
INSPIRATION_TYPE_TOOL = "🧰 现成工具"
INSPIRATION_TYPE_CASE = "💡 网友案例灵感"

INSPIRATION_TYPES: list[str] = [
    INSPIRATION_TYPE_TOOL,
    INSPIRATION_TYPE_CASE,
]

TOOL_CATEGORIES: list[str] = [
    "AI视频/图像",
    "AI配音/音频",
    "文案/脚本",
    "Agent/自动化",
    "剪辑/设计",
    "效率/知识管理",
    "财经/数据",
    "交互/产品创意",
    "其他",
]

PRICING_OPTIONS: list[str] = [
    "开源免费",
    "免费额度+付费",
    "纯付费",
    "本地部署",
    "网友自制/未公开",
    "待确认",
]

VERIFY_STATUS_VERIFIED = "✅ 已核实"
VERIFY_STATUS_PARTIAL = "⚠️ 部分核实"
VERIFY_STATUS_CASE = "💡 案例灵感(无公开链接)"
VERIFY_STATUS_MANUAL = "❓ 待人工核对"

VERIFY_OPTIONS: list[str] = [
    VERIFY_STATUS_VERIFIED,
    VERIFY_STATUS_PARTIAL,
    VERIFY_STATUS_CASE,
    VERIFY_STATUS_MANUAL,
]

TRIAL_OPTIONS: list[str] = [
    "待试用",
    "已上手好用",
    "已收录做灵感",
    "已弃用",
]

RATING_HANG = "🔥 夯（好用）"
RATING_LA = "🗑️ 拉（垃圾）"
RATING_OPTIONS: list[str] = [
    RATING_HANG,
    RATING_LA,
]


# ------------------------------------------------------------------------------
# Stage 1：视频多模态 / ASR 提取（工具/案例 + 字幕 + 最佳演示时间戳 + 效果解说 + 思路扩展）
# ------------------------------------------------------------------------------


class RawMentionedItem(BaseModel):
    """从视频画面与口播中识别出的单个工具或网友创意案例。"""

    raw_name: str = Field(
        description="工具/开源项目名称，或为网友自制案例提炼的 15 字以内精准名称（例如：AI自动画分镜交互原型）。"
    )
    likely_type: Literal["tool", "creator_case"] = Field(
        description="判断这是公开可查的现成工具/开源项目（tool），还是网友自己做的展示案例/Demo/无教程创意效果（creator_case）。"
    )
    clues_from_video: str = Field(
        description="视频中关于该工具/案例的关键特征线索（做什么的、界面形态、技术栈线索、作者演示场景等）。"
    )
    video_usage_notes: str = Field(
        default="",
        description="视频中演示的具体安装命令、参数、核心步骤；如无教程则简述视频里展示的操作流程。",
    )
    mentioned_urls: list[str] = Field(
        default_factory=list,
        description="视频画面或口播中直接出现的网址、域名或 GitHub 仓库路径（如无则填 []）。",
    )
    demo_start_sec: float = Field(
        default=0.0,
        description="视频中最能直观体现该工具/案例【核心演示效果】的高光画面起始秒数（例如 6.0；图文或无明确演示填 0）。",
    )
    demo_end_sec: float = Field(
        default=6.0,
        description="核心演示效果高光画面结束秒数（建议截取 4~7 秒最精华的动态操作/效果变化段，例如 12.0）。",
    )
    visual_effect_explanation: str = Field(
        description=(
            "【功能与演示效果解说】仔细看视频画面（或口播描述）写清楚：1) 呈现了什么核心演示效果/交互过程；"
            "2) 拆解出背后的核心功能模块；3) 即使没有教程，也反推出大概的实现原理或可复现技术路线（3~6 行清晰分点）。"
        )
    )
    idea_expansion: str = Field(
        description=(
            "【思路扩展】必须包含两部分（分点换行）：\n"
            "1. 可补充延伸的功能：在这个工具/案例基础上，还能叠加哪些更实用或更惊艳的进阶功能（2~4 条）；\n"
            "2. 可用在哪些其他方向：这套机制、交互或视觉效果可以跨界迁移到哪些其他方向/产品/内容赛道（3~5 条具体可落地方向）。"
        )
    )


class VideoToolExtraction(BaseModel):
    """第一阶段输出：完整视频字幕 + 识别出的全部工具/案例清单。"""

    video_title: str = Field(description="20 字以内的简洁视频主题标题。")
    transcript: str = Field(
        description="高保真还原完整视频口播字幕/逐字稿（保留所有工具名、网址、命令、关键数字，合理分段）。"
    )
    items: list[RawMentionedItem] = Field(
        description="视频核心介绍的全部工具或网友创意案例列表（合集推了几个就拆成几条；单个案例/工具只返回 1 条）。"
    )


# ------------------------------------------------------------------------------
# Stage 2 & 3：联网核实与综合强化模型
# ------------------------------------------------------------------------------


class WebVerifiedDraft(BaseModel):
    """第二阶段联网搜索/核查返回的结构化结果。"""

    official_name: str = Field(description="经核实后的官方准确名称（若是网友未公开案例则保留精炼中文命名）。")
    is_public_tool: bool = Field(
        description="经核实，这是否是一个公开可查的现成工具/开源项目（true），还是检索不到官方链接的网友自制案例/Demo（false）。"
    )
    categories: list[str] = Field(
        description="1~3 个分类标签，必须从以下选项中选取：AI视频/图像、AI配音/音频、文案/脚本、Agent/自动化、剪辑/设计、效率/知识管理、财经/数据、交互/产品创意、其他"
    )
    official_url: str = Field(
        default="",
        description="经核实的官方网站 URL（完整 https://...；查不到或不确定必须留空 ''，严禁编造！）。",
    )
    github_url: str = Field(
        default="",
        description="经核实的官方 GitHub 仓库 URL（格式 https://github.com/owner/repo；查不到或未开源必须留空 ''，严禁编造！）。",
    )
    pricing_deploy: str = Field(
        default="待确认",
        description="必须从以下单选中选 1 项：开源免费、免费额度+付费、纯付费、本地部署、网友自制/未公开、待确认",
    )
    how_it_helps_me: str = Field(
        description="结合自媒体内容创作、AI 自动化办公、效率工具开发与个人知识复盘场景，用大白话说明它能帮我做什么（2~4 句）。"
    )
    usage_guide: str = Field(
        description="如果是现成工具：写出清晰上手步骤与命令；如果是网友无教程案例：写出基于演示反推的低成本复刻/替代实现步骤（分条换行）。"
    )
    refined_effect_explanation: str = Field(
        description="整合视频与检索信息后的【功能与演示效果解说】（清晰描述动图里呈现的效果、核心功能模块与底层实现思路，分点换行）。"
    )
    refined_idea_expansion: str = Field(
        description=(
            "极具启发性的【思路扩展】（必须分成两段）：\n"
            "【可补充延伸的功能】列出 2~4 个能直接增强该工具/案例的新功能点；\n"
            "【可迁移的其他方向】列出 3~5 个可以应用到其他赛道、内容形态或效率产品中的跨界方向。"
        )
    )
    search_confidence: Literal["high", "medium", "low"] = Field(
        default="medium",
        description="对本次核实准确性的自评：high=明确确认官方来源；medium=部分确认；low=查不到公开官方来源。",
    )


@dataclass
class VerifiedInspirationItem:
    """经过提取 + 联网核实 + HTTP/GitHub 实测 + GIF 截取后的最终入库条目。"""

    official_name: str
    inspiration_type: str  # 🧰 现成工具 | 💡 网友案例灵感
    categories: list[str]
    verification_status: str
    official_url: str
    github_url: str
    github_stats: str
    pricing_deploy: str
    how_it_helps_me: str
    usage_guide: str
    effect_explanation: str
    idea_expansion: str
    demo_gif_path: Optional[Path] = None
    demo_time_range: str = ""


@dataclass
class ToolVideoResult:
    """一条工具/灵感视频完整处理后的产物（含 1 份完整字幕 + N 条核实与灵感拆解条目）。"""

    video_title: str
    author: str
    source_url: str
    transcript: str
    tools: list[VerifiedInspirationItem] = field(default_factory=list)
    _gif_tmp_dir: Optional[Path] = None

    def cleanup_gifs(self) -> None:
        if self._gif_tmp_dir and self._gif_tmp_dir.exists():
            shutil.rmtree(self._gif_tmp_dir, ignore_errors=True)


EXTRACT_SYSTEM_PROMPT = """你是一位精通全球 AI 工具、开源项目与创意交互设计的资深产品架构师。
用户发来一条视频，它可能是：
- **类型 A（现成工具/开源项目）**：博主推荐某个公开软件、AI 工具、插件或 GitHub 开源项目；
- **类型 B（网友创意案例灵感）**：网友自己做出来的炫酷 Demo、交互作品、自动化小工具或视觉效果展示，在网上可能搜不到名字也没有现成教程！

请你仔细提取口播并结合画面演示，一次性完成：
1. 【完整字幕】：高保真还原完整视频口播字幕（合理分段、标点清晰），精准保留英文名、命令与网址线索。
2. 【精准识别每个工具/案例】：合集推了几个就拆成几条；单个作品/工具只返回 1 条。
3. 【精准定位演示高光时间段（极重要！】】：找出最能体现该工具/案例“核心动态演示效果”的 **4~7 秒黄金片段**，准确填写 `demo_start_sec` 和 `demo_end_sec`（避开纯黑屏、开头寒暄或结尾求关注画面）。
4. 【功能与演示效果解说】：把演示的动态效果、核心功能模块讲透；如果没有教程，反推出大概的实现原理或技术栈。
5. 【思路扩展】：务实且富有启发性地给出「可补充延伸的功能」和「可以用在哪些其他方向/赛道」。
全程使用地道简体中文，严格按 JSON Schema 输出。"""


VERIFY_SYSTEM_PROMPT = """你是一位严谨的开源软件核查专家兼产品创新顾问。请核实以下视频中提到的工具或网友创意案例（如具备联网搜索工具，务必先联网检索）：
1. **核实是否为公开工具**：
   - 如果能确认其**真实官方网站**或 **官方 GitHub 仓库**（`https://github.com/owner/repo`），准确填入并设 `is_public_tool: true`；
   - 如果这是网友自制的展示案例、未开源 Demo，或者不确定官方入口，**绝对禁止编造假链接**！请将 `official_url` 和 `github_url` 留空 `""`，设 `is_public_tool: false`、`pricing_deploy: "网友自制/未公开"`。
2. **能帮我做什么（how_it_helps_me）**：结合自媒体内容创作、AI 与 Agent 自动化工作流、效率小工具开发、知识复盘等实用场景，直白写出具体价值。
3. **使用说明（usage_guide）**：现成工具写官方安装与上手步骤；无教程的网友案例写**低成本复刻/技术实现路径**。
4. **功能与演示效果解说（refined_effect_explanation）**：把核心效果、交互细节与功能机制讲清楚（配在 GIF 动图旁边让人一眼看懂）。
5. **思路扩展（refined_idea_expansion）**：必须包含两部分：
   - `【可补充延伸的功能】`（2~4 条进阶功能升级点）
   - `【可迁移的其他方向】`（3~5 条可跨界应用到其他赛道、内容形态或效率产品的方向）

请严格只输出唯一一个合法 JSON 对象，字段必须完整：
{
  "official_name": "名称",
  "is_public_tool": true,
  "categories": ["从 AI视频/图像、AI配音/音频、文案/脚本、Agent/自动化、剪辑/设计、效率/知识管理、财经/数据、交互/产品创意、其他 中选1~3项"],
  "official_url": "https://... 或空字符串",
  "github_url": "https://github.com/owner/repo 或空字符串",
  "pricing_deploy": "开源免费 | 免费额度+付费 | 纯付费 | 本地部署 | 网友自制/未公开 | 待确认",
  "how_it_helps_me": "直白说明能帮我做什么（2~4句）",
  "usage_guide": "上手使用步骤或复刻实现步骤（分条换行）",
  "refined_effect_explanation": "图文并茂配GIF的功能与演示效果解说（分条换行）",
  "refined_idea_expansion": "【可补充延伸的功能】\n1. ...\n\n【可迁移的其他方向】\n1. ...",
  "search_confidence": "high | medium | low"
}"""


def _format_stars(count: int) -> str:
    if count >= 1000:
        return f"⭐ {count / 1000:.1f}k"
    return f"⭐ {count}"


def _clean_url(url: str) -> str:
    raw = (url or "").strip().strip("<>()[]\"'.,;，。；")
    if not raw:
        return ""
    if raw.startswith("www."):
        raw = "https://" + raw
    if not raw.startswith(("http://", "https://")):
        return ""
    lower = raw.lower()
    if any(bad in lower for bad in ("example.com", "google.com/search", "baidu.com/s?", "vertexaisearch.cloud.google.com")):
        return ""
    return raw


def _probe_video_duration(video_path: Path) -> float:
    """用 ffprobe 读取视频总时长（秒）。"""
    ffprobe_bin = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
    if not Path(ffprobe_bin).exists():
        return 0.0
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            text=True,
            timeout=15,
        ).strip()
        return max(0.0, float(out))
    except Exception:
        return 0.0


def extract_demo_gif(
    video_path: Optional[Path],
    out_dir: Path,
    file_stem: str,
    start_sec: float,
    end_sec: float,
    max_gif_mb: float = 8.0,
) -> tuple[Optional[Path], str]:
    """用 ffmpeg 两遍调色板从高清原视频截取核心演示片段并生成流畅 GIF（自动控体积 ≤ 8MB）。"""
    if not video_path or not video_path.exists():
        return None, ""
    ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    if not Path(ffmpeg_bin).exists():
        logger.warning("未找到 ffmpeg，跳过演示 GIF 截取。")
        return None, ""

    total_dur = _probe_video_duration(video_path)
    if total_dur <= 0.5:
        return None, ""

    s = max(0.0, float(start_sec or 0.0))
    e = float(end_sec or 0.0)
    if e <= s + 1.0:
        s = min(max(0.0, total_dur * 0.18), max(0.0, total_dur - 5.0))
        e = min(total_dur, s + 5.5)
    if s >= total_dur - 1.0:
        s = max(0.0, total_dur - 5.0)
        e = total_dur
    dur = min(max(2.5, e - s), 7.5)
    if s + dur > total_dur:
        dur = max(1.5, total_dur - s)
    end_actual = s + dur

    safe_stem = re.sub(r'[\\/:*?"<>|\r\n\t\s]+', "_", file_stem)[:30] or "demo"
    out_gif = out_dir / f"{safe_stem}_demo.gif"
    palette = out_dir / f"{safe_stem}_palette.png"

    presets = [
        (480, 8),
        (380, 7),
        (320, 6),
    ]
    for width, fps in presets:
        try:
            vf_base = f"fps={fps},scale={width}:-1:flags=lanczos"
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-ss",
                    f"{s:.2f}",
                    "-t",
                    f"{dur:.2f}",
                    "-i",
                    str(video_path),
                    "-vf",
                    f"{vf_base},palettegen=stats_mode=diff",
                    str(palette),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=60,
            )
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-ss",
                    f"{s:.2f}",
                    "-t",
                    f"{dur:.2f}",
                    "-i",
                    str(video_path),
                    "-i",
                    str(palette),
                    "-lavfi",
                    f"{vf_base} [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=3",
                    str(out_gif),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=90,
            )
            if out_gif.exists():
                size_mb = out_gif.stat().st_size / (1024 * 1024)
                logger.info("🎞️ 已生成演示 GIF (%dx, %dfps): %.2f MB (%s)", width, fps, size_mb, out_gif.name)
                if size_mb <= max_gif_mb:
                    return out_gif, f"{int(s):02d}s ~ {int(end_actual):02d}s"
        except Exception as exc:
            logger.warning("生成 GIF 档位 (%dp@%dfps) 失败: %s", width, fps, exc)
        finally:
            if palette.exists():
                try:
                    palette.unlink()
                except OSError:
                    pass

    if out_gif.exists() and out_gif.stat().st_size > 0:
        return out_gif, f"{int(s):02d}s ~ {int(end_actual):02d}s"
    return None, ""


def _verify_github_repo(github_url: str) -> tuple[bool, str, str, str]:
    """代码级实测核验 GitHub 仓库是否存在，返回 (verified, canonical_url, stats_str, homepage_url)。"""
    cleaned = _clean_url(github_url)
    if not cleaned:
        return False, "", "", ""

    m = re.search(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", cleaned)
    if not m:
        return False, "", "", ""
    owner = m.group(1)
    repo = re.sub(r"\.git$", "", m.group(2))
    canonical = f"https://github.com/{owner}/{repo}"
    api_url = f"https://api.github.com/repos/{owner}/{repo}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Feishu-Tool-Inspiration/1.2",
    }

    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(api_url, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                stars = int(data.get("stargazers_count") or 0)
                lic_obj = data.get("license") or {}
                lic_name = lic_obj.get("spdx_id") or lic_obj.get("name") or ""
                if lic_name in {"NOASSERTION", "Other"}:
                    lic_name = ""
                stats = _format_stars(stars) + (f" · {lic_name}" if lic_name else "")
                homepage = _clean_url(str(data.get("homepage") or ""))
                real_url = str(data.get("html_url") or canonical)
                return True, real_url, stats, homepage
            if resp.status_code == 404:
                logger.info("GitHub API 核验返回 404，已丢弃疑似幻觉链接: %s", canonical)
                return False, "", "", ""
            web_resp = client.head(canonical, headers={"User-Agent": "Mozilla/5.0"})
            if web_resp.status_code < 400:
                return True, canonical, "已核实开源仓库", ""
    except Exception as exc:
        logger.warning("核验 GitHub 仓库失败 (%s): %s", canonical, exc)
    return False, "", "", ""


def _verify_website_url(site_url: str) -> tuple[bool, str]:
    """代码级实测核验官方网站是否真实可解析且非 404。"""
    cleaned = _clean_url(site_url)
    if not cleaned:
        return False, ""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.head(cleaned, headers=headers)
            if resp.status_code in {405, 403, 400}:
                resp = client.get(cleaned, headers=headers)
            if resp.status_code < 400 or resp.status_code in {403, 429}:
                final_url = str(resp.url) if resp.status_code < 400 else cleaned
                return True, final_url
            logger.info("官网核验返回 %d，丢弃失效链接: %s", resp.status_code, cleaned)
            return False, ""
    except Exception as exc:
        logger.warning("核验官方网站失败 (%s): %s", cleaned, exc)
        return False, ""


class ToolAnalyzer:
    """双引擎工具灵感分析器：提取字幕/案例 -> 联网/知识核实 -> HTTP/GitHub 实测 -> 截取演示 GIF + 思路扩展。"""

    def __init__(self, settings: Settings, analyzer: Optional[UnifiedAnalyzer] = None) -> None:
        self.settings = settings
        self.analyzer = analyzer or UnifiedAnalyzer(settings)

    def _extract_from_media(self, media: DouyinMedia) -> VideoToolExtraction:
        """阶段 1：双引擎提取完整视频字幕、工具/案例线索、高光演示时间戳、效果解说与思路扩展。"""
        dur_hint = ""
        src_vid = media.raw_video_path or media.video_path
        if media.media_type == "video" and src_vid and src_vid.exists():
            sec = _probe_video_duration(src_vid)
            if sec > 0:
                dur_hint = f"- 视频总时长：约 {sec:.1f} 秒（请确保 demo_start_sec / demo_end_sec 落在此范围内）\n"

        meta_prompt = (
            f"以下是用户发给「工具灵感」的一条视频/图文信息：\n"
            f"- 作者：{media.author or '未知'}\n"
            f"- 原视频标题/简介：{media.raw_desc or '无'}\n"
            f"{dur_hint}\n"
            "请完整提取视频口播字幕，识别视频介绍的工具或网友创意案例，精准标出最佳动态演示的起止秒数（4~7秒），并给出详细的效果功能解说与思路扩展。"
        )
        raw_json, asr_transcript = self.analyzer.run_media_json(
            media=media,
            system_prompt=EXTRACT_SYSTEM_PROMPT,
            meta_prompt=meta_prompt,
            schema_model=VideoToolExtraction,
            audio_only=False,
        )
        extracted = VideoToolExtraction.model_validate_json(raw_json)
        if asr_transcript and not extracted.transcript.strip():
            extracted.transcript = asr_transcript
        return extracted

    def _verify_single_item(
        self,
        raw_item: RawMentionedItem,
        video_title: str,
        transcript_excerpt: str,
        source_video_path: Optional[Path],
        gif_dir: Path,
        idx: int,
    ) -> VerifiedInspirationItem:
        """阶段 2 + 3 + 4：联网核实（Gemini 开启 Google Search；DeepSeek 走结构化核查）-> HTTP/GitHub 实测 -> 截取演示 GIF。"""
        search_prompt = (
            f"视频标题：{video_title}\n"
            f"视频识别条目名：{raw_item.raw_name}\n"
            f"初步判断类型：{'现成公开工具' if raw_item.likely_type == 'tool' else '网友自制创意案例/无教程Demo'}\n"
            f"视频线索：{raw_item.clues_from_video}\n"
            f"视频画面演示效果解说：{raw_item.visual_effect_explanation}\n"
            f"视频中演示步骤：{raw_item.video_usage_notes or '无教程/仅效果演示'}\n"
            f"视频中露出的链接线索：{', '.join(raw_item.mentioned_urls) if raw_item.mentioned_urls else '无'}\n"
            f"第一阶段思路扩展参考：\n{raw_item.idea_expansion}\n"
            f"视频字幕片段：\n{transcript_excerpt[:1200]}\n\n"
            "请先核实这是否是公开工具（查真实官网与 GitHub，绝不编造）；"
            "无论是否查得到公开链接，都请输出精炼的功能效果解说、上手/复刻说明、能帮我做什么，以及高价值的【可补充延伸的功能】+【可迁移的其他方向】思路扩展，严格返回 JSON 对象。"
        )

        draft: Optional[WebVerifiedDraft] = None
        last_exc: Exception | None = None
        try:
            raw_json = self.analyzer.run_text_with_search_json(
                system_prompt=VERIFY_SYSTEM_PROMPT,
                user_prompt=search_prompt,
                schema_model=WebVerifiedDraft,
                retries=3,
            )
            draft = WebVerifiedDraft.model_validate_json(raw_json)
        except Exception as exc:
            last_exc = exc

        # 无论联网成功与否，只要有源视频，就截取高光演示效果 GIF
        gif_path, gif_range = extract_demo_gif(
            video_path=source_video_path,
            out_dir=gif_dir,
            file_stem=f"{idx}_{raw_item.raw_name}",
            start_sec=raw_item.demo_start_sec,
            end_sec=raw_item.demo_end_sec,
        )

        if draft is None:
            logger.warning("联网核实失败，降级使用第一阶段拆解结果: %s (%s)", raw_item.raw_name, last_exc)
            is_case = raw_item.likely_type == "creator_case"
            return VerifiedInspirationItem(
                official_name=raw_item.raw_name,
                inspiration_type=INSPIRATION_TYPE_CASE if is_case else INSPIRATION_TYPE_TOOL,
                categories=["交互/产品创意"] if is_case else ["其他"],
                verification_status=VERIFY_STATUS_CASE if is_case else VERIFY_STATUS_MANUAL,
                official_url="",
                github_url="",
                github_stats="",
                pricing_deploy="网友自制/未公开" if is_case else "待确认",
                how_it_helps_me=raw_item.clues_from_video,
                usage_guide=raw_item.video_usage_notes or "暂无公开教程，请参考功能效果解说中的原理反推。",
                effect_explanation=raw_item.visual_effect_explanation,
                idea_expansion=raw_item.idea_expansion,
                demo_gif_path=gif_path,
                demo_time_range=gif_range,
            )

        valid_cats = [c for c in draft.categories if c in TOOL_CATEGORIES] or ["其他"]
        valid_pricing = draft.pricing_deploy if draft.pricing_deploy in PRICING_OPTIONS else "待确认"

        # 代码级 HTTP / GitHub API 实测核验（无论 Gemini 还是 DeepSeek 均杜绝假链接）
        gh_ok, gh_url, gh_stats, gh_homepage = _verify_github_repo(draft.github_url)
        if not gh_ok:
            for u in raw_item.mentioned_urls:
                if "github.com" in u.lower():
                    gh_ok, gh_url, gh_stats, gh_homepage = _verify_github_repo(u)
                    if gh_ok:
                        break

        site_candidate = draft.official_url or gh_homepage
        if site_candidate and gh_url and site_candidate.rstrip("/") == gh_url.rstrip("/"):
            site_candidate = gh_homepage if (gh_homepage and gh_homepage.rstrip("/") != gh_url.rstrip("/")) else ""

        site_ok, site_url = _verify_website_url(site_candidate)
        if not site_ok and gh_homepage and gh_homepage != site_candidate:
            site_ok, site_url = _verify_website_url(gh_homepage)

        if gh_ok or site_ok:
            insp_type = INSPIRATION_TYPE_TOOL
            verify_status = VERIFY_STATUS_VERIFIED
            if gh_ok and valid_pricing in {"待确认", "网友自制/未公开"}:
                valid_pricing = "开源免费"
        elif (not draft.is_public_tool) or (raw_item.likely_type == "creator_case"):
            insp_type = INSPIRATION_TYPE_CASE
            verify_status = VERIFY_STATUS_CASE
            if valid_pricing == "待确认":
                valid_pricing = "网友自制/未公开"
        elif draft.search_confidence == "high":
            insp_type = INSPIRATION_TYPE_TOOL
            verify_status = VERIFY_STATUS_PARTIAL
        else:
            insp_type = INSPIRATION_TYPE_CASE
            verify_status = VERIFY_STATUS_MANUAL

        return VerifiedInspirationItem(
            official_name=draft.official_name.strip() or raw_item.raw_name.strip(),
            inspiration_type=insp_type,
            categories=valid_cats[:3],
            verification_status=verify_status,
            official_url=site_url,
            github_url=gh_url,
            github_stats=gh_stats,
            pricing_deploy=valid_pricing,
            how_it_helps_me=draft.how_it_helps_me.strip(),
            usage_guide=draft.usage_guide.strip(),
            effect_explanation=draft.refined_effect_explanation.strip() or raw_item.visual_effect_explanation.strip(),
            idea_expansion=draft.refined_idea_expansion.strip() or raw_item.idea_expansion.strip(),
            demo_gif_path=gif_path,
            demo_time_range=gif_range,
        )

    def analyze_tool_video(self, media: DouyinMedia, source_url: str) -> ToolVideoResult:
        """端到端处理工具/创意案例视频：提字幕 + 抽条目 -> 核实 -> 截取演示 GIF -> 输出完整拆解。"""
        extracted = self._extract_from_media(media)
        raw_items = extracted.items or [
            RawMentionedItem(
                raw_name=extracted.video_title or "未命名灵感案例",
                likely_type="creator_case",
                clues_from_video=media.raw_desc or extracted.transcript[:300],
                video_usage_notes="",
                mentioned_urls=[],
                demo_start_sec=0.0,
                demo_end_sec=6.0,
                visual_effect_explanation=media.raw_desc or extracted.transcript[:300],
                idea_expansion="请结合原视频画面进一步补充延伸方向。",
            )
        ]

        gif_tmp_dir = Path(tempfile.mkdtemp(prefix="tool_gif_"))
        source_video = (
            media.raw_video_path
            if (media.raw_video_path and media.raw_video_path.exists())
            else media.video_path
        )

        verified_items: list[VerifiedInspirationItem] = []
        seen_names: set[str] = set()
        for idx, ri in enumerate(raw_items[:6], 1):
            logger.info("🔍 正在核实并拆解灵感条目 (%d/%d): %s ...", idx, min(len(raw_items), 6), ri.raw_name)
            item = self._verify_single_item(
                raw_item=ri,
                video_title=extracted.video_title,
                transcript_excerpt=extracted.transcript,
                source_video_path=source_video if media.media_type == "video" else None,
                gif_dir=gif_tmp_dir,
                idx=idx,
            )
            norm_key = item.official_name.strip().lower()
            if norm_key and norm_key not in seen_names:
                verified_items.append(item)
                seen_names.add(norm_key)

        return ToolVideoResult(
            video_title=extracted.video_title.strip() or (media.raw_desc or "工具灵感视频")[:20],
            author=media.author or "未知作者",
            source_url=source_url,
            transcript=extracted.transcript.strip(),
            tools=verified_items,
            _gif_tmp_dir=gif_tmp_dir,
        )
