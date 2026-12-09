"""Round J 流水线隔离/路径互逆/HTTP与MCP边界校验回归测试（纯标准库 unittest，全隔离）。"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.request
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
_SCRIPTS_DIR = ROOT / "scripts"
if _SCRIPTS_DIR.is_dir() and str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _isolation  # noqa: E402
import pipeline as pipeline_mod  # noqa: E402

from novel_cli import mcp_server  # noqa: E402
from novel_cli.io_utils import CommandError  # noqa: E402
from novel_core import asset_index, config, db, migrate  # noqa: E402
from novel_core.services import ServiceError  # noqa: E402
from novel_desktop import router, server  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestRoundJHardening(unittest.TestCase):
    """覆盖 Round J 修复的流水线诊断隔离、迁移路径互逆、HTTP 与 MCP 参数防御。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="round_j_"))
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

    # ------------------------------------------------------------------
    # J1: scripts/pipeline.py 诊断目录隔离与只读文件系统重试容错
    # ------------------------------------------------------------------

    def test_pipeline_debug_dir_follows_data_dir_and_never_pollutes_repo_root(self):
        """未 patch pipeline.ROOT 时，JSON 解析失败的诊断文件必须落入用户数据目录而非仓库根。"""
        slices = {
            "pass1_structure": {
                "chapters": [{"index": 1, "title": "第一章", "reason": "开篇", "text": "正文", "tail500": "正文"}]
            }
        }
        bad_resp = {
            "text": "非 JSON 文本响应",
            "model_id": "m",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost": 0.0,
            "elapsed": 0.1,
        }
        good_resp = {
            "text": json.dumps(
                {
                    "chapter_analyses": [{"chapter": 1, "title": "第一章", "role": "开篇"}],
                    "aggregate": {"hook_type_freq": {}, "hook_min_interval": 1},
                }
            ),
            "model_id": "m",
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "cost": 0.0,
            "elapsed": 0.1,
        }
        with mock.patch.object(pipeline_mod.llm_client, "resolve_model", return_value=("m", {"model_name": "m"})), \
             mock.patch.object(pipeline_mod.llm_client, "chat", side_effect=[bad_resp, good_resp]):
            out = pipeline_mod.run_pass("pass1_structure", slices, {}, dry_run=False, model_id="m")

        self.assertIn("chapter_analyses", out)
        expected_debug = self._tmp / "corpus" / "debug" / "pass1_structure_attempt0.txt"
        self.assertTrue(expected_debug.is_file())
        self.assertFalse((ROOT / "corpus" / "debug" / "pass1_structure_attempt0.txt").exists())

    def test_pipeline_json_retry_survives_readonly_debug_dir_oserror(self):
        """安装目录只读（写诊断文件抛 PermissionError）时，不得中断 run_pass 的自纠错重试。"""
        slices = {
            "pass1_structure": {
                "chapters": [{"index": 1, "title": "第一章", "reason": "开篇", "text": "正文", "tail500": "正文"}]
            }
        }
        bad_resp = {
            "text": "broken json",
            "model_id": "m",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost": 0.0,
            "elapsed": 0.1,
        }
        good_resp = {
            "text": json.dumps(
                {
                    "chapter_analyses": [{"chapter": 1, "title": "第一章", "role": "开篇"}],
                    "aggregate": {"hook_type_freq": {}, "hook_min_interval": 1},
                }
            ),
            "model_id": "m",
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "cost": 0.0,
            "elapsed": 0.1,
        }

        class _ReadOnlyDir:
            def mkdir(self, *args, **kwargs):
                raise PermissionError("Program Files is read-only")

        with mock.patch.object(pipeline_mod, "_resolve_debug_dir", return_value=_ReadOnlyDir()), \
             mock.patch.object(pipeline_mod.llm_client, "resolve_model", return_value=("m", {"model_name": "m"})), \
             mock.patch.object(pipeline_mod.llm_client, "chat", side_effect=[bad_resp, good_resp]):
            out = pipeline_mod.run_pass("pass1_structure", slices, {}, dry_run=False, model_id="m")
        self.assertIn("chapter_analyses", out)

    # ------------------------------------------------------------------
    # J2: migrate.rel_path / resolve_rel_path 隔离目录与嵌套路径互逆
    # ------------------------------------------------------------------

    def test_rel_path_and_resolve_rel_path_roundtrip_under_isolated_and_nested_dirs(self):
        """ASSETS_ROOT 目录名非 'assets'（如 assets_root）或含子目录时，rel_path 与 resolve_rel_path 必须严格互逆。"""
        db.init_schema()
        db.apply_migrations()
        gp = config.ASSETS_ROOT / "alpha-genre-pack.json"
        gp.write_text(json.dumps({"meta": {"genre": "alpha"}, "rules": ["r1"]}), encoding="utf-8")
        nested = config.ASSETS_ROOT / "book_sub" / "c1-b0-pass1_structure.json"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text("{}", encoding="utf-8")

        rel_gp = migrate.rel_path(gp)
        rel_nested = migrate.rel_path(nested)
        self.assertEqual(migrate.resolve_rel_path(rel_gp), gp)
        self.assertEqual(migrate.resolve_rel_path(rel_nested), nested)
        self.assertEqual(migrate.resolve_rel_path(f"{config.ASSETS_ROOT.name}/{gp.name}"), gp)

        self.assertTrue(migrate.sync_asset(gp))
        asset_index.index.invalidate()
        ov = asset_index.index.get_overview()
        self.assertEqual(ov["total_genre_packs"], 1)
        self.assertEqual(ov["assets_by_kind"].get("genre_pack"), 1)

    # ------------------------------------------------------------------
    # J3: server.py 与 router.py 边界加固
    # ------------------------------------------------------------------

    def test_write_service_file_cleans_tmp_on_replace_failure(self):
        """write_service_file 在 os.replace 失败时必须清理遗留 .tmp 文件。"""
        with mock.patch("novel_desktop.server.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                server.write_service_file("127.0.0.1", 8000, token="tok", token_required=False)
        leftovers = list(config.STATE_ROOT.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_gui_server_start_closes_httpd_when_post_bind_step_fails(self):
        """_start_inner 绑定 HTTP 套接字后若后续步骤抛错，必须关闭 httpd 并释放单实例锁。"""
        p = _free_port()
        srv1 = server.GuiServer(preferred_port=p)
        with mock.patch("novel_desktop.server.threading.Thread.start", side_effect=RuntimeError("thread boom")):
            with self.assertRaises(RuntimeError):
                srv1.start()
        self.assertIsNone(getattr(srv1, "_httpd", None))
        self.assertFalse(config.LOCK_PATH.exists())

        srv2 = server.GuiServer(preferred_port=p)
        host, port = srv2.start()
        try:
            self.assertEqual(host, "127.0.0.1")
            self.assertEqual(port, p)
        finally:
            srv2.shutdown()

    def test_router_rejects_bool_float_and_negative_pagination_params(self):
        """/api/assets、/api/asset、/api/writing/stats 必须拒绝 bool/float/负数整型参数（400）。"""
        bad_cases = [
            ("GET", "/api/assets", {"offset": -1}),
            ("GET", "/api/assets", {"limit": 0}),
            ("GET", "/api/assets", {"offset": True}),
            ("GET", "/api/assets", {"limit": 1.5}),
            ("GET", "/api/asset", {"book_id": "b1", "chapter": True, "pass": "pass1_structure"}),
            ("GET", "/api/asset", {"book_id": "b1", "batch": 1.2, "pass": "pass1_structure"}),
            ("GET", "/api/writing/stats", {"days": True}),
            ("GET", "/api/writing/stats", {"days": 3.5}),
        ]
        for method, path, query in bad_cases:
            with self.subTest(path=path, query=query), self.assertRaises(ServiceError) as cm:
                router.dispatch(method, path, {}, dict(query))
            self.assertEqual(cm.exception.code, 400)

    def test_admin_login_rejects_non_string_credentials_with_400(self):
        """POST /api/admin/login 传入非字符串 username/password 时必须返回 400 而非强转字符串。"""
        srv = server.GuiServer(preferred_port=_free_port())
        host, port = srv.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            url = f"http://{host}:{port}/api/admin/login"
            for bad_body in (
                {"username": ["admin"], "password": "pw"},
                {"username": "admin", "password": True},
            ):
                req = urllib.request.Request(
                    url,
                    data=json.dumps(bad_body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    opener.open(req, timeout=5)
                self.assertEqual(cm.exception.code, 400)
                cm.exception.close()
        finally:
            srv.shutdown()

    # ------------------------------------------------------------------
    # J4: mcp_server.py JSON-RPC 参数类型与有限正浮点数防御
    # ------------------------------------------------------------------

    def test_mcp_rejects_non_object_arguments_for_tools_call_and_prompts_get(self):
        """tools/call 与 prompts/get 的 arguments 非 JSON 对象时必须返回 -32602。"""
        dummy_args = types.SimpleNamespace(no_auto_serve=True, keep_alive=False, base_url=None, token=None, timeout=5.0)

        resp_tool = mcp_server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "novel_words_count", "arguments": "not-an-object"},
            },
            dummy_args,
            self._tmp,
        )
        assert resp_tool is not None
        self.assertEqual(resp_tool["error"]["code"], -32602)

        resp_prompt = mcp_server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "prompts/get",
                "params": {"name": "dissect_book", "arguments": ["bad-list"]},
            },
            dummy_args,
            self._tmp,
        )
        assert resp_prompt is not None
        self.assertEqual(resp_prompt["error"]["code"], -32602)

    def test_mcp_opt_pos_float_rejects_bool_nan_inf_and_non_positive(self):
        """_opt_pos_float 必须拒绝 bool / <=0 / NaN / Inf，接受有限正数与 None 默认值。"""
        self.assertEqual(mcp_server._opt_pos_float({}, "timeout", default=60.0), 60.0)
        self.assertEqual(mcp_server._opt_pos_float({"timeout": 12.5}, "timeout", default=60.0), 12.5)
        for bad in (True, False, 0, -1.5, float("nan"), float("inf"), float("-inf"), "abc"):
            with self.subTest(bad=bad), self.assertRaises(CommandError) as cm:
                mcp_server._opt_pos_float({"timeout": bad}, "timeout", default=60.0)
            self.assertEqual(cm.exception.exit_code, 2)


if __name__ == "__main__":
    unittest.main()
