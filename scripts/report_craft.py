#!/usr/bin/env python3
"""
笔法深度分析报告生成器 — craft-card → 可交付 Markdown 报告

把 Pass5 产出的 craft-card JSON 转成人类可读的深度分析报告。
报告可直接用于：闲鱼卖"XX作者写作技法拆解"、自我学习、写作教学。

用法:
  python report_craft.py <craft-card.json> [--out report.md]
"""
import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT / "reports"

# 铁律二：报告字符数硬门槛（字符数口径）
MIN_REPORT_CHARS = 10000


def _technique_block(t: dict, idx: int) -> str:
    """单个技法 → Markdown 段落。兼容中文/英文字段名。"""
    if not isinstance(t, dict):
        return f"**{idx}. {t}**"
    lines = []
    name = t.get("name") or t.get("technique_name") or f"技法{idx}"
    lines.append(f"**{idx}. {name}**")
    desc = t.get("description") or t.get("example_in_text") or ""
    if desc:
        lines.append(f"- **手法**：{desc}")
    if t.get("effect"):
        lines.append(f"- **效果**：{t['effect']}")
    skeleton = t.get("skeleton") or t.get("abstract_pattern") or ""
    if skeleton:
        lines.append(f"- **可复用骨架**：`{skeleton}`")
    anti = t.get("anti_pattern") or t.get("反例") or t.get("counter_example") or ""
    if anti:
        lines.append(f"- **反例**（该作者不会这么写）：{anti}")
    # === 渲染 deep_analysis 7 段（铁律二：深度字段是万字报告的主要来源）===
    da = t.get("deep_analysis")
    if not isinstance(da, dict):
        da = {}
    for field, label in [
        ("reader_psychology", "读者心理机制"),
        ("execution_steps", "执行步骤"),
        ("applicable_scene", "适用场景"),
        ("usage_boundary", "使用边界"),
        ("intensity_control", "强度控制"),
        ("combo_patterns", "组合套路"),
        ("migration_checklist", "迁移清单"),
    ]:
        v = da.get(field)
        if v:
            lines.append(f"- **{label}**：{v}")
    return "\n".join(lines)


