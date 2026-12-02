---
name: feishu-knowledge-assistant
description: >
  帮用户从零搭建「飞书三巨头（知识助理 + 文案拉片 + 工具灵感）+ 定期知识内化与双层只读认知库」全自动系统：
  1) 知识助理：通过 Gemini 多模态或 DeepSeek(+ASR) 四维交叉拆解（AI知识点/自媒体提升/投资理财/爆款脚本），沉淀飞书文档、四本专题总册、独立多维表格；每周日或满 10 条自动内化进四本《活体方法论总纲》，遇观点冲突推飞书选 A/B/C 锁定，并同步本地双层只读认知库（chmod 555/444 硬锁）；
  2) 文案拉片：零视频留存（流式剥离音频用完即删），按账号/视频合集维度自动合并写入飞书知识库云文档，做编导级 8 维文案深度拆解并记录实时赞评藏享量，永久按作品 ID 去重；
  3) 工具灵感：独立多维表格权限隔离，现成工具联网核实 + HTTP/GitHub API 代码级实测杜绝假链接，网友无教程案例自动截取演示 GIF 动图 + 功能解说 + 延伸功能与跨界思路扩展，并内置「夯/拉」实测打分与仪表盘方案。
  当用户说“抖音收藏总是吃灰”、“把视频自动整理到飞书知识库”、“搭飞书知识助理/文案拉片/工具灵感机器人”、
  “用 DeepSeek 或 Gemini 自动总结视频进飞书”、“按账号或合集拆解爆款文案”、“自动收录整理 AI 工具和创意案例 GIF”、“搭建本地双层只读经验库”时触发本技能。
---

# 飞书三巨头自动化搭建技能（知识助理 + 文案拉片 + 工具灵感）

本 Skill 封装了一套已在生产环境长期实战验证的 **零服务器费、合盖休眠秒级自愈、支持 Gemini / DeepSeek 双引擎** 的飞书个人知识库、文案拆解与工具灵感雷达系统，可直接运行于 **豆包工作、WorkBuddy、Antigravity、Claude Code** 或本地终端。

---

## 一、 核心架构（三机器人职责清晰 + 权限隔离）

| 机器人 | 核心职责 | 自动化链路 | 归档落点 | 是否留存本地视频 |
| --- | --- | --- | --- | --- |
| **知识助理** | 干货归档 + 定期内化 + 冲突仲裁 | 四维交叉拆解 → 独立文档 + 4 本总册 + 知识库多维表格 → 每周日/满 10 条跨笔记内化进 4 本《活体总纲》→ 观点冲突发 A/B/C 拍板 → 原子同步本地双层只读认知库 | 飞书知识库归档目录 + 专属多维表格 + `~/个人认知库/` | ❌ 不留存 |
| **文案拉片** | 对标账号/合集纯文案深度拆解 | 流式剥离轻量音频（不下载视频）→ 编导级 8 维文案拆解 + 记录保存时赞评藏享量 → 按 **合集/账号维度自动合并追加** 到同一份云文档 → 永久作品 ID 去重 | 飞书知识库 `📝 文案拉片库`（支持一次发多条链接 & `/列表`） | ❌ 不留存 |
| **工具灵感** | AI 工具核验 & 网友创意案例雷达 | 现成工具联网核实 + HTTP/GitHub API 实测（零假链接）；网友无教程案例自动用 `ffmpeg` 截取 4~7s 高清演示 GIF + 功能解说 + 延伸/跨界思路扩展 + 聊天回传 GIF | 独立权限隔离的《工具灵感管理系统》（18 列含 `实测打分` 夯/拉） | ❌ 不留存（仅传 GIF） |

> **全员防丢与休眠自愈保障（`src/offline_sync.py`）**：三位机器人均内置 **WebSocket 健康看门狗 + macOS 休眠唤醒自愈**（合盖唤醒或断连超 40s 自动安全退出交由 `launchd` 1 秒重建）、30 秒离线补录、10 秒待定队列续跑（最多 30 次）、5 分钟卡死任务解救与 Gemini 90 秒硬超时。

---

## 二、 Agent 标准执行步骤（SOP）

当用户触发本 Skill 时，请按以下顺序引导并替用户落地：

### 第 1 步：确认模型引擎与启用机器人组合
先询问用户 2 个问题：
1. **选择模型引擎**（详见 `references/model-providers.md`）：
   - **Gemini 模式（默认・多模态直出 + Google Search）**：`LLM_PROVIDER=gemini`，直接看视频画面+听口播，且「工具灵感」可开启官方 Google Search 联网核实；
   - **DeepSeek 模式（国内免代理推荐）**：`LLM_PROVIDER=deepseek`，搭配硅基流动 `FunAudioLLM/SenseVoiceSmall`（或本地 Whisper）转写口播，三位机器人全部支持 DeepSeek 引擎，且「工具灵感」同样保留代码级 HTTP + GitHub API 实测与 `ffmpeg` GIF 截取！
2. **确认启用的机器人**：必开「知识助理」，按需开启「文案拉片」与「工具灵感」（强烈推荐三开，分工极清晰）。

