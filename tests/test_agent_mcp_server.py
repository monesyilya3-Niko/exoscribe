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
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

import _isolation  # noqa: E402

from novel_cli.domain_commands import (  # noqa: E402
    MCP_PROMPT_NAMES,
    MCP_RESOURCE_TEMPLATES,
    MCP_RESOURCE_URIS,
    MCP_TOOL_NAMES,
)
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

    def _run_mcp(self, stdin_bytes: bytes, data_dir: Path | None = None,
                 extra_env: dict[str, str] | None = None,
                 extra_args: list[str] | None = None,
                 timeout: int = 30) -> tuple[int, bytes, str]:
        target_dir = data_dir or config.STATE_ROOT
        env = _cli_env()
        if extra_env:
            env.update(extra_env)
        cmd = [
            sys.executable, "-m", "novel_cli",
            "--data-dir", str(target_dir),
            "mcp", *(extra_args or []),
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            env=env,
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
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
        self.assertEqual(init_res["serverInfo"]["name"], "exoscribe")
        self.assertEqual(init_res["serverInfo"]["version"], CORE_VERSION)
        for cap_key in ("tools", "resources", "prompts", "logging"):
            self.assertIn(cap_key, init_res["capabilities"])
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
            rc, out, err = self._run_mcp(
                frames, data_dir=empty_dir, extra_args=["--no-auto-serve"],
            )
            self.assertEqual(rc, 0, err)
            resps = [json.loads(line) for line in out.decode("utf-8").splitlines() if line.strip()]
            self.assertEqual(len(resps), 2)
            self.assertTrue(resps[0]["result"]["isError"])
            self.assertEqual(resps[1]["result"], {})
        finally:
            _isolation.remove_tree(empty_dir)

    def test_dual_mode_agent_direct_tools_session(self):
        """MCP 工具完整验证双模式检测、auto 自动接管拆书、提交 Pass 与写作 Prompt/接管生成。"""
        book_fp = self._tmp / "mcp_dual_book.txt"
        book_fp.write_text(
            "\n\n".join(f"第{i}章 雪夜\n\n孤灯照雪，长剑未寒。" * 30 for i in range(1, 7)),
            encoding="utf-8",
        )
        setup_reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "novel_models_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "novel_import_book", "arguments": {"path": str(book_fp)}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "novel_assets_list", "arguments": {"kind": "voice", "limit": 1}}},
        ]
        stdin1 = "\n".join(json.dumps(r, ensure_ascii=False) for r in setup_reqs).encode("utf-8") + b"\n"
        with mock.patch.dict(os.environ, {"NOVEL_LAB_FORCE_NO_MODEL": "1"}, clear=False):
            rc, out, err = self._run_mcp(stdin1, extra_env={"NOVEL_LAB_FORCE_NO_MODEL": "1"})
        self.assertEqual(rc, 0, err)
        by_id1 = {json.loads(ln)["id"]: json.loads(ln) for ln in out.decode("utf-8").splitlines() if ln.strip()}

        mstat = json.loads(by_id1[2]["result"]["content"][0]["text"])
        self.assertFalse(mstat["ready"])
        self.assertEqual(mstat["execution_mode"], "agent_direct")

        bid = json.loads(by_id1[3]["result"]["content"][0]["text"])["book_id"]
        assets = json.loads(by_id1[4]["result"]["content"][0]["text"])["items"]
        raw_vid = assets[0].get("id") or assets[0].get("asset_id")
        voice_ref = str(raw_vid) if str(raw_vid).startswith("voice:") else f"voice:{raw_vid}"

        pass1_payload = {
            "chapter_analyses": [
                {
                    "chapter": str(i),
                    "title": f"第{i}章 雪夜",
                    "role": "推进",
                    "beats": ["埋线与压迫"],
                    "hook": {"type": "悬念", "strength": "strong", "note": "门外响起叩门声"},
                    "foreshadow": [f"暗线{i}"],
                    "summary": "主角于孤灯下布下后手。",
                }
                for i in range(1, 5)
            ],
            "aggregate": {"climax_cycle": 3},
        }
        flow_reqs = [
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "novel_analyze",
                    "arguments": {"book_id": bid, "genre": "xuanhuan", "include_first_prompt": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "novel_takeover_get", "arguments": {"book_id": bid}},
            },
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "novel_takeover_submit",
                    "arguments": {"book_id": bid, "pass_name": "pass1_structure", "content": pass1_payload},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "novel_api_request",
                    "arguments": {"method": "POST", "path": "/api/writing/projects", "body": {"name": "mcp_dual_proj"}},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_inject",
                    "arguments": {"voice": voice_ref, "project": "mcp_dual_proj", "chapter_no": 1, "task_outline": "雪夜破阵"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_generate",
                    "arguments": {"project": "mcp_dual_proj", "chapter_no": 1, "voice": voice_ref, "task": "雪夜破阵"},
                },
            },
        ]
        stdin2 = "\n".join(json.dumps(r, ensure_ascii=False) for r in flow_reqs).encode("utf-8") + b"\n"
        with mock.patch.dict(os.environ, {"NOVEL_LAB_FORCE_NO_MODEL": "1"}, clear=False):
            rc, out2, err2 = self._run_mcp(stdin2, extra_env={"NOVEL_LAB_FORCE_NO_MODEL": "1"})
        self.assertEqual(rc, 0, err2)
        by_id2 = {json.loads(ln)["id"]: json.loads(ln) for ln in out2.decode("utf-8").splitlines() if ln.strip()}

        for rid in (10, 11, 12, 13, 14, 15):
            self.assertFalse(by_id2[rid]["result"]["isError"], f"id={rid} failed: {by_id2[rid]}")

        ana_res = json.loads(by_id2[10]["result"]["content"][0]["text"])
        self.assertEqual(ana_res["execution_mode"], "agent_direct")
        self.assertEqual(ana_res["first_prompt"]["pass_name"], "pass1_structure")

        tget_res = json.loads(by_id2[11]["result"]["content"][0]["text"])
        self.assertEqual(tget_res["pass_name"], "pass1_structure")

        tsub_res = json.loads(by_id2[12]["result"]["content"][0]["text"])
        self.assertEqual(tsub_res["next_pass"], "pass2_character")

        inj_res = json.loads(by_id2[14]["result"]["content"][0]["text"])
        self.assertIn("雪夜破阵", inj_res["prompt"])

        gen_res = json.loads(by_id2[15]["result"]["content"][0]["text"])
        self.assertEqual(gen_res["execution_mode"], "agent_direct")
        self.assertFalse(gen_res["used_api_key"])
        self.assertTrue(gen_res.get("prompt"))
        self.assertTrue(gen_res.get("next_steps"))

    def test_resources_prompts_and_logging(self):
        """MCP 完整协议：resources/list|read、prompts/list|get、logging/setLevel 与 notifications/cancelled。"""
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 999}},
            {"jsonrpc": "2.0", "id": 2, "method": "logging/setLevel", "params": {"level": "debug"}},
            {"jsonrpc": "2.0", "id": 3, "method": "logging/setLevel", "params": {"level": "bogus"}},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "novel://status"}},
            {"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "novel://models"}},
            {"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": "novel://books"}},
            {"jsonrpc": "2.0", "id": 8, "method": "resources/read", "params": {"uri": "novel://projects"}},
            {"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {"uri": "novel://capabilities"}},
            {"jsonrpc": "2.0", "id": 10, "method": "resources/read", "params": {"uri": "novel://unknown"}},
            {"jsonrpc": "2.0", "id": 11, "method": "prompts/list"},
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "prompts/get",
                "params": {"name": "dissect_book", "arguments": {"book_id": "demo-book", "genre": "xuanhuan"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "prompts/get",
                "params": {"name": "write_chapter", "arguments": {"project": "p1", "chapter_no": 1}},
            },
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "prompts/get",
                "params": {"name": "polish_chapter", "arguments": {"text": "章节样本正文", "platform_id": "qidian"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "prompts/get",
                "params": {"name": "dissect_book", "arguments": {}},
            },
        ]
        stdin_bytes = "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs).encode("utf-8") + b"\n"
        rc, out, err = self._run_mcp(stdin_bytes)
        self.assertEqual(rc, 0, err)
        by_id = {json.loads(ln)["id"]: json.loads(ln) for ln in out.decode("utf-8").splitlines() if ln.strip()}
        self.assertEqual(len(by_id), 15)

        self.assertEqual(by_id[2]["result"], {})
        self.assertEqual(by_id[3]["error"]["code"], -32602)

        res_list = by_id[4]["result"]["resources"]
        self.assertEqual([r["uri"] for r in res_list], MCP_RESOURCE_URIS)
        for rid, expected_uri in zip((5, 6, 7, 8, 9), MCP_RESOURCE_URIS, strict=True):
            contents = by_id[rid]["result"]["contents"]
            self.assertEqual(contents[0]["uri"], expected_uri)
            self.assertIsNotNone(json.loads(contents[0]["text"]))
        self.assertEqual(by_id[10]["error"]["code"], -32602)

        prompt_list = by_id[11]["result"]["prompts"]
        self.assertEqual([p["name"] for p in prompt_list], MCP_PROMPT_NAMES)
        for rid in (12, 13, 14):
            msgs = by_id[rid]["result"]["messages"]
            self.assertTrue(msgs[0]["content"]["text"].strip())
        self.assertEqual(by_id[15]["error"]["code"], -32602)

    def test_mcp_lazy_auto_serve_and_cleanup_on_eof(self):
        """未预先启服务时 `mcp` 应懒拉起本地服务并在 EOF 时自动关闭清理 service.json。"""
        empty_dir = Path(tempfile.mkdtemp(prefix="mcp_autostart_"))
        try:
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "novel://capabilities"}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "novel_health", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "novel://books"}},
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "novel_api_request",
                        "arguments": {"method": "GET", "path": "/api/system/agent-info"},
                    },
                },
            ]
            stdin_bytes = "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs).encode("utf-8") + b"\n"
            rc, out, err = self._run_mcp(stdin_bytes, data_dir=empty_dir, timeout=60)
            self.assertEqual(rc, 0, err)
            by_id = {json.loads(ln)["id"]: json.loads(ln) for ln in out.decode("utf-8").splitlines() if ln.strip()}
            cap_data = json.loads(by_id[2]["result"]["contents"][0]["text"])
            self.assertFalse(cap_data["server_reachable"])
            health_res = by_id[3]["result"]
            self.assertFalse(health_res["isError"], health_res)
            health_payload = json.loads(health_res["content"][0]["text"])
            self.assertIn("disk", health_payload)
            self.assertIn("model", health_payload)
            books_payload = json.loads(by_id[4]["result"]["contents"][0]["text"])
            self.assertIn("books", books_payload)
            info_res = by_id[5]["result"]
            self.assertFalse(info_res["isError"], info_res)
            info_payload = json.loads(info_res["content"][0]["text"])
            self.assertEqual(info_payload.get("managed_by"), "novel-mcp")
            self.assertFalse((empty_dir / "service.json").exists(), "MCP EOF 后应关闭并清理自启服务")
        finally:
            _isolation.remove_tree(empty_dir)

    def test_new_native_tools_and_input_validation(self):
        """验证 5 个新增高频 MCP 工具与参数校验/novel_api_request 安全边界。"""
        book_fp = self._tmp / "mcp_native_tools_book.txt"
        book_fp.write_text(
            "\n\n".join(f"第{i}章 青石街\n\n寒风吹过青石板，檐角铁马叮当作响。" * 25 for i in range(1, 6)),
            encoding="utf-8",
        )
        export_out = self._tmp / "exports" / "mcp_native_proj.md"

        setup_reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "novel_import_book", "arguments": {"path": str(book_fp)}},
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "novel_api_request",
                    "arguments": {"method": "POST", "path": "/api/writing/projects", "body": {"name": "mcp_native_proj"}},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_save_chapter",
                    "arguments": {
                        "project": "mcp_native_proj",
                        "chapter_no": 1,
                        "title": "第1章 青石街",
                        "content": "寒风吹过青石板。\n\n油灯晃了三下。",
                    },
                },
            },
        ]
        stdin1 = "\n".join(json.dumps(r, ensure_ascii=False) for r in setup_reqs).encode("utf-8") + b"\n"
        rc1, out1, err1 = self._run_mcp(stdin1)
        self.assertEqual(rc1, 0, err1)
        by_id1 = {json.loads(ln)["id"]: json.loads(ln) for ln in out1.decode("utf-8").splitlines() if ln.strip()}
        for rid in (2, 3, 4):
            self.assertFalse(by_id1[rid]["result"]["isError"], f"setup id={rid} failed: {by_id1[rid]}")
        bid = json.loads(by_id1[2]["result"]["content"][0]["text"])["book_id"]

        reqs = [
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "novel_takeover_status", "arguments": {"book_id": bid}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "novel_writing_chapters", "arguments": {"project": "mcp_native_proj"}}},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "novel_writing_read_chapter", "arguments": {"project": "mcp_native_proj", "chapter_no": 1}}},
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_export",
                    "arguments": {"project": "mcp_native_proj", "format": "md", "out_path": str(export_out)},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "novel_words_count", "arguments": {"text": "寒风吹过青石板 test", "mode": "auto"}},
            },
            # 输入校验与 novel_api_request 安全防线
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {"name": "novel_api_request", "arguments": {"method": "TRACE", "path": "/api/system/status"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 16,
                "method": "tools/call",
                "params": {"name": "novel_api_request", "arguments": {"method": "GET", "path": "/etc/passwd"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 17,
                "method": "tools/call",
                "params": {"name": "novel_api_request", "arguments": {"method": "GET", "path": "/api/../secret"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 18,
                "method": "tools/call",
                "params": {"name": "novel_book_results", "arguments": {"book_id": ""}},
            },
            {
                "jsonrpc": "2.0",
                "id": 19,
                "method": "tools/call",
                "params": {"name": "novel_deslop", "arguments": {"text": "   "}},
            },
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_save_chapter",
                    "arguments": {"project": "mcp_native_proj", "chapter_no": 0, "content": "正文"},
                },
            },
            {"jsonrpc": "2.0", "id": 21, "method": "ping"},
        ]
        stdin2 = "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs).encode("utf-8") + b"\n"
        rc2, out2, err2 = self._run_mcp(stdin2)
        self.assertEqual(rc2, 0, err2)
        by_id2 = {json.loads(ln)["id"]: json.loads(ln) for ln in out2.decode("utf-8").splitlines() if ln.strip()}

        for ok_id in (10, 11, 12, 13, 14):
            self.assertFalse(by_id2[ok_id]["result"]["isError"], f"id={ok_id} failed: {by_id2[ok_id]}")

        tstatus = json.loads(by_id2[10]["result"]["content"][0]["text"])
        self.assertEqual(tstatus["next_pass"], "pass1_structure")
        self.assertEqual(len(tstatus["pending_passes"]), 5)

        ch_list_text = by_id2[11]["result"]["content"][0]["text"]
        self.assertIn("第1章 青石街", ch_list_text)

        ch_read_text = by_id2[12]["result"]["content"][0]["text"]
        self.assertIn("寒风吹过青石板", ch_read_text)

        exp_payload = json.loads(by_id2[13]["result"]["content"][0]["text"])
        self.assertEqual(exp_payload["saved_to"], str(export_out.resolve()))
        self.assertGreater(exp_payload["bytes_written"], 0)
        self.assertTrue(export_out.is_file())
        self.assertIn("寒风吹过青石板", export_out.read_text(encoding="utf-8"))

        words_payload = json.loads(by_id2[14]["result"]["content"][0]["text"])
        self.assertGreater(words_payload["total"], 0)

        for err_id in (15, 16, 17, 18, 19, 20):
            self.assertTrue(by_id2[err_id]["result"]["isError"], f"id={err_id} 应触发参数校验错误: {by_id2[err_id]}")

        self.assertEqual(by_id2[21]["result"], {})

    def test_resource_templates_new_tools_and_epub_shunn_export(self):
        """验证 resources/templates/list、3 个新工具、epub/shunn 导出与 LSP 越界帧恢复。"""
        book_fp = self._tmp / "mcp_tmpl_book.txt"
        book_fp.write_text(
            "\n\n".join(f"第{i}章 霜钟\n\n风雪夜归人，孤灯照长阶。" * 25 for i in range(1, 6)),
            encoding="utf-8",
        )
        epub_out = self._tmp / "exports" / "mcp_tmpl_proj.epub"

        setup_reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "resources/templates/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "novel_import_book", "arguments": {"path": str(book_fp)}},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "novel_assets_list", "arguments": {"kind": "voice", "limit": 1}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "novel_writing_create_project", "arguments": {"name": "mcp_tmpl_proj"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_save_chapter",
                    "arguments": {
                        "project": "mcp_tmpl_proj",
                        "chapter_no": 1,
                        "title": "第1章 雪夜",
                        "content": "风雪夜归人，孤灯照长阶。\n\n推门入室。",
                    },
                },
            },
        ]
        stdin1 = "\n".join(json.dumps(r, ensure_ascii=False) for r in setup_reqs).encode("utf-8") + b"\n"
        rc1, out1, err1 = self._run_mcp(stdin1)
        self.assertEqual(rc1, 0, err1)
        by_id1 = {json.loads(ln)["id"]: json.loads(ln) for ln in out1.decode("utf-8").splitlines() if ln.strip()}

        tmpls = by_id1[2]["result"]["resourceTemplates"]
        self.assertEqual([t["uriTemplate"] for t in tmpls], MCP_RESOURCE_TEMPLATES)

        for rid in (3, 4, 5, 6):
            self.assertFalse(by_id1[rid]["result"]["isError"], f"setup id={rid} failed: {by_id1[rid]}")

        bid = json.loads(by_id1[3]["result"]["content"][0]["text"])["book_id"]
        first_asset = json.loads(by_id1[4]["result"]["content"][0]["text"])["items"][0]
        kind = str(first_asset.get("kind") or "voice")
        aid = str(first_asset.get("id") or first_asset.get("asset_id"))

        reqs = [
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "novel_book_info", "arguments": {"book_id": bid}},
            },
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "novel_asset_get", "arguments": {"kind": kind, "asset_id": aid}},
            },
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_export",
                    "arguments": {"project": "mcp_tmpl_proj", "format": "epub", "out_path": str(epub_out)},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "novel_writing_export",
                    "arguments": {"project": "mcp_tmpl_proj", "format": "shunn"},
                },
            },
            {"jsonrpc": "2.0", "id": 14, "method": "resources/read", "params": {"uri": f"novel://book/{bid}"}},
            {"jsonrpc": "2.0", "id": 15, "method": "resources/read", "params": {"uri": "novel://project/mcp_tmpl_proj/chapters"}},
            {"jsonrpc": "2.0", "id": 16, "method": "resources/read", "params": {"uri": f"novel://asset/{kind}/{aid}"}},
            {"jsonrpc": "2.0", "id": 17, "method": "resources/read", "params": {"uri": "novel://book/"}},
        ]
        stdin2 = "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs).encode("utf-8") + b"\n"
        rc2, out2, err2 = self._run_mcp(stdin2)
        self.assertEqual(rc2, 0, err2)
        by_id2 = {json.loads(ln)["id"]: json.loads(ln) for ln in out2.decode("utf-8").splitlines() if ln.strip()}

        for ok_id in (10, 11, 12, 13):
            self.assertFalse(by_id2[ok_id]["result"]["isError"], f"id={ok_id} failed: {by_id2[ok_id]}")

        binfo = json.loads(by_id2[10]["result"]["content"][0]["text"])
        self.assertEqual(binfo.get("book_id"), bid)
        self.assertIn("chapters", binfo)

        epub_res = json.loads(by_id2[12]["result"]["content"][0]["text"])
        self.assertEqual(epub_res["saved_to"], str(epub_out.resolve()))
        self.assertTrue(epub_out.read_bytes().startswith(b"PK\x03\x04"))

        shunn_res = json.loads(by_id2[13]["result"]["content"][0]["text"])
        self.assertIn("风雪夜归人", shunn_res.get("content", ""))

        r_book = json.loads(by_id2[14]["result"]["contents"][0]["text"])
        self.assertIn("chapters", r_book)
        self.assertIn("第1章 雪夜", by_id2[15]["result"]["contents"][0]["text"])
        self.assertTrue(json.loads(by_id2[16]["result"]["contents"][0]["text"]))
        self.assertEqual(by_id2[17]["error"]["code"], -32602)

        # 验证超限 Content-Length 头返回 -32700 且进程不退出、后续 LSP 消息继续正常响应
        bad_then_ping = (
            b"Content-Length: 99999999\r\n\r\n"
            + _lsp_frame({"jsonrpc": "2.0", "id": 99, "method": "ping"})
        )
        rc3, out3, err3 = self._run_mcp(bad_then_ping)
        self.assertEqual(rc3, 0, err3)
        first_line, rest_lsp = out3.split(b"\n", 1)
        err_msg = json.loads(first_line.decode("utf-8"))
        self.assertEqual(err_msg["error"]["code"], -32700)
        lsp_msgs = _parse_lsp_stream(rest_lsp)
        self.assertEqual(lsp_msgs, [{"jsonrpc": "2.0", "id": 99, "result": {}}])

    def test_lsp_header_order_and_opt_pos_int_validation(self):
        """验证 Content-Type 先于 Content-Length 的 LSP 帧与可选正整数严格校验。"""
        ping1 = json.dumps({"jsonrpc": "2.0", "id": 201, "method": "ping"}).encode("utf-8")
        frame1 = (
            f"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
            f"Content-Length: {len(ping1)}\r\n\r\n".encode("ascii")
            + ping1
        )
        bad_hdr_only = b"Content-Type: application/json\r\n\r\n"
        frame2 = _lsp_frame({"jsonrpc": "2.0", "id": 202, "method": "ping"})

        rc, out, err = self._run_mcp(frame1 + bad_hdr_only + frame2)
        self.assertEqual(rc, 0, err)

        sep1 = out.index(b"\r\n\r\n")
        len1 = int(out[:sep1].split(b":", 1)[1].strip())
        msg1_end = sep1 + 4 + len1
        msg1 = json.loads(out[sep1 + 4:msg1_end].decode("utf-8"))
        self.assertEqual(msg1, {"jsonrpc": "2.0", "id": 201, "result": {}})

        err_line, rest_lsp = out[msg1_end:].split(b"\n", 1)
        err_obj = json.loads(err_line.decode("utf-8"))
        self.assertEqual(err_obj["error"]["code"], -32700)
        self.assertIn("Content-Length", err_obj["error"]["message"])
        self.assertEqual(
            _parse_lsp_stream(rest_lsp),
            [{"jsonrpc": "2.0", "id": 202, "result": {}}],
        )

        bad_calls = [
            {
                "jsonrpc": "2.0",
                "id": 210,
                "method": "tools/call",
                "params": {"name": "novel_assets_list", "arguments": {"limit": True}},
            },
            {
                "jsonrpc": "2.0",
                "id": 211,
                "method": "tools/call",
                "params": {
                    "name": "novel_tension_analysis",
                    "arguments": {"text": "风雪夜归人", "segments_count": 0},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 212,
                "method": "tools/call",
                "params": {
                    "name": "novel_platform_diagnose",
                    "arguments": {"platform_id": "qidian", "chapter_text": "风雪夜归人", "chapter_num": -1},
                },
            },
        ]
        stdin_bad = "\n".join(json.dumps(r, ensure_ascii=False) for r in bad_calls).encode("utf-8") + b"\n"
        rc2, out2, err2 = self._run_mcp(stdin_bad)
        self.assertEqual(rc2, 0, err2)
        by_id = {json.loads(ln)["id"]: json.loads(ln) for ln in out2.decode("utf-8").splitlines() if ln.strip()}
        for rid in (210, 211, 212):
            self.assertTrue(by_id[rid]["result"]["isError"], by_id[rid])
            self.assertIn("正整数", by_id[rid]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
