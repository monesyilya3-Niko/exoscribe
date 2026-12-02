"""Agent 版零依赖 MCP stdio 服务器端到端测试（JSONL 与 Content-Length 双帧）。"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

import _isolation  # noqa: E402

from novel_cli.domain_commands import MCP_TOOL_NAMES  # noqa: E402
from novel_core import __version__ as CORE_VERSION  # noqa: E402
from novel_core import config  # noqa: E402
from novel_desktop import server as desktop_server  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    pp_parts = [str(ROOT / "packages" / "novel-cli" / "src")]
    if env.get("PYTHONPATH"):
        pp_parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _lsp_frame(obj: dict[str, Any]) -> bytes:
    payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload


def _parse_lsp_stream(raw: bytes) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    idx = 0
    total = len(raw)
    while idx < total:
        while idx < total and raw[idx:idx + 1] in (b"\r", b"\n", b" "):
            idx += 1
        if idx >= total:
            break
        sep = raw.find(b"\r\n\r\n", idx)
        sep_len = 4
        if sep == -1:
            sep = raw.find(b"\n\n", idx)
            sep_len = 2
        if sep == -1:
            raise AssertionError(f"缺少 LSP header 分隔符：{raw[idx:idx + 120]!r}")
        header = raw[idx:sep].decode("ascii")
        length = None
        for line in header.splitlines():
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        if length is None:
            raise AssertionError(f"缺少 Content-Length：{header!r}")
        body_start = sep + sep_len
        body_end = body_start + length
        body = raw[body_start:body_end]
        messages.append(json.loads(body.decode("utf-8")))
        idx = body_end
    return messages


class TestAgentMcpServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = Path(tempfile.mkdtemp(prefix="agent_mcp_"))
        cls._iso = _isolation.isolate_paths(cls._tmp)
        cls._iso.__enter__()
        cls.srv = desktop_server.GuiServer(
            preferred_port=_free_port(),
            handshake_token="mcp-test-handshake-token",
        )
        cls.host, cls.port = cls.srv.start()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.srv.shutdown()
        finally:
            cls._iso.__exit__(None, None, None)
            _isolation.remove_tree(cls._tmp)

    def _run_mcp(self, stdin_bytes: bytes, data_dir: Path | None = None) -> tuple[int, bytes, str]:
        target_dir = data_dir or config.STATE_ROOT
        proc = subprocess.run(
            [sys.executable, "-m", "novel_cli", "--data-dir", str(target_dir), "mcp"],
            cwd=str(ROOT),
            env=_cli_env(),
            input=stdin_bytes,
            capture_output=True,
            timeout=30,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", "replace")

    def test_jsonl_full_session(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "novel_health", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "novel_deslop",
                    "arguments": {"text": "他感到非常愤怒，心中泛起滔天巨浪。", "lang": "zh"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_save_chapter",
                    "arguments": {
                        "project": "mcp_demo",
                        "chapter_no": 1,
                        "content": "风声掠过屋檐，他推开门。\n\n油灯晃了一下。",
                        "title": "第1章 初夜",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "novel_writing_projects", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "novel_api_request",
                    "arguments": {
                        "method": "POST",
                        "path": "/api/writing/count-words",
                        "body": {"text": "寒风吹过青石板"},
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "novel_constitution_check",
                    "arguments": {
                        "text": "林凡掏出手枪，哈哈大笑。",
                        "rules": [
                            {
                                "id": "no-gun",
                                "name": "禁火器",
                                "severity": "high",
                                "terms": ["手枪"],
                                "penalty": 20,
                            },
                        ],
                        "characters_forbidden": {"林凡": ["哈哈"]},
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            },
        ]
        stdin_bytes = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests).encode("utf-8") + b"\n"
        rc, out, err = self._run_mcp(stdin_bytes)
        self.assertEqual(rc, 0, err)
        lines = [line for line in out.decode("utf-8").splitlines() if line.strip()]
        # notifications/initialized 不回包：共 10 条有 id 的响应
        self.assertEqual(len(lines), 10, f"实际行数={len(lines)}: {lines}")
        by_id = {json.loads(line)["id"]: json.loads(line) for line in lines}

        init_res = by_id[1]["result"]
        self.assertEqual(init_res["serverInfo"]["version"], CORE_VERSION)
        self.assertEqual(by_id[2]["result"], {})

        tools = by_id[3]["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], MCP_TOOL_NAMES)

        for ok_id in (4, 5, 6, 7, 8, 9):
            res = by_id[ok_id]["result"]
            self.assertFalse(res["isError"], f"id={ok_id} failed: {res}")
            payload = json.loads(res["content"][0]["text"])
            self.assertIsNotNone(payload)

        # projects 里应可见刚写入章节的 mcp_demo
        projs = json.loads(by_id[7]["result"]["content"][0]["text"])
        self.assertTrue(any(p.get("id") == "mcp_demo" or p.get("name") == "mcp_demo" for p in projs))

        # constitution 应同时命中规则违宪与角色禁语
        const_res = json.loads(by_id[9]["result"]["content"][0]["text"])
        self.assertFalse(const_res["is_compliant"])
        self.assertTrue(const_res.get("character_voice_alerts"))

        # 未知工具应通过 MCP tools/call 错误信封返回 isError=True 而非崩进程
        err_res = by_id[10]["result"]
        self.assertTrue(err_res["isError"])

    def test_content_length_lsp_framing(self):
        frames = (
            _lsp_frame({
                "jsonrpc": "2.0",
                "id": "lsp-1",
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            })
            + _lsp_frame({
                "jsonrpc": "2.0",
                "id": "lsp-2",
                "method": "tools/call",
                "params": {"name": "novel_health", "arguments": {}},
            })
        )
        rc, out, err = self._run_mcp(frames)
        self.assertEqual(rc, 0, err)
        msgs = _parse_lsp_stream(out)
        self.assertEqual([m["id"] for m in msgs], ["lsp-1", "lsp-2"])
        self.assertEqual(msgs[0]["result"]["serverInfo"]["version"], CORE_VERSION)
        self.assertFalse(msgs[1]["result"]["isError"])

    def test_service_unavailable_returns_is_error_and_stays_alive(self):
        empty_dir = Path(tempfile.mkdtemp(prefix="mcp_down_"))
        try:
            frames = (
                json.dumps({
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "novel_health", "arguments": {}},
                }).encode("utf-8")
                + b"\n"
                + json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}).encode("utf-8")
                + b"\n"
            )
            rc, out, err = self._run_mcp(frames, data_dir=empty_dir)
            self.assertEqual(rc, 0, err)
            resps = [json.loads(line) for line in out.decode("utf-8").splitlines() if line.strip()]
            self.assertEqual(len(resps), 2)
            self.assertTrue(resps[0]["result"]["isError"])
            self.assertEqual(resps[1]["result"], {})
        finally:
            _isolation.remove_tree(empty_dir)


if __name__ == "__main__":
    unittest.main()
