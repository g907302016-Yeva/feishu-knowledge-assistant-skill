#!/usr/bin/env python3
"""个人实战经验库（01_我的实战经验库）安全原子入库工具。

用途：
仅在项目/视频完工复盘、且经用户明确确认草案后调用。
本脚本会自动完成：
1. 备份当前经验文件历史快照至 data/experience_snapshots/（防误改丢失）；
2. 瞬时解锁本地认知库 -> 写入确认后的增量更新 -> 刷新 INDEX.md 实时统计；
3. 在 finally 中强制重新锁回 chmod 555 / 444 只读硬锁，绝不触碰 02_外部参考库_飞书自动同步/。
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import DATA_DIR, Settings
from src.feishu_client import PLAYBOOK_META, FeishuKnowledgeClient
from src.knowledge_synthesizer import (
    EXPERIENCE_SUBDIR,
    KnowledgeSynthesizer,
    atomic_vault_write,
    render_experience_starter_md,
    scan_experience_vault,
)

SECTION_META = {
    "rule": {"heading_kw": "生效铁律", "prefix": "E", "date_label": "验证日期"},
    "redline": {"heading_kw": "避坑红线", "prefix": "B", "date_label": "踩坑日期"},
    "hypothesis": {"heading_kw": "待验证假设", "prefix": "T", "date_label": "立项日期"},
}


def _validate_md_basename(filename: str) -> str:
    clean = (filename or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise ValueError(f"非法文件名：{filename!r}（只允许单个 .md 文件名）")
    if not clean.endswith(".md"):
        clean += ".md"
    return clean


def _snapshot_file(target_file: Path) -> Path | None:
    if not target_file.exists():
        return None
    snap_dir = DATA_DIR / "experience_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    snap_path = snap_dir / f"{target_file.stem}_{ts}.md"
    shutil.copy2(target_file, snap_path)
    snaps = sorted(snap_dir.glob("*.md"))
    for old in snaps[:-50]:
        try:
            old.unlink()
        except OSError:
            pass
    return snap_path


def _next_entry_code(text: str, prefix: str) -> str:
    """计算某分区下一个递增编号（跳过 HTML 模板注释，确保首条记录从 01 开始）。"""
    cleaned = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    nums = [int(m.group(1)) for m in re.finditer(rf"\[{prefix}(\d+)\]", cleaned)]
    nxt = (max(nums) + 1) if nums else 1
    return f"{prefix}{nxt:02d}"


def _insert_entry_into_markdown(
    text: str,
    section_key: str,
    title: str,
    content: str,
    source_project: str,
) -> tuple[str, str]:
    meta = SECTION_META[section_key]
    code = _next_entry_code(text, meta["prefix"])
    today = datetime.now().strftime("%Y-%m-%d")
    src_part = f"｜来源项目：{source_project}" if source_project else ""
    new_line = f"- **[{code}] {title.strip()}**（{meta['date_label']}：{today}{src_part}）：{content.strip()}"

    lines = text.splitlines()
    target_idx = -1
    next_sec_idx = len(lines)
    for i, raw in enumerate(lines):
        if raw.startswith("## ") and meta["heading_kw"] in raw:
            target_idx = i
            for j in range(i + 1, len(lines)):
                if lines[j].startswith("## "):
                    next_sec_idx = j
                    break
            break

    if target_idx < 0:
        raise RuntimeError(f"目标文件中未找到包含「{meta['heading_kw']}」的二级标题分区。")

    sec_body = lines[target_idx + 1 : next_sec_idx]
    cleaned_body = [ln for ln in sec_body if not re.fullmatch(r"_（.*?）_", ln.strip())]
    while cleaned_body and cleaned_body[-1].strip() == "":
        cleaned_body.pop()
    cleaned_body.append(new_line)
    cleaned_body.append("")

    updated_lines = lines[: target_idx + 1] + cleaned_body + lines[next_sec_idx:]

    log_line = f"- `{today}` 新增 [{code}] {title.strip()}（归入{meta['heading_kw']}）"
    log_idx = -1
    for i, raw in enumerate(updated_lines):
        if raw.startswith("## ") and "演进日志" in raw:
            log_idx = i
            break
    if log_idx >= 0:
        insert_pos = log_idx + 1
        while insert_pos < len(updated_lines) and updated_lines[insert_pos].strip() == "":
            insert_pos += 1
        updated_lines.insert(insert_pos, log_line)
    else:
        updated_lines.extend(["", "## 📜 实战复盘演进日志", "", log_line])

    return "\n".join(updated_lines).rstrip() + "\n", code


def _refresh_index(settings: Settings) -> None:
    feishu = FeishuKnowledgeClient(settings)
    synth = KnowledgeSynthesizer(settings, feishu)
    cached_urls: dict[str, str] = {}
    for dom, pmeta in PLAYBOOK_META.items():
        cached = feishu.state.get(pmeta["state_key"])
        if isinstance(cached, dict) and cached.get("url"):
            cached_urls[dom] = cached["url"]

    with atomic_vault_write(settings.local_vault_dir) as vdir:
        exp_dir = vdir / EXPERIENCE_SUBDIR
        (vdir / "INDEX.md").write_text(
            synth._render_local_index_md(cached_urls, exp_dir),
            encoding="utf-8",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="个人实战经验库安全原子更新工具")
    parser.add_argument("--list", action="store_true", help="查看当前实战经验库全部题材文件与统计")
    parser.add_argument("--new-genre", type=str, default="", help="新增题材文件名（如 题材_人物访谈.md）")
    parser.add_argument("--scope", type=str, default="", help="配合 --new-genre 使用：说明该题材适用范围")
    parser.add_argument("--file", type=str, default="", help="目标经验文件名（如 00_通用铁律.md 或 题材_口播解说.md）")
    parser.add_argument(
        "--section",
        choices=["rule", "redline", "hypothesis"],
        default="",
        help="写入分区：rule=生效铁律, redline=避坑红线, hypothesis=待验证假设",
    )
    parser.add_argument("--title", type=str, default="", help="经验条目标题")
    parser.add_argument("--content", type=str, default="", help="经验条目详细内容")
    parser.add_argument("--source", type=str, default="", help="来源项目/视频名称")
    parser.add_argument("--replace-from", type=str, default="", help="用整理好的整份 Markdown 文件替换目标经验文件（自动先留快照）")
    args = parser.parse_args()

    settings = Settings.load()
    vault_dir = settings.local_vault_dir
    exp_dir = vault_dir / EXPERIENCE_SUBDIR

    if args.list:
        items = scan_experience_vault(exp_dir)
        print(f"📂 实战经验库：{exp_dir}（共 {len(items)} 个文件）")
        for it in items:
            print(
                f"  - {it['filename']} | ✅ 铁律 {it['rules']} / 🚫 红线 {it['redlines']} / 🧪 待验证 {it['hypotheses']}"
            )
        return 0

    if args.new_genre:
        fname = _validate_md_basename(args.new_genre)
        title = fname.replace(".md", "").replace("题材_", "").replace("专项_", "") + "实战经验"
        scope = args.scope.strip() or f"做【{title}】相关项目/视频时必读"
        with atomic_vault_write(vault_dir) as vdir:
            ed = vdir / EXPERIENCE_SUBDIR
            ed.mkdir(parents=True, exist_ok=True)
            target = ed / fname
            if target.exists():
                print(f"ℹ️ 文件已存在，未覆盖：{target}")
                return 0
            target.write_text(render_experience_starter_md(title, scope), encoding="utf-8")
        _refresh_index(settings)
        print(f"✅ 已新建题材经验文件并重新锁定只读：{exp_dir / fname}")
        return 0

    if args.file and args.replace_from:
        fname = _validate_md_basename(args.file)
        src_path = Path(args.replace_from).expanduser()
        if not src_path.exists():
            print(f"❌ 找不到源文件：{src_path}")
            return 1
        new_text = src_path.read_text(encoding="utf-8")
        with atomic_vault_write(vault_dir) as vdir:
            ed = vdir / EXPERIENCE_SUBDIR
            ed.mkdir(parents=True, exist_ok=True)
            target = ed / fname
            snap = _snapshot_file(target)
            target.write_text(new_text, encoding="utf-8")
        _refresh_index(settings)
        print(f"✅ 已原子更新 {exp_dir / fname} 并重新锁定只读（历史快照：{snap or '首次创建'}）")
        return 0

    if args.file and args.section and args.title and args.content:
        fname = _validate_md_basename(args.file)
        with atomic_vault_write(vault_dir) as vdir:
            ed = vdir / EXPERIENCE_SUBDIR
            ed.mkdir(parents=True, exist_ok=True)
            target = ed / fname
            if not target.exists():
                raise FileNotFoundError(f"经验文件不存在：{target}（可先用 --new-genre 创建）")
            snap = _snapshot_file(target)
            old_text = target.read_text(encoding="utf-8")
            updated_text, code = _insert_entry_into_markdown(
                old_text,
                section_key=args.section,
                title=args.title,
                content=args.content,
                source_project=args.source,
            )
            target.write_text(updated_text, encoding="utf-8")
        _refresh_index(settings)
        print(f"✅ 已写入 [{code}] 至 {exp_dir / fname} 并重新锁定只读（历史快照：{snap}）")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
