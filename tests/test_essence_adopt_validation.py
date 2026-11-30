"""精华库反哺的目标语义校验（2026-11-29）。

实测缺陷
--------
`adopt_asset_to_project` 不做任何类型校验：把 trope（高潮爆点模型）转成
「人物卡」，会在写作工坊里生成一个名为
    《书》高潮爆点与爽点波峰模型
的"角色"——语义完全错误的脏记录，且会一路进入后续生成用的上下文。

另外旧实现对未知 target_kind 会**静默落到 note 分支**（末尾 else），
调用方以为转成了大纲、实际拿到便签。

现在：
  · 未知目标 → 400，并列出可选值
  · 类别与目标不匹配 → 400，说明可选目标
  · 匹配 → 正常写入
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

import _isolation  # noqa: E402

from gui import db, essence_service  # noqa: E402
from gui.services import ServiceError  # noqa: E402

CHAPTER = "“你来了。”老人没有回头。\n“我来了。”林渊把刀放在桌上。\n"
TEXT = "\n\n".join(f"第{i}章 节\n\n" + CHAPTER * 4 for i in range(1, 4))


class TestAdoptTargetValidation(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="adopt_qa_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))
        db.init_schema()
        db.apply_migrations()  # essence_* 表在 0003 迁移里创建
        essence_service.create_or_update_book(
            book_id="adopt-book", title="反哺测试书", genre="xianxia",
            platform="qidian", total_chapters=3, total_chars=len(TEXT),
        )
        self.result = essence_service.extract_macro_essence(
            TEXT, "反哺测试书", genre="xianxia", platform="qidian")
        # 建资产
        for a in self.result["suggestedAssets"]:
            essence_service.create_asset(
                book_id="adopt-book", category=a["category"], title=a["title"],
                summary=a.get("summary") or "", content=a.get("content") or "",
            )
        self.assets = essence_service.list_assets(book_id="adopt-book")

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)

    def _asset(self, category: str) -> dict:
        for a in self.assets:
            if (a.get("category") or a.get("kind")) == category:
                return a
        self.skipTest(f"没有 {category} 类资产")
        raise AssertionError  # pragma: no cover

    def test_semantically_wrong_target_is_rejected(self):
        trope = self._asset("trope")
        with self.assertRaises(ServiceError) as ctx:
            essence_service.adopt_asset_to_project(
                trope["id"], "目标项目", target_kind="character")
        self.assertEqual(ctx.exception.code, 400)
        self.assertIn("不能转入人物卡", str(ctx.exception))

    def test_matching_target_is_accepted(self):
        persona = self._asset("persona")
        res = essence_service.adopt_asset_to_project(
            persona["id"], "目标项目", target_kind="character")
        self.assertTrue(res["adopted"])
        self.assertEqual(res["target_kind"], "character")

    def test_unknown_target_is_rejected_not_silently_noted(self):
        """旧实现会把未知目标静默当成便签，调用方毫不知情。"""
        trope = self._asset("trope")
        with self.assertRaises(ServiceError) as ctx:
            essence_service.adopt_asset_to_project(
                trope["id"], "目标项目", target_kind="garbage")
        self.assertEqual(ctx.exception.code, 400)
        self.assertIn("未知的反哺目标", str(ctx.exception))

    def test_book_adopt_still_works(self):
        """整本反哺按类别自动选目标，不能被新校验挡住。"""
        res = essence_service.adopt_book_to_project("adopt-book", "整本项目")
        self.assertTrue(res["adopted"])
        self.assertGreaterEqual(res["total_adopted"], 1)


if __name__ == "__main__":
    unittest.main()
