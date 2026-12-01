# 飞书知识助理 & 拉片助理（Agent Skill + 开源自动化系统）

> 彻底告别“短视频收藏即吃灰”！手机刷到好视频随手转发给飞书机器人，电脑后台零服务器费全自动完成 **提取转写 → AI 四维交叉拆解 → 飞书知识库精排版归档 + 专题总册自动生长 + 多维表格索引 + 每周消化提醒**。

支持 **Gemini 多模态直出** 与 **DeepSeek（国内免代理 + ASR 语音转文字）** 自由切换，并且已打包为标准 **Agent Skill**，可直接导入 **豆包工作 / WorkBuddy / Antigravity / Claude Code** 使用！

---

## ✨ 核心特性

- **🤖 双机器人清晰分工（去平台前缀，优雅可扩展）**
  - **知识助理**：专注知识消化与沉淀，**不留存本地视频**（用完即删，零硬盘负担）。
  - **拉片助理**：遇到想精拆的爆款视频单独发给她，自动导出 **高清无水印原视频 + 高保真逐字稿 + 前 3 秒钩子 + 分段节奏拉片 + 爆款公式（`.md`）**，并直接将文件发回飞书聊天。
- **🧠 双引擎自由切换（Gemini / DeepSeek / 任意 OpenAI 兼容）**
  - **Gemini 模式**：使用 `google-genai`（Interactions API）直接看视频画面（含字幕/PPT/操作界面）+ 听人声口播，一步出稿，零额外 ASR 工具。
  - **DeepSeek 模式（国内直连）**：搭配 **硅基流动 SenseVoiceSmall**（免费/极低价）或 **本地 Whisper** 语音转文字，再由 DeepSeek 完成全部四维拆解与拉片，无需梯子。
- **📚 四维交叉拆解 + 四本专题总册自动生长**
  - 默认自动拆解并归类到四大方向（支持多选交叉命中）：
    1. 🤖 **AI知识点**
    2. 🎬 **自媒体提升帮助**
    3. 💰 **投资理财**（自动识别投资理财、宏观财经、资产配置与风控）
    4. 🔥 **爆款内容脚本拆解**（不属于前三类时强制兜底拆解；属于前三类但开头钩子/结构极佳时也可交叉拆解）
  - 每条内容同时完成 **三处沉淀**：① 知识库独立云文档；② 追加进对应的专题总册；③ 写入总控多维表格（配合飞书原生自动化每周日定时提醒未消化清单）。
- **🎨 精品排版 + 生产级稳定保障**
  - 云文档自动插入 **居中圆形作者头像 + 居中账号名与热度**、正文标准中文 **首字缩进**、AI 自动识别核心重点并渲染为 **飞书原生加粗**；
  - **短链 + 作品唯一 ID 双层防重**：即便在抖音重新复制生成不同短链也能 100% 拦截（发 `重做 + 链接` 可强制重跑）；
  - **合盖休眠 / 关机防丢单**：内置持久化 `pending_tasks` 待定队列，断网超时自动挂起，开盖联网 20 秒内自动续跑，并自动补拉关机期间离线历史消息；
  - **严格只处理链接**：日常说话/提问绝不误入知识库。

---

## 🚀 快速开始（3 种使用方式）

### 方式一：导入 豆包工作 / WorkBuddy / Antigravity / Claude Code 作为 Skill（推荐）
直接让你的 AI 助手读取本仓库的 `SKILL.md`，它会一步步带你完成环境安装、模型选择、飞书配置与开机自启。

- **WorkBuddy / 豆包工作 ZIP 导入**：
  ```bash
  git clone https://github.com/g907302016-Yeva/feishu-knowledge-assistant-skill.git
  cd feishu-knowledge-assistant-skill
  ./scripts/package_skill_zip.sh
  ```
  在 WorkBuddy / 豆包工作 的「技能管理 → 上传技能」中上传生成的 `feishu-knowledge-assistant-skill.zip` 即可（详细图文步骤见 [references/workbuddy-doubao-guide.md](references/workbuddy-doubao-guide.md)）。
- **本地目录热加载**：
  ```bash
  cp -r feishu-knowledge-assistant-skill ~/.workbuddy/skills/feishu-knowledge-assistant
  ```

