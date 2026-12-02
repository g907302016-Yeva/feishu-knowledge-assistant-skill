"""双引擎内容分析器：支持 Gemini 多模态直出 与 DeepSeek(+ASR 语音转文字) 无缝切换。"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field

from .config import Settings
from .douyin_parser import DouyinMedia

logger = logging.getLogger(__name__)

# 四大固定知识方向常量，与飞书多维表格及四本专题总册一一对应
CAT_AI = "AI知识点"
CAT_MEDIA = "自媒体提升帮助"
CAT_FINANCE = "投资理财"
CAT_VIRAL = "爆款内容脚本拆解"

CategoryLiteral = Literal["AI知识点", "自媒体提升帮助", "投资理财", "爆款内容脚本拆解"]


class DouyinAnalysis(BaseModel):
    """知识助理结构化输出模型：覆盖完整总结与四大定向拆解维度。"""

    title: str = Field(description="去掉标题党情绪词，提炼成 18 字以内、清晰可检索的知识笔记标题。")
    summary: str = Field(description="30~70 字一句话总结这条视频/图文最核心的价值。")
    categories: list[CategoryLiteral] = Field(
        description=(
            "命中的方向列表（可多选，至少 1 项）。"
            "如果内容既不属于 AI知识点、自媒体提升帮助，也不属于 投资理财，则必须归类为 爆款内容脚本拆解。"
        )
    )
    ai_knowledge: str = Field(
        default="",
        description=(
            "【AI知识点】如果内容涉及 AI 工具、模型特性、Prompt 写法、自动化工作流、Agent 技巧或技术概念，"
            "按条提炼具体知识点与可复用用法（每条换行）；如果不涉及 AI，必须返回空字符串 ''。"
        ),
    )
    media_growth: str = Field(
        default="",
        description=(
            "【自媒体提升帮助】如果内容对自媒体创作/运营有帮助（选题策略、账号定位、流量逻辑、剪辑节奏、配音画面、变现转化等），"
            "具体拆解对自媒体人有哪些提升与落地动作（每条换行）；如果不涉及，必须返回空字符串 ''。"
        ),
    )
    finance_knowledge: str = Field(
        default="",
        description=(
            "【投资理财】如果内容涉及投资理财、宏观财经、股票/基金/ETF/债券/黄金/加密货币、资产配置、房产、保险、税务、"
            "商业周期、企业财报分析或财商避坑指南，按条提炼核心逻辑、数据结论与实操要点（每条换行）；"
            "如果不涉及投资理财或财经知识，必须返回空字符串 ''。"
        ),
    )
    viral_script: str = Field(
        default="",
        description=(
            "【爆款内容脚本拆解】重点拆解：1) 黄金前3秒开头钩子文案与视觉；2) 情绪起承转合与留存设计；"
            "3) 文案/叙事结构公式；4) 可直接套用的仿写模板。"
            "规则：当 ai_knowledge、media_growth 和 finance_knowledge 都为空时，本字段必须深度填写！"
            "如果前三项有内容但视频本身开头/脚本结构极其炸裂，也欢迎补充拆解；否则可返回空字符串 ''。"
        ),
    )
    action_items: list[str] = Field(
        default_factory=list,
        description="看完这条内容后，具体可以立刻落地的 1~3 个行动项。",
    )
    full_notes: str = Field(description="去掉口水话和废话后的完整结构化干货笔记（用分点与换行清晰呈现）。")
    transcript: str = Field(description="尽量完整、准确地还原视频口播逐字稿，或图文每一页的核心文字内容。")


class LapianScript(BaseModel):
    """拉片助理结构化输出模型：高保真逐字稿 + 导演级拉片节奏拆解。"""

    title: str = Field(description="18 字以内的简洁拉片标题（用于文件命名）。")
    hook_3s: str = Field(description="黄金前 3 秒拆解：逐字写出开头钩子原话，并拆解画面/情绪/悬念留存技巧。")
    structure_beats: str = Field(
        description="按时间线/逻辑段落逐段拉片，重点拆解每一段的转场、情绪递进、留存钩子和结尾引导。"
    )
    script_formula: str = Field(description="可直接套用的爆款结构骨架公式（抽象出通用模板，方便仿写）。")
    clean_transcript: str = Field(
        description="逐字精准还原完整口播文稿（合理分段、标点清晰、保留原汁原味的口语节奏与金句）。"
    )


KNOWLEDGE_SYSTEM_PROMPT = """你是一位顶级的个人知识管理专家、AI 工程师、财经投资分析师兼千万粉自媒体脚本总监。
用户收藏了这条视频/图文内容，请你一次性完成：
1. 还原准确逐字稿与核心干货笔记；
2. 按照用户专属的【四大方向】进行精准交叉拆解，绝不敷衍、绝不说空话：
   - 方向一【AI知识点】：提取具体工具名、参数、Prompt 逻辑、工作流思路、技术原理，做到“不看原视频也能照着复现”；
   - 方向二【自媒体提升帮助】：站在自媒体创作者视角，提炼对选题、涨粉、完播率、表现力、变现的实际帮助；
   - 方向三【投资理财】：精准识别投资理财与财经知识（宏观经济、股市/基金/ETF/黄金/资产配置、房产、保险、税务、商业周期、财务与风控避坑），提炼底层逻辑、关键数据与可执行的理财原则；
   - 方向四【爆款内容脚本拆解】：如果这条视频**不属于前三类**，**必须**归类到【爆款内容脚本拆解】并深度拆解其前3秒钩子、情绪钩子、结构骨架和可套用公式；如果它属于前三类但本身开头钩子或表达结构极具爆款潜质，也一并拆解。
