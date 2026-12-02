# 飞书三巨头自动化系统：知识助理 + 文案拉片 + 工具灵感（Agent Skill + 开源系统）

> 彻底告别“短视频收藏即吃灰、工具找不着官网、拆爆款文案占满硬盘”！手机刷到好内容，按用途随手转发给对应的飞书机器人，电脑后台零服务器费全自动完成 **知识沉淀内化 / 账号合集文案拆解 / 工具联网实测与案例 GIF 收录**。

全系三大机器人均支持 **Gemini 多模态直出** 与 **DeepSeek（国内免代理 + ASR 语音转文字）** 双引擎自由切换，内置 **macOS 休眠唤醒秒级自愈看门狗**，并已打包为标准 **Agent Skill**，可直接导入 **豆包工作 / WorkBuddy / Antigravity / Claude Code** 使用！

---

## ✨ 核心特性（v1.2.0 飞书三巨头全景）

### 1. 🤖 飞书三巨头清晰分工 + 多维表格权限隔离
- **🧠 知识助理（`--mode knowledge`）**：日常干货归档 + 定期知识内化 + 冲突仲裁
  - **四维交叉拆解**：自动识别 **🤖 AI知识点 / 🎬 自媒体提升帮助 / 💰 投资理财 / 🔥 爆款内容脚本拆解**，一次写入 **独立精排版云文档 + 4 本专题总册 + 知识库专属多维表格**；
  - **定期自动内化 + 观点冲突人类拍板**：每周日 21:00（含周一补跑）+ 待内化满 10 条自动触发 + 随时发 `/内化`，自动跨笔记提炼进 4 本飞书《活体方法论总纲》；发现观点实质对立绝不擅自覆盖，主动推飞书给出 **A / B / 融合建议 C**，回复 `C01 选C` 或自定义意见永久锁定；
  - **本地双层只读认知库（`~/个人认知库/`）**：物理分离 **`01_我的实战经验库/`（第一顺位 · 一手实证）** 与 **`02_外部参考库_飞书自动同步/`（第二顺位）**，全程 `chmod 555 / 444` 操作系统硬锁，配合「平时 0 读取、说“参考经验库”才按需加载」的省 Token 规则。
- **✍️ 文案拉片（`--mode lapian`，`v1.2.0` 全新重构）**：纯文案深度拆解，零视频下载
  - **彻底不下载留存视频**：流式剥离百 KB 级临时音频听写口播（用完即删），零硬盘负担；
  - **按账号 / 合集维度自动合并入库**：属于视频合集自动合并到 `📚 [合集] 《合集名》（@作者名）`，普通作品自动合并到 `👤 [账号] @作者名 — 文案拆解集`，后续同账号/合集持续追加进同一份飞书知识库云文档；
  - **编导级 8 维文案拆解 + 实时互动量快照**：每篇记录保存时刻的 **点赞 / 收藏 / 评论 / 分享量**，输出核心议题与受众、黄金前 3 秒钩子、文案结构骨架、情绪曲线与金句、结尾钩子、可套用仿写公式与完整逐字稿；
  - **永久作品 ID 去重 + 批量发送**：重复视频秒级跳过不重复拆解；支持单条消息一次发多条链接；发 `/列表` 一键查看所有已建档账号/合集文档。
