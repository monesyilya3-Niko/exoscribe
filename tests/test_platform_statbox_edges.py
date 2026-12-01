"""平台工具的边界回归（2026-12-01 实测两处缺陷）。

缺陷 1：ASCII 属性面板只解析到标题行
------------------------------------
原实现用单条正则匹配方框，收尾字符类含 ``+``，于是**任意 ``+---+`` 分隔线
都被当成块结束边**。而「表头 + 分隔线 + 字段」正是最常见的属性面板画法：

    +-----------------+
    | Status Window   |
    +-----------------+   ← 老实现到此为止
    | STR: 18         |   ← 字段全丢
    +-----------------+

结果 ``fields`` 恒为空且无任何提示。改为逐行扫描后修复。

缺陷 2：Royal Road 空正文静默 200
---------------------------------
``/api/platform/royalroad/format`` 只校类型不校非空，传空 text（或把正文
错放进 content 字段）会返回 200 + 空 formatted——"成功"的空文稿最坏会被
直接贴给编辑。现与 ``/platform/format`` 统一为 400。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from novel_core import platform_service  # noqa: E402

ASCII_WITH_SEPARATOR = (
    "+-----------------+\n"
    "| Status Window   |\n"
    "+-----------------+\n"
    "| STR: 18         |\n"
    "| AGI: 22         |\n"
    "+-----------------+\n"
)

ASCII_FLAT = (
    "+------------------------------------+\n"
    "| Status: Carl                       |\n"
    "| Level: 42                          |\n"
    "+------------------------------------+\n"
)

UNICODE_BOX = (
    "┌──────────────┐\n"
    "│ 属性面板     │\n"
    "├──────────────┤\n"
    "│ 力量：18     │\n"
    "│ 敏捷：22     │\n"
    "└──────────────┘\n"
)


class TestAsciiStatBox(unittest.TestCase):
    def test_separator_rows_do_not_truncate_fields(self):
        boxes = platform_service.parse_stat_box(ASCII_WITH_SEPARATOR)
        self.assertEqual(len(boxes), 1)
        fields = boxes[0]["fields"]
        self.assertEqual(fields.get("STR"), "18",
                         f"分隔线之后的字段被丢了：{fields}")
        self.assertEqual(fields.get("AGI"), "22")

    def test_box_without_separator_still_works(self):
        boxes = platform_service.parse_stat_box(ASCII_FLAT)
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0]["fields"].get("Level"), "42")
        self.assertEqual(boxes[0]["title"], "Status Window")

    def test_unicode_box_with_separator(self):
        boxes = platform_service.parse_stat_box(UNICODE_BOX)
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0]["fields"].get("力量"), "18")
        self.assertEqual(boxes[0]["fields"].get("敏捷"), "22")

    def test_two_boxes_do_not_swallow_each_other(self):
        text = ASCII_WITH_SEPARATOR + "\n正文一句。\n\n" + ASCII_FLAT
        boxes = platform_service.parse_stat_box(text)
        self.assertEqual(len(boxes), 2, f"应识别 2 个面板，实际 {len(boxes)}")
        self.assertEqual(boxes[0]["fields"].get("STR"), "18")
        self.assertEqual(boxes[1]["fields"].get("Level"), "42")

    def test_box_spans_are_sane(self):
        boxes = platform_service.parse_stat_box(ASCII_WITH_SEPARATOR)
        box = boxes[0]
        self.assertLess(box["start"], box["end"])
        self.assertEqual(box["char_count"], box["end"] - box["start"])
        # raw_text 必须覆盖整块（含字段行），否则下游展示会缺内容
        self.assertIn("STR: 18", box["raw_text"])


class TestRoyalRoadEmptyText(unittest.TestCase):
    """空正文必须 400（与 /platform/format 同口径）。"""

    def test_empty_text_rejected(self):
        from novel_core.services import ServiceError
        from novel_desktop import router

        for text in ("", "   ", "\n\n  \t"):
            with self.assertRaises(ServiceError, msg=f"{text!r} 未被拒绝"):
                router._h_royalroad_format({}, {"title": "C1", "text": text})

    def test_non_empty_still_accepted(self):
        from novel_desktop import router

        payload = router._h_royalroad_format({}, {"title": "C1", "text": "正文一段。"})
        formatted = payload["data"]["formatted"]
        self.assertIn("正文一段。", formatted)


if __name__ == "__main__":
    unittest.main()
