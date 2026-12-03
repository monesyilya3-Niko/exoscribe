"""Round H 内核稳定性/数据安全/桌面生命周期回归测试（纯标准库 unittest，全隔离）。"""
from __future__ import annotations

import json
import shutil
import subprocess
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
    advanced_service,
    builtin_sync,
    config,
    db,
    migrate,
    style_service,
    writing_extra,
    writing_service,
)
from novel_core.services import ServiceError  # noqa: E402


class TestRoundHHardening(unittest.TestCase):
    """覆盖 Round H 修复的 6 类核心服务与桌面主进程缺陷。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="round_h_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        config.ASSETS_ROOT.mkdir(parents=True, exist_ok=True)
        config.NOVEL_DIR.mkdir(parents=True, exist_ok=True)
        config.STATE_ROOT.mkdir(parents=True, exist_ok=True)
        config.PROMPTS_DIR.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        try:
            db.close()
        finally:
            self._iso.__exit__(None, None, None)
            _isolation.remove_tree(self._tmp)

    # ------------------------------------------------------------------
    # H1: advanced_service
    # ------------------------------------------------------------------

    def test_delete_asset_underscore_does_not_delete_wildcard_match_in_sqlite(self):
        """LIKE '%:foo_a-voice-card' 不能因 '_' 通配符误删 'voice:fooXa-voice-card'。"""
        db.init_schema()
        db.apply_migrations()
        payload = {
            "meta": {"title": "样书", "genre": "xuanhuan"},
            "narration": {},
            "dialogue": {"character_voices": []},
            "emotion_handling": {},
            "banned": {},
        }
        fp_a = config.ASSETS_ROOT / "foo_a-voice-card.json"
        fp_x = config.ASSETS_ROOT / "fooXa-voice-card.json"
        fp_a.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        fp_x.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(migrate.sync_asset(fp_a))
        self.assertTrue(migrate.sync_asset(fp_x))

        advanced_service.delete_asset("voice", "foo_a-voice-card")

        rows = {r[0] for r in db.get_conn().execute("SELECT asset_key FROM assets").fetchall()}
        self.assertNotIn("voice:foo_a-voice-card", rows)
        self.assertIn("voice:fooXa-voice-card", rows, "LIKE 通配符 '_' 误删了无关资产的 SQLite 索引行")
        self.assertTrue(fp_x.is_file())

    def test_corrupt_non_dict_or_null_meta_voice_card_does_not_crash(self):
        """非 dict 顶层或 meta: null 的 voice-card 不得让蒸馏/聚合接口 500。"""
        (config.ASSETS_ROOT / "bad_list-voice-card.json").write_text("[]", encoding="utf-8")
        (config.ASSETS_ROOT / "null_meta-voice-card.json").write_text(
            json.dumps({"meta": None}), encoding="utf-8")
        for idx in ("ok1", "ok2"):
            (config.ASSETS_ROOT / f"{idx}-voice-card.json").write_text(
                json.dumps({"meta": {"title": idx, "genre": "xuanhuan"}}),
                encoding="utf-8",
            )

        status = advanced_service.distill_status("xuanhuan")
        self.assertEqual(status["books"], ["ok1", "ok2"])
        self.assertEqual(status["book_count"], 2)
        self.assertTrue(status["can_distill"])

        with self.assertRaises(ServiceError) as ctx_agg:
            advanced_service.aggregate_genre("xuanhuan")
        self.assertEqual(ctx_agg.exception.code, 400)

        with self.assertRaises(ServiceError) as ctx_dist:
            advanced_service.distill_genre("xuanhuan", book_names=["ok1"])
        self.assertEqual(ctx_dist.exception.code, 400)

    def test_atomic_write_asset_cleans_tmp_on_replace_failure(self):
        target = config.ASSETS_ROOT / "atomic-check.json"
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                advanced_service._atomic_write_asset(target, {"ok": True})
        self.assertFalse(target.exists())
        self.assertEqual(list(config.ASSETS_ROOT.glob("*.tmp")), [])

    # ------------------------------------------------------------------
    # H2: style_service
    # ------------------------------------------------------------------

    def test_reserved_windows_names_rejected_400(self):
        for bad in ("CON", "NUL", "aux", "COM1", "LPT9"):
            with self.assertRaises(ServiceError, msg=bad) as ctx_s:
                style_service.save_style(bad, {"metrics": {}})
            self.assertEqual(ctx_s.exception.code, 400)
            with self.assertRaises(ServiceError, msg=bad) as ctx_g:
                style_service.get_style(bad)
            self.assertEqual(ctx_g.exception.code, 400)

    def test_non_dict_json_and_null_metrics_handled_safely(self):
        d = style_service._ensure_styles_dir()
        (d / "list_bad.json").write_text("[1, 2, 3]", encoding="utf-8")
        (d / "null_metrics.json").write_text(
            json.dumps({"name": "null_metrics", "created_at": 123, "metrics": None}),
            encoding="utf-8",
        )

        listed = style_service.list_styles()
        names = [s["name"] for s in listed]
        self.assertEqual(names, ["null_metrics"])
        self.assertEqual(listed[0]["created_at"], "")
        self.assertEqual(listed[0]["metrics"], {})

        with self.assertRaises(ServiceError) as ctx_g:
            style_service.get_style("list_bad")
        self.assertEqual(ctx_g.exception.code, 500)

        out = style_service.apply_style_prompt("null_metrics", "写一章。")
        self.assertTrue(out["guidance"])

    def test_save_style_cleans_tmp_on_replace_failure(self):
        with mock.patch("os.replace", side_effect=OSError("io error")):
            with self.assertRaises(OSError):
                style_service.save_style("tmp_fail_style", {"metrics": {}})
        d = style_service._styles_dir()
        self.assertFalse((d / "tmp_fail_style.json").exists())
        self.assertEqual(list(d.glob("*.tmp")), [])

    # ------------------------------------------------------------------
    # H3: builtin_sync
    # ------------------------------------------------------------------

    def test_reindex_missing_in_db_excludes_failed_sync_asset(self):
        db.init_schema()
        db.apply_migrations()
        (config.ASSETS_ROOT / "valid-trope.json").write_text(
            json.dumps({"meta": {"kind": "trope"}, "tropes": []}), encoding="utf-8")
        (config.ASSETS_ROOT / "corrupt-list.json").write_text("[]", encoding="utf-8")

        reindexed = builtin_sync._reindex_missing_in_db(config.ASSETS_ROOT)
        self.assertIn("valid-trope.json", reindexed)
        self.assertNotIn("corrupt-list.json", reindexed)

    def test_sync_and_write_manifest_atomic_no_tmp_leftover(self):
        fake_root = self._tmp / "fake_root"
        (fake_root / "assets").mkdir(parents=True, exist_ok=True)
        (fake_root / "assets" / "built_in.json").write_text(
            json.dumps({"meta": {"kind": "trope"}, "tropes": []}), encoding="utf-8")

        with mock.patch.object(config, "ROOT_DIR", fake_root):
            manifest = builtin_sync.write_manifest()
            self.assertIn("built_in.json", manifest["files"])
            self.assertEqual(list(fake_root.glob("*.tmp")), [])

            report = builtin_sync.sync()
            self.assertEqual(report["copied"], ["built_in.json"])
            self.assertTrue((config.ASSETS_ROOT / "built_in.json").is_file())
            self.assertEqual(list(config.ASSETS_ROOT.glob("*.tmp")), [])

            (config.ASSETS_ROOT / "built_in.json").unlink()
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                failed = builtin_sync.sync()
            self.assertEqual(failed["copied"], [])
            self.assertFalse((config.ASSETS_ROOT / "built_in.json").exists())
            self.assertEqual(list(config.ASSETS_ROOT.glob("*.tmp")), [])

    # ------------------------------------------------------------------
    # H4: writing_extra
    # ------------------------------------------------------------------

    def test_delete_project_chapter_rejects_default_readonly(self):
        ch_dir = config.NOVEL_DIR / "chapters"
        ch_dir.mkdir(parents=True, exist_ok=True)
        ch_fp = ch_dir / "chapter-001.txt"
        ch_fp.write_text("默认只读项目章节内容" * 10, encoding="utf-8")

        with self.assertRaises(ServiceError) as ctx:
            writing_extra.delete_project_chapter("default", 1)
        self.assertEqual(ctx.exception.code, 400)
        self.assertTrue(ch_fp.is_file(), "default 只读项目的章节文件不应被删除")

    def test_export_project_txt_strips_markdown_heading_with_trailing_spaces(self):
        db.init_schema()
        db.apply_migrations()
        writing_service.create_project("export_proj")
        writing_service.import_chapter(
            project="export_proj",
            chapter_no=1,
            content="# 第1章 暮冬初雪   \n正文第一段。\n第二行内容。",
        )
        res = writing_extra.export_project_txt("export_proj")
        self.assertTrue(res["content"].startswith("第1章 暮冬初雪\n正文第一段。"))

    # ------------------------------------------------------------------
    # H5: writing_service
    # ------------------------------------------------------------------

    def test_list_projects_tolerates_non_dict_state_json(self):
        proj = config.NOVEL_DIR / "list_state_proj"
        proj.mkdir(parents=True, exist_ok=True)
        (proj / "state.json").write_text("[]", encoding="utf-8")

        projects = writing_service.list_projects()
        found = [p for p in projects if p["id"] == "list_state_proj"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["name"], "list_state_proj")

    def test_atomic_write_json_cleans_tmp_on_failure(self):
        target = config.NOVEL_DIR / "state_fail.json"
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                writing_service._atomic_write_json(target, {"name": "x"})
        self.assertFalse(target.exists())
        self.assertEqual(list(config.NOVEL_DIR.glob("*.tmp")), [])

    def test_inject_save_atomic_and_null_meta_safe(self):
        vc = {
            "meta": {"title": "测试注入书", "genre": "xuanhuan"},
            "narration": {},
            "dialogue": {"character_voices": []},
            "emotion_handling": {},
            "banned": {"never_used_words": []},
        }
        (config.ASSETS_ROOT / "injbook-voice-card.json").write_text(
            json.dumps(vc, ensure_ascii=False), encoding="utf-8")

        out = writing_service.inject(voice="voice:injbook-voice-card", save=True)
        self.assertTrue(out["meta"]["saved_path"])
        self.assertEqual(list(config.PROMPTS_DIR.glob("*.tmp")), [])

        with (
            mock.patch.object(
                writing_service, "_load_asset_of_kind",
                return_value={"meta": None, "narration": {}, "dialogue": {},
                              "emotion_handling": {}, "banned": {}},
            ),
            mock.patch.object(writing_service.engine_adapter, "build_writing_prompt",
                              return_value="mock prompt"),
        ):
            out2 = writing_service.inject(voice="voice:injbook-voice-card", save=True)
        self.assertEqual(out2["meta"]["source_title"], "")
        self.assertEqual(out2["meta"]["genre"], "")
        self.assertEqual(list(config.PROMPTS_DIR.glob("*.tmp")), [])

    # ------------------------------------------------------------------
    # H6: desktop/main.js
    # ------------------------------------------------------------------

    def test_main_js_syntax_and_lifecycle_guards(self):
        main_fp = ROOT / "desktop" / "main.js"
        text = main_fp.read_text(encoding="utf-8")

        start_block = text.split("function startBackend()", 1)[1].split("function windowStatePath", 1)[0]
        stop_block = text.split("function stopBackend()", 1)[1].split("app.on('window-all-closed'", 1)[0]
        for label, blk in (("startBackend", start_block), ("stopBackend", stop_block)):
            self.assertIn("backendUrl = null", blk, f"{label} 未重置 backendUrl")
            self.assertIn("handshakeToken = null", blk, f"{label} 未重置 handshakeToken")
        self.assertIn("app.quitting = false", start_block, "startBackend 重启前未重置 app.quitting")

        node = shutil.which("node")
        if node is None:
            self.skipTest("node 不可用，跳过 JS 语法与行为校验")

        chk = subprocess.run([node, "--check", str(main_fp)], capture_output=True, text=True, timeout=30)
        self.assertEqual(chk.returncode, 0, f"node --check 失败: {chk.stderr}")

        wait_fn_src = text[text.index("function waitForHttp("):text.index("\n\nfunction startBackend()")]
        js_probe = (
            "const { EventEmitter } = require('events');\n"
            "let calls = 0;\n"
            "const fakeHttp = {\n"
            "  get(_url, _opts, cb) {\n"
            "    calls += 1;\n"
            "    const req = new EventEmitter();\n"
            "    req.destroy = () => { req.emit('error', new Error('aborted')); };\n"
            "    req.setTimeout = (_ms, onTimeout) => { setTimeout(onTimeout, 5); };\n"
            "    if (calls >= 3) {\n"
            "      setTimeout(() => cb({ statusCode: 200, resume() {} }), 1);\n"
            "    }\n"
            "    return req;\n"
            "  }\n"
            "};\n"
            "const buildWaitForHttp = new Function('http', 'handshakeToken', "
            + json.dumps(wait_fn_src + "\nreturn waitForHttp;") + ");\n"
            "const waitForHttp = buildWaitForHttp(fakeHttp, 'tok');\n"
            "waitForHttp('http://127.0.0.1:1', 5000).then(() => {\n"
            "  setTimeout(() => {\n"
            "    if (calls !== 3) { console.error('EXPECTED 3 calls, GOT ' + calls); process.exit(1); }\n"
            "    process.exit(0);\n"
            "  }, 80);\n"
            "}).catch((e) => { console.error(e); process.exit(1); });\n"
        )
        beh = subprocess.run([node, "-e", js_probe], capture_output=True, text=True, timeout=30)
        self.assertEqual(beh.returncode, 0, f"waitForHttp 重复 retry 防护失败:\n{beh.stdout}{beh.stderr}")


if __name__ == "__main__":
    unittest.main()
