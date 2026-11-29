"""统计不得被分页默认值截断（2026-11-29）。

缺陷
----
``asset_index.count_by_kind`` 要用「文件是否存在」校正计数，却调了
``db.list_asset_rows()``——那个函数默认 ``limit=50``。

于是校正只看得到按名字排序的前 50 行：真实库有 143 个资产，首页只报 50
（genre_pack 51→9、prose_card 48→9 断崖式缩水），而资产库列表照常显示 143。
**同一份数据在首页和资产库两个页面自相矛盾。**

分页是给「列表」用的；凡是**统计**都必须看全量。
修法：新增 ``db.all_asset_kind_paths()``（不分页、只取两列）供校正使用。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolation  # noqa: E402

from gui import asset_index, config, db, migrate  # noqa: E402


class TestCountsAreNotPaged(unittest.TestCase):
    N = 60  # 超过 list_asset_rows 的默认 limit=50

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="count_paging_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))
        db.init_schema()
        asset_index.index.invalidate()
        config.ASSETS_ROOT.mkdir(parents=True, exist_ok=True)
        # 隔离目录里资产目录叫 assets_root（生产叫 assets），而 resolve_rel_path
        # 只对 ssets/ 前缀特殊处理，隔离环境会回落到 ROOT_DIR。这里把解析
        # 桩成本地文件——本用例考的是「统计是否被分页截断」，不是路径解析。
        self._patch = mock.patch.object(
            migrate, 'resolve_rel_path',
            side_effect=lambda p: config.ASSETS_ROOT / Path(str(p)).name)
        self._patch.start()
        self.addCleanup(self._patch.stop)

        for i in range(self.N):
            # 用真实命名模式，让 infer_kind 判定为 voice（否则类型推断不出来）
            name = f"book{i:03d}-voice-card.json"
            (config.ASSETS_ROOT / name).write_text(
                json.dumps({"meta": {"title": name}}, ensure_ascii=False), encoding="utf-8")
            # 走生产路径建索引（与组装后 sync_asset 一致）
            self.assertTrue(migrate.sync_asset(config.ASSETS_ROOT / name),
                            f"索引 {name} 失败")

    def tearDown(self):
        db.close()
        asset_index.index.invalidate()
        self._iso.__exit__(None, None, None)

    def test_overview_counts_all_assets_not_just_first_page(self):
        ov = asset_index.index.get_overview()
        self.assertEqual(
            ov["assets_by_kind"].get("voice"), self.N,
            f"只统计到 {ov['assets_by_kind'].get('voice')} 个（应为 {self.N}）——"
            "统计被分页默认值截断了")
        self.assertEqual(ov["total_assets"], self.N,
                         f"total_assets={ov['total_assets']}，应为 {self.N}")

    def test_all_asset_kind_paths_is_unpaged(self):
        rows = db.all_asset_kind_paths()
        self.assertEqual(len(rows), self.N,
                         "all_asset_kind_paths 不该有分页上限")
        # 与分页查询对比，证明差异确实来自 limit
        self.assertEqual(len(db.list_asset_rows()), min(50, self.N),
                         "前置条件：list_asset_rows 默认 limit=50")

    def test_counts_match_library_total(self):
        """首页的资产数必须与资产库（同类资产的 total）一致。"""
        ov = asset_index.index.get_overview()
        listed = asset_index.index.list_assets("voice", limit=500)
        self.assertEqual(ov["assets_by_kind"].get("voice"), listed["total"],
                         "首页与资产库对同一批资产给出了不同的数")


if __name__ == "__main__":
    unittest.main()
