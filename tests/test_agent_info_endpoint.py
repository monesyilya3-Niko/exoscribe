"""「Agent 接入」接口契约（S4）。

桌面端与 Agent 端共用同一份数据，但用户此前无从得知 Agent 该怎么连——
地址、令牌、命令全得翻文档。本接口把事实摊到界面上。

三个必须成立的点：
1. 端口来自**实际监听地址**，不是配置值（端口被占用会自动 +1，配置值会连错进程）
2. 监听 0.0.0.0 时对外展示 127.0.0.1（0.0.0.0 不是可连接地址）
3. 命令清单里的每条命令都必须以 ``novel `` 开头（否则用户复制了也跑不通）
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
from novel_desktop import router  # noqa: E402


class TestAgentInfoEndpoint(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="agentinfo_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        self._saved_runtime = dict(router.RUNTIME)
        self.addCleanup(self._restore)

    def _restore(self):
        router.RUNTIME.clear()
        router.RUNTIME.update(self._saved_runtime)
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    def _call(self) -> dict:
        payload = router._h_system_agent_info({}, {})
        self.assertEqual(payload["code"], 0)
        return payload["data"]

    def test_reports_actual_listening_port(self):
        router.RUNTIME.update({"host": "127.0.0.1", "port": 8123})
        data = self._call()
        self.assertEqual(data["port"], 8123)
        self.assertEqual(data["base_url"], "http://127.0.0.1:8123")

    def test_wildcard_bind_is_displayed_as_loopback(self):
        """监听 0.0.0.0 时不能把 0.0.0.0 当连接地址给用户。"""
        router.RUNTIME.update({"host": "0.0.0.0", "port": 9000})
        data = self._call()
        self.assertEqual(data["host"], "127.0.0.1")
        self.assertEqual(data["base_url"], "http://127.0.0.1:9000")

    def test_token_state_is_reported(self):
        router.RUNTIME.update({"port": 8000, "token_required": True})
        self.assertTrue(self._call()["token_required"])
        router.RUNTIME.update({"token_required": False})
        self.assertFalse(self._call()["token_required"])

    def test_commands_are_runnable(self):
        router.RUNTIME.update({"port": 8000})
        commands = self._call()["commands"]
        self.assertGreaterEqual(len(commands), 3)
        for cmd in commands:
            self.assertTrue(cmd["command"].startswith("novel "),
                            f"命令必须以 novel 开头，否则复制了跑不通：{cmd}")
            self.assertTrue(cmd.get("desc"), f"命令缺少说明：{cmd}")

    def test_reports_shared_data_dir(self):
        router.RUNTIME.update({"port": 8000})
        data = self._call()
        self.assertTrue(data["data_dir_shared"])
        from novel_core import config

        self.assertEqual(Path(data["data_dir"]), Path(config.STATE_ROOT))
        self.assertTrue(str(data["service_file"]).endswith("service.json"))

    def test_no_port_yields_empty_base_url(self):
        """端口未就绪（服务还没绑定）时不要编造地址。"""
        router.RUNTIME.update({"port": 0})
        data = self._call()
        self.assertEqual(data["base_url"], "")
        self.assertEqual(data["port"], 0)


if __name__ == "__main__":
    unittest.main()
