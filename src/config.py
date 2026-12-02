"""项目全局配置与飞书链接解析工具（支持 Gemini 与 DeepSeek/OpenAI 兼容双引擎）。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

# 项目根目录（自动相对定位，不写死本机路径）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
LOGS_DIR = PROJECT_ROOT / "logs"
TMP_DIR = PROJECT_ROOT / "tmp"

for _d in (DATA_DIR, LOGS_DIR, TMP_DIR):
    _d.mkdir(parents=True, exist_ok=True)


@dataclass
class FeishuResourceRef:
    """解析后的飞书资源链接引用信息。"""

    raw_url: str
    kind: str  # "wiki" | "base" | "docx" | "unknown"
    token: str
    table_id: str = ""


def parse_feishu_url(url: str) -> FeishuResourceRef:
    """从飞书浏览器链接中提取资源类型、token 以及多维表格 table_id。"""
    raw = (url or "").strip()
    if not raw:
        return FeishuResourceRef(raw_url="", kind="unknown", token="", table_id="")

    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    table_id = qs.get("table", [""])[0]

    match = re.search(r"/(wiki|base|docx)/([A-Za-z0-9]+)", parsed.path)
    if match:
        return FeishuResourceRef(
            raw_url=raw,
            kind=match.group(1),
            token=match.group(2),
            table_id=table_id,
        )

    if re.fullmatch(r"[A-Za-z0-9]{15,}", raw):
        return FeishuResourceRef(raw_url=raw, kind="unknown", token=raw, table_id=table_id)

    return FeishuResourceRef(raw_url=raw, kind="unknown", token="", table_id=table_id)


@dataclass
class Settings:
    """应用运行所需全部配置项。"""

    # 模型引擎：gemini | deepseek | openai_compatible
    llm_provider: str
    # Gemini 配置
    gemini_api_key: str
    gemini_model: str
    # DeepSeek / OpenAI 兼容配置
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    # ASR 语音转文字配置（DeepSeek 等纯文本模型使用）
    asr_provider: str  # siliconflow | openai_whisper | local_whisper | none
    asr_api_key: str
    asr_base_url: str
    asr_model: str
    # 飞书知识助理配置
    feishu_app_id: str
    feishu_app_secret: str
    feishu_wiki_parent_url: str
    feishu_bitable_url: str
    feishu_doc_ai_url: str
    feishu_doc_media_url: str
    feishu_doc_finance_url: str
    feishu_doc_viral_url: str
    max_video_mb: int
    save_no_watermark_video: bool
    video_save_dir: Path
    # 飞书「文案拉片」配置（按账号/合集合并纯文案 8 维拆解，不留存视频）
    lapian_feishu_app_id: str
    lapian_feishu_app_secret: str
    lapian_save_dir: Path
    lapian_wiki_parent_url: str
    # 飞书「工具灵感」独立机器人与权限隔离多维表格配置
    tool_feishu_app_id: str
    tool_feishu_app_secret: str
    tool_bitable_url: str
    tool_bitable_wiki_url: str
    tool_bitable_table_id: str
    # 定期知识内化、冲突仲裁与本地双层只读认知库配置
    local_vault_dir: Path
    synthesize_batch_threshold: int
    synthesize_weekly_day: int
    synthesize_weekly_hour: int

    @classmethod
    def load(cls, env_path: Path | None = None) -> "Settings":
        """从 .env 文件及系统环境变量加载配置。"""
        target_env = env_path or (PROJECT_ROOT / ".env")
        if target_env.exists():
            load_dotenv(dotenv_path=target_env, override=True)
        else:
            load_dotenv(override=False)

        provider = (os.getenv("LLM_PROVIDER", "gemini").strip().lower() or "gemini")
        save_flag = os.getenv("SAVE_NO_WATERMARK_VIDEO", "false").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        save_dir_str = os.getenv("VIDEO_SAVE_DIR", "./downloads/knowledge").strip()
        lapian_dir_str = os.getenv("LAPIAN_SAVE_DIR", "~/Videos/FeishuLapian").strip()
        vault_dir_str = os.getenv("LOCAL_VAULT_DIR", "~/个人认知库").strip()

        return cls(
            llm_provider=provider,
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen",
            deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip().rstrip("/"),
            deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat",
            asr_provider=(os.getenv("ASR_PROVIDER", "siliconflow").strip().lower() or "siliconflow"),
            asr_api_key=os.getenv("ASR_API_KEY", "").strip(),
            asr_base_url=os.getenv("ASR_BASE_URL", "https://api.siliconflow.cn/v1").strip().rstrip("/"),
            asr_model=os.getenv("ASR_MODEL", "FunAudioLLM/SenseVoiceSmall").strip()
            or "FunAudioLLM/SenseVoiceSmall",
            feishu_app_id=os.getenv("FEISHU_APP_ID", "").strip(),
            feishu_app_secret=os.getenv("FEISHU_APP_SECRET", "").strip(),
            feishu_wiki_parent_url=os.getenv("FEISHU_WIKI_PARENT_URL", "").strip(),
            feishu_bitable_url=os.getenv("FEISHU_BITABLE_URL", "").strip(),
            feishu_doc_ai_url=os.getenv("FEISHU_DOC_AI_URL", "").strip(),
            feishu_doc_media_url=os.getenv("FEISHU_DOC_MEDIA_URL", "").strip(),
            feishu_doc_finance_url=os.getenv("FEISHU_DOC_FINANCE_URL", "").strip(),
            feishu_doc_viral_url=os.getenv("FEISHU_DOC_VIRAL_URL", "").strip(),
            max_video_mb=int(os.getenv("MAX_VIDEO_MB", "18") or "18"),
            save_no_watermark_video=save_flag,
            video_save_dir=Path(save_dir_str).expanduser(),
            lapian_feishu_app_id=os.getenv("LAPIAN_FEISHU_APP_ID", "").strip(),
            lapian_feishu_app_secret=os.getenv("LAPIAN_FEISHU_APP_SECRET", "").strip(),
            lapian_save_dir=Path(lapian_dir_str).expanduser(),
            lapian_wiki_parent_url=os.getenv("LAPIAN_WIKI_PARENT_URL", "").strip(),
            tool_feishu_app_id=os.getenv("TOOL_FEISHU_APP_ID", "").strip(),
            tool_feishu_app_secret=os.getenv("TOOL_FEISHU_APP_SECRET", "").strip(),
            tool_bitable_url=os.getenv("TOOL_BITABLE_URL", "").strip(),
            tool_bitable_wiki_url=os.getenv("TOOL_BITABLE_WIKI_URL", "").strip(),
            tool_bitable_table_id=os.getenv("TOOL_BITABLE_TABLE_ID", "").strip(),
            local_vault_dir=Path(vault_dir_str).expanduser(),
            synthesize_batch_threshold=int(os.getenv("SYNTHESIZE_BATCH_THRESHOLD", "10") or "10"),
            synthesize_weekly_day=int(os.getenv("SYNTHESIZE_WEEKLY_DAY", "6") or "6"),
            synthesize_weekly_hour=int(os.getenv("SYNTHESIZE_WEEKLY_HOUR", "21") or "21"),
        )

    def validate_llm(self) -> list[str]:
        """校验当前所选 LLM 引擎对应的必填配置。"""
        missing: list[str] = []
        if self.llm_provider == "gemini":
            if not self.gemini_api_key or self.gemini_api_key.startswith("your_"):
                missing.append("GEMINI_API_KEY（LLM_PROVIDER=gemini 时必填）")
        elif self.llm_provider in {"deepseek", "openai_compatible"}:
            if not self.deepseek_api_key or self.deepseek_api_key.startswith("your_"):
                missing.append("DEEPSEEK_API_KEY（LLM_PROVIDER=deepseek/openai_compatible 时必填）")
        else:
            missing.append(f"不支持的 LLM_PROVIDER={self.llm_provider}，可选：gemini / deepseek / openai_compatible")
        return missing

    def validate(self, require_feishu: bool = True) -> list[str]:
        """校验知识助理运行所需的全部必填项。"""
        missing = self.validate_llm()
        if require_feishu:
            if not self.feishu_app_id or "your_" in self.feishu_app_id:
                missing.append("FEISHU_APP_ID（飞书知识助理 App ID）")
            if not self.feishu_app_secret or "your_" in self.feishu_app_secret:
                missing.append("FEISHU_APP_SECRET（飞书知识助理 App Secret）")
            if not self.feishu_wiki_parent_url or "your-tenant" in self.feishu_wiki_parent_url:
                missing.append("FEISHU_WIKI_PARENT_URL（飞书知识库归档目录链接）")
            if not self.feishu_bitable_url or "your-tenant" in self.feishu_bitable_url:
                missing.append("FEISHU_BITABLE_URL（飞书总控多维表格链接）")
        return missing
