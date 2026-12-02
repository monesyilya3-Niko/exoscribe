"""章节删除闭环（2026-12-01 新增能力）。

背景
----
全仓 12 条 DELETE 路由里此前**没有章节**——用户写错章号、重复导入、或建了
测试章之后，界面与 API 都没有任何办法删掉，只能自己进
``novel/<项目>/chapters/`` 手删文件。这是真实的工作流阻塞。

本组守卫：
- 删除后章节从列表消失、统计（扫文件得出）同步下降
- 删除不存在的章节 → 404；非法章号 → 400
- 编码损坏的章节也能删掉（不能因为读不了就永久留着）
- 只能删自己项目的章节（路径不拼接用户输入）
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

from novel_core import config, db, writing_extra, writing_service  # noqa: E402
from novel_core.services import ServiceError  # noqa: E402

BODY = "沈青砚推开门，雨声灌了进来。他抬头看向那柄断剑。" * 20


class TestDeleteChapter(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="del_chapter_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        db.init_schema()
        db.apply_migrations()
        writing_service.create_project("删章测试")
        for no in (1, 2, 3):
            writing_service.import_chapter(project="删章测试", chapter_no=no, content=BODY)

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    def test_delete_removes_chapter_and_stats(self):
        before = writing_extra.get_stats("删章测试")
        self.assertEqual(before["total_chapters"], 3)

        res = writing_service.delete_project_chapter("删章测试", 2)
        self.assertTrue(res["deleted"])
        self.assertEqual(res["chapter_no"], 2)
        self.assertGreater(res["words_removed"], 0)

        after = writing_extra.get_stats("删章测试")
        self.assertEqual(after["total_chapters"], 2, "删除后章节数应下降")
        self.assertLess(after["total_words"], before["total_words"], "累计字数应下降")

        nos = [c["chapter_no"] for c in writing_service.list_project_chapters("删章测试")]
        self.assertEqual(nos, [1, 3], f"删除后列表应剩 1/3，实际 {nos}")

    def test_delete_missing_returns_404(self):
        with self.assertRaises(ServiceError) as ctx:
            writing_service.delete_project_chapter("删章测试", 99)
        self.assertEqual(ctx.exception.code, 404)

    def test_delete_twice_second_is_404(self):
        writing_service.delete_project_chapter("删章测试", 1)
        with self.assertRaises(ServiceError) as ctx:
            writing_service.delete_project_chapter("删章测试", 1)
        self.assertEqual(ctx.exception.code, 404)

    def test_invalid_chapter_no_rejected(self):
        for bad in (0, -1, True, "2"):
            with self.assertRaises(ServiceError, msg=f"{bad!r} 未被拒绝") as ctx:
                writing_service.delete_project_chapter("删章测试", bad)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, 400)

    def test_corrupt_encoding_chapter_can_still_be_deleted(self):
        """编码坏掉的章节必须能删——否则用户永久卡着一个坏文件。"""
        chapters_dir = config.NOVEL_DIR / "删章测试" / "chapters"
        target = next(chapters_dir.rglob("chapter-003.txt"), None)
        self.assertIsNotNone(target, "找不到第 3 章文件")
        target.write_bytes(b"\xff\xfe\x00\x00broken")  # 非法编码

        res = writing_service.delete_project_chapter("删章测试", 3)
        self.assertTrue(res["deleted"])
        self.assertFalse(target.exists())

    def test_delete_does_not_touch_other_projects(self):
        writing_service.create_project("另一个项目")
        writing_service.import_chapter(project="另一个项目", chapter_no=1, content=BODY)
        writing_service.delete_project_chapter("删章测试", 1)
        other = writing_service.list_project_chapters("另一个项目")
        self.assertEqual([c["chapter_no"] for c in other], [1],
                         "删除其他项目的章节时误伤了本项目")

    def test_route_is_registered(self):
        from novel_desktop import router

        paths = [p.pattern for m, p, _ in router.ROUTES
                 if m == "DELETE" and "chapters" in p.pattern]
        self.assertEqual(len(paths), 1, f"章节删除路由未注册或重复：{paths}")


if __name__ == "__main__":
    unittest.main()
