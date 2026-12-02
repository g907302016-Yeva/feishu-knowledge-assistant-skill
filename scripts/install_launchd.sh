#!/bin/zsh
# 通用 macOS 开机后台自启安装脚本（动态定位项目目录，支持「知识助理 + 文案拉片 + 工具灵感」三独立守护进程）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="${PROJECT_DIR}/.venv/bin/python"

if [[ ! -x "${PYTHON_BIN}" ]]; then
    echo "❌ 未找到虚拟环境 Python：${PYTHON_BIN}"
    echo "请先运行：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
    exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "${PROJECT_DIR}/logs"

install_agent() {
    local LABEL="$1"
    local MODE="$2"
    local LOG_PREFIX="$3"
    local PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"

    cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${PYTHON_BIN}</string>
        <string>${PROJECT_DIR}/main.py</string>
        <string>--mode</string>
        <string>${MODE}</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${PROJECT_DIR}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>${PROJECT_DIR}/logs/${LOG_PREFIX}.out.log</string>
    <key>StandardErrorPath</key>
    <string>${PROJECT_DIR}/logs/${LOG_PREFIX}.err.log</string>
</dict>
</plist>
EOF

    launchctl unload "${PLIST_PATH}" 2>/dev/null || true
    launchctl load "${PLIST_PATH}"
    echo "✅ 已启动后台服务：${LABEL} (mode=${MODE})"
}

# 1. 必装：「知识助理」
install_agent "com.feishu.knowledge-assistant" "knowledge" "knowledge_launchd"

# 2. 按需自动安装：「文案拉片」
if [[ -f "${PROJECT_DIR}/.env" ]] && grep -Eq "^LAPIAN_FEISHU_APP_ID=cli_" "${PROJECT_DIR}/.env"; then
    install_agent "com.feishu.lapian-assistant" "lapian" "lapian_launchd"
else
    echo "ℹ️  未在 .env 中检测到 LAPIAN_FEISHU_APP_ID，跳过「文案拉片」守护进程。"
fi

# 3. 按需自动安装：「工具灵感」
if [[ -f "${PROJECT_DIR}/.env" ]] && grep -Eq "^TOOL_FEISHU_APP_ID=cli_" "${PROJECT_DIR}/.env"; then
    install_agent "com.feishu.tool-inspiration" "tool" "tool_launchd"
else
    echo "ℹ️  未在 .env 中检测到 TOOL_FEISHU_APP_ID，跳过「工具灵感」守护进程。"
fi

echo ""
echo "📄 知识助理日志：${PROJECT_DIR}/logs/bot.log"
echo "📄 文案拉片日志：${PROJECT_DIR}/logs/lapian_bot.log"
echo "📄 工具灵感日志：${PROJECT_DIR}/logs/tool_bot.log"
echo "💡 内置休眠唤醒看门狗：合盖休眠后网络恢复 40s 内若长连接未自动恢复，将自动安全退出并由 launchd 在 1 秒内秒级重建！"
