"""抖音收藏 → Gemini 多模态三维拆解 → 飞书知识库 命令行主入口。"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from src.bot import FeishuDouyinBot
from src.config import LOGS_DIR, Settings
from src.feishu_client import FeishuKnowledgeClient
from src.knowledge_synthesizer import KnowledgeSynthesizer, format_synthesis_report_text
from src.lapian_bot import FeishuLapianBot
from src.pipeline import DouyinToFeishuPipeline, format_feishu_reply


def setup_logging(log_name: str = "bot.log") -> None:
    """配置控制台与本地文件双通道日志。"""
    log_file = LOGS_DIR / log_name
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="抖音收藏 → Gemini 三维拆解 → 飞书知识库 & 专属抖音拉片助理"
    )
    parser.add_argument(
        "--mode",
        choices=["knowledge", "lapian"],
        default="knowledge",
        help="运行模式：knowledge=抖音知识助理（默认）；lapian=抖音拉片助理（无水印视频+逐字稿）",
    )
    parser.add_argument(
        "--init-feishu",
        action="store_true",
        help="一键校验/补齐飞书多维表格字段，并在知识库自动创建四本专题总册与四本活体方法论总纲",
    )
    parser.add_argument(
        "--synthesize",
        action="store_true",
        help="立即执行一次全 4 领域知识内化扫描，刷新飞书活体总纲与本地双层只读认知库",
    )
    parser.add_argument(
        "--test-url",
        type=str,
        default="",
        help="端到端测试一条抖音口令或链接（会真实调用 Gemini 与飞书）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="配合 --test-url 使用：仅解析并调用 Gemini 输出拆解结果，不写入飞书",
    )
    args = parser.parse_args()
    setup_logging("lapian_bot.log" if args.mode == "lapian" else "bot.log")

    settings = Settings.load()

    if args.mode == "lapian":
        missing_llm = settings.validate_llm()
        if missing_llm or not settings.lapian_feishu_app_id or not settings.lapian_feishu_app_secret:
            print("❌ 无法启动拉片助理，请检查 .env 中的模型 API Key 与 LAPIAN_FEISHU_APP_ID / LAPIAN_FEISHU_APP_SECRET")
            for item in missing_llm:
                print(f"   - {item}")
            return 1
        lapian_bot = FeishuLapianBot(settings)
        lapian_bot.start()
        return 0

    if args.init_feishu:
        missing = settings.validate(require_feishu=True)
        # 初始化飞书时暂不强制要求模型 Key
        llm_missing = set(settings.validate_llm())
        missing = [m for m in missing if m not in llm_missing]
        if missing:
            print("❌ 缺少必要配置，请先完善 .env 文件：")
            for item in missing:
                print(f"   - {item}")
            return 1

        print("🔧 正在自检并初始化飞书知识库多维表格与四本专题总册...")
        feishu = FeishuKnowledgeClient(settings)
        res = feishu.init_feishu_schema()
        print("✅ 飞书初始化完成！")
        print(f"   - 多维表格 app_token: {res['app_token']} / table_id: {res['table_id']}")
        if res["created_fields"]:
            print(f"   - 已自动补齐缺失字段：{', '.join(res['created_fields'])}")
        else:
            print("   - 多维表格字段已齐全，无需补齐。")
        print("   - 四本专题总册已就绪：")
        for cat, url in res["compendiums"].items():
            print(f"     * 【{cat}】{url}")
        print("   - 四本活体方法论总纲已就绪：")
        for cat, url in (res.get("playbooks") or {}).items():
            print(f"     * 【{cat}】{url}")
        return 0

    if args.synthesize:
        missing = settings.validate(require_feishu=True)
        if missing:
            print("❌ 缺少必要配置，请先完善 .env 文件：")
            for item in missing:
                print(f"   - {item}")
            return 1

        feishu = FeishuKnowledgeClient(settings)
        synthesizer = KnowledgeSynthesizer(settings, feishu)
        report = synthesizer.run_synthesis(trigger_reason="命令行手动触发")
        print("\n" + "=" * 60)
        print(format_synthesis_report_text(report))
        print("=" * 60)
        return 0

    if args.test_url:
        missing = settings.validate(require_feishu=not args.dry_run)
        if missing:
            print("❌ 缺少必要配置，请先完善 .env 文件：")
            for item in missing:
                print(f"   - {item}")
            return 1

        pipeline = DouyinToFeishuPipeline(settings, enable_feishu=not args.dry_run)
        outcome = pipeline.run(args.test_url, write_feishu=not args.dry_run)
        print("\n" + "=" * 60)
        print(format_feishu_reply(outcome))
        print("=" * 60)
        if outcome.analysis:
            print("\n结构化 JSON 详情：")
            print(json.dumps(outcome.analysis.model_dump(), ensure_ascii=False, indent=2))
        return 0

    # 默认模式：启动飞书长连接机器人
    missing = settings.validate(require_feishu=True)
    if missing:
        print("❌ 无法启动飞书机器人，请先在项目目录的 .env 中填好以下配置：")
        for item in missing:
            print(f"   - {item}")
        return 1

    bot = FeishuDouyinBot(settings)
    bot.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
