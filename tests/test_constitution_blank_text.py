"""宪法/正典审查：空正文不得「默认合规 100 分」（2026-12-01 实测缺陷）。

缺陷
----
``check_constitution_compliance("")`` 直接返回：

    {"compliance_score": 100, "is_compliant": true,
     "violations": [], "summary": "文本为空，默认合规"}

于是 ``POST /api/essence/constitution/check`` 传空 body（或把正文放错字段名）
会拿到一个**绿色的「通过」**。调用方看到 is_compliant=true 就会认为已经过
宪法审查，最坏直接投稿。

与打分（writing_service.score）、质检（quality_service.check/book）统一为：
没有可审查内容就 400，不给假绿灯。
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

from novel_core import db, essence_service  # noqa: E402
from novel_core.services import ServiceError  # noqa: E402

BLANKS = ("", "   ", "\n\n\t \r\n")


class TestConstitutionBlankText(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="constitution_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        db.init_schema()
        db.apply_migrations()

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    def test_service_rejects_blank(self):
        for text in BLANKS:
            with self.assertRaises(ServiceError, msg=f"{text!r} 未被拒绝") as ctx:
                essence_service.check_constitution_compliance(text)
            self.assertEqual(ctx.exception.code, 400)
            self.assertIn("为空", str(ctx.exception))

    def test_service_rejects_none(self):
        with self.assertRaises(ServiceError) as ctx:
            essence_service.check_constitution_compliance(None)  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, 400)

    def test_route_rejects_blank_body(self):
        from novel_desktop import router

        for body in ({}, {"text": ""}, {"text": "   "}, {"content": "\n\t"}):
            with self.assertRaises(ServiceError, msg=f"{body!r} 未被拒绝"):
                router._h_essence_constitution_check({}, body)

    def test_real_text_still_reviewed(self):
        """正常正文必须照常出结论（不能把有效内容也拦掉）。"""
        good = "江春屿坐在长椅上，把围巾往上拉了拉。风穿过操场，落叶沙沙响着。"
        res = essence_service.check_constitution_compliance(good)
        self.assertTrue(res["is_compliant"])
        self.assertEqual(res["compliance_score"], 100)

        bad = "他心念一动，体内元婴飞快运转，一道灵气灌注双目。"
        res_bad = essence_service.check_constitution_compliance(bad)
        self.assertFalse(res_bad["is_compliant"])
        self.assertTrue(any(v["matched_term"] == "元婴" for v in res_bad["violations"]))


if __name__ == "__main__":
    unittest.main()
