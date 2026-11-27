"""源文件已丢失的书：错误提示必须说清是「源文件没了」，而不是「未导入」。

2026-11-27 实测缺陷
-------------------
``_BOOKS`` 是 LRU（_BOOKS_MAX=3）。被淘汰的书靠 ``source_path`` 透明重载，
源文件早就没了的书重载必然失败，``_books_get`` 返回 None，
``_get_book_or_raise`` 于是抛「未导入（请先 import）」。

可这本书**明明在资产库里**——列表里还标着「源文件丢失」。
用户照提示去重新 import，只会多出一本重复书。

判据：库里确实有这本书（books 表有行）但源文件不存在时，错误信息
必须包含「源文件已丢失」，且**不得**包含「未导入」。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import _isolation  # noqa: E402


class TestMissingSourceMessage(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="nl-missing-src-")
        self._ctx = _isolation.isolate_paths(Path(self._tmp))
        self._ctx.__enter__()
        from gui import db, services
        self.db = db
        self.services = services
        db.init_schema()
        # 造一本源文件已删除的书
        src = Path(self._tmp) / "会被删掉的书.txt"
        src.write_text("第1章 起\n\n雨停了。\n\n第2章 承\n\n门开着。\n", encoding="utf-8")
        self.book_id = services.import_book(str(src))["book_id"]
        self.src = src
        src.unlink()
        # 模拟 LRU 淘汰：清空内存缓存，逼它走透明重载
        with services._books_lock:
            services._BOOKS.pop(self.book_id, None)

    def tearDown(self):
        try:
            self._ctx.__exit__(None, None, None)
        finally:
            _isolation.remove_tree(Path(self._tmp))

    def test_message_says_source_missing_not_not_imported(self):
        err = None
        try:
            self.services._get_book_or_raise(self.book_id)
        except Exception as exc:  # noqa: BLE001 - 就是要看它抛什么
            err = exc
        self.assertIsNotNone(err, "应当抛错")
        msg = str(err)
        self.assertIn("源文件已丢失", msg,
                      f"提示没说清是源文件丢失，用户会被引去重新导入：{msg}")
        self.assertNotIn("未导入", msg,
                         f"书明明在库里，不该说「未导入」：{msg}")

    def test_hint_is_none_when_source_exists(self):
        """源文件还在时不得误报——这是防误伤的反向守卫。"""
        self.src.write_text("第1章 起\n\n雨停了。\n", encoding="utf-8")
        self.assertIsNone(self.services._missing_source_hint(self.book_id))

    def test_unknown_book_keeps_original_message(self):
        """真正不存在的书仍报「未导入」，别把两种情形混为一谈。"""
        err = None
        try:
            self.services._get_book_or_raise("根本没这本书-zzz")
        except Exception as exc:  # noqa: BLE001
            err = exc
        self.assertIsNotNone(err)
        self.assertIn("未导入", str(err))


if __name__ == "__main__":
    unittest.main()