- **💡 工具灵感（`--mode tool`，`v1.2.0` 全新上线）**：AI 工具核验雷达 & 网友创意案例 GIF 库
  - **独立多维表格权限隔离**：专属 **《工具灵感管理系统》**（18 列完整结构），仅授权给「工具灵感」编辑，与知识库互不干扰；
  - **双模式智能分流**：
    - `🧰 现成工具`：提取字幕 → Gemini 开启 Google Search 联网核实（DeepSeek 走结构化核查）→ **代码级 HTTP 探测 + GitHub API 实测**（拉取真实 Stars 与开源协议，杜绝假链接）→ 输出官网/GitHub/使用说明/能帮我做什么；
    - `💡 网友案例灵感`：无教程/搜不到网址的创意 Demo 自动用 `ffmpeg` 两遍调色板截取 **4~7 秒高清流畅演示 GIF（≤ 8MB）**，上传表格附件列并直传飞书私聊窗口 + 输出【功能与效果解说】+【可补充延伸的功能 & 可迁移的其他方向】思路扩展；
  - **实测打分（夯 / 拉）& 仪表盘**：内置 `实测打分` 列（默认空=未使用；`🔥 夯（好用）` / `🗑️ 拉（垃圾）`），搭配飞书原生一键打分按钮与可视化总览仪表盘（配置教程见 [references/tool-inspiration-and-copywriting-guide.md](references/tool-inspiration-and-copywriting-guide.md)）。

### 2. ⚡ 双引擎自由切换 + 休眠断网秒级自愈
- **Gemini / DeepSeek 双引擎全覆盖**：三位机器人均通过 `src/llm_analyzer.py` 统一引擎层无缝切换 Gemini 多模态直出或 DeepSeek（+硅基流动 SenseVoice / 本地 Whisper）国内直连模式；
- **休眠唤醒看门狗（`v1.2.0` 加固）**：针对笔记本合盖休眠导致 WebSocket 重连偶发假死，新增 `start_ws_health_watchdog` 健康看门狗（断连超 40 秒或唤醒未恢复自动安全退出交由 `launchd` 1 秒重建）、30 秒离线历史补录、10 秒待定队列续跑（最多 30 次）、5 分钟僵尸任务解锁与 Gemini 90 秒硬超时。

---

## 🚀 快速开始（3 种使用方式）

