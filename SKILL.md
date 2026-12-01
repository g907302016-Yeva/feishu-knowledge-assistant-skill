---
name: feishu-knowledge-assistant
description: >
  帮用户从零搭建「飞书知识助理 + 拉片助理」双机器人自动化系统：把刷到的抖音等短视频/图文链接，
  自动通过 Gemini 多模态或 DeepSeek(+ASR语音转文字) 进行四维交叉拆解（AI知识点 / 自媒体提升帮助 / 投资理财 / 爆款内容脚本拆解），
  生成带居中圆形作者头像、首字缩进与重点加粗的飞书知识库云文档，同步追加到四本专题总册并写入总控多维表格；
  同时支持独立的「拉片助理」按需导出高清无水印视频与逐字稿拉片文稿。
  当用户说“抖音收藏总是吃灰”、“把视频自动整理到飞书知识库”、“搭飞书知识助理/拉片助理”、
  “用 DeepSeek 或 Gemini 自动总结视频进飞书”、“导出无水印视频和逐字稿”时触发本技能。
---

# 飞书双助理自动化搭建技能（知识助理 + 拉片助理）

本 Skill 封装了一套已在生产环境实战打通的 **零服务器费、防合盖丢单、支持 Gemini / DeepSeek 双引擎** 的飞书个人知识库与自媒体拉片工作流，可直接运行于 **豆包工作、WorkBuddy、Antigravity、Claude Code** 或本地终端。

---

## 一、 核心架构（双机器人职责分离）

| 机器人 | 职责 | 自动化链路 | 是否保留本地视频 |
| --- | --- | --- | --- |
| **知识助理** | 日常干货消化与知识库沉淀 | 仅处理分享链接 → 短链+作品ID双层防重 → AI 四维拆解 → 知识库独立云文档（居中圆形头像+首字缩进+重点加粗）+ 追加四本专题总册 + 写入多维表格 | ❌ 不留存（用完清理临时文件） |
| **拉片助理** | 爆款视频精拆拉片 | 仅处理分享链接 → 导出高清无水印原视频 + AI 提取高保真逐字稿/前3秒钩子/分段节奏/脚本公式（`.md`）→ 本地留存并直接发回飞书聊天 | ✅ 仅拉片留存至本地目录 |

> **关键防丢保障**：内置持久化 `pending_tasks` 待定队列（`src/offline_sync.py`）。收到链接先落盘待办，真正归档成功才消单；中途合盖休眠、断网或超时自动挂起，开盖联网后 20 秒内自动续跑，并定时补拉关机期间的离线历史消息。

---

## 二、 Agent 标准执行步骤（SOP）

当用户触发本 Skill 时，请按以下顺序引导并替用户落地：

### 第 1 步：确认模型引擎与运行环境
先询问用户 2 个问题：
1. **选择模型引擎**（详见 `references/model-providers.md`）：
   - **Gemini 模式（默认・多模态直出）**：`LLM_PROVIDER=gemini`，直接听视频+看画面，无需额外语音转文字工具；
   - **DeepSeek 模式（国内免代理推荐）**：`LLM_PROVIDER=deepseek`，搭配硅基流动 `FunAudioLLM/SenseVoiceSmall`（或本地 Whisper）先把音轨转文字，再由 DeepSeek 完成四维拆解与拉片。
2. **是否同时启用第二个机器人「拉片助理」**（只存知识可仅开知识助理；做自媒体需要无水印原片和逐字稿建议双开）。

检查本机依赖：`python3`（建议 3.10+）与 `ffmpeg`（用于 360p@2fps 轻量压缩、圆形头像裁剪与音频提取）。安装 Python 依赖：
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 第 2 步：配置飞书开放平台与知识库
按 `references/feishu-setup-guide.md` 引导（或使用浏览器能力协助用户）完成：
1. 在飞书新建或指定：
   - 一个知识库归档目录页面（获取 `/wiki/xxxx` 链接）
   - 一张多维表格（获取 `/base/xxxx` 或 `/wiki/xxxx` 链接）
