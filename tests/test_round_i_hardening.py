"""Round I 核心服务硬化与一致性回归测试（纯标准库 unittest，全隔离）。"""
from __future__ import annotations

import json
import logging
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_TESTS_DIR = Path(__file__).resolve().parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

import _isolation  # noqa: E402

from novel_core import (  # noqa: E402
    asset_index,
    config,
    db,
    essence_service,
    migrate,
    quality_service,
    services,
    state_store,
)
from novel_core.services import ServiceError  # noqa: E402


class TestRoundIHardening(unittest.TestCase):
    """覆盖 Round I 修复的 5 类核心服务缺陷（I1–I5）。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="round_i_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        for d in (
            config.ASSETS_ROOT,
            config.NOVEL_DIR,
            config.CORPUS_DIR,
            config.REPORTS_DIR,
            config.STATE_ROOT,
            config.STATE_JSON_DIR,
            config.PROMPTS_DIR,
            config.CONFIG_DIR,
        ):
            d.mkdir(parents=True, exist_ok=True)
        asset_index.index.invalidate()

    def tearDown(self):
        try:
            db.close()
        finally:
            asset_index.index.invalidate()
            self._iso.__exit__(None, None, None)
            _isolation.remove_tree(self._tmp)

    def _scratch_entries(self) -> set[str]:
        scratch = config.STATE_ROOT / "scratch"
        return {p.name for p in scratch.iterdir()} if scratch.is_dir() else set()

    # ------------------------------------------------------------------
    # I1: quality_service
    # ------------------------------------------------------------------

    def test_check_external_dir_rejects_400_without_leaking_scratch(self):
        """check() 传入外部目录抛 400 时，必须立即回收已复制的 qc-external-* 副本。"""
        ext_root = Path(tempfile.mkdtemp(prefix="round_i_ext_"))
        try:
            book_dir = ext_root / "外部目录稿"
            book_dir.mkdir()
            (book_dir / "第001章.txt").write_text("第一章正文。" * 60, encoding="utf-8")
            before = self._scratch_entries()

            with self.assertRaises(ServiceError) as cm:
                quality_service.check(target=str(book_dir))
            self.assertEqual(cm.exception.code, 400)
            self.assertIn("单章文件", str(cm.exception))
            self.assertEqual(self._scratch_entries(), before)
        finally:
            shutil.rmtree(ext_root, ignore_errors=True)

    def test_book_single_file_does_not_scan_sibling_chapters(self):
        """book(target=单文件) 只应检查目标单章，不得误扫父目录里的兄弟章节。"""
        ch_dir = config.NOVEL_DIR / "proj_single" / "chapters"
        ch_dir.mkdir(parents=True, exist_ok=True)
        clean_lines = [f"他走过第{i}道石阶，抬头望向远处的灯塔。" for i in range(1, 55)]
        (ch_dir / "chapter-001.txt").write_text("\n".join(clean_lines), encoding="utf-8")
        # 兄弟章节含高密度重复句，若误传 fp.parent 会把第 2 章一起扫进来
        (ch_dir / "chapter-002.txt").write_text(
            "完全重复的灌水句子用来触发章内重复告警。\n" * 40,
            encoding="utf-8",
        )

        res = quality_service.book(target="proj_single/chapters/chapter-001.txt")
        self.assertEqual(res.get("total_chapters"), 1)
        issue_chapters = {it.get("chapter") for it in res.get("issues", [])}
        self.assertNotIn(2, issue_chapters)

    def test_check_and_list_qc_reports_tolerate_non_dict_json(self):
        """题材包 / voice-card / 历史质检报告为 [] 或非对象 meta 时不得崩溃 500。"""
        (config.ASSETS_ROOT / "array-gp.json").write_text("[]", encoding="utf-8")
        (config.ASSETS_ROOT / "array-voice.json").write_text("[]", encoding="utf-8")
        self.assertIsNone(quality_service._checked_asset_path("voice:array-voice", "voice"))

        res = quality_service.check(
            text="她推开木门，风雪扑面而来。“进来坐。”他低声说。" * 15,
            voice="voice:array-voice",
            genre_pack="genre_pack:array-gp",
        )
        self.assertIn("quality", res)
        self.assertNotIn("consistency", res)

        qc_dir = config.REPORTS_DIR / "qc"
        qc_dir.mkdir(parents=True, exist_ok=True)
        (qc_dir / "bad-list-qc.json").write_text("[]", encoding="utf-8")
        (qc_dir / "bad-meta-qc.json").write_text(
            json.dumps({"verdict": "PASS", "total_score": 88.5, "meta": "not-a-dict"}),
            encoding="utf-8",
        )
        reports = quality_service.list_qc_reports()
        by_name = {r["name"]: r for r in reports}
        self.assertNotIn("bad-list-qc", by_name)
        self.assertEqual(by_name["bad-meta-qc"]["verdict"], "PASS")
        self.assertTrue(by_name["bad-meta-qc"]["created_at"])

    def test_run_qc_task_atomic_write_cleans_tmp_on_replace_failure(self):
        """_run_qc_task 落盘报告时若 os.replace 失败，必须回收 .tmp 并标记任务 error。"""
        ch_dir = config.CORPUS_DIR / "qc_atomic_book"
        ch_dir.mkdir(parents=True, exist_ok=True)
        (ch_dir / "001.txt").write_text("第一章 测试\n\n" + "她缓步走入长廊。\n" * 35, encoding="utf-8")

        task_id = "q-atomicfail01"
        with quality_service._QUALITY_LOCK:
            quality_service._QUALITY_TASKS[task_id] = {
                "task_id": task_id,
                "status": "running",
                "phase": "qc",
                "created_at": 1.0,
            }
        try:
            with mock.patch("novel_core.quality_service.os.replace", side_effect=OSError("disk full")):
                quality_service._run_qc_task(
                    task_id,
                    str(ch_dir),
                    None,
                    None,
                    None,
                    None,
                    None,
                    False,
                    "qc_atomic_book",
                )
            st = quality_service.qc_task_state(task_id)
            self.assertEqual(st["status"], "error")
            qc_dir = config.REPORTS_DIR / "qc"
            leftovers = list(qc_dir.glob("*.tmp")) if qc_dir.is_dir() else []
            self.assertEqual(leftovers, [])
        finally:
            with quality_service._QUALITY_LOCK:
                quality_service._QUALITY_TASKS.pop(task_id, None)

    # ------------------------------------------------------------------
    # I2: state_store
    # ------------------------------------------------------------------

    def test_update_state_migrates_legacy_state_without_losing_progress(self):
        """update_state 在新目录无文件但旧目录（STATE_ROOT）有历史状态时，不得抹掉旧批进度。"""
        legacy_fp = state_store.legacy_state_path_for("legacy_b1")
        new_fp = state_store.state_path_for("legacy_b1")
        self.assertNotEqual(legacy_fp, new_fp)
        legacy_payload = {
            "schema_version": 1,
            "book_id": "legacy_b1",
            "title": "旧版书稿",
            "state_revision": 4,
            "cursor": "c0-b1",
            "chapter_states": {"c0-b0": {"status": "success", "asset": "a1", "ts": 100}},
            "asset_index": {"c0": ["c0-b0"]},
        }
        legacy_fp.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")
        self.assertFalse(new_fp.exists())

        with state_store.update_state("legacy_b1") as st:
            self.assertEqual(st["title"], "旧版书稿")
            self.assertEqual(st["chapter_states"]["c0-b0"]["status"], "success")
            st["status"] = "paused"

        self.assertTrue(new_fp.is_file())
        persisted = json.loads(new_fp.read_text(encoding="utf-8"))
        self.assertEqual(persisted["status"], "paused")
        self.assertEqual(persisted["chapter_states"]["c0-b0"]["status"], "success")

    def test_update_state_no_deadlock_when_state_json_dir_equals_state_root(self):
        """当 STATE_JSON_DIR == STATE_ROOT 时，update_state 回退路径绝不能自死锁。"""
        with mock.patch.object(config, "STATE_JSON_DIR", config.STATE_ROOT):
            fp = state_store.state_path_for("same_dir_book")
            fp.write_text(
                json.dumps({"book_id": "same_dir_book", "title": "同目录", "chapter_states": {}}),
                encoding="utf-8",
            )
            with state_store.update_state("same_dir_book") as st:
                st["cursor"] = "c1-b0"
            with state_store.update_state("brand_new_same_dir") as st2:
                st2["cursor"] = "c0-b1"
            self.assertEqual(state_store.load_state("same_dir_book")["cursor"], "c1-b0")
            self.assertEqual(state_store.load_state("brand_new_same_dir")["cursor"], "c0-b1")

    def test_update_state_new_book_no_corrupt_warning_and_tolerates_non_dict(self):
        """新书首次 update_state 不得误报『状态文件损坏』；非对象 JSON 与 null chapter_states 安全容错。"""
        records: list[logging.LogRecord] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        handler = _Capture(level=logging.WARNING)
        state_store._log.addHandler(handler)
        try:
            with state_store.update_state("fresh_book_001") as st:
                st["title"] = "全新书"
            corrupt_msgs = [r.getMessage() for r in records if "状态文件损坏" in r.getMessage()]
            self.assertEqual(corrupt_msgs, [])
        finally:
            state_store._log.removeHandler(handler)

        bad_fp = state_store.state_path_for("array_state")
        bad_fp.write_text("[]", encoding="utf-8")
        recovered = state_store.load_state("array_state")
        self.assertIsInstance(recovered, dict)
        self.assertEqual(recovered["book_id"], "array_state")

        null_cs_fp = state_store.state_path_for("null_cs_book")
        null_cs_fp.write_text(
            json.dumps({"book_id": "null_cs_book", "title": "空批表", "chapter_states": None}),
            encoding="utf-8",
        )
        summaries = {s["book_id"]: s for s in state_store.list_books_summary()}
        self.assertIn("null_cs_book", summaries)
        self.assertEqual(summaries["null_cs_book"]["done"], 0)

    # ------------------------------------------------------------------
    # I3: essence_service
    # ------------------------------------------------------------------

    def test_essence_book_meta_validation_and_corrupt_db_tolerance(self):
        """create_or_update_book 拦截非对象 meta / 布尔整型；DB 存量非对象 meta_json 不致 500。"""
        db.init_schema()
        db.apply_migrations()

        with self.assertRaises(ServiceError) as cm_meta:
            essence_service.create_or_update_book("eb1", "神作测试", meta=[])  # type: ignore[arg-type]
        self.assertEqual(cm_meta.exception.code, 400)

        with self.assertRaises(ServiceError) as cm_bool:
            essence_service.create_or_update_book("eb1", "神作测试", total_chapters=True)
        self.assertEqual(cm_bool.exception.code, 400)

        with self.assertRaises(ServiceError) as cm_str:
            essence_service.create_or_update_book("eb1", "神作测试", genre=123)  # type: ignore[arg-type]
        self.assertEqual(cm_str.exception.code, 400)

        essence_service.create_or_update_book("eb1", "神作测试", total_chapters=10, total_chars=30000)
        with db.tx() as conn:
            conn.execute("UPDATE essence_books SET meta_json = '[]' WHERE book_id = ?", ("eb1",))
        got = essence_service.get_book("eb1")
        self.assertEqual(got["meta"], {})
        self.assertEqual(got["avgChapterLen"], 3000)

        with db.tx() as conn:
            conn.execute("UPDATE essence_books SET meta_json = 'null' WHERE book_id = ?", ("eb1",))
        books = essence_service.list_books()
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0]["meta"], {})

    def test_essence_list_assets_escapes_like_wildcards(self):
        """list_assets 的 tag 与 query 必须将 % / _ / \\ 当字面量匹配，不得触发通配误命中。"""
        db.init_schema()
        db.apply_migrations()
        essence_service.create_or_update_book("eb_like", "通配符测试书")
        essence_service.create_asset(
            book_id="eb_like",
            category="trope",
            title="同步率 100% 觉醒",
            content="主角同步率达到 100% 触发二段觉醒。",
            tags="sys_v1,core",
        )
        essence_service.create_asset(
            book_id="eb_like",
            category="trope",
            title="同步率 1000 觉醒",
            content="主角同步率达到 1000 触发超载。",
            tags="sysXv1,core",
        )

        by_pct = essence_service.list_assets(book_id="eb_like", query="100%")
        self.assertEqual([a["title"] for a in by_pct], ["同步率 100% 觉醒"])

        by_tag = essence_service.list_assets(book_id="eb_like", tag="sys_v1")
        self.assertEqual([a["title"] for a in by_tag], ["同步率 100% 觉醒"])

    # ------------------------------------------------------------------
    # I4: services
    # ------------------------------------------------------------------

    def test_services_tolerates_non_dict_assets_and_bad_meta(self):
        """批级 pass 文件为 [] 或整书卡 meta 为非字典时，get_asset / get_book_results 不得 500。"""
        db.init_schema()
        db.apply_migrations()
        book_txt = config.CORPUS_DIR / "服务容错书.txt"
        book_txt.write_text(
            "第一章 启程\n\n" + "少年背起行囊走出山村。\n" * 40,
            encoding="utf-8",
        )
        imported = services.import_book(str(book_txt))
        bid = imported["book_id"]

        ap = state_store.asset_path(bid, 1, 0, "pass1_structure")
        ap.parent.mkdir(parents=True, exist_ok=True)
        ap.write_text("[]", encoding="utf-8")
        self.assertEqual(services.get_asset(bid, 1, 0, "pass1_structure"), {})

        (config.ASSETS_ROOT / f"{bid}-voice-card.json").write_text(
            json.dumps({"meta": "corrupt-meta-string"}),
            encoding="utf-8",
        )
        (config.ASSETS_ROOT / f"{bid}-structure-obs.json").write_text("[]", encoding="utf-8")
        res = services.get_book_results(bid)
        self.assertEqual(res["book_id"], bid)
        self.assertEqual(res["title"], bid)
        self.assertEqual(res["structure"], {})

    def test_save_takeover_pass_cleans_tmp_on_replace_error(self):
        """save_takeover_pass 在 os.replace 抛错时必须清理遗留 .tmp 文件。"""
        with mock.patch("novel_core.services.os.replace", side_effect=OSError("replace boom")):
            with self.assertRaises(OSError):
                services.save_takeover_pass("demo_book", "pass1_structure", {"summary": "ok"})
        raw_dir = config.CORPUS_DIR / "raw" / "demo_book"
        leftovers = list(raw_dir.glob("*.tmp")) if raw_dir.is_dir() else []
        self.assertEqual(leftovers, [])

    # ------------------------------------------------------------------
    # I5: asset_index
    # ------------------------------------------------------------------

    def test_get_overview_total_genre_packs_matches_disk_verified_count(self):
        """磁盘删除题材包但 SQLite 存量行未清时，get_overview 的 total_genre_packs 必须与磁盘一致。"""
        db.init_schema()
        db.apply_migrations()
        assets_dir = self._tmp / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(config, "ASSETS_ROOT", assets_dir):
            gp_a = config.ASSETS_ROOT / "alpha-genre-pack.json"
            gp_b = config.ASSETS_ROOT / "beta-genre-pack.json"
            payload = {"meta": {"genre": "alpha"}, "rules": ["规则一"]}
            gp_a.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            gp_b.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(migrate.sync_asset(gp_a))
            self.assertTrue(migrate.sync_asset(gp_b))

            # 模拟用户在文件管理器直接删掉其中一个题材包
            gp_b.unlink()
            asset_index.index.invalidate()
            ov = asset_index.index.get_overview()
            self.assertEqual(ov["assets_by_kind"].get("genre_pack", 0), 1)
            self.assertEqual(ov["total_genre_packs"], 1)

    def test_list_from_scan_filters_by_genre_and_book_id(self):
        """无 SQLite 回退扫描路径（_list_from_scan）必须遵守 genre 与 book_id 过滤条件。"""
        vc1 = {
            "meta": {"title": "甲书", "genre": "xianxia"},
            "narration": {"pov": "third"},
        }
        vc2 = {
            "meta": {"title": "乙书", "genre": "scifi"},
            "narration": {"pov": "first"},
        }
        (config.ASSETS_ROOT / "bookA-voice-card.json").write_text(
            json.dumps(vc1, ensure_ascii=False), encoding="utf-8"
        )
        (config.ASSETS_ROOT / "bookB-voice-card.json").write_text(
            json.dumps(vc2, ensure_ascii=False), encoding="utf-8"
        )
        asset_index.index.invalidate()

        by_genre = asset_index.index._list_from_scan("voice", "xianxia", None, 0, 50)
        self.assertEqual(by_genre["total"], 1)
        self.assertEqual(by_genre["items"][0]["name"], "bookA-voice-card")

        by_book = asset_index.index._list_from_scan(None, None, "bookB", 0, 50)
        self.assertEqual(by_book["total"], 1)
        self.assertEqual(by_book["items"][0]["name"], "bookB-voice-card")


if __name__ == "__main__":
    unittest.main()