def _dimension_section(dim_key: str, dim_data, dim_label: str) -> str:
    """单个技法维度 → Markdown 章节。兼容 dict 和 list 两种格式。"""
    if not dim_data or not isinstance(dim_data, (dict, list)):
        return ""
    # 兼容：dim_data 可能是 list（直接技法数组）或 dict（{techniques: [...]}）
    if isinstance(dim_data, list):
        techniques = [t for t in dim_data if isinstance(t, dict)]
        if not techniques:
            return ""
    else:
        raw_techs = dim_data.get("techniques")
        techniques = [t for t in raw_techs if isinstance(t, dict)] if isinstance(raw_techs, list) else []
    lines = [f"### {dim_label}\n"]
    if techniques:
        for i, t in enumerate(techniques, 1):
            lines.append(_technique_block(t, i))
            lines.append("")
    # 维度特有字段（仅 dict 格式有）
    if isinstance(dim_data, list):
        return "\n".join(lines)
    for key, label in [
        ("buried_payoff_ratio", "伏笔回收率"),
        ("note", "备注"),
        ("suspense_maintenance", "悬念维持手法"),
        ("info_asymmetry", "信息差运用"),
        ("dominant_style", "主要风格"),
        ("peak_valley_pattern", "张力起伏模式"),
        ("subtext_ratio", "潜台词占比"),
        ("tempo_shift_triggers", "节奏切换触发条件"),
        ("dominant_sense", "最常用感官"),
        ("rare_sense_usage", "罕见感官用法"),
    ]:
        val = dim_data.get(key)
        if val is not None:
            if (
                isinstance(val, float)
                and not isinstance(val, bool)
                and math.isfinite(val)
                and (0.0 <= val <= 1.0 or "ratio" in key or "rate" in key)
            ):
                lines.append(f"- **{label}**：{val:.0%}")
            else:
                lines.append(f"- **{label}**：{val}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def _is_finite_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def render_craft_report(craft: dict) -> str:
    """craft-card JSON → 完整 Markdown 报告。"""
    if not isinstance(craft, dict):
        craft = {}
    meta = craft.get("meta") if isinstance(craft.get("meta"), dict) else {}
    analysis = craft.get("craft_analysis") if isinstance(craft.get("craft_analysis"), dict) else {}
    summary = craft.get("craft_summary") if isinstance(craft.get("craft_summary"), dict) else {}

    title = meta.get("source_title") or "未知作品"
    author = meta.get("author") or "未知"
    genre = meta.get("genre") or ""
    platform = meta.get("platform") or ""
    raw_conf = meta.get("confidence", 0)
    conf_val = float(raw_conf) if _is_finite_num(raw_conf) else 0.0
    raw_chapters = meta.get("sample_chapters")
    if isinstance(raw_chapters, list):
        chapter_count = len(raw_chapters)
    elif isinstance(raw_chapters, int) and not isinstance(raw_chapters, bool) and raw_chapters >= 0:
        chapter_count = raw_chapters
    else:
        chapter_count = 0
    raw_words = meta.get("total_sample_words", 0)
    words = int(raw_words) if _is_finite_num(raw_words) else 0

    lines = [
        f"# 《{title}》写作技法深度拆解报告",
        "",
        f"> **作者**：{author}",
        f"> **题材**：{genre} · **平台**：{platform}",
        f"> **分析样本**：{chapter_count} 章（{words:,} 字）",
        f"> **置信度**：{conf_val:.0%}",
        f"> **生成时间**：{meta.get('extracted_at') or '未知'}",
        "",
        "---",
        "",
        "## 技法总览",
        "",
    ]

    # 总览
    top3 = summary.get("top_3_strengths")
    if isinstance(top3, list) and top3:
        lines.append("### 最强技法 TOP 3")
        for i, s in enumerate(top3, 1):
            lines.append(f"{i}. {s}")
        lines.append("")

    uniq = summary.get("unique_techniques")
    if isinstance(uniq, list) and uniq:
        lines.append("### 该作者独有技法")
        for t in uniq:
            lines.append(f"- {t}")
        lines.append("")

    reusable = summary.get("reusable_patterns")
    if isinstance(reusable, list) and reusable:
        lines.append("### 最值得学习复用的模式")
        for p in reusable:
            lines.append(f"- {p}")
        lines.append("")

    lines.append("---")
    lines.append("")

    # 10 维深度拆解
    DIMENSIONS = [
        ("foreshadowing", "伏笔技法"),
        ("information_release", "信息释放技法"),
        ("pov_control", "视角控制技法"),
        ("scene_transition", "场景转换技法"),
        ("tension_building", "张力构建技法"),
        ("dialogue_craft", "对话技法"),
        ("rhythm_control", "节奏控制技法"),
        ("sensory_craft", "感官运用技法"),
        ("narrative_engine", "叙事引擎"),
        ("emotional_algorithm", "情感算法"),
    ]

    lines.append(f"## {len(DIMENSIONS)} 维技法深度拆解\n")
    for dim_key, dim_label in DIMENSIONS:
        section = _dimension_section(dim_key, analysis.get(dim_key, {}), dim_label)
        if section:
            lines.append(section)
            lines.append("---")
            lines.append("")

    # 免责声明
    lines.extend([
        "",
        "---",
        "",
        "> 本报告由 novel-lab 拆书引擎 Pass5 笔法分析模块自动生成。",
        "> 所有技法骨架均为抽象模式，不含原文引用，可安全用于写作参考。",
        "> 重要创作决策请结合原文精读和专业编辑意见。",
    ])

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="craft-card → 可交付 Markdown 报告")
    parser.add_argument("craft_card", help="craft-card JSON 文件路径")
    parser.add_argument("--out", help="输出 Markdown 文件路径（默认 reports/<书名>-笔法分析.md）")
    args = parser.parse_args(argv)

    craft_path = Path(args.craft_card)
    if not craft_path.exists():
        print(f"✗ 文件不存在: {craft_path}", file=sys.stderr)
        return 1

    craft = json.loads(craft_path.read_text(encoding="utf-8-sig"))
    report = render_craft_report(craft)

    if args.out:
        out_path = Path(args.out)
    else:
        meta_obj = craft.get("meta") if isinstance(craft, dict) and isinstance(craft.get("meta"), dict) else {}
        title = meta_obj.get("source_title") or "unknown"
        out_path = REPORTS_DIR / f"{title}-笔法分析.md"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    print(f"✓ 报告已生成: {out_path}")

    # 铁律二：笔法分析单份字数提示（硬闸是 novel.py 分析 的合计校验）
    if len(report) < MIN_REPORT_CHARS:
        print(f"⚠ 笔法分析单份字数 {len(report)} < {MIN_REPORT_CHARS}，"
              f"合计硬校验在 novel.py 分析（check_combined_report_length）")

    return 0


if __name__ == "__main__":
    sys.exit(main())
