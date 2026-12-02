"""Agent 版 CLI 全业务命令与生命周期端到端测试（真实 HTTP 服务 + 隔离数据目录）。"""
from __future__ import annotations

import contextlib
import io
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

from novel_cli import __main__ as cli_main  # noqa: E402
from novel_cli.discovery import pid_alive  # noqa: E402
from novel_cli.domain_commands import CLI_COMMAND_CATALOG, MCP_TOOL_NAMES  # noqa: E402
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


class TestAgentCliBusinessCommands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = Path(tempfile.mkdtemp(prefix="agent_cli_biz_"))
        cls._iso = _isolation.isolate_paths(cls._tmp)
        cls._iso.__enter__()
        cls.srv = desktop_server.GuiServer(
            preferred_port=_free_port(),
            handshake_token="cli-biz-handshake-token",
        )
        cls.host, cls.port = cls.srv.start()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.srv.shutdown()
        finally:
            cls._iso.__exit__(None, None, None)
            _isolation.remove_tree(cls._tmp)

    def _run_cli(self, argv: list[str], *, stdin_text: str | None = None) -> tuple[int, dict[str, Any]]:
        out = io.StringIO()
        err = io.StringIO()
        old_stdin = sys.stdin
        if stdin_text is not None:
            sys.stdin = io.StringIO(stdin_text)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli_main.main(["--data-dir", str(config.STATE_ROOT), *argv])
        finally:
            sys.stdin = old_stdin
        raw = out.getvalue().strip()
        self.assertTrue(raw, f"命令 {argv} stdout 为空；stderr={err.getvalue()}")
        return rc, json.loads(raw)

    def test_capabilities_and_read_discovery(self):
        rc, env = self._run_cli(["capabilities"])
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["ok"])
        data = env["data"]
        self.assertEqual(data["cli_version"], CORE_VERSION)
        self.assertTrue(data["server_reachable"])
        self.assertEqual((data.get("agent_info") or {}).get("auth_mode"), "desktop_auto")
        self.assertEqual([c["name"] for c in data["commands"]], [c["name"] for c in CLI_COMMAND_CATALOG])
        self.assertEqual(data["mcp_tools"], MCP_TOOL_NAMES)

        for cmd in (["health"], ["status"], ["overview"], ["doctor"]):
            rc, res = self._run_cli(cmd)
            self.assertEqual(rc, 0, f"{cmd}: {res}")
            self.assertTrue(res["ok"])

        human_out = io.StringIO()
        human_err = io.StringIO()
        with contextlib.redirect_stdout(human_out), contextlib.redirect_stderr(human_err):
            rc_h = cli_main.main(["--data-dir", str(config.STATE_ROOT), "--human", "capabilities"])
        self.assertEqual(rc_h, 0, human_err.getvalue())
        table_text = human_out.getvalue()
        self.assertIn("capabilities", table_text)
        self.assertIn("mcp", table_text)

    def test_import_analyze_results_reports_and_asset(self):
        book_file = self._tmp / "sample_novel.txt"
        body_para = "夜雨打在青瓦上，少年收剑入鞘，缓步走过长街。街角灯笼微晃，茶馆里有人低声议论。"
        sample_text = (
            "第1章 夜雨青瓦\n\n" + (body_para * 8) + "\n\n"
            "第2章 长街故人\n\n" + (body_para * 8) + "\n"
        )
        book_file.write_text(sample_text, encoding="utf-8")

        rc, imp = self._run_cli(["import", str(book_file)])
        self.assertEqual(rc, 0, imp)
        book_id = imp["data"]["book_id"]

        rc, bk = self._run_cli(["book", book_id])
        self.assertEqual(rc, 0, bk)
        self.assertEqual(bk["data"]["book_id"], book_id)

        rc, off = self._run_cli(["analyze", book_id, "--mode", "offline"])
        self.assertEqual(rc, 0, off)
        self.assertEqual(off["data"]["book_id"], book_id)

        rc, res = self._run_cli(["results", book_id])
        self.assertEqual(rc, 0, res)
        self.assertIsInstance(res["data"], dict)

        rc, rep = self._run_cli(["reports"])
        self.assertEqual(rc, 0, rep)

        rc, assets_env = self._run_cli(["assets", "--limit", "5"])
        self.assertEqual(rc, 0, assets_env)
        items = (assets_env["data"] or {}).get("items") or []
        self.assertTrue(items, "默认隔离库启动后应同步内置资产")
        first = items[0]
        aid = first.get("id") or first.get("asset_id")
        kind = first["kind"]
        rc, detail = self._run_cli(["asset", kind, str(aid)])
        self.assertEqual(rc, 0, detail)

    def test_text_diagnostics_including_gbk_and_json_flags(self):
        gbk_file = self._tmp / "chapter_gbk.txt"
        gbk_text = (
            "第1章 风雪夜\n\n"
            "他在风雪中推开木门，炉火未熄。他感到非常愤怒，心中泛起滔天巨浪。\n"
            "桌上的冷茶还剩半盏，门外忽然传来急促的脚步声。\n"
        )
        gbk_file.write_bytes(gbk_text.encode("gbk"))

        rc, chk_text = self._run_cli(["check", "--text", gbk_text])
        self.assertEqual(rc, 0, chk_text)
        rc, chk_file = self._run_cli(["check", "--file", str(gbk_file)])
        self.assertEqual(rc, 0, chk_file)
        self.assertEqual(chk_text["data"].get("overall"), chk_file["data"].get("overall"))

        rc, des = self._run_cli(["deslop", "--file", str(gbk_file), "--lang", "zh"])
        self.assertEqual(rc, 0, des)
        self.assertIn("ai_score", des["data"])

        rc, poi = self._run_cli(["poison", "--text", "他被反派当众羞辱却笑着鞠躬退下"])
        self.assertEqual(rc, 0, poi)

        cf_path = self._tmp / "char_forbidden.json"
        cf_path.write_text(json.dumps({"林凡": ["哈哈"]}, ensure_ascii=False), encoding="utf-8")
        rules_json = json.dumps([
            {"id": "no-gun", "name": "古代禁火器", "severity": "high", "terms": ["手枪"], "penalty": 20},
        ], ensure_ascii=False)
        rc, const = self._run_cli([
            "constitution",
            "--text", "林凡从怀里掏出一把手枪，哈哈大笑。",
            "--rules", rules_json,
            "--characters-forbidden", f"@{cf_path}",
        ])
        self.assertEqual(rc, 0, const)
        self.assertFalse(const["data"].get("is_compliant", True))
        self.assertTrue(const["data"].get("violations"))
        self.assertTrue(const["data"].get("character_voice_alerts"))

        rc, ten = self._run_cli(["tension", "--text", gbk_text, "--segments", "6"])
        self.assertEqual(rc, 0, ten)

        rc, wrd = self._run_cli(["words", "--text", "风雪夜归人", "--mode", "zh"])
        self.assertEqual(rc, 0, wrd)

    def test_platform_and_essence_commands(self):
        rc, plist = self._run_cli(["platform", "list"])
        self.assertEqual(rc, 0, plist)

        sample = "第1章 开篇\n\n夜雨落瓦，长灯未灭。"
        for act in ("check", "diagnose", "format"):
            rc, pres = self._run_cli(["platform", act, "qidian", "--text", sample, "--title", "开篇"])
            self.assertEqual(rc, 0, f"{act}: {pres}")

        rc, st = self._run_cli(["essence", "stats"])
        self.assertEqual(rc, 0, st)
        self.assertGreater((st["data"] or {}).get("total_books", 0), 0)

        rc, books = self._run_cli(["essence", "books"])
        self.assertEqual(rc, 0, books)
        book_rows = (books["data"] or {}).get("books") or []
        self.assertTrue(book_rows)
        first_book_id = book_rows[0]["book_id"]

        rc, one = self._run_cli(["essence", "book", first_book_id])
        self.assertEqual(rc, 0, one)

        rc, e_assets = self._run_cli(["essence", "assets", "--book-id", first_book_id])
        self.assertEqual(rc, 0, e_assets)
        asset_rows = (e_assets["data"] or {}).get("assets") or []
        self.assertTrue(asset_rows)

        proj_name = "cli_essence_proj"
        self._run_cli(["project", "create", proj_name])
        rc, adopted = self._run_cli([
            "essence", "adopt", str(asset_rows[0]["id"]),
            "--project", proj_name, "--target-kind", "note",
        ])
        self.assertEqual(rc, 0, adopted)
        self._run_cli(["project", "delete", proj_name])

    def test_project_crud_export_and_api_body_variants(self):
        proj = "cli_proj_v14"
        renamed = "cli_proj_renamed"

        rc, created = self._run_cli(["project", "create", proj])
        self.assertEqual(rc, 0, created)

        rc, listed = self._run_cli(["project", "list"])
        self.assertEqual(rc, 0, listed)
        self.assertTrue(any(p.get("name") == proj or p.get("id") == proj for p in listed["data"]))

        rc, wr = self._run_cli([
            "project", "write", proj, "1",
            "--text", "青石街尽头飘来淡淡药香，他停住脚步。",
            "--title", "第1章 药香",
        ])
        self.assertEqual(rc, 0, wr)

        rc, chaps = self._run_cli(["project", "chapters", proj])
        self.assertEqual(rc, 0, chaps)
        self.assertTrue(chaps["data"])

        rc, rd = self._run_cli(["project", "read", proj, "1"])
        self.assertEqual(rc, 0, rd)
        self.assertIn("青石街", rd["data"].get("content", ""))

        txt_out = self._tmp / "out.txt"
        docx_out = self._tmp / "out.docx"
        epub_out = self._tmp / "out.epub"
        for fmt, out_fp in (("txt", txt_out), ("docx", docx_out), ("epub", epub_out)):
            rc, exp = self._run_cli(["project", "export", proj, "--format", fmt, "--out", str(out_fp)])
            self.assertEqual(rc, 0, f"{fmt}: {exp}")
            self.assertTrue(out_fp.is_file())
            self.assertGreater(exp["data"].get("bytes_written", 0), 0)
        self.assertTrue(docx_out.read_bytes().startswith(b"PK\x03\x04"))
        self.assertTrue(epub_out.read_bytes().startswith(b"PK\x03\x04"))

        rc, ren = self._run_cli(["project", "rename", proj, renamed])
        self.assertEqual(rc, 0, ren)

        rc, dch = self._run_cli(["project", "delete-chapter", renamed, "1"])
        self.assertEqual(rc, 0, dch)

        rc, dpr = self._run_cli(["project", "delete", renamed])
        self.assertEqual(rc, 0, dpr)

        # api --body @file 与 --body -
        body_fp = self._tmp / "words_body.json"
        body_fp.write_text('{"text": "风雪夜归人"}', encoding="utf-8")
        rc, a1 = self._run_cli(["api", "POST", "/api/writing/count-words", "--body", f"@{body_fp}"])
        self.assertEqual(rc, 0, a1)
        rc, a2 = self._run_cli(
            ["api", "POST", "/api/writing/count-words", "--body", "-"],
            stdin_text='{"text": "风雪夜归人"}',
        )
        self.assertEqual(rc, 0, a2)
        self.assertEqual(a1["data"], a2["data"])

    def test_stop_refuses_desktop_managed_service_without_force(self):
        rc, res = self._run_cli(["stop"])
        self.assertEqual(rc, 1, res)
        self.assertFalse(res["ok"])
        self.assertIn("desktop", (res.get("error") or {}).get("message", ""))
        rc_health, h = self._run_cli(["health"])
        self.assertEqual(rc_health, 0, h)
        self.assertTrue(h["data"]["reachable"])


