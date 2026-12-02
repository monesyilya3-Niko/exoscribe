"""空白正文不得产出「假成绩」（2026-12-01 实测缺陷）。

缺陷
----
三个评分入口的校验都写成 ``if not text``——空白字符串是真值，于是
``text="   "`` 会一路走到评分函数：

    writing_service.score(text="   ")      → 200，score 23（看起来像个成绩）
    quality_service.check(text="   ")      → 200，单章质检 24 分 FAIL
    quality_service.book(text="   ")       → 200，进入全书质检流程

用户或 Agent 粘错内容时拿到一个**看起来正常却毫无意义**的分数，而且
``details`` 里写着「章: (3 字)」，外人根本看不出这是空内容。
章节文件是空文件 / 只有换行时同样落进这个坑。

修法：入口统一用 ``strip()`` 判空白并 400；文件读入后再判一次。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

import _isolation  # noqa: E402

from novel_core import db, quality_service, writing_service  # noqa: E402
from novel_core.services import ServiceError  # noqa: E402

BLANKS = ("", "   ", "\n\n\t \r\n")


class TestBlankTextRejected(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="blank_score_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        db.init_schema()
        db.apply_migrations()

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    def test_writing_score_rejects_blank(self):
        for text in BLANKS:
            with self.assertRaises(ServiceError, msg=f"{text!r} 未被拒绝") as ctx:
                writing_service.score("voice:x", text=text)
            self.assertEqual(ctx.exception.code, 400)
            # 空串走「需要 text 或 chapter_path」，空白串走「正文为空」，
            # 两者都是 400 明确拒绝；非空串必须说明是空白内容。
            if text:
                self.assertIn("为空", str(ctx.exception))

    def test_writing_score_rejects_blank_file(self):
        fp = self._tmp / "blank.txt"
        fp.write_text("   \n\n", encoding="utf-8")
        with self.assertRaises(ServiceError) as ctx:
            writing_service.score("", chapter_path=str(fp))
        self.assertEqual(ctx.exception.code, 400)

    def test_single_chapter_check_rejects_blank(self):
        for text in BLANKS:
            with self.assertRaises(ServiceError, msg=f"{text!r} 未被拒绝"):
                quality_service.check(text=text)

    def test_book_quality_rejects_blank(self):
        for text in BLANKS:
            with self.assertRaises(ServiceError, msg=f"{text!r} 未被拒绝"):
                quality_service.book(text=text)

    def test_real_text_still_scored(self):
        """真实正文必须照常打分（不能把有效内容也拦掉）。"""
        text = ("雨停了三日，旧街石板缝里还汪着水。沈青砚推门进去，屋里很冷。\n\n"
                "“你来了。”老人没有回头。\n")
        res = quality_service.check(text=text)
        self.assertIsInstance(res, dict)
        self.assertTrue(res, "有效正文应返回非空结果")


if __name__ == "__main__":
    unittest.main()
