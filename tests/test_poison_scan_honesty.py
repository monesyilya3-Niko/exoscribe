"""毒点扫描的诚实性守卫（2026-12-01 实测两处缺陷）。

缺陷 1：超长正文静默截断却报「安全」
------------------------------------
``check_poison`` 只扫描前 ``MAX_SCAN_LINES``（10000）行，但返回结果里
**没有任何截断信息**。实测把毒点放在第 10051 行：

    score=0  verdict="安全：未发现明显弃坑毒点，行文节奏舒畅"

一本 30 万字长篇行数动辄上万，用户会拿到一个自信的错误结论。

缺陷 2：纯空白文本被报「安全」
------------------------------
只有空串走「文本为空」分支，纯空白落到扫描流程 → 得到
「安全：未发现明显弃坑毒点」——把「没内容」谎报成「没问题」。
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

from novel_core import poison_checker  # noqa: E402

POISON_LINE = "他跪在地上，扇了自己两个耳光。"


class TestPoisonTruncation(unittest.TestCase):
    def test_truncation_is_reported(self):
        """毒点落在扫描窗口之外时，结论必须标明不完整。"""
        lines = ["他继续赶路。"] * (poison_checker.MAX_SCAN_LINES + 50)
        lines.append(POISON_LINE)
        res = poison_checker.check_poison("\n".join(lines))

        self.assertTrue(res["truncated"], "超长文本未标记 truncated")
        self.assertEqual(res["scanned_lines"], poison_checker.MAX_SCAN_LINES)
        self.assertEqual(res["total_lines"], len(lines))
        self.assertIn("不完整", res["verdict"],
                      f"截断时结论必须说明不完整，实际：{res['verdict']!r}")
        self.assertIn(str(res["total_lines"]), res["verdict"])

    def test_short_text_is_not_truncated(self):
        res = poison_checker.check_poison(POISON_LINE)
        self.assertFalse(res["truncated"])
        self.assertEqual(res["scanned_lines"], 1)
        self.assertEqual(res["total_lines"], 1)
        self.assertNotIn("不完整", res["verdict"])
        self.assertEqual(res["score"], 25)

    def test_exactly_at_limit_is_not_truncated(self):
        lines = ["他继续赶路。"] * poison_checker.MAX_SCAN_LINES
        res = poison_checker.check_poison("\n".join(lines))
        self.assertFalse(res["truncated"], "恰好等于上限不该算截断")
        self.assertEqual(res["scanned_lines"], poison_checker.MAX_SCAN_LINES)


class TestPoisonEmptyText(unittest.TestCase):
    def test_whitespace_only_is_empty_not_safe(self):
        for text in ("", "   ", "\n\n\t  \r\n"):
            res = poison_checker.check_poison(text)
            self.assertEqual(res["score"], 0)
            self.assertIn("文本为空", res["verdict"],
                          f"{text!r} 应报「文本为空」，实际 {res['verdict']!r}")
            self.assertNotIn("安全", res["verdict"],
                             f"{text!r} 被谎报成「安全」")
            self.assertEqual(res["scanned_lines"], 0)
            self.assertFalse(res["truncated"])

    def test_real_clean_text_is_still_safe(self):
        res = poison_checker.check_poison("他推门进去，雨声灌了进来。" * 20)
        self.assertIn("安全", res["verdict"])
        self.assertEqual(res["total_issues"], 0)


if __name__ == "__main__":
    unittest.main()
