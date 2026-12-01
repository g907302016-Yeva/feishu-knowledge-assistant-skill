#!/bin/zsh
# 将本仓库打包为标准 Agent Skill ZIP（适用于 WorkBuddy / 豆包工作 上传导入）
# 自动排除 .env、.venv、data、logs、.git 等敏感或大体积目录

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
OUT_ZIP="${PROJECT_DIR}/feishu-knowledge-assistant-skill.zip"

rm -f "${OUT_ZIP}"

cd "${PROJECT_DIR}"
zip -r "${OUT_ZIP}" \
    SKILL.md \
    README.md \
    LICENSE \
    .env.example \
    requirements.txt \
    main.py \
    src \
    scripts \
    references \
    -x "*/__pycache__/*" "*.pyc" "*.DS_Store"

echo "✅ 已生成干净的 Skill 导入包：${OUT_ZIP}"
echo "👉 可直接在 WorkBuddy / 豆包工作 -> 技能管理 -> 上传技能 中导入此 ZIP。"
