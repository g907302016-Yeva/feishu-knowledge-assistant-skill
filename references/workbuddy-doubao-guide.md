# 在 豆包工作 / WorkBuddy / Antigravity / Claude Code 中使用本 Skill

本仓库严格遵循通用 Agent Skill 标准（根目录即包含 `SKILL.md`、`scripts/`、`references/` 和完整可执行代码），可在各大 AI 工作台即插即用。

---

## 一、 在 WorkBuddy 中导入运行

### 方法 1：ZIP 一键上传（最简单）
1. 克隆本仓库并在本地打包干净的 ZIP（自动剔除敏感配置）：
   ```bash
   git clone https://github.com/g907302016-Yeva/feishu-knowledge-assistant-skill.git
   cd feishu-knowledge-assistant-skill
   chmod +x scripts/package_skill_zip.sh
   ./scripts/package_skill_zip.sh
   ```
2. 打开 **WorkBuddy** 客户端 → 左侧 **「专家·技能·连接器」/「技能管理」** → 点击 **「上传技能」**，选择刚刚生成的 `feishu-knowledge-assistant-skill.zip`。

### 方法 2：本地目录热加载（适合开发者）
```bash
mkdir -p ~/.workbuddy/skills
cp -r feishu-knowledge-assistant-skill ~/.workbuddy/skills/feishu-knowledge-assistant
```
重启或刷新 WorkBuddy 即可自动加载。

---

## 二、 在 豆包工作（Doubao Work）中导入运行

1. 打开 **豆包工作** → 进入 **「技能 / Skill 管理」**（或项目工作区技能面板）；
2. 选择 **导入本地技能目录**（指向克隆后的 `feishu-knowledge-assistant-skill` 目录）或 **上传 Skill ZIP 包**（使用上方脚本打包的 `feishu-knowledge-assistant-skill.zip`）；
3. 导入成功后，直接用自然语言跟豆包工作对话触发，例如：
   - *“用 DeepSeek 帮我搭一套飞书知识助理，把刷到的抖音收藏自动整理进飞书知识库”*
   - *“帮我同时开启拉片助理，让我可以把爆款视频导出无水印原片和逐字稿”*
   - *“帮我执行飞书知识库初始化，并配置 Mac 开机自动后台运行”*

---

## 三、 在 Antigravity / Claude Code 中使用

将本目录复制到对应工具的全局技能目录即可自动发现：
- **Antigravity**：`~/.gemini/config/skills/feishu-knowledge-assistant/`
- **Claude Code**：`~/.claude/skills/feishu-knowledge-assistant/`

---

## 四、 常见问题排查

1. **导入后如何验证 Skill 已生效？**
   直接对 AI 说一句口语化需求（例如 *“我抖音收藏的视频总吃灰，帮我搭个飞书知识助理自动归档”*），观察 AI 是否自动读取 `SKILL.md` 并按 SOP 询问你选 **Gemini** 还是 **DeepSeek**。
2. **电脑合盖或关机时发给机器人的链接会丢吗？**
   不会。代码内置持久化待定队列（`data/sync_cursor_*.json`）：中途合盖断网自动挂起，开盖连上 Wi-Fi 20 秒内自动续跑；关机期间发的消息在开机后会自动从飞书拉取历史记录补录（需在飞书后台开通 `im:message:readonly` 权限，并先发过一条 `ping` 激活会话）。
3. **不想留存视频占硬盘怎么办？**
   `.env` 中默认 `SAVE_NO_WATERMARK_VIDEO=false`，发给 **知识助理** 的视频分析完会自动删除；只有专门发给 **拉片助理** 的视频才会保留高清无水印原片到本地。
