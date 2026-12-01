# 模型引擎切换指南（Gemini vs DeepSeek / OpenAI 兼容）

本项目通过 `.env` 中的 `LLM_PROVIDER` 实现双引擎无缝切换，**无需修改任何业务代码**。

---

## 方案 A：Gemini 多模态直出（推荐・最省心）

适合有 Gemini API 访问环境的用户：直接上传轻量压缩后的视频/图文给 Gemini，**一次调用同时看清屏幕字幕/PPT + 听清人声口播 + 输出四维拆解 JSON**，无需额外配置语音转文字工具。

```env
LLM_PROVIDER=gemini
GEMINI_API_KEY=你的_Google_AI_Studio_Key
# 默认均衡快速模型 gemini-4-hydrogen；追求极致深度可改 gemini-4-neon
GEMINI_MODEL=gemini-4-hydrogen
```

---

## 方案 B：DeepSeek + ASR 语音转文字（国内免代理首选）

由于 DeepSeek 官方模型为纯文本大模型，无法直接听音频/看视频，本方案自动完成两步串联：
`ffmpeg 提取极小音频 (audio.mp3)` → `ASR 语音转文字` → `DeepSeek 四维拆解 / 拉片分析`

### 1. DeepSeek + 硅基流动 SenseVoiceSmall（最推荐・国内直连・免费/极低价）
前往 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取 `DEEPSEEK_API_KEY`，前往 [硅基流动 SiliconFlow](https://cloud.siliconflow.cn/) 获取 `ASR_API_KEY`（支持 `FunAudioLLM/SenseVoiceSmall` 高精度中文口播转写）：

```env
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=sk-你的DeepSeek密钥
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat

ASR_PROVIDER=siliconflow
ASR_API_KEY=sk-你的硅基流动密钥
ASR_BASE_URL=https://api.siliconflow.cn/v1
ASR_MODEL=FunAudioLLM/SenseVoiceSmall
```

### 2. DeepSeek + 本机免费离线 Whisper（零 ASR API 费用）
如果不想注册硅基流动，可在虚拟环境里安装 `openai-whisper`（`.venv/bin/pip install openai-whisper`），然后配置：

```env
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=sk-你的DeepSeek密钥
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat

ASR_PROVIDER=local_whisper
ASR_MODEL=small
```

---

## 方案 C：其他任意 OpenAI 兼容模型（豆包火山方舟 / 通义千问 / Kimi / Ollama）

只要目标平台提供 OpenAI 兼容的 `/chat/completions` 接口，均可将 `LLM_PROVIDER` 设为 `openai_compatible` 并修改 `DEEPSEEK_BASE_URL` 和 `DEEPSEEK_MODEL`：

```env
LLM_PROVIDER=openai_compatible
# 示例：阿里云百炼通义千问
DEEPSEEK_API_KEY=sk-你的阿里云百炼密钥
DEEPSEEK_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
DEEPSEEK_MODEL=qwen-plus

ASR_PROVIDER=siliconflow
ASR_API_KEY=sk-你的硅基流动密钥
ASR_BASE_URL=https://api.siliconflow.cn/v1
ASR_MODEL=FunAudioLLM/SenseVoiceSmall
```
