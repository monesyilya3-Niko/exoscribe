"""Round G 内核/安全/并发/CLI 专项回归测试（纯标准库 unittest，全隔离）。"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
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

from gui import admin, auto_backup, config, db, model_service, system_service  # noqa: E402
from gui.services import ServiceError  # noqa: E402
from novel_cli import discovery, shell  # noqa: E402
from novel_core import proc  # noqa: E402
from novel_desktop import router as desktop_router  # noqa: E402
from novel_desktop import server as desktop_server  # noqa: E402


class TestRoundGHardening(unittest.TestCase):
    """覆盖 Round G 修复的 9 项真实稳定性、安全与并发缺陷。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="round_g_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        system_service.invalidate_dir_size_cache()

    def tearDown(self):
        try:
            admin._sessions.clear()
            admin._failed_logins.clear()
            system_service.invalidate_dir_size_cache()
        finally:
            self._iso.__exit__(None, None, None)
            _isolation.remove_tree(self._tmp)

    def test_proc_pid_is_alive_handles_invalid_and_win_access_denied(self):
        """bool/0/负数直接判 False；Windows ERROR_ACCESS_DENIED (PID 4) 判存活。"""
        self.assertFalse(proc.pid_is_alive(True))  # type: ignore[arg-type]
        self.assertFalse(proc.pid_is_alive(False))  # type: ignore[arg-type]
        self.assertFalse(proc.pid_is_alive(0))
        self.assertFalse(proc.pid_is_alive(-99))
        self.assertTrue(proc.pid_is_alive(os.getpid()))
        if os.name == "nt":
            self.assertTrue(proc.win_pid_is_alive(4))
            self.assertTrue(proc.pid_is_alive(4))

        fake_kernel32 = mock.MagicMock()
        fake_kernel32.OpenProcess.return_value = 0
        with (
            mock.patch.object(os, "name", "nt"),
            mock.patch("ctypes.WinDLL", return_value=fake_kernel32, create=True) as win_dll_mock,
            mock.patch("ctypes.set_last_error", create=True),
            mock.patch("ctypes.get_last_error", return_value=5, create=True),
        ):
            self.assertTrue(proc.win_pid_is_alive(4321))
            self.assertTrue(proc.pid_is_alive(4321))
        win_dll_mock.assert_called_with("kernel32", use_last_error=True)

    def test_secret_store_win_dpapi_uses_use_last_error_and_roundtrips(self):
        """secret_store 在 Windows 上经 WinDLL(use_last_error=True) 完成加解密与错误报告。"""
        scripts_dir = str(ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import secret_store  # noqa: E402

        if os.name == "nt":
            raw = b'{"api_key":"sk-round-g-test"}'
            blob = secret_store._dpapi_protect(raw)
            self.assertEqual(secret_store._dpapi_unprotect(blob), raw)
            with self.assertRaises(OSError) as ctx:
                secret_store._dpapi_unprotect(b"not-a-valid-dpapi-blob")
            self.assertIn("err=", str(ctx.exception))

    def test_daily_backup_if_due_concurrent_runs_once(self):
        """跨日首次并发请求只能在锁内执行一次备份，不可重复触发。"""
        saved_date = auto_backup._last_backup_date
        auto_backup._last_backup_date = None
        calls = {"n": 0}
        barrier = threading.Barrier(8)
        errors: list[BaseException] = []

        def fake_backup():
            time.sleep(0.03)
            calls["n"] += 1
            return self._tmp / "index.db.bak-20261202-000001"

        def worker():
            try:
                barrier.wait(timeout=5.0)
                auto_backup.daily_backup_if_due()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        try:
            from gui import migrate

            with mock.patch.object(migrate, "backup", side_effect=fake_backup):
                threads = [threading.Thread(target=worker) for _ in range(8)]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=10.0)
            self.assertFalse(errors, errors)
            self.assertEqual(calls["n"], 1)
        finally:
            auto_backup._last_backup_date = saved_date

    def test_db_backup_to_failed_verify_leaves_no_corrupt_file(self):
        """校验失败时 db.backup_to 不得在正式目录留下损坏备份或临时文件。"""
        db.init_schema()
        dst = self._tmp / "backups" / "index.db.bak-20261202-120000"
        with mock.patch.object(db, "_verify_backup", side_effect=RuntimeError("corrupt")):
            with self.assertRaises(RuntimeError):
                db.backup_to(dst)
        self.assertFalse(dst.exists())
        leftovers = list(dst.parent.glob("*.tmp*"))
        self.assertEqual(leftovers, [])

        # 验证正常备份可落盘且无残余临时文件
        db.backup_to(dst)
        self.assertTrue(dst.is_file())
        self.assertEqual(list(dst.parent.glob("*.tmp*")), [])

    def test_system_settings_handles_corrupt_sections_and_concurrent_updates(self):
        """settings.json 出现非 dict 节时不 500，并发 update_settings 不丢失或损坏 JSON。"""
        settings_fp = config.STATE_ROOT / "settings.json"
        settings_fp.parent.mkdir(parents=True, exist_ok=True)
        settings_fp.write_text(
            json.dumps({"thresholds": None, "writing": "broken", "ui": 123}),
            encoding="utf-8",
        )

        cur = system_service.get_settings()
        self.assertEqual(cur["thresholds"]["quality_pass_line"], 75)
        self.assertEqual(cur["writing"]["default_words"], 2400)
        self.assertEqual(cur["ui"]["mode"], "simple")
        self.assertIn("EXOSCRIBE_PORT", cur["env_overrides"])

        updated = system_service.update_settings({"thresholds": {"quality_pass_line": 82}})
        self.assertEqual(updated["thresholds"]["quality_pass_line"], 82)

        barrier = threading.Barrier(6)
        errors: list[BaseException] = []

        def updater(idx: int):
            try:
                barrier.wait(timeout=5.0)
                if idx % 2 == 0:
                    system_service.update_settings({"ui": {"mode": "advanced"}})
                else:
                    system_service.update_settings({"writing": {"default_words": 2600}})
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=updater, args=(i,)) for i in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10.0)
        self.assertFalse(errors, errors)
        final_saved = json.loads(settings_fp.read_text(encoding="utf-8"))
        self.assertEqual(final_saved["ui"]["mode"], "advanced")
        self.assertEqual(final_saved["writing"]["default_words"], 2600)
        self.assertEqual(list(settings_fp.parent.glob("settings.json.*.tmp")), [])

    def test_config_get_or_create_agent_token_concurrent_returns_same_token(self):
        """多线程/进程并发初始化 .agent_token 时所有调用方必须获得同一份持久化令牌。"""
        barrier = threading.Barrier(8)
        tokens: list[str] = []
        tok_lock = threading.Lock()
        errors: list[BaseException] = []

        def grab():
            try:
                barrier.wait(timeout=5.0)
                tok = config.get_or_create_agent_token()
                with tok_lock:
                    tokens.append(tok)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=grab) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10.0)
        self.assertFalse(errors, errors)
        self.assertEqual(len(tokens), 8)
        self.assertEqual(len(set(tokens)), 1, f"并发生成了多份不同令牌：{tokens}")
        disk_token = config.agent_token_file().read_text(encoding="utf-8").strip()
        self.assertEqual(tokens[0], disk_token)
        self.assertEqual(list(config.STATE_ROOT.glob(".agent_token.*.tmp")), [])

    def test_model_service_validates_optional_fields_crlf_headers_and_atomic_save(self):
        """model_service 严格拦截 CRLF header 与非法可选字段；llm_client.save_models 原子落盘。"""
        cfg: dict[str, dict] = {"models": {}, "roles": {}, "routes": {}}
        secrets: dict[str, str] = {}

        with (
            mock.patch("gui.model_service.engine_adapter.models_load", side_effect=lambda: cfg),
            mock.patch("gui.model_service.engine_adapter.models_save", side_effect=lambda c: cfg.update(c)),
            mock.patch("gui.model_service.engine_adapter.secrets_load", side_effect=lambda: secrets),
            mock.patch("gui.model_service.engine_adapter.secrets_save", side_effect=lambda s: secrets.update(s)),
        ):
            self.assertFalse(model_service._model_has_key({}, "m1", {"api_key_env": 123}))
            base = {
                "id": "m1",
                "protocol": "openai",
                "base_url": "https://api.example.com/v1",
                "model_name": "gpt-4o-mini",
            }
            for bad_patch in (
                {"api_key_env": 123},
                {"note": ["bad"]},
                {"context_window": True},
                {"context_window": 0},
                {"context_window": -100},
                {"context_window": 1.5},
                {"extra_headers": {"X-Evil\r\nInjected": "1"}},
                {"extra_headers": {"X-Val": "abc\nX-Bypass: 1"}},
                {"extra_headers": {"X-Num": 42}},
            ):
                with self.assertRaises(ServiceError, msg=repr(bad_patch)) as ctx:
                    model_service.add_model({**base, **bad_patch})
                self.assertEqual(ctx.exception.code, 400)

            created = model_service.add_model({
                **base,
                "context_window": 32768,
                "extra_headers": {"X-App": "Exoscribe"},
            })
            self.assertEqual(created["context_window"], 32768)
            self.assertEqual(created["extra_headers"], {"X-App": "Exoscribe"})
            with self.assertRaises(ServiceError) as ctx_upd:
                model_service.update_model("m1", {"extra_headers": {"X-Bad\nH": "v"}})
            self.assertEqual(ctx_upd.exception.code, 400)

        scripts_dir = str(ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import llm_client  # noqa: E402

        cfg_dir = self._tmp / "user_cfg"
        with mock.patch.object(llm_client, "user_config_dir", return_value=cfg_dir):
            llm_client.save_models({"version": 1, "models": {"m1": {"protocol": "openai"}}, "roles": {}, "routes": {}})
        saved_models = json.loads((cfg_dir / "models.json").read_text(encoding="utf-8"))
        self.assertIn("m1", saved_models["models"])
        self.assertEqual(list(cfg_dir.glob("models.json.*.tmp")), [])

    def test_server_exception_logs_mask_sensitive_query_and_write_service_managed_by(self):
        """异常日志必须脱敏查询参数凭据，write_service_file 优先 EXOSCRIBE_MANAGED_BY。"""
        srv_src = Path(desktop_server.__file__).read_text(encoding="utf-8")
        for line in srv_src.splitlines():
            if "_log.exception" in line:
                self.assertNotIn(", self.path)", line, f"未脱敏的异常路径日志：{line}")

        with mock.patch.dict(
            os.environ,
            {"EXOSCRIBE_MANAGED_BY": "novel-mcp", "NOVEL_LAB_MANAGED_BY": "legacy"},
            clear=False,
        ):
            svc_fp = desktop_server.write_service_file(
                "127.0.0.1", 18995, token="tok-x", token_required=True, managed_by="",
            )
            data = json.loads(svc_fp.read_text(encoding="utf-8"))
            self.assertEqual(data["managed_by"], "novel-mcp")

        h = desktop_server._Handler.__new__(desktop_server._Handler)
        h.command = "GET"
        h.path = "/api/overview?handshake=top-secret-token&handshake_token=sse-secret&auth=env-secret"
        h.headers = {}
        h._check_auth = lambda: True  # type: ignore[method-assign]
        h._inject_admin_ctx = lambda *_a: None  # type: ignore[method-assign]
        h._send_json = lambda *_a: None  # type: ignore[method-assign]

        with (
            mock.patch.object(desktop_router, "dispatch", side_effect=RuntimeError("boom")),
            self.assertLogs(desktop_server._log, level="ERROR") as captured,
        ):
            h.do_GET()

        joined = "\n".join(captured.output)
        self.assertNotIn("top-secret-token", joined)
        self.assertNotIn("sse-secret", joined)
        self.assertNotIn("env-secret", joined)
        self.assertIn("handshake=***", joined)

    def test_admin_audit_concurrent_and_dir_size_matches_files(self):
        """多线程并发 admin.audit 不产生损坏 JSONL，_dir_size 正常统计目录体积。"""
        barrier = threading.Barrier(8)
        errors: list[BaseException] = []

        def writer(tid_idx: int):
            try:
                barrier.wait(timeout=5.0)
                for j in range(20):
                    admin.audit("admin", "127.0.0.1", f"act.{tid_idx}", f"item-{j}")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=10.0)
        self.assertFalse(errors, errors)
        audit_fp = admin._audit_file()
        rows = [json.loads(ln) for ln in audit_fp.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(rows), 160)

        probe_dir = self._tmp / "dir_size_probe"
        (probe_dir / "sub").mkdir(parents=True, exist_ok=True)
        (probe_dir / "a.bin").write_bytes(b"a" * 100)
        (probe_dir / "sub" / "b.bin").write_bytes(b"b" * 250)
        self.assertEqual(admin._dir_size(probe_dir), 350)

    def test_shell_clears_stale_info_after_stop_and_blocks_case_insensitive_shell(self):
        """REPL 大小写无关拦截嵌套 shell/mcp，执行 stop 停服后重置 stale info。"""
        discovery.write_service(
            self._tmp,
            discovery.ServiceInfo(
                host="127.0.0.1", port=18998, pid=os.getpid(), managed_by="novel-shell",
            ),
        )
        dispatched: list[list[str]] = []

        def fake_dispatch(argv: list[str]) -> int:
            dispatched.append(list(argv))
            if argv and argv[-1] == "stop":
                discovery.clear_service(self._tmp)
            return 0

        fake_stdin = io.StringIO("SHELL\nMCP\nEXOSCRIBE stop\nhealth\n")
        fake_stdout = io.StringIO()
        fake_stderr = io.StringIO()
        args = SimpleNamespace(
            no_auto_serve=True,
            base_url=None,
            token=None,
            data_dir=str(self._tmp),
            timeout=60.0,
        )
        with (
            mock.patch.object(sys, "stdin", fake_stdin),
            mock.patch.object(sys, "stdout", fake_stdout),
            mock.patch.object(sys, "stderr", fake_stderr),
            mock.patch.object(
                shell,
                "_probe_mode",
                side_effect=lambda info_arg, _a: "agent_direct" if info_arg is not None else "offline",
            ),
        ):
            rc = shell.run_shell(args, self._tmp, dispatch_argv=fake_dispatch)

        self.assertEqual(rc, 0)
        err_out = fake_stderr.getvalue()
        self.assertEqual(err_out.count("不支持嵌套执行"), 2)
        self.assertEqual(len(dispatched), 2)
        self.assertEqual(dispatched[0][-1], "stop")
        self.assertEqual(dispatched[1][-1], "health")
        self.assertFalse(discovery.service_path(self._tmp).exists())


if __name__ == "__main__":
    unittest.main()
