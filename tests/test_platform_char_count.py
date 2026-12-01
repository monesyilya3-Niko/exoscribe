"""平台合规判定的字数口径（2026-12-01 实测缺陷）。

缺陷
----
``check_chapter_compliance`` / ``diagnose_chapter`` 原先用 ``len(text)`` 判断
字数，把换行与缩进空白都计入。于是多敲空行就能把短章顶过平台下限：

    番茄下限 1500：len=1550（可见内容仅 1200）→ compliant=True
    Webnovel 下限 1200：len=1250（可见内容仅 942）→ compliant=True

平台侧按真实字数判，用户拿着"已合规"的稿子会被拒。

修法：统一走 ``platform_char_count``（去空白字符数），与导出/写作统计同一口径。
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


class TestPlatformCharCount(unittest.TestCase):
    def test_ignores_whitespace(self):
        text = "雨停了。\n\n  他推门进去。\n"
        self.assertEqual(platform_service.platform_char_count(text),
                         len("雨停了。他推门进去。"))
        self.assertLess(platform_service.platform_char_count(text), len(text))

    def test_empty(self):
        self.assertEqual(platform_service.platform_char_count(""), 0)
        self.assertEqual(platform_service.platform_char_count("  \n\t "), 0)


class TestComplianceUsesRealCharCount(unittest.TestCase):
    def test_newline_padding_cannot_fake_minimum(self):
        """用空行把 len 顶到下限之上，但真实字数不足 → 必须判不合规。"""
        for pid, p in platform_service.PLATFORMS.items():
            minimum = p["chapter_min_chars"]
            body = "雨停了三日。" * ((minimum - 100) // 7)
            padded = body + "\n" * (minimum - len(body) + 50)
            self.assertGreaterEqual(len(padded), minimum,
                                    "前置条件：裸长度应已达标")
            res = platform_service.check_chapter_compliance(pid, padded)
            self.assertFalse(
                res["compliant"],
                f"{pid}: 真实字数 {platform_service.platform_char_count(padded)} "
                f"< 下限 {minimum}，却被判合规（裸长度 {len(padded)}）")
            types = {i["type"] for i in res["issues"]}
            self.assertIn("word_count", types)

    def test_reported_char_count_is_real(self):
        text = "字" * 1200 + "\n" * 400
        res = platform_service.check_chapter_compliance("fanqie", text)
        self.assertEqual(res["char_count"], 1200,
                         "返回的 char_count 必须是去空白字数，否则前端显示与判定不一致")

    def test_boundaries(self):
        p = platform_service.PLATFORMS["fanqie"]
        cases = (
            (p["chapter_min_chars"], True, None),
            (p["chapter_min_chars"] - 1, False, "word_count"),
            (p["chapter_max_chars"], True, None),
            (p["chapter_max_chars"] + 1, True, "word_count"),  # 超上限只是 warning
        )
        for n, expect_ok, expect_issue in cases:
            res = platform_service.check_chapter_compliance("fanqie", "字" * n)
            self.assertEqual(res["compliant"], expect_ok, f"n={n}")
            if expect_issue:
                self.assertIn(expect_issue, {i["type"] for i in res["issues"]})

    def test_diagnose_reports_real_chars(self):
        """诊断也必须是同一口径（否则同一章在两个接口里字数不同）。"""
        text = "字" * 900 + "\n" * 600
        res = platform_service.diagnose_chapter("fanqie", text)
        self.assertEqual(res["char_count"], 900)

    def test_full_chapter_count_in_format(self):
        """格式化结果的字数也按去空白口径，与导出面板一致。"""
        content = "正文一段。\n\n又一段。" * 20
        res = platform_service.format_chapter("fanqie", 1, "第1章", content)
        self.assertEqual(res["content_char_count"],
                         platform_service.platform_char_count(content))


if __name__ == "__main__":
    unittest.main()
