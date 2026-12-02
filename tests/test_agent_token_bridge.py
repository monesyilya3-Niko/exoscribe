"""Agent 接入桥梁（2026-12-01，S4 补齐）。

背景（真实缺陷）
---------------
安装版桌面端由 Electron 以 ``gui/launch.py --no-browser`` 启动 → 生成一次性
握手令牌 → ``/api/*`` 必须携带 ``X-Handshake-Token``。而「Agent 接入」面板让
用户跑 ``novel health`` 等命令：

* 桌面端此前**从不写** ``service.json``（只有 ``novel serve`` 写）→ CLI 连
  「服务描述文件」都找不到；
* 即使指了 ``--url``，CLI 发的是 ``X-Auth-Token`` → 403。

结论：安装版上 Agent 根本连不上，面板是假功能。

修法：服务启动时为 Agent 生成**持久**令牌（数据目录 ``agent-token``，0600），
写进 ``service.json``；鉴权同时接受握手头与 Agent 令牌；CLI 发现服务时自动
读取令牌。本组守卫端到端验证这条链路。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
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

from novel_core import config  # noqa: E402
from novel_desktop import server as desktop_server  # noqa: E402

HANDSHAKE = "test-handshake-token-0123456789"


class TestAgentTokenBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = Path(tempfile.mkdtemp(prefix="agent_bridge_"))
        cls._iso = _isolation.isolate_paths(cls._tmp)
        cls._iso.__enter__()
        cls.srv = desktop_server.GuiServer(handshake_token=HANDSHAKE)
        cls.host, cls.port = cls.srv.start()
        cls.base = f"http://{cls.host}:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        try:
            cls.srv.shutdown()
        finally:
            cls._iso.__exit__(None, None, None)
            __import__("shutil").rmtree(cls._tmp, ignore_errors=True)

    # -- 工具 ---------------------------------------------------------------
    def call(self, path: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, {}

    # -- 用例 ---------------------------------------------------------------
    def test_service_file_written_with_agent_token(self):
        path = config.STATE_ROOT / "service.json"
        self.assertTrue(path.is_file(), "桌面端启动后应写 service.json（Agent 才能发现服务）")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(int(data["port"]), self.port)
        self.assertEqual(int(data["pid"]), __import__("os").getpid())
        self.assertTrue(data["token_required"])
        self.assertTrue(data.get("token"), "service.json 必须带 Agent 令牌")

    def test_agent_token_file_persisted(self):
        token_fp = config.agent_token_file()
        self.assertTrue(token_fp.is_relative_to(self._tmp),
                        f"agent_token_file() 未随 STATE_ROOT 隔离：{token_fp}")
        self.assertTrue(token_fp.is_file())
        token = token_fp.read_text(encoding="utf-8").strip()
        service = json.loads((config.STATE_ROOT / "service.json").read_text(encoding="utf-8"))
        self.assertEqual(token, service["token"], "service.json 里的令牌应与 agent-token 文件一致")

    def test_handshake_header_still_works(self):
        status, _ = self.call("/api/status", {"X-Handshake-Token": HANDSHAKE})
        self.assertEqual(status, 200)

    def test_agent_token_accepted_as_auth_header(self):
        token = config.agent_token_file().read_text(encoding="utf-8").strip()
        status, _ = self.call("/api/status", {"X-Auth-Token": token})
        self.assertEqual(status, 200,
                         "Agent 令牌应被接受（否则安装版上 CLI 永远 403）")

    def test_wrong_token_rejected(self):
        for headers in ({}, {"X-Handshake-Token": "wrong"}, {"X-Auth-Token": "wrong"}):
            status, _ = self.call("/api/status", headers)
            self.assertEqual(status, 403, f"{headers} 应被拒绝")

    def test_cli_discovers_service_and_authenticates(self):
        """真实链路：CLI 读 service.json → 自动带 Agent 令牌 → 拿到数据。"""
        from novel_cli import discovery
        from novel_cli.client import Client

        info, reason = discovery.discover(config.STATE_ROOT)
        self.assertIsNotNone(info, f"CLI 未能发现服务：{reason}")
        self.assertEqual(info.port, self.port)
        self.assertTrue(info.token, "discovery 应读回 Agent 令牌")

        client = Client(info)
        health = client.health(timeout=20)
        self.assertIsInstance(health, dict, f"CLI health 失败：{health}")
        self.assertTrue(health)

    def test_health_output_redacts_token(self):
        """`novel health` 常被贴进 issue/日志——令牌必须脱敏。"""
        from types import SimpleNamespace

        from novel_cli import commands

        args = SimpleNamespace(base_url=None, token=None)
        data, _meta = commands.cmd_health(args, config.STATE_ROOT)
        service = (data or {}).get("service") or {}
        self.assertTrue(service, "health 应返回 service 信息")
        self.assertEqual(service.get("token"), "***",
                         f"health 输出泄漏了完整令牌：{service.get('token')!r}")


class TestNovelLabDataDirEnv(unittest.TestCase):
    """验证仅设置 NOVEL_LAB_DATA_DIR 时，内核配置、动态令牌与 llm_client 全链跟随。"""

    def test_novel_lab_data_dir_redirects_config_and_llm_client(self):
        import os
        import subprocess

        tmp = Path(tempfile.mkdtemp(prefix="nld_env_"))
        try:
            env = dict(os.environ)
            env.pop("XUAN_DATA_DIR", None)
            env["NOVEL_LAB_DATA_DIR"] = str(tmp)
            env["PYTHONPATH"] = os.pathsep.join([
                str(ROOT),
                str(ROOT / "packages" / "novel-core" / "src"),
            ])
            code = (
                "import json; "
                "from novel_core import config; "
                "from scripts import llm_client; "
                "print(json.dumps({"
                "'state_root': str(config.STATE_ROOT), "
                "'token_file': str(config.agent_token_file()), "
                "'llm_cfg': str(llm_client.user_config_dir())"
                "}))"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            info = json.loads(proc.stdout.strip())
            resolved_tmp = tmp.resolve()
            self.assertEqual(Path(info["state_root"]).resolve(), resolved_tmp)
            self.assertTrue(Path(info["token_file"]).resolve().is_relative_to(resolved_tmp))
            self.assertEqual(Path(info["llm_cfg"]).resolve(), resolved_tmp / "config")
        finally:
            _isolation.remove_tree(tmp)


if __name__ == "__main__":
    unittest.main()
