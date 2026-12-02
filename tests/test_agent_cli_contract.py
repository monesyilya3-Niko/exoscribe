"""Agent CLI（packages/novel-cli）契约测试。

这是**两个产品线**里的 Agent 版入口，契约必须钉死：
- 输出永远是可直接 `json.loads` 的信封 `{"ok","data","error","meta"}`
- 成功与失败同构
- 退出码 0/1/2/3 与内容一致（Agent 靠退出码判断成败）

用真实服务跑（`novel serve` 起的就是桌面端同一套 HTTP 服务），
而不是 mock——否则测不到服务发现、鉴权头、启动等待这些真问题。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI_SRC = ROOT / "packages" / "novel-cli" / "src"


def _env(data_dir: Path) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(CLI_SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["EXOSCRIBE_DATA_DIR"] = str(data_dir)
    env["NOVEL_LAB_DATA_DIR"] = str(data_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run(args: list[str], data_dir: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "novel_cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


class TestAgentCliContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="novel_cli_qa_"))
        cls.started = _run(["serve", "--detach"], cls.tmp, timeout=180)
        if cls.started.returncode != 0:
            raise unittest.SkipTest(
                f"服务未能启动（环境问题？）：{cls.started.stdout[-400:]}"
                f"{cls.started.stderr[-400:]}")

    @classmethod
    def tearDownClass(cls):
        _run(["stop"], cls.tmp, timeout=60)
        time.sleep(0.5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _json(self, proc: subprocess.CompletedProcess) -> dict:
        self.assertTrue(proc.stdout.strip(), f"stdout 为空；stderr={proc.stderr[-400:]}")
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            self.fail(f"输出不是合法 JSON：{exc}\nstdout={proc.stdout[:600]}")

    # -- 信封 ---------------------------------------------------------------

    def test_success_envelope_shape(self):
        payload = self._json(_run(["health"], self.tmp))
        self.assertTrue(payload["ok"])
        self.assertIsNone(payload["error"])
        self.assertIn("data", payload)
        self.assertIn("meta", payload)
        self.assertEqual(payload["meta"]["command"], "health")

    def test_failure_envelope_is_same_shape(self):
        proc = _run(["api", "GET", "/api/does-not-exist"], self.tmp)
        payload = self._json(proc)
        self.assertFalse(payload["ok"])
        self.assertIsNone(payload["data"])
        for key in ("kind", "message"):
            self.assertIn(key, payload["error"])

    # -- 退出码 -------------------------------------------------------------

    def test_exit_code_success(self):
        proc = _run(["books"], self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stdout[-300:])
        self.assertTrue(self._json(proc)["ok"])

    def test_exit_code_runtime_failure(self):
        proc = _run(["api", "GET", "/api/does-not-exist"], self.tmp)
        self.assertEqual(proc.returncode, 1, "业务/HTTP 失败应为退出码 1")
        self.assertFalse(self._json(proc)["ok"])

    def test_exit_code_usage_error(self):
        proc = _run(["api"], self.tmp)  # 缺 method/path
        self.assertEqual(proc.returncode, 2, "参数错误应为退出码 2")

    # -- 服务发现 -----------------------------------------------------------

    def test_service_file_is_written(self):
        path = self.tmp / "service.json"
        self.assertTrue(path.is_file())
        info = json.loads(path.read_text(encoding="utf-8"))
        for key in ("pid", "host", "port"):
            self.assertIn(key, info)
        self.assertGreater(info["port"], 0)

    def test_health_reports_base_url_and_pid(self):
        payload = self._json(_run(["health"], self.tmp))
        self.assertTrue(payload["data"]["reachable"])
        self.assertTrue(payload["data"]["base_url"].startswith("http://"))
        self.assertIsNotNone(payload["data"]["service"]["pid"])

    def test_doctor_runs(self):
        payload = self._json(_run(["doctor"], self.tmp))
        self.assertTrue(payload["ok"])
        checks = {c["check"]: c for c in payload["data"]["checks"]}
        self.assertIn("python", checks)
        self.assertIn("repo_root", checks)
        self.assertTrue(checks["repo_root"]["ok"])

    # -- 逃生口 -------------------------------------------------------------

    def test_api_escape_hatch_get(self):
        payload = self._json(_run(["api", "GET", "/api/overview"], self.tmp))
        self.assertTrue(payload["ok"])
        self.assertIn("total_imported_books", payload["data"])

    def test_api_escape_hatch_rejects_bad_body(self):
        proc = _run(["api", "POST", "/api/x", "--body", "{not json"], self.tmp)
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(self._json(proc)["ok"])


class TestAgentCliWithoutService(unittest.TestCase):
    """服务没起时必须给出**可执行**的建议，而不是含糊报错。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="novel_cli_down_"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_health_exit_3_and_hint(self):
        proc = _run(["health"], self.tmp)
        self.assertEqual(proc.returncode, 3, "服务不可达应为退出码 3")
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["kind"], "service_unavailable")
        self.assertIn("hint", payload["error"])
        self.assertIn("serve", payload["error"]["hint"])

    def test_stale_service_file_is_cleaned(self):
        """service.json 指向已退出的进程：应识别为陈旧并清理，而不是傻等。"""
        (self.tmp / "service.json").write_text(json.dumps({
            "pid": 999999, "host": "127.0.0.1", "port": 1,
            "token_required": False, "started_at": "", "version": "x",
        }), encoding="utf-8")
        proc = _run(["health"], self.tmp)
        self.assertEqual(proc.returncode, 3)
        self.assertFalse((self.tmp / "service.json").is_file(),
                         "陈旧的 service.json 应被清理")


if __name__ == "__main__":
    unittest.main()