### 方式一：导入 豆包工作 / WorkBuddy / Antigravity / Claude Code 作为 Skill（推荐）
直接下载 [Releases](https://github.com/g907302016-Yeva/feishu-knowledge-assistant-skill/releases) 中的最新版 `feishu-knowledge-assistant-skill.zip`，或克隆后本地打包：
```bash
git clone https://github.com/g907302016-Yeva/feishu-knowledge-assistant-skill.git
cd feishu-knowledge-assistant-skill
./scripts/package_skill_zip.sh
```
在 WorkBuddy / 豆包工作 的「技能管理 → 上传技能」中导入 ZIP 即可（详见 [references/workbuddy-doubao-guide.md](references/workbuddy-doubao-guide.md)）。

### 方式二：直接命令行运行（支持 Gemini 或 DeepSeek）

#### 1. 安装依赖（需 Python 3.10+ 和 `ffmpeg`）
```bash
git clone https://github.com/g907302016-Yeva/feishu-knowledge-assistant-skill.git
cd feishu-knowledge-assistant-skill

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

#### 2. 配置 `.env`（选择模型引擎并填入飞书凭证）
- **使用 Gemini（多模态直出 + Google Search）**：
  ```env
  LLM_PROVIDER=gemini
  GEMINI_API_KEY=你的_Gemini_Key
  GEMINI_MODEL=gemini-4-hydrogen
  ```
- **切换为 DeepSeek（国内直连，免代理）**：
  ```env
  LLM_PROVIDER=deepseek
  DEEPSEEK_API_KEY=你的_DeepSeek_Key
  DEEPSEEK_BASE_URL=https://api.deepseek.com
  DEEPSEEK_MODEL=deepseek-chat

  ASR_PROVIDER=siliconflow
  ASR_API_KEY=你的_硅基流动_Key
  ASR_BASE_URL=https://api.siliconflow.cn/v1
  ASR_MODEL=FunAudioLLM/SenseVoiceSmall
  ```
- 按需填入「知识助理」、「文案拉片」、「工具灵感」的飞书凭证与链接（详查 [references/feishu-setup-guide.md](references/feishu-setup-guide.md) 和 [references/tool-inspiration-and-copywriting-guide.md](references/tool-inspiration-and-copywriting-guide.md)）。

#### 3. 一键初始化飞书表格与知识库结构
```bash
# 初始化「知识助理」多维表格、四本专题总册与四本活体方法论总纲
.venv/bin/python main.py --init-feishu

# （如启用工具灵感）初始化独立 18 列《工具灵感表》
.venv/bin/python main.py --init-tool-table
```

#### 4. 分进程启动机器人（走飞书官方 WebSocket 长连接，无需公网服务器）
```bash
.venv/bin/python main.py --mode knowledge   # 知识助理
.venv/bin/python main.py --mode lapian      # 文案拉片（可选）
.venv/bin/python main.py --mode tool        # 工具灵感（可选）
```

### 方式三：macOS 一键设为开机后台静默自启（含休眠自愈）
```bash
chmod +x scripts/install_launchd.sh
./scripts/install_launchd.sh
```
脚本会自动识别 `.env` 中启用的机器人，一键注册为 1~3 个独立守护进程并开启 `KeepAlive=true`，配合内置休眠看门狗实现 7×24 小时自动续跑不丢单。

---

## 📂 仓库结构

```text
feishu-knowledge-assistant-skill/
├── SKILL.md                                           # 通用 Agent Skill 规范（兼容 豆包工作 / WorkBuddy / Antigravity / Claude Code）
├── README.md                                          # 项目说明与快速开始
├── .env.example                                       # 全量脱敏配置模板（三机器人 + Gemini / DeepSeek 双引擎）
├── main.py                                            # 主入口（--mode knowledge|lapian|tool / --init-feishu / --init-tool-table / --synthesize）
├── src/
│   ├── config.py                                      # 统一配置加载与飞书 URL 解析
│   ├── douyin_parser.py                               # 作品解析（含账号/合集维度）、零视频流式剥离音频、360p 压缩与圆形头像裁剪
│   ├── llm_analyzer.py                                # Gemini 多模态(+Google Search) & DeepSeek(+ASR) 统一双引擎层
│   ├── feishu_client.py                               # 飞书云文档精排版、四本专题总册、四本活体总纲与多维表格读写
│   ├── knowledge_synthesizer.py                       # 定期跨笔记内化、观点冲突仲裁与本地双层只读认知库同步
│   ├── offline_sync.py                                # 持久化待定队列 + 30秒离线补录 + 休眠唤醒 WebSocket 自愈看门狗
│   ├── pipeline.py                                    # 双层防重与知识助理归档流水线
│   ├── bot.py                                         # 「知识助理」长连接机器人
│   ├── lapian_bot.py                                  # 「文案拉片」长连接机器人（零视频留存、账号/合集合并 8 维拆解）
│   ├── tool_analyzer.py                               # 「工具灵感」双引擎核心分析器（联网核实 + HTTP/GitHub 实测 + GIF 截取 + 思路扩展）
│   └── tool_bot.py                                    # 「工具灵感」独立长连接机器人（18 列独立多维表格 + 动图直传）
├── scripts/
│   ├── update_experience.py                           # 实战经验库安全原子入库工具（自动备份快照 + 重锁只读）
│   ├── install_launchd.sh                             # macOS 三机器人开机后台自启安装脚本
│   └── package_skill_zip.sh                           # 一键打包 WorkBuddy / 豆包工作 ZIP 技能包
└── references/
    ├── feishu-setup-guide.md                          # 飞书开放平台基础权限、多维表格与知识库配置手册
    ├── tool-inspiration-and-copywriting-guide.md      # 「工具灵感」（夯/拉按钮与仪表盘）与「文案拉片」（账号合集合并）专题指南
    ├── model-providers.md                             # Gemini / DeepSeek / 豆包 / 通义千问切换指南
    ├── knowledge-synthesis-guide.md                   # 定期内化、冲突仲裁与本地双层只读认知库指南
    └── workbuddy-doubao-guide.md                      # 豆包工作 / WorkBuddy 导入与触发指南
```

---

## 📄 License

[MIT](LICENSE)