3. 严禁强行凑数：不涉及的维度必须留空 `""`，且 `categories` 必须与非空维度严格一致。
4. 【重点自动加粗规范】：在 `summary`、`ai_knowledge`、`media_growth`、`finance_knowledge`、`viral_script`、`action_items`、`full_notes` 中，**主动识别每一段/每一条中最核心的关键词、关键结论、工具名、关键数字或金句，并用 Markdown 双星号 `**重点内容**` 包裹**（每条标出 1~3 处重点即可，不要整段全加粗）。
5. 【段落清晰】：`full_notes` 和 `transcript` 请按自然逻辑合理分段（段与段之间换行），便于文档首字缩进排版。
6. 全程使用地道、精炼的简体中文输出，严格返回合法 JSON。"""

LAPIAN_SYSTEM_PROMPT = """你是一位千万粉爆款短视频编导与专业拉片总监。
用户发来一条想要专门「拉片学习」的视频，请完成两件核心任务：
1. 【高保真逐字稿】：一字不漏、准确还原完整口播文稿（合理分段、标点清晰），保留所有口语停顿、反转词、关键数字和金句；
2. 【导演级拉片拆解】：重点拆解黄金前 3 秒钩子、分段节奏、情绪留存设计，以及抽象出 1 套可直接套用的爆款脚本公式。
全程使用地道、干练的简体中文，严格返回合法 JSON。"""


def _extract_json_block(raw_text: str) -> str:
    """清理模型偶尔包裹的 ```json ... ``` 代码块，提取纯 JSON 文本。"""
    text = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        return fence.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _transcribe_audio(audio_path: Optional[Path], settings: Settings) -> str:
    """为 DeepSeek 等纯文本模型提供语音转文字（ASR）能力。

    支持：
    - siliconflow: 硅基流动 OpenAI 兼容接口（默认 FunAudioLLM/SenseVoiceSmall，免费/低价、国内直连）
    - openai_whisper: 任意 OpenAI /audio/transcriptions 兼容接口
    - local_whisper: 调用本机已安装的 whisper CLI（零费用离线）
    - none: 不转写，退化使用视频标题与简介
    """
    if not audio_path or not audio_path.exists():
        return ""
    provider = settings.asr_provider
    if provider == "none":
        return ""

    if provider in {"siliconflow", "openai_whisper"}:
        if not settings.asr_api_key or settings.asr_api_key.startswith("your_"):
            logger.warning("ASR_PROVIDER=%s 但未配置 ASR_API_KEY，将仅使用视频标题与简介分析。", provider)
            return ""
        endpoint = f"{settings.asr_base_url}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {settings.asr_api_key}"}
        logger.info("正在调用 ASR(%s / %s) 提取口播逐字稿...", provider, settings.asr_model)
        with audio_path.open("rb") as fp:
            files = {"file": (audio_path.name, fp, "audio/mpeg")}
            data = {"model": settings.asr_model}
            with httpx.Client(timeout=180.0) as client:
                resp = client.post(endpoint, headers=headers, files=files, data=data)
                resp.raise_for_status()
                body = resp.json()
                text = (body.get("text") or "").strip()
                logger.info("ASR 转写完成，长度 %d 字。", len(text))
                return text

    if provider == "local_whisper":
        whisper_bin = shutil.which("whisper")
        if not whisper_bin:
            logger.warning("未找到本机 whisper 命令（可 pip install openai-whisper），退化为简介分析。")
            return ""
        out_dir = Path(tempfile.mkdtemp(prefix="whisper_out_"))
        try:
            subprocess.run(
                [
                    whisper_bin,
                    str(audio_path),
                    "--language",
                    "Chinese",
                    "--model",
                    settings.asr_model if settings.asr_model in {"tiny", "base", "small", "medium", "large"} else "small",
                    "--output_format",
                    "txt",
                    "--output_dir",
                    str(out_dir),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=300,
            )
            txt_file = out_dir / f"{audio_path.stem}.txt"
            return txt_file.read_text(encoding="utf-8").strip() if txt_file.exists() else ""
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    return ""


def _call_openai_compatible_json(
    settings: Settings,
    system_prompt: str,
    user_prompt: str,
    schema_model: type[BaseModel],
) -> str:
    """调用 DeepSeek 或任意 OpenAI 兼容 Chat Completions 接口强制输出结构化 JSON。"""
    base = settings.deepseek_base_url.rstrip("/")
    url = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
    # DeepSeek 官方同时支持 /chat/completions 与 /v1/chat/completions
    if "api.deepseek.com" in base and not base.endswith("/v1"):
        url = f"{base}/chat/completions"

    schema_json = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    full_system = (
        f"{system_prompt}\n\n"
        f"请严格按照以下 JSON Schema 输出唯一一个合法的 JSON 对象，不要输出任何额外解释：\n{schema_json}"
    )

    payload = {
        "model": settings.deepseek_model,
        "messages": [
            {"role": "system", "content": full_system},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {settings.deepseek_api_key}",
        "Content-Type": "application/json",
    }

    with httpx.Client(timeout=180.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return _extract_json_block(content)


class UnifiedAnalyzer:
    """统一双引擎分析器：根据 LLM_PROVIDER 自动路由至 Gemini 多模态 或 DeepSeek(+ASR)。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.provider = settings.llm_provider
        self._gemini_client = None
        if self.provider == "gemini":
            from google import genai

            # 内置 90 秒单次请求硬超时，避免笔记本休眠断网后底层 socket 永久挂死
            self._gemini_client = genai.Client(
                api_key=settings.gemini_api_key,
                http_options={"timeout": 90_000},
            )

    def _gemini_upload_and_wait(self, file_path: str, retries: int = 3) -> object:
        assert self._gemini_client is not None
        last_exc: Exception | None = None
        uploaded = None
        for attempt in range(1, retries + 1):
            try:
                uploaded = self._gemini_client.files.upload(file=file_path)
                break
            except Exception as exc:
                last_exc = exc
                logger.warning("上传文件至 Gemini 第 %d/%d 次失败: %s", attempt, retries, exc)
                if attempt < retries:
                    time.sleep(2 * attempt)
        if uploaded is None:
            raise RuntimeError(f"上传媒体至 Gemini 失败: {last_exc}") from last_exc

        deadline = time.time() + 180
        while not uploaded.state or uploaded.state.name != "ACTIVE":
            if uploaded.state and uploaded.state.name == "FAILED":
                raise RuntimeError(f"Gemini 文件处理失败: {uploaded.name}")
            if time.time() > deadline:
                raise TimeoutError(f"等待 Gemini 处理媒体超时: {uploaded.name}")
            time.sleep(3)
            uploaded = self._gemini_client.files.get(name=uploaded.name)
        return uploaded

    def _gemini_run_multimodal(
        self,
        media: DouyinMedia,
        system_prompt: str,
        meta_prompt: str,
        schema_model: type[BaseModel],
    ) -> str:
        assert self._gemini_client is not None
        uploaded_files: list[object] = []
        try:
            input_parts: list[dict] = [{"type": "text", "text": meta_prompt}]
            if media.media_type == "video":
                if media.video_path and media.video_path.exists():
                    try:
                        up = self._gemini_upload_and_wait(str(media.video_path), retries=2)
                        uploaded_files.append(up)
                        input_parts.append(
                            {"type": "video", "uri": up.uri, "mime_type": up.mime_type or "video/mp4"}
                        )
                    except Exception as exc:
                        if media.audio_path and media.audio_path.exists():
                            logger.warning("视频上传失败，自动降级为纯音频上传: %s", exc)
                            up = self._gemini_upload_and_wait(str(media.audio_path), retries=3)
                            uploaded_files.append(up)
                            input_parts.append(
                                {"type": "audio", "uri": up.uri, "mime_type": up.mime_type or "audio/mpeg"}
                            )
                        else:
                            raise
                elif media.audio_path and media.audio_path.exists():
                    up = self._gemini_upload_and_wait(str(media.audio_path), retries=3)
                    uploaded_files.append(up)
                    input_parts.append(
                        {"type": "audio", "uri": up.uri, "mime_type": up.mime_type or "audio/mpeg"}
                    )
            elif media.media_type == "images":
                for img_path in media.image_paths:
                    up = self._gemini_upload_and_wait(str(img_path), retries=2)
                    uploaded_files.append(up)
                    input_parts.append(
                        {"type": "image", "uri": up.uri, "mime_type": up.mime_type or "image/jpeg"}
                    )

            interaction = self._gemini_client.interactions.create(
                model=self.settings.gemini_model,
                system_instruction=system_prompt,
                input=input_parts,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema_model.model_json_schema(),
                },
            )
            if not interaction.output_text:
                raise RuntimeError("Gemini 返回内容为空。")
            return interaction.output_text
        finally:
            for f in uploaded_files:
                try:
                    self._gemini_client.files.delete(name=f.name)
                except Exception:
                    pass

    def _normalize_knowledge(self, result: DouyinAnalysis) -> DouyinAnalysis:
        """代码层二次兜底校验：确保四大方向标签与字段内容严格一致。"""
        cats: list[CategoryLiteral] = []
        if result.ai_knowledge.strip():
            cats.append(CAT_AI)
        if result.media_growth.strip():
            cats.append(CAT_MEDIA)
        if result.finance_knowledge.strip():
            cats.append(CAT_FINANCE)
        if result.viral_script.strip():
            cats.append(CAT_VIRAL)

        if not cats:
            cats = [CAT_VIRAL]
            if not result.viral_script.strip():
                result.viral_script = f"核心结构与亮点：\n{result.summary}\n{result.full_notes}"
        result.categories = cats
        return result

    def analyze_knowledge(self, media: DouyinMedia) -> DouyinAnalysis:
        """执行知识助理四维拆解（Gemini 多模态直出 或 DeepSeek+ASR）。"""
        meta_prompt = (
            f"以下是用户收藏的一条作品基础信息：\n"
            f"- 作者：{media.author or '未知'}\n"
            f"- 原文标题/简介：{media.raw_desc or '无'}\n"
            f"- 互动数据：点赞 {media.digg_count} / 收藏 {media.collect_count} / "
            f"评论 {media.comment_count} / 分享 {media.share_count}\n\n"
        )

        if self.provider == "gemini":
            raw_json = self._gemini_run_multimodal(
                media=media,
                system_prompt=KNOWLEDGE_SYSTEM_PROMPT,
                meta_prompt=meta_prompt + "请结合视频画面与人声（或图文图片）全面分析，严格按 JSON Schema 输出。",
                schema_model=DouyinAnalysis,
            )
            parsed = DouyinAnalysis.model_validate_json(raw_json)
            return self._normalize_knowledge(parsed)

        # DeepSeek / OpenAI 兼容路径：先 ASR 转写口播，再由 DeepSeek 结构化四维拆解
        transcript = _transcribe_audio(media.audio_path, self.settings)
        user_prompt = (
            f"{meta_prompt}"
            f"【语音转文字完整口播稿】：\n"
            f"{transcript or '（未配置 ASR 或音频无口播，请依据标题/简介尽可能拆解）'}\n\n"
            "请严格按照 JSON Schema 输出四大方向拆解结果。"
        )
        raw_json = _call_openai_compatible_json(
            settings=self.settings,
            system_prompt=KNOWLEDGE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema_model=DouyinAnalysis,
        )
        parsed = DouyinAnalysis.model_validate_json(raw_json)
        if transcript and not parsed.transcript.strip():
            parsed.transcript = transcript
        return self._normalize_knowledge(parsed)

    def analyze_lapian(self, media: DouyinMedia) -> LapianScript:
        """执行拉片助理高保真逐字稿与节奏拆解（Gemini 多模态直出 或 DeepSeek+ASR）。"""
        meta_prompt = (
            f"作品作者：{media.author or '未知'}\n"
            f"原作品简介：{media.raw_desc or '无'}\n"
            f"热度数据：👍 {media.digg_count} / ⭐ {media.collect_count} / 💬 {media.comment_count}\n\n"
        )

        if self.provider == "gemini":
            raw_json = self._gemini_run_multimodal(
                media=media,
                system_prompt=LAPIAN_SYSTEM_PROMPT,
                meta_prompt=meta_prompt + "请仔细听完并看完这条视频，输出高保真完整逐字稿与专业拉片拆解。",
                schema_model=LapianScript,
            )
            return LapianScript.model_validate_json(raw_json)

        transcript = _transcribe_audio(media.audio_path, self.settings)
        user_prompt = (
            f"{meta_prompt}"
            f"【语音转文字原始口播稿】：\n"
            f"{transcript or '（未提取到音频口播，请基于简介输出）'}\n\n"
            "请对口播稿进行标点润色分段（不删减原话），并完成黄金前3秒、分段节奏拉片和爆款公式拆解。"
        )
        raw_json = _call_openai_compatible_json(
            settings=self.settings,
            system_prompt=LAPIAN_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema_model=LapianScript,
        )
        parsed = LapianScript.model_validate_json(raw_json)
        if transcript and not parsed.clean_transcript.strip():
            parsed.clean_transcript = transcript
        return parsed

    def run_structured_text_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_model: type[BaseModel],
        retries: int = 3,
    ) -> str:
        """统一双引擎纯文本结构化 JSON 推理（供知识定期内化与冲突仲裁使用，支持 Gemini 与 DeepSeek）。"""
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                if self.provider == "gemini":
                    assert self._gemini_client is not None
                    interaction = self._gemini_client.interactions.create(
                        model=self.settings.gemini_model,
                        system_instruction=system_prompt,
                        input=user_prompt,
                        response_format={
                            "type": "text",
                            "mime_type": "application/json",
                            "schema": schema_model.model_json_schema(),
                        },
                    )
                    if interaction.output_text:
                        return interaction.output_text
                    raise RuntimeError("Gemini 返回内容为空。")

                return _call_openai_compatible_json(
                    settings=self.settings,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    schema_model=schema_model,
                )
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "结构化推理调用 (%s) 第 %d/%d 次失败: %s",
                    self.provider,
                    attempt,
                    retries,
                    exc,
                )
                if attempt < retries:
                    time.sleep(2 * attempt)
        raise RuntimeError(f"模型 ({self.provider}) 连续 {retries} 次调用失败: {last_exc}") from last_exc

    def run_media_json(
        self,
        media: DouyinMedia,
        system_prompt: str,
        meta_prompt: str,
        schema_model: type[BaseModel],
        audio_only: bool = False,
        retries: int = 3,
    ) -> tuple[str, str]:
        """通用双引擎多模态/音频结构化推理（供工具灵感、文案拉片等模块复用）。

        返回 `(json_text, asr_transcript)`：
        - Gemini 模式：直接上传视频/音频/图文进行原生多模态理解，asr_transcript 为空；
        - DeepSeek / OpenAI 兼容模式：先调用 ASR 将音频转文字，再连同元数据交由模型结构化输出。
        """
        last_exc: Exception | None = None
        if self.provider == "gemini":
            assert self._gemini_client is not None
            # 当 audio_only=True 时构造轻量视图，避免误上传视频
            target_media = media
            if audio_only and media.media_type == "video":
                target_media = DouyinMedia(
                    source_url=media.source_url,
                    item_id=media.item_id,
                    media_type="video",
                    raw_desc=media.raw_desc,
                    author=media.author,
                    audio_path=media.audio_path,
                )
            for attempt in range(1, retries + 1):
                try:
                    raw_json = self._gemini_run_multimodal(
                        media=target_media,
                        system_prompt=system_prompt,
                        meta_prompt=meta_prompt,
                        schema_model=schema_model,
                    )
                    return _extract_json_block(raw_json), ""
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Gemini 多模态结构化推理第 %d/%d 次失败: %s", attempt, retries, exc)
                    if attempt < retries:
                        time.sleep(2 * attempt)
            raise RuntimeError(f"Gemini 多模态推理失败: {last_exc}") from last_exc

        # DeepSeek / OpenAI 兼容路径：先 ASR 转文字再推理
        transcript = _transcribe_audio(media.audio_path, self.settings)
        user_prompt = (
            f"{meta_prompt}\n\n"
            f"【语音转文字口播稿】：\n"
            f"{transcript or '（未提取到音频口播或未配置 ASR，请基于作品标题/简介尽量拆解）'}\n\n"
            "请严格按照 JSON Schema 输出合法 JSON。"
        )
        raw_json = self.run_structured_text_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_model=schema_model,
            retries=retries,
        )
        return _extract_json_block(raw_json), transcript

    def run_text_with_search_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_model: type[BaseModel],
        retries: int = 3,
    ) -> str:
        """双引擎联网/核查结构化推理：
        - Gemini 模式：开启官方 Google Search 实时联网搜索（tools=[{"type": "google_search"}]）；
        - DeepSeek / OpenAI 兼容模式：平滑回退至结构化 JSON 推理（配合代码级 HTTP + GitHub API 实测校验）。
        """
        if self.provider == "gemini":
            assert self._gemini_client is not None
            last_exc: Exception | None = None
            for attempt in range(1, retries + 1):
                try:
                    interaction = self._gemini_client.interactions.create(
                        model=self.settings.gemini_model,
                        system_instruction=system_prompt,
                        input=user_prompt,
                        tools=[{"type": "google_search"}],
                    )
                    raw_text = interaction.output_text or ""
                    if raw_text:
                        return _extract_json_block(raw_text)
                    raise RuntimeError("Gemini 联网搜索推理返回为空。")
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Gemini 联网搜索推理第 %d/%d 次失败: %s", attempt, retries, exc)
                    if attempt < retries:
                        time.sleep(2 * attempt)
            raise RuntimeError(f"Gemini 联网搜索连续 {retries} 次失败: {last_exc}") from last_exc

        return self.run_structured_text_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_model=schema_model,
            retries=retries,
        )
