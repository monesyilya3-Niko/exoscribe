"""写作项目重命名闭环（2026-12-01 新增能力）。

背景：项目此前只能新建/删除；改名必须「新建项目 + 手动搬文件」，书稿一多
等于做不到。重命名要同时改：目录名、state.json、库里五张关联表的 project 字段。
关键风险是**半新半旧**（目录改了、库里还是旧名），所以本组守卫重点验证一致性。
"""
from __future__ import annotations

import json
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


class TestRenameProject(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="rename_project_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        db.init_schema()
        db.apply_migrations()
        writing_service.create_project("旧名字")
        writing_service.import_chapter(project="旧名字", chapter_no=1, content=BODY)
        writing_service.import_chapter(project="旧名字", chapter_no=2, content=BODY)
        writing_extra.create_outline("旧名字", title="第一章大纲")
        writing_extra.create_character("旧名字", name="沈青砚")
        writing_extra.create_note("旧名字", title="灵感")
        writing_extra.update_project_meta("旧名字", platform="fanqie")
        writing_extra.record_words("旧名字", 1200, chapters=1)

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    def _counts(self, project: str) -> dict[str, int]:
        conn = db.get_conn()
        return {
            t: conn.execute(f"SELECT count(*) FROM {t} WHERE project = ?", (project,)).fetchone()[0]
            for t in writing_extra._PROJECT_SCOPED_TABLES
            if db.table_exists(t)
        }

    def test_rename_moves_everything(self):
        old_dir = config.NOVEL_DIR / "旧名字"
        new_dir = config.NOVEL_DIR / "新名字"
        self.assertTrue(old_dir.is_dir())

        res = writing_service.rename_project("旧名字", "新名字")
        self.assertTrue(res["renamed"])
        self.assertEqual(res["old_name"], "旧名字")
        self.assertEqual(res["new_name"], "新名字")

        # 目录
        self.assertFalse(old_dir.exists(), "旧目录应已不存在")
        self.assertTrue(new_dir.is_dir(), "新目录应存在")
        # state.json 里的显示名
        state = json.loads((new_dir / "state.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(state.get("name"), "新名字")
        # 章节内容仍可读（目录搬移没丢文件）
        chapters = writing_service.list_project_chapters("新名字")
        self.assertEqual([c["chapter_no"] for c in chapters], [1, 2])
        # 五张关联表全部指向新名
        self.assertTrue(all(v == 0 for v in self._counts("旧名字").values()),
                        f"旧名残留：{self._counts('旧名字')}")
        new_counts = self._counts("新名字")
        self.assertTrue(all(v > 0 for v in new_counts.values()),
                        f"新名应有数据：{new_counts}")
        # 项目列表：旧名消失、新名出现
        ids = [p["id"] for p in writing_service.list_projects()]
        self.assertNotIn("旧名字", ids)
        self.assertIn("新名字", ids)

    def test_rename_to_existing_dir_conflicts(self):
        writing_service.create_project("已占用的名字")
        with self.assertRaises(ServiceError) as ctx:
            writing_service.rename_project("旧名字", "已占用的名字")
        self.assertEqual(ctx.exception.code, 409)
        # 冲突时不得动原目录
        self.assertTrue((config.NOVEL_DIR / "旧名字").is_dir())
        self.assertTrue((config.NOVEL_DIR / "已占用的名字").is_dir())

    def test_rename_to_name_with_leftover_rows_conflicts(self):
        """目标名在库里还有残留行时拒绝——否则主键冲突会变成半新半旧。"""
        writing_extra.update_project_meta("残留项目", platform="qidian")
        with self.assertRaises(ServiceError) as ctx:
            writing_service.rename_project("旧名字", "残留项目")
        self.assertEqual(ctx.exception.code, 409)
        self.assertIn("残留", str(ctx.exception))
        self.assertTrue((config.NOVEL_DIR / "旧名字").is_dir())

    def test_same_name_rejected(self):
        with self.assertRaises(ServiceError) as ctx:
            writing_service.rename_project("旧名字", "旧名字")
        self.assertEqual(ctx.exception.code, 400)

    def test_invalid_new_names_rejected(self):
        for bad in ("", "   ", "有 空格", "a/b", "..", "default", "x" * 80, "CON"):
            with self.assertRaises(ServiceError, msg=f"{bad!r} 未被拒绝"):
                writing_service.rename_project("旧名字", bad)

    def test_missing_source_returns_404(self):
        with self.assertRaises(ServiceError) as ctx:
            writing_service.rename_project("不存在的项目", "随便")
        self.assertEqual(ctx.exception.code, 404)

    def test_default_rejected(self):
        with self.assertRaises(ServiceError) as ctx:
            writing_service.rename_project("default", "新名字")
        self.assertEqual(ctx.exception.code, 400)

    def test_route_registered(self):
        from novel_desktop import router

        patterns = [p.pattern for m, p, _ in router.ROUTES
                    if m == "POST" and "rename" in p.pattern]
        self.assertEqual(len(patterns), 1, f"改名路由未注册或重复：{patterns}")


if __name__ == "__main__":
    unittest.main()
