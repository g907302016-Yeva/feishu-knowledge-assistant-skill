"""飞书三巨头自动化系统主入口（知识助理 + 文案拉片 + 工具灵感，支持 Gemini / DeepSeek 双引擎）。"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from src.bot import FeishuDouyinBot
from src.config import LOGS_DIR, Settings
from src.douyin_parser import extract_douyin_url, fetch_douyin_media
from src.feishu_client import FeishuKnowledgeClient
from src.knowledge_synthesizer import KnowledgeSynthesizer, format_synthesis_report_text
from src.lapian_bot import FeishuLapianBot
from src.pipeline import DouyinToFeishuPipeline, format_feishu_reply
from src.tool_analyzer import ToolAnalyzer
from src.tool_bot import FeishuToolBot, ToolBitableClient, format_tool_reply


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
        description="飞书三巨头自动化系统：知识助理（四维归档+定期内化+冲突仲裁）/ 文案拉片（账号合集合并8维拆解）/ 工具灵感（联网实测+GIF+思路扩展）"
    )
    parser.add_argument(
        "--mode",
        choices=["knowledge", "lapian", "tool"],
        default="knowledge",
        help="运行模式：knowledge=知识助理（默认）；lapian=文案拉片（零视频留存、账号/合集合并8维拆解）；tool=工具灵感（联网核实+GIF+夯拉打分表）",
    )
    parser.add_argument(
        "--init-feishu",
        action="store_true",
        help="一键校验/补齐知识库多维表格字段，并在知识库自动创建四本专题总册与四本活体方法论总纲",
    )
    parser.add_argument(
        "--init-tool-table",
        action="store_true",
        help="一键初始化或升级独立《工具灵感表》（自动建表并补齐 18 个字段与实测打分选项）",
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
        help="端到端测试一条链接走「知识助理」流水线（默认写入飞书，配合 --dry-run 可仅打印结果）",
    )
    parser.add_argument(
        "--test-tool-url",
        type=str,
        default="",
        help="端到端测试一条链接走「工具灵感」流水线（提字幕+联网/HTTP实测+截取GIF，配合 --dry-run 不入表）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="配合 --test-url 或 --test-tool-url 使用：仅解析并调用模型输出拆解结果，不写入飞书",
    )
    args = parser.parse_args()

    log_map = {
        "knowledge": "bot.log",
        "lapian": "lapian_bot.log",
        "tool": "tool_bot.log",
    }
    setup_logging(log_map.get(args.mode, "bot.log"))

    settings = Settings.load()

    if args.init_tool_table:
        if not (settings.tool_bitable_url or settings.feishu_bitable_url):
            print("❌ 请先在 .env 中填写 TOOL_BITABLE_URL（或 FEISHU_BITABLE_URL）")
            return 1
        client = ToolBitableClient(settings)
        app_token, table_id, table_url = client.ensure_tool_table()
        print("✅ 《工具灵感表》已初始化/升级完成（18 列完整结构）！")
        print(f"   - app_token: {app_token}")
        print(f"   - table_id:  {table_id}")
        print(f"   - 表格链接:  {table_url}")
        return 0

    if args.test_tool_url:
        missing_llm = settings.validate_llm()
        if missing_llm:
            print("❌ 缺少模型配置，请先完善 .env：")
            for item in missing_llm:
                print(f"   - {item}")
            return 1
        url = extract_douyin_url(args.test_tool_url) or args.test_tool_url.strip()
        media = fetch_douyin_media(url, max_video_mb=settings.max_video_mb)
        result = None
        try:
            analyzer = ToolAnalyzer(settings)
            result = analyzer.analyze_tool_video(media, source_url=url)
            table_url = "（dry-run 未写入飞书）"
            if not args.dry_run:
                bitable = ToolBitableClient(settings)
                _, table_url = bitable.insert_tools(result)
            print("\n" + "=" * 60)
            print(format_tool_reply(result, table_url))
            print("=" * 60)
            return 0
        finally:
            if result:
                result.cleanup_gifs()
            media.cleanup()

    if args.mode == "tool":
        missing_llm = settings.validate_llm()
        if missing_llm or not settings.tool_feishu_app_id or not settings.tool_feishu_app_secret:
            print("❌ 无法启动「工具灵感」机器人，请检查 .env 中的模型 API Key 与 TOOL_FEISHU_APP_ID / TOOL_FEISHU_APP_SECRET")
            for item in missing_llm:
                print(f"   - {item}")
            return 1
        tool_bot = FeishuToolBot(settings)
        tool_bot.start()
        return 0

    if args.mode == "lapian":
        missing_llm = settings.validate_llm()
        if missing_llm or not settings.lapian_feishu_app_id or not settings.lapian_feishu_app_secret:
            print("❌ 无法启动「文案拉片」机器人，请检查 .env 中的模型 API Key 与 LAPIAN_FEISHU_APP_ID / LAPIAN_FEISHU_APP_SECRET")
            for item in missing_llm:
                print(f"   - {item}")
            return 1
        lapian_bot = FeishuLapianBot(settings)
        lapian_bot.start()
        return 0

    if args.init_feishu:
        missing = settings.validate(require_feishu=True)
        llm_missing = set(settings.validate_llm())
        missing = [m for m in missing if m not in llm_missing]
        if missing:
            print("❌ 缺少必要配置，请先完善 .env 文件：")
            for item in missing:
                print(f"   - {item}")
            return 1

        print("🔧 正在自检并初始化飞书知识库多维表格、四本专题总册与四本活体方法论总纲...")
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

    # 默认模式：启动飞书知识助理长连接机器人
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