2. 创建自建应用 **「知识助理」**，开通机器人能力与 **6 项应用身份权限**：
   - `im:message`、`im:message.p2p_msg:readonly`、`im:message:readonly`
   - `bitable:app`、`docx:document`、`wiki:wiki`
   - 发布 `1.0.0` 后，务必将该应用添加为**多维表格的文档应用（可编辑）**以及**飞书知识库的可编辑成员**。
3. （可选）创建第二个自建应用 **「拉片助理」**，开通机器人能力与 **4 项权限**：
   - `im:message`、`im:message.p2p_msg:readonly`、`im:message:readonly`、`im:resource`

### 第 3 步：填写 `.env` 并一键初始化飞书结构
复制 `.env.example` 为 `.env`，填入模型 Key、飞书 App ID/Secret 与飞书链接，执行一键初始化：
```bash
.venv/bin/python main.py --init-feishu
```
该命令会自动完成：
- 校验并补齐多维表格所有字段（含 `所属方向` 多选中的 `AI知识点 / 自媒体提升帮助 / 投资理财 / 爆款内容脚本拆解`）；
- 在知识库归档目录下自动创建四本专题总册（并将文档链接回显，可填入 `.env`）。

### 第 4 步：启动长连接并激活飞书事件订阅
**先启动本地进程建立 WebSocket 长连接**，再回到飞书后台保存事件订阅（顺序不可颠倒）：
```bash
# 启动知识助理
.venv/bin/python main.py --mode knowledge

# 如启用了拉片助理，在另一个终端或守护进程中独立启动
.venv/bin/python main.py --mode lapian
```
> macOS 用户可直接执行 `./scripts/install_launchd.sh` 一键注册为开机后台静默自启服务。

启动并确认日志输出 `connected to wss://msg-frontier.feishu.cn` 后，回到飞书开放平台对应应用的 **「事件与回调」**：
1. 订阅方式选择 **「使用长连接接收事件」** 并点击保存；
2. 添加事件 **`im.message.receive_v1`（接收消息 v2.0）**；
3. 在「版本管理与发布」中发布新版本上线。

### 第 5 步：验收与激活离线补录
让用户在飞书中分别搜索 **`知识助理`** 和 **`拉片助理`**：
1. 发一条 `ping` 确认在线并记录私聊会话 ID（激活关机离线补录能力）；
2. 发一条真实短视频分享链接完成端到端验收；
3. 在飞书多维表格中配置「每周日定时查找 `消化状态=未消化` 并发送飞书提醒」的原生自动化流程。

---

## 三、 必须严格遵守的实战避坑红线

1. **双机器人必须分进程运行**：`lark-oapi` 的 `lark.ws.Client` 使用模块级事件循环，切勿在同一进程内直接开两个 `ws.Client`，必须通过 `--mode knowledge` 和 `--mode lapian` 独立进程运行。
2. **先起脚本再保存长连接**：飞书后台保存「使用长连接接收事件」时会校验客户端是否已在线，必须先运行起机器人再点保存。
3. **双端授权缺一不可**：仅开 `bitable:app` 和 `wiki:wiki` 仍会报权限不足，必须手动把机器人添加为多维表格文档应用（可编辑）和知识库成员（可编辑）。
4. **大视频必须先轻量压缩**：原始 30~80MB 视频直接上传易断链超时，代码已内置 `ffmpeg` 压至 `360p@2fps + 48k 单声道`（约 2~9MB）并提取纯 MP3 兜底。
5. **只归档链接，不分析日常说话**：除 `ping/测试/状态` 外，非链接消息一律不触发 AI 分析与归档，防止日常聊天污染知识库。
6. **严禁泄露密钥**：`.env`、`data/`、`logs/` 已加入 `.gitignore`，切勿提交任何真实 API Key、App Secret 或私有飞书链接。

---

## 四、 按需查阅参考文档

- 飞书开放平台权限、多维表格与知识库配置细则：查阅 `references/feishu-setup-guide.md`
- Gemini 与 DeepSeek（+硅基流动 SenseVoice / 本地 Whisper）切换说明：查阅 `references/model-providers.md`
- 在 豆包工作 / WorkBuddy / Antigravity / Claude Code 中导入和运行：查阅 `references/workbuddy-doubao-guide.md`
