"""写作项目删除闭环（2026-12-01 新增能力）。

背景：写作项目建出来就是一个目录，但此前**没有任何删除入口**——项目名拼错、
或建了试验项目之后，列表里永远挂着它，目录与 outlines/characters/notes/
daily_stats/meta 五张表的行也一直在。只能去文件系统手删目录，库里还会留脏数据。

本组守卫：
- 删目录 + 清 5 张关联表；别的项目不受影响
- default（CLI 只读）拒绝；不存在 → 404；非法名/穿越 → 400
- 删完列表里消失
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


class TestDeleteProject(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="del_project_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        db.init_schema()
        db.apply_migrations()
        writing_service.create_project("待删项目")
        writing_service.import_chapter(project="待删项目", chapter_no=1, content=BODY)
        writing_extra.create_outline("待删项目", title="第一章大纲")
        writing_extra.create_character("待删项目", name="沈青砚")
        writing_extra.create_note("待删项目", title="灵感")
        writing_extra.update_project_meta("待删项目", platform="fanqie")
        writing_extra.record_words("待删项目", 1200, chapters=1)

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    def _row_counts(self, project: str) -> dict[str, int]:
        conn = db.get_conn()
        return {
            t: conn.execute(f"SELECT count(*) FROM {t} WHERE project = ?", (project,)).fetchone()[0]
            for t in writing_extra._PROJECT_SCOPED_TABLES
            if db.table_exists(t)
        }

    def test_delete_removes_dir_and_related_rows(self):
        target = config.NOVEL_DIR / "待删项目"
        self.assertTrue(target.is_dir())
        before = self._row_counts("待删项目")
        self.assertTrue(all(v > 0 for v in before.values()),
                        f"前置条件：各表都应有行，实际 {before}")

        res = writing_service.delete_project("待删项目")
        self.assertTrue(res["deleted"])
        self.assertEqual(res["project"], "待删项目")
        self.assertGreaterEqual(res["chapters_removed"], 1)

        self.assertFalse(target.exists(), "项目目录应被删除")
        after = self._row_counts("待删项目")
        self.assertTrue(all(v == 0 for v in after.values()),
                        f"关联表应清空，实际 {after}")

        names = [p["id"] for p in writing_service.list_projects()]
        self.assertNotIn("待删项目", names)

    def test_delete_missing_returns_404(self):
        with self.assertRaises(ServiceError) as ctx:
            writing_service.delete_project("不存在的项目")
        self.assertEqual(ctx.exception.code, 404)

    def test_default_project_rejected(self):
        with self.assertRaises(ServiceError) as ctx:
            writing_service.delete_project("default")
        self.assertEqual(ctx.exception.code, 400)

    def test_traversal_names_rejected(self):
        for bad in ("../outside", "..", "a/b", "a\\b", " default "):
            with self.assertRaises(ServiceError, msg=f"{bad!r} 未被拒绝"):
                writing_service.delete_project(bad)

    def test_other_projects_untouched(self):
        writing_service.create_project("保留项目")
        writing_service.import_chapter(project="保留项目", chapter_no=1, content=BODY)
        writing_service.delete_project("待删项目")
        self.assertTrue((config.NOVEL_DIR / "保留项目").is_dir())
        chapters = writing_service.list_project_chapters("保留项目")
        self.assertEqual([c["chapter_no"] for c in chapters], [1])

    def test_route_registered(self):
        from novel_desktop import router

        patterns = [p.pattern for m, p, _ in router.ROUTES
                    if m == "DELETE" and p.pattern.startswith(r"^/api/writing/projects/") 
                    and "chapters" not in p.pattern]
        self.assertEqual(len(patterns), 1, f"项目删除路由未注册或重复：{patterns}")


if __name__ == "__main__":
    unittest.main()