class TestAgentServeStopLifecycle(unittest.TestCase):
    """子进程真实拉起 `novel serve --detach` 再优雅 `novel stop`。"""

    def test_serve_detach_health_and_graceful_stop(self):
        tmp = Path(tempfile.mkdtemp(prefix="agent_serve_"))
        pid: int | None = None
        try:
            env = _cli_env()
            serve = subprocess.run(
                [
                    sys.executable, "-m", "novel_cli",
                    "--data-dir", str(tmp),
                    "serve", "--detach", "--host", "127.0.0.1",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            self.assertEqual(serve.returncode, 0, serve.stderr or serve.stdout)
            serve_env = json.loads(serve.stdout)
            self.assertTrue(serve_env["ok"], serve_env)
            data = serve_env["data"]
            pid = int(data["pid"])
            self.assertEqual(data["managed_by"], "novel-cli")
            self.assertNotIn("token", data, "serve 输出不得泄漏明文令牌")

            svc_file = tmp / "service.json"
            self.assertTrue(svc_file.is_file())
            svc_raw = json.loads(svc_file.read_text(encoding="utf-8"))
            self.assertEqual(svc_raw.get("managed_by"), "novel-cli")
            self.assertTrue(svc_raw.get("token"), "子进程写入的持久 Agent 令牌应被保留")

            health = subprocess.run(
                [sys.executable, "-m", "novel_cli", "--data-dir", str(tmp), "health"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            self.assertEqual(health.returncode, 0, health.stderr or health.stdout)
            health_env = json.loads(health.stdout)
            self.assertEqual((health_env["data"].get("service") or {}).get("token"), "***")

            stop = subprocess.run(
                [sys.executable, "-m", "novel_cli", "--data-dir", str(tmp), "stop"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            self.assertEqual(stop.returncode, 0, stop.stderr or stop.stdout)
            stop_env = json.loads(stop.stdout)
            self.assertTrue(stop_env["data"]["stopped"], stop_env)
            self.assertFalse(svc_file.exists(), "stop 后应清理 service.json")
            self.assertFalse(pid_alive(pid), "stop 后服务进程应已退出")
            pid = None
        finally:
            if pid and pid_alive(pid):
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                   capture_output=True, check=False)
                else:
                    os.kill(pid, 9)
            _isolation.remove_tree(tmp)


if __name__ == "__main__":
    unittest.main()