检查本机依赖：`python3`（建议 3.10+）与 `ffmpeg`（用于视频轻量压缩、圆形头像裁剪、流式音频剥离与两遍调色板 GIF 截取）。安装依赖：
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 第 2 步：配置飞书开放平台、知识库与权限隔离表格
按 `references/feishu-setup-guide.md` 与 `references/tool-inspiration-and-copywriting-guide.md` 协助用户完成：
1. **「知识助理」**（6 项权限：`im:message`、`im:message.p2p_msg:readonly`、`im:message:readonly`、`bitable:app`、`docx:document`、`wiki:wiki`）：加入知识库可编辑成员 + 知识库专属多维表格文档应用（可编辑）。
2. **「文案拉片」**（可选，6 项权限：`im:message`、`im:message.p2p_msg:readonly`、`im:message:readonly`、`wiki:wiki`、`docx:document`、`drive:drive`）：在知识库建 `📝 文案拉片库` 目录页，将机器人加入知识库可编辑成员。
3. **「工具灵感」**（可选，6 项权限：`im:message`、`im:message.p2p_msg:readonly`、`im:message:readonly`、`im:resource`、`bitable:app`、`drive:drive`）：单独建一本 **《工具灵感管理系统》** 多维表格，**只授权给「工具灵感」可编辑**实现权限隔离。

### 第 3 步：填写 `.env` 并一键初始化结构
复制 `.env.example` 为 `.env`，填好配置后执行一键初始化：
```bash
# 1. 初始化「知识助理」多维表格、四本专题总册与四本活体方法论总纲
.venv/bin/python main.py --init-feishu

# 2. （若启用工具灵感）一键初始化独立《工具灵感表》（18 列完整结构，含演示GIF与实测打分）
.venv/bin/python main.py --init-tool-table

# 3. （可选）立即执行一次全 4 领域知识内化并初始化本地双层只读认知库（~/个人认知库/）
.venv/bin/python main.py --synthesize
```

### 第 4 步：分进程启动长连接并激活飞书事件订阅
**先启动本地进程建立 WebSocket 长连接**，再回到飞书后台保存事件订阅（顺序不可颠倒）：
```bash
.venv/bin/python main.py --mode knowledge   # 知识助理
.venv/bin/python main.py --mode lapian      # 文案拉片（可选）
.venv/bin/python main.py --mode tool        # 工具灵感（可选）
```
> macOS 用户直接运行 `./scripts/install_launchd.sh`，脚本会自动检测 `.env` 中配置了哪些机器人，一键注册为开机后台静默自启 + 休眠自愈守护进程！

确认日志出现 `connected to wss://msg-frontier.feishu.cn` 后，分别到对应飞书应用的 **「事件与回调」**：
1. 订阅方式选择 **「使用长连接接收事件」** 并保存；
2. 添加事件 **`im.message.receive_v1`（接收消息 v2.0）**；
3. 发布新版本上线。

### 第 5 步：验收与进阶配置
1. 在飞书分别给三个机器人发 `状态` 激活离线补录游标并确认在线；
2. **知识助理**：发链接验证四维归档，发 `/内化`、`/冲突`、`/手册` 验证知识内化与 A/B/C 冲突裁决，按 `references/knowledge-synthesis-guide.md` 挂载「纯手动口令触发」的省 Token 全局规则；
3. **文案拉片**：发单条或多条链接验证按账号/合集自动合并入库，发 `/列表` 查看合并目录，重发同链接验证秒级去重；
4. **工具灵感**：发工具或创意 Demo 链接验证联网实测/GIF 回传，并按 `references/tool-inspiration-and-copywriting-guide.md` 在表格中配置「打分：夯 / 打分：拉」一键按钮与总览仪表盘。

---

## 三、 必须严格遵守的实战避坑红线

1. **三机器人必须分进程运行**：`lark-oapi` 的 `lark.ws.Client` 使用模块级事件循环，切勿在同一进程内启动多个 `ws.Client`，必须通过 `--mode knowledge / lapian / tool` 独立运行。
2. **先起脚本再保存长连接**：飞书后台保存「使用长连接接收事件」时会校验客户端是否在线，务必先启动机器人再保存。
3. **双端授权与权限隔离**：仅在开放平台勾选权限不够，必须在飞书文档/知识库/多维表格内手动添加应用为可编辑成员；建议《工具灵感管理系统》与知识库多维表格分开授权。
4. **只处理链接与显式指令，不分析日常聊天**：三位机器人均默认忽略日常闲聊，防止污染知识库与表格。
5. **一手实战经验库与二手外部参考库严格分离**：飞书自动内化只写 `02_外部参考库_飞书自动同步/`，绝不覆盖 `01_我的实战经验库/`；整棵目录施加 `chmod 555 / 444` 只读硬锁。
6. **严禁泄露密钥**：`.env`、`data/`、`logs/` 已加入 `.gitignore`，切勿提交任何真实 API Key、App Secret 或私有飞书链接。

---

## 四、 按需查阅参考文档

- 飞书开放平台基础权限、多维表格与知识库配置：查阅 `references/feishu-setup-guide.md`
- 「工具灵感」（夯/拉按钮、仪表盘、GIF）与「文案拉片」（账号/合集合并）指南：查阅 `references/tool-inspiration-and-copywriting-guide.md`
- Gemini 与 DeepSeek（+硅基流动 SenseVoice / 本地 Whisper）双引擎切换说明：查阅 `references/model-providers.md`
- 定期知识内化、冲突仲裁与本地双层只读认知库指南：查阅 `references/knowledge-synthesis-guide.md`
- 在 豆包工作 / WorkBuddy / Antigravity / Claude Code 中导入和运行：查阅 `references/workbuddy-doubao-guide.md`