### 方式二：直接命令行运行（支持 Gemini 或 DeepSeek）

#### 1. 安装依赖（需 Python 3.10+ 和 `ffmpeg`）
```bash
git clone https://github.com/g907302016-Yeva/feishu-knowledge-assistant-skill.git
cd feishu-knowledge-assistant-skill

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

#### 2. 配置 `.env`（二选一切换模型）
- **使用 Gemini（多模态直出）**：
  ```env
  LLM_PROVIDER=gemini
  GEMINI_API_KEY=你的_Gemini_Key
  GEMINI_MODEL=gemini-4-hydrogen
  ```
- **切换为 DeepSeek（国内直连，无需代理）**：
  ```env
  LLM_PROVIDER=deepseek
  DEEPSEEK_API_KEY=你的_DeepSeek_Key
  DEEPSEEK_BASE_URL=https://api.deepseek.com
  DEEPSEEK_MODEL=deepseek-chat

  # 推荐搭配硅基流动免费/低价 SenseVoiceSmall 进行语音转文字（也可改 local_whisper 离线转写）
  ASR_PROVIDER=siliconflow
  ASR_API_KEY=你的_硅基流动_Key
  ASR_BASE_URL=https://api.siliconflow.cn/v1
  ASR_MODEL=FunAudioLLM/SenseVoiceSmall
  ```
- 再填入你的飞书自建应用凭证与知识库/多维表格链接（完整飞书后台操作步骤见 [references/feishu-setup-guide.md](references/feishu-setup-guide.md)）。

#### 3. 一键初始化飞书表格字段与四本专题总册
```bash
.venv/bin/python main.py --init-feishu
```

#### 4. 启动机器人（无需公网服务器，走飞书官方 WebSocket 长连接）
```bash
# 启动「知识助理」
.venv/bin/python main.py --mode knowledge

# （可选）新开终端启动「拉片助理」
.venv/bin/python main.py --mode lapian
```

### 方式三：macOS 一键设为开机后台静默自启
```bash
chmod +x scripts/install_launchd.sh
./scripts/install_launchd.sh
```
脚本会自动识别当前目录和 `.env` 配置：必装 `知识助理`，若 `.env` 填了 `LAPIAN_FEISHU_APP_ID` 则同步安装 `拉片助理`，开机后在后台静默运行。

---

## 📂 仓库结构

```text
feishu-knowledge-assistant-skill/
├── SKILL.md                           # 通用 Agent Skill 规范（兼容 豆包工作 / WorkBuddy / Antigravity / Claude Code）
├── README.md                          # 项目说明与快速开始
├── .env.example                       # 全量脱敏配置模板（Gemini / DeepSeek 双模式）
├── main.py                            # 主入口（--mode knowledge|lapian / --init-feishu / --test-url）
├── src/
│   ├── config.py                      # 统一配置加载与飞书 URL 解析
│   ├── douyin_parser.py               # 无水印视频/图文解析、360p@2fps 压缩与圆形头像裁剪
│   ├── llm_analyzer.py                # Gemini 多模态 + DeepSeek(+ASR) 双引擎分析器
│   ├── feishu_client.py               # 飞书云文档精排版、四本总册追加与多维表格写入
│   ├── offline_sync.py                # 持久化待定队列 + 合盖/关机自动续跑补录
│   ├── pipeline.py                    # 双层防重与核心归档流水线
│   ├── bot.py                         # 「知识助理」长连接机器人
│   └── lapian_bot.py                  # 「拉片助理」长连接机器人
├── scripts/
│   ├── install_launchd.sh             # macOS 开机后台自启安装脚本
│   └── package_skill_zip.sh           # 一键打包 WorkBuddy / 豆包工作 ZIP 技能包
└── references/
    ├── feishu-setup-guide.md          # 飞书开放平台权限与多维表格配置手册
    ├── model-providers.md             # Gemini / DeepSeek / 豆包 / 通义千问切换指南
    └── workbuddy-doubao-guide.md      # 豆包工作 / WorkBuddy 导入与触发指南
```

---

## 📄 License

[MIT](LICENSE)
