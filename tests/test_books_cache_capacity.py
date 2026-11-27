"""书籍 LRU 缓存容量：容量内不得发生磁盘重载（2026-11-27）。

背景：``_BOOKS_MAX`` 曾是 3。用户库里书多于 3 本时，每次访问被淘汰的那本
都要重读文件 + 重新切章。实测（300 章 / 63KB）：抖动态每次 62–64ms，
按线性推算 1MB 的书约 1 秒——换着看几本书就会明显卡。

内存侧完全不是问题：缓存里存的就是正文字符串本身，300 章的书约 0.08MB。

这条用例守的是**行为**而不是数字：容量内的书反复访问，不得触发磁盘重载。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import _isolation  # noqa: E402


class TestBooksCacheCapacity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="nl-books-lru-")
        self._ctx = _isolation.isolate_paths(Path(self._tmp))
        self._ctx.__enter__()
        from gui import db, services
        self.db = db
        self.services = services
        db.init_schema()
        with services._books_lock:
            services._BOOKS.clear()
            services._BOOK_INDEX.clear()

    def tearDown(self):
        try:
            with self.services._books_lock:
                self.services._BOOKS.clear()
                self.services._BOOK_INDEX.clear()
            self._ctx.__exit__(None, None, None)
        finally:
            _isolation.remove_tree(Path(self._tmp))

    def _import(self, tag: str) -> str:
        fp = Path(self._tmp) / f"缓存容量-{tag}.txt"
        fp.write_text("第1章 起\n\n雨停了。\n\n第2章 承\n\n门开着。\n", encoding="utf-8")
        return self.services.import_book(str(fp))["book_id"]

    def test_capacity_covers_a_normal_library(self):
        """容量得能装下常见个人书库（≥8 本），否则一定抖。"""
        self.assertGreaterEqual(
            self.services._BOOKS_MAX, 8,
            "缓存上限太小：书比它多时每次换书都要重读整本（实测 63KB 就要 62ms）")

    def test_no_disk_reload_within_capacity(self):
        """容量内的书反复访问，不得重读磁盘。"""
        n = min(self.services._BOOKS_MAX, 6)
        ids = [self._import(str(i)) for i in range(n)]

        # 先把所有书读一遍（此时才可能发生加载）
        for bid in ids:
            self.assertIsNotNone(self.services._books_get(bid))

        # 之后的反复访问必须是纯内存命中
        with mock.patch.object(self.services, "_load_book_from_disk",
                               side_effect=AssertionError("容量内不应重读磁盘")):
            for _ in range(3):
                for bid in ids:
                    self.assertIsNotNone(self.services._books_get(bid))

    def test_eviction_beyond_capacity_still_reloads(self):
        """超出容量仍能靠源文件透明重载——淘汰不等于丢失。"""
        n = self.services._BOOKS_MAX + 1
        ids = [self._import(str(i)) for i in range(n)]
        # 第一本已被淘汰，但源文件还在，应能重载回来
        self.assertIsNotNone(self.services._books_get(ids[0]))


if __name__ == "__main__":
    unittest.main()
