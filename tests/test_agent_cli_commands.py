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

from novel_cli import __main__ as cli_main  # noqa: E402
from novel_cli.client import Client  # noqa: E402
from novel_cli.discovery import ServiceInfo, data_dir, pid_alive  # noqa: E402
from novel_cli.domain_commands import (  # noqa: E402
    CLI_COMMAND_CATALOG,
    MCP_PROMPT_NAMES,
    MCP_RESOURCE_URIS,
    MCP_TOOL_NAMES,
)
from novel_core import __version__ as CORE_VERSION  # noqa: E402
from novel_core import config, engine_adapter, services  # noqa: E402
from novel_desktop import server as desktop_server  # noqa: E402


def _valid_takeover_pass_payloads() -> dict[str, dict[str, Any]]:
    """构造可通过 validate_asset_card 校验且能生成万字报告的五遍 Pass JSON。"""
    long_note = "叙事推进紧凑扎实，冲突层层递进，人物动机与伏笔暗线严丝合缝。" * 8
    ch_analyses = [
        {
            "chapter": str(i),
            "title": f"第{i}章 寒江夜雪",
            "role": "推进" if i % 2 else "爆发",
            "beats": [f"节拍A：{long_note[:80]}", f"节拍B：{long_note[:80]}"],
            "hook": {"type": "危机降临", "strength": "strong", "note": long_note[:80]},
            "foreshadow": [f"暗线埋设{i}：{long_note[:60]}"],
            "summary": f"主角在风雪绝境中识破陷阱并完成反制。{long_note}",
        }
        for i in range(1, 12)
    ]
    pass1 = {
        "chapter_analyses": ch_analyses,
        "aggregate": {
            "hook_type_freq": {"危机降临": 6, "悬念揭示": 5},
            "hook_min_interval": 1,
            "foreshadow_avg_span": 4,
            "foreshadow_max_span": 9,
            "foreshadow_concurrent_open": 3,
            "climax_cycle": 4,
        },
    }
    roles = ["主角", "女主", "反派", "导师", "配角", "配角"]
    pass2 = {
        "characters": [
            {
                "name": f"角色{idx}",
                "role": roles[idx - 1],
                "speech_style": f"言辞冷峻克制，短句机锋鲜明（{long_note[:60]}）",
                "catchphrases": ["先看证据", "不必多言"],
                "forbidden_words": ["人家", "嘤嘤"],
                "emotional_tell": f"情绪紧绷时指节轻叩桌面，呼吸微沉。{long_note[:60]}",
            }
            for idx in range(1, 7)
        ]
    }
    pass3 = {
        "narration": {
            "pov": "third_limited",
            "burst_pattern": f"长句铺陈环境压迫，短句收束致命动作。{long_note}",
            "sentence_rhythm": {
                "avg_length": 17.5,
                "short_ratio": 0.35,
                "long_ratio": 0.12,
            },
            "paragraph": {"avg_lines": 2.4, "chars_per_para": 68.0},
        },
        "dialogue": {
            "dialogue_ratio": 0.32,
            "tags": ["短促", "冷峻"],
        },
        "emotion": {
            "mode": "动作外化式",
            "direct_statement_ratio": 0.12,
            "show_dont_tell": f"以呼吸停顿与视线偏移承载剧烈情绪波动。{long_note}",
        },
        "imagery": {
            "domains": ["寒江", "残灯", "铁锈"],
            "examples": [f"残灯火苗在寒风中摇曳。{long_note[:60]}"],
        },
        "banned": {
            "words": ["霎时间", "恐怖如斯", "倒吸一口凉气"],
            "phrases": ["不由得"],
        },
    }
    pass4 = {
        "payoff_density": {
            "per_thousand_words": 0.85,
            "payoff_types": [
                {
                    "type": "反杀",
                    "buildup_length": 1600,
                    "skeleton": f"反派设局围堵施压，主角借规则漏洞当场反制。{long_note}",
                }
            ],
        },
        "opening_analysis": {
            "chapter_1": {
                "hook_position": 120,
                "first_300_words_task": f"寒江生死追杀直接切入主线危机。{long_note}",
            },
            "common_mistakes": [f"忌开篇堆砌千字世界观百科说明。{long_note[:60]}"],
        },
        "paywall": {
            "chapter_range": "15-20",
            "cliffhanger_strategy": f"卷末暗线揭晓引发更高层势力对决。{long_note}",
        },
        "skeleton": f"三段式蓄势与爽点兑现骨架。{long_note}",
        "dry_spell_tolerance": 2,
        "update_rhythm": "日更两章，每章约 2500 字",
        "retention_risk_points": [{"chapter": "2", "reason": "中段过渡需保持次级冲突"}],
    }
    craft_dims = (
        "foreshadowing",
        "information_release",
        "pov_control",
        "scene_transition",
        "tension_building",
        "dialogue_craft",
        "rhythm_control",
        "sensory_craft",
        "narrative_engine",
        "emotional_algorithm",
    )
    pass5 = {
        "craft_analysis": {
            dim: {
                "techniques": [
                    {
                        "name": f"{dim}_核心技法_{k}",
                        "description": f"技法深度拆解与文本机制说明：{long_note}",
                        "effect": f"读者体验与追读张力强化效果：{long_note[:100]}",
                        "skeleton": f"可迁移四步结构骨架：{long_note[:100]}",
                        "anti_pattern": f"常见失效反例警示：{long_note[:80]}",
                    }
                    for k in range(1, 4)
                ]
            }
            for dim in craft_dims
        },
        "craft_summary": {
            "top_3_strengths": [f"核心长板优势 {k}：{long_note[:80]}" for k in range(1, 4)],
            "unique_techniques": [f"独创叙事技法 {k}：{long_note[:80]}" for k in range(1, 4)],
            "reusable_patterns": [f"可复用实战模板 {k}：{long_note[:80]}" for k in range(1, 4)],
        },
    }
    return {
        "pass1_structure": pass1,
        "pass2_character": pass2,
        "pass3_style": pass3,
        "pass4_commercial": pass4,
        "pass5_craft": pass5,
    }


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
        self.assertEqual(data["cli_aliases"], ["novel", "exoscribe"])
        self.assertEqual(len(data["commands"]), 30)
        self.assertTrue(all(c.get("pillar") for c in data["commands"]))
        self.assertEqual(
            [p["id"] for p in data["pillars"]],
            ["narratology", "qa", "agent_runtime", "authoring"],
        )
        self.assertEqual([c["name"] for c in data["commands"]], [c["name"] for c in CLI_COMMAND_CATALOG])
        self.assertEqual(data["mcp_tools"], MCP_TOOL_NAMES)
        self.assertEqual(data["mcp_resources"], MCP_RESOURCE_URIS)
        self.assertEqual(data["mcp_prompts"], MCP_PROMPT_NAMES)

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

    def test_dual_mode_no_api_key_takeover_and_agent_writing(self):
        """无可用 API Key 时，analyze 与 generate 自动切入 Agent 直接接管并闭环成书/写章。"""
        cfg_dir = self._tmp / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        models_cfg = {
            "version": 1,
            "models": {
                "demo-llm": {
                    "protocol": "openai",
                    "base_url": "https://api.example.com/v1",
                    "model_name": "demo-chat",
                    "api_key_env": "NOVEL_LAB_TEST_UNSET_KEY",
                },
            },
            "roles": {"default": "demo-llm", "cheap": "demo-llm", "strong": "demo-llm"},
            "routes": {},
        }
        (cfg_dir / "models.json").write_text(json.dumps(models_cfg, ensure_ascii=False), encoding="utf-8")

        env_clean = {k: v for k, v in os.environ.items() if k != "NOVEL_LAB_TEST_UNSET_KEY"}
        env_clean.pop("NOVEL_LAB_FORCE_NO_MODEL", None)
        try:
            with mock.patch.dict(os.environ, env_clean, clear=True):
                rc, mlist = self._run_cli(["models", "list"])
                self.assertEqual(rc, 0, mlist)
                self.assertFalse(mlist["data"]["ready"])
                self.assertEqual(mlist["data"]["execution_mode"], "agent_direct")
                self.assertEqual(mlist["data"]["models"][0]["id"], "demo-llm")
                self.assertFalse(mlist["data"]["models"][0]["has_key"])
                self.assertFalse(mlist["data"]["models"][0]["ready"])

                human_out = io.StringIO()
                with contextlib.redirect_stdout(human_out):
                    rc_mh = cli_main.main(["--data-dir", str(config.STATE_ROOT), "--human", "models", "list"])
                self.assertEqual(rc_mh, 0)
                self.assertIn("demo-llm", human_out.getvalue())

                rc, h = self._run_cli(["health"])
                self.assertEqual(rc, 0, h)
                self.assertEqual(h["data"]["system"]["execution_mode"], "agent_direct")
                self.assertFalse(h["data"]["system"]["model_ready"])

                rc, cap = self._run_cli(["capabilities"])
                self.assertEqual(rc, 0, cap)
                self.assertEqual(cap["data"]["execution_policy"], "prefer_api_key_else_agent_direct")
                self.assertEqual(cap["data"]["llm_mode"], "agent_direct")
                self.assertFalse(cap["data"]["model_ready"])

                book_fp = self._tmp / "dual_takeover_book.txt"
                chapters_txt = [
                    f"第{i}章 风雪第{i}重\n\n" + (f"“你当真要拔剑？”陆沉冷声问道。第{i}章风雪夜战。" * 300)
                    for i in range(1, 11)
                ]
                book_fp.write_text("\n\n".join(chapters_txt), encoding="utf-8")

                rc, imp = self._run_cli(["import", str(book_fp)])
                self.assertEqual(rc, 0, imp)
                bid = imp["data"]["book_id"]

                # default --mode auto without API Key -> automatically Agent direct takeover
                rc, ana = self._run_cli(["analyze", bid, "--genre", "xuanhuan", "--include-prompt"])
                self.assertEqual(rc, 0, ana)
                adata = ana["data"]
                self.assertEqual(adata["execution_mode"], "agent_direct")
                self.assertFalse(adata["used_api_key"])
                self.assertEqual(adata["takeover"]["next_pass"], "pass1_structure")
                self.assertEqual(len(adata["takeover"]["pending_passes"]), 5)
                self.assertEqual(adata["first_prompt"]["pass_name"], "pass1_structure")
                self.assertTrue(adata["first_prompt"]["prompt_bundle"])

                # takeover status --human + get omitting pass_name
                t_out = io.StringIO()
                with contextlib.redirect_stdout(t_out):
                    rc_ts = cli_main.main(["--data-dir", str(config.STATE_ROOT), "--human", "takeover", "status", bid])
                self.assertEqual(rc_ts, 0)
                self.assertIn("pass1_structure", t_out.getvalue())

                rc, auto_get = self._run_cli(["takeover", "get", bid])
                self.assertEqual(rc, 0, auto_get)
                self.assertEqual(auto_get["data"]["pass_name"], "pass1_structure")

                payloads = _valid_takeover_pass_payloads()
                for p_name, p_obj in payloads.items():
                    rc, sub = self._run_cli(
                        ["takeover", "submit", bid, p_name, "--stdin"],
                        stdin_text=json.dumps(p_obj, ensure_ascii=False),
                    )
                    self.assertEqual(rc, 0, f"{p_name}: {sub}")
                    self.assertTrue(Path(sub["data"]["saved_path"]).is_file())

                rc, done_get = self._run_cli(["takeover", "get", bid])
                self.assertEqual(rc, 0, done_get)
                self.assertTrue(done_get["data"].get("all_passes_saved"))

                rc, fin = self._run_cli(["takeover", "finish", bid, "--genre", "xuanhuan"])
                self.assertEqual(rc, 0, fin)
                self.assertEqual(len(fin["data"]["assembled"]), 4)
                self.assertTrue(fin["data"]["report_ok"], fin["data"])
                self.assertGreaterEqual(fin["data"]["total_chars"], 10000)
                self.assertEqual(len(fin["data"]["reports"]), 2)

                # Agent-direct writing loop (inject + generate auto + --mode api error)
                proj = "dual_agent_proj"
                self._run_cli(["project", "create", proj])
                voice_ref = f"voice:{bid}-voice-card"
                rc, inj = self._run_cli([
                    "project", "inject", "--voice", voice_ref,
                    "--project", proj, "--chapter-no", "1", "--task-outline", "风雪夜伏击",
                ])
                self.assertEqual(rc, 0, inj)
                self.assertIn("风雪夜伏击", inj["data"]["prompt"])

                rc, gen_auto = self._run_cli([
                    "project", "generate", proj, "1",
                    "--voice", voice_ref, "--task", "风雪夜伏击",
                ])
                self.assertEqual(rc, 0, gen_auto)
                self.assertEqual(gen_auto["data"]["execution_mode"], "agent_direct")
                self.assertFalse(gen_auto["data"]["used_api_key"])
                self.assertTrue(gen_auto["data"].get("prompt"))
                self.assertTrue(gen_auto["data"].get("guide_markdown"))
                self.assertTrue(gen_auto["data"].get("next_steps"))

                rc_api, gen_api = self._run_cli([
                    "project", "generate", proj, "1",
                    "--voice", voice_ref, "--task", "风雪夜伏击", "--mode", "api",
                ])
                self.assertEqual(rc_api, 1, gen_api)
                self.assertIn("API Key", (gen_api.get("error") or {}).get("message", ""))
                self._run_cli(["project", "delete", proj])
        finally:
            _isolation.remove_tree(cfg_dir)

    def test_dual_mode_with_api_key_prefers_api_and_falls_back_on_quota(self):
        """有可用 API Key 时优先走外部 API；遇到 402/欠费熔断时自动退回 Agent 直接接管；--mode agent 强制不走外调。"""
        cfg_dir = self._tmp / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        models_cfg = {
            "version": 1,
            "models": {
                "demo-llm": {
                    "protocol": "openai",
                    "base_url": "https://api.example.com/v1",
                    "model_name": "demo-chat",
                    "api_key_env": "NOVEL_LAB_TEST_UNSET_KEY",
                },
            },
            "roles": {"default": "demo-llm", "cheap": "demo-llm", "strong": "demo-llm"},
            "routes": {},
        }
        (cfg_dir / "models.json").write_text(json.dumps(models_cfg, ensure_ascii=False), encoding="utf-8")

        env_clean = {k: v for k, v in os.environ.items() if k != "NOVEL_LAB_TEST_UNSET_KEY"}
        env_clean.pop("NOVEL_LAB_FORCE_NO_MODEL", None)
        try:
            with mock.patch.dict(os.environ, env_clean, clear=True):
                rc, sk = self._run_cli(["models", "set-key", "demo-llm", "--key", "sk-agent-secret-123"])
                self.assertEqual(rc, 0, sk)
                self.assertTrue(sk["data"]["has_key"])

                rc, mlist = self._run_cli(["models", "list"])
                self.assertEqual(rc, 0, mlist)
                self.assertTrue(mlist["data"]["ready"])
                self.assertEqual(mlist["data"]["execution_mode"], "api_key")
                self.assertTrue(mlist["data"]["models"][0]["has_key"])
                self.assertTrue(mlist["data"]["models"][0]["ready"])

                rc, h = self._run_cli(["health"])
                self.assertEqual(rc, 0, h)
                self.assertEqual(h["data"]["system"]["execution_mode"], "api_key")
                self.assertTrue(h["data"]["system"]["model_ready"])

                rc, cap = self._run_cli(["capabilities"])
                self.assertEqual(rc, 0, cap)
                self.assertEqual(cap["data"]["llm_mode"], "api_key")
                self.assertTrue(cap["data"]["model_ready"])

                book_fp = self._tmp / "dual_api_book.txt"
                book_fp.write_text(
                    "\n\n".join(f"第{i}章 古道\n\n少年提刀行于古道，暮色压城。" * 20 for i in range(1, 7)),
                    encoding="utf-8",
                )
                rc, imp = self._run_cli(["import", str(book_fp)])
                self.assertEqual(rc, 0, imp)
                bid = imp["data"]["book_id"]

                # 1. 有 API Key 时 analyze default auto 优先走外部模型 API
                with mock.patch.object(
                    services,
                    "run_full_analysis",
                    return_value={"task_id": bid, "cursor": "c1-b0", "status": "running"},
                ) as mock_full:
                    rc, ana_api = self._run_cli(["analyze", bid, "--genre", "xuanhuan"])
                self.assertEqual(rc, 0, ana_api)
                mock_full.assert_called_once()
                self.assertEqual(ana_api["data"]["execution_mode"], "api_key")
                self.assertTrue(ana_api["data"]["used_api_key"])

                # 2. --mode auto --wait 遇 HTTP 402 熔断时自动降级回 Agent 直接接管
                with mock.patch.object(
                    services,
                    "run_full_analysis",
                    return_value={"task_id": bid, "cursor": "c1-b0", "status": "running"},
                ), mock.patch.object(
                    services,
                    "get_status",
                    return_value={
                        "book_id": bid,
                        "status": "error",
                        "last_error": "HTTP 402: insufficient balance",
                        "takeover_guide_path": "",
                    },
                ):
                    rc, ana_fb = self._run_cli([
                        "analyze", bid, "--genre", "xuanhuan", "--wait", "--include-prompt",
                    ])
                self.assertEqual(rc, 0, ana_fb)
                self.assertEqual(ana_fb["data"]["execution_mode"], "agent_direct")
                self.assertFalse(ana_fb["data"]["used_api_key"])
                self.assertEqual(ana_fb["data"]["fallback_from"], "api_key")
                self.assertIn("HTTP 402", ana_fb["data"]["api_error"])
                self.assertTrue(ana_fb["data"]["takeover"]["sampled_ready"])
                self.assertEqual(ana_fb["data"]["first_prompt"]["pass_name"], "pass1_structure")

                # 3. 写作 generate：有 API Key 时优先走外部模型；--mode agent 绕过 API Key；402 自动退回 inject
                rc, v_assets = self._run_cli(["assets", "--kind", "voice", "--limit", "1"])
                self.assertEqual(rc, 0, v_assets)
                voice_id = (v_assets["data"]["items"][0]).get("id") or (v_assets["data"]["items"][0]).get("asset_id")
                voice_ref = str(voice_id) if str(voice_id).startswith("voice:") else f"voice:{voice_id}"

                proj = "dual_api_write_proj"
                self._run_cli(["project", "create", proj])

                with mock.patch.object(
                    engine_adapter,
                    "llm_chat",
                    return_value={"text": "风雪落满长街，他收刀入鞘，目光如炬。\n\n" * 60},
                ) as mock_chat:
                    rc, gen_llm = self._run_cli([
                        "project", "generate", proj, "1",
                        "--voice", voice_ref, "--task", "古道夜归", "--wait",
                    ])
                self.assertEqual(rc, 0, gen_llm)
                self.assertGreaterEqual(mock_chat.call_count, 1)
                self.assertEqual(gen_llm["data"]["execution_mode"], "api_key")
                self.assertTrue(gen_llm["data"]["used_api_key"])

                with mock.patch.object(
                    engine_adapter,
                    "llm_chat",
                    side_effect=AssertionError("agent mode must not invoke external llm_chat"),
                ):
                    rc, gen_forced_agent = self._run_cli([
                        "project", "generate", proj, "2",
                        "--voice", voice_ref, "--task", "古道伏击", "--mode", "agent",
                    ])
                self.assertEqual(rc, 0, gen_forced_agent)
                self.assertEqual(gen_forced_agent["data"]["execution_mode"], "agent_direct")
                self.assertFalse(gen_forced_agent["data"]["used_api_key"])
                self.assertTrue(gen_forced_agent["data"].get("prompt"))

                with mock.patch.object(
                    engine_adapter,
                    "llm_chat",
                    side_effect=RuntimeError("HTTP 402: insufficient balance"),
                ):
                    rc, gen_quota_fb = self._run_cli([
                        "project", "generate", proj, "3",
                        "--voice", voice_ref, "--task", "夜雨破局", "--wait",
                    ])
                self.assertEqual(rc, 0, gen_quota_fb)
                self.assertEqual(gen_quota_fb["data"]["execution_mode"], "agent_direct")
                self.assertFalse(gen_quota_fb["data"]["used_api_key"])
                self.assertEqual(gen_quota_fb["data"]["fallback_from"], "api_key")
                self.assertIn("HTTP 402", gen_quota_fb["data"]["api_error"])
                self.assertTrue(gen_quota_fb["data"].get("prompt"))

                self._run_cli(["project", "delete", proj])
        finally:
            _isolation.remove_tree(cfg_dir)

    def test_models_presets_add_delete_and_env_compat(self):
        """验证 models presets/add/delete 闭环与 EXOSCRIBE_* 环境变量优先解析。"""
        rc_p, p_env = self._run_cli(["models", "presets"])
        self.assertEqual(rc_p, 0, p_env)
        self.assertGreater(p_env["data"]["count"], 0)
        preset_ids = [item["id"] for item in p_env["data"]["presets"]]
        first_preset = "deepseek" if "deepseek" in preset_ids else preset_ids[0]

        h_out = io.StringIO()
        with contextlib.redirect_stdout(h_out):
            rc_hp = cli_main.main(["--data-dir", str(config.STATE_ROOT), "--human", "models", "presets"])
        self.assertEqual(rc_hp, 0)
        self.assertIn(first_preset, h_out.getvalue())

        mid = "test-exo-preset"
        try:
            rc_a, a_env = self._run_cli([
                "models", "add", mid, "--preset", first_preset, "--key", "sk-exo-demo-1234",
            ])
            self.assertEqual(rc_a, 0, a_env)

            rc_l, l_env = self._run_cli(["models", "list"])
            self.assertEqual(rc_l, 0, l_env)
            found = {m["id"]: m for m in l_env["data"]["models"]}
            self.assertIn(mid, found)
            self.assertTrue(found[mid]["has_key"])
        finally:
            self._run_cli(["models", "delete", mid])

        rc_l2, l_env2 = self._run_cli(["models", "list"])
        self.assertEqual(rc_l2, 0, l_env2)
        self.assertNotIn(mid, {m["id"] for m in l_env2["data"]["models"]})

        exo_dir = self._tmp / "exo_prio"
        nld_dir = self._tmp / "nld_fallback"
        with mock.patch.dict(
            os.environ,
            {
                "EXOSCRIBE_DATA_DIR": str(exo_dir),
                "NOVEL_LAB_DATA_DIR": str(nld_dir),
                "EXOSCRIBE_TOKEN": "exo-tok",
                "NOVEL_LAB_TOKEN": "nld-tok",
            },
            clear=False,
        ):
            self.assertEqual(data_dir(None), exo_dir.resolve())
            c = Client(ServiceInfo(host="127.0.0.1", port=8000, token="svc-tok"))
            self.assertEqual(c.token, "exo-tok")

    def test_mcp_config_clients_and_atomic_write(self):
        """验证 mcp-config 生成各客户端配置及原子合并写入 JSON。"""
        rc_c, codex_env = self._run_cli(["mcp-config", "--client", "codex", "--prefer-python"])
        self.assertEqual(rc_c, 0, codex_env)
        self.assertIn("[mcp_servers.exoscribe]", codex_env["data"]["toml_snippet"])
        self.assertIn("novel_cli", codex_env["data"]["rendered"])

        rc_cc, cc_env = self._run_cli(["mcp-config", "--client", "claude-cli", "--name", "custom-exo"])
        self.assertEqual(rc_cc, 0, cc_env)
        self.assertTrue(cc_env["data"]["claude_cli_command"].startswith("claude mcp add custom-exo"))

        target = self._tmp / "clients" / "mcp.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({
            "mcpServers": {"keep-me": {"command": "other", "args": []}},
        }), encoding="utf-8")

        out_h = io.StringIO()
        with contextlib.redirect_stdout(out_h):
            rc_w = cli_main.main([
                "--data-dir", str(config.STATE_ROOT),
                "--human", "mcp-config",
                "--client", "cursor",
                "--write", str(target),
            ])
        self.assertEqual(rc_w, 0)
        self.assertIn(str(target.resolve()), out_h.getvalue())
        merged = json.loads(target.read_text(encoding="utf-8"))
        self.assertIn("keep-me", merged["mcpServers"])
        self.assertIn("exoscribe", merged["mcpServers"])

    def test_shell_repl_and_exoscribe_prefix(self):
        """验证 shell 非 TTY 管道交互模式与 exoscribe/novel 前缀兼容。"""
        out = io.StringIO()
        err = io.StringIO()
        script = "# comment line\nhelp\nexoscribe health\nbooks\nexit\n"
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(script)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli_main.main([
                    "--data-dir", str(config.STATE_ROOT),
                    "shell", "--no-auto-serve",
                ])
        finally:
            sys.stdin = old_stdin
        self.assertEqual(rc, 0, err.getvalue())
        text_out = out.getvalue()
        self.assertIn("Exoscribe", text_out)
        self.assertIn("常用终端工作台指令", text_out)
        self.assertIn("reachable", text_out)

    def test_doctor_reports_llm_mode_and_cli_executables(self):
        """doctor 应返回 llm_mode 与 cli_executables 检查项且整体 ok=True。"""
        rc, env = self._run_cli(["doctor"])
        self.assertEqual(rc, 0, env)
        self.assertTrue(env["data"]["ok"], env)
        checks = {c["check"]: c for c in env["data"]["checks"]}
        self.assertIn("cli_executables", checks)
        self.assertIn("llm_mode", checks)
        self.assertTrue(checks["llm_mode"]["ok"])
        self.assertRegex(checks["llm_mode"]["detail"], r"(api_key|agent_direct)")


class TestServiceCtlConcurrencyAndSafety(unittest.TestCase):
    """验证并发自启竞态保护、expected_pid 防误杀与胜出者接管。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="svc_ctl_race_"))
        self.addCleanup(lambda: _isolation.remove_tree(self._tmp))

    def test_clear_service_if_not_live_preserves_other_live_pid(self):
        from novel_cli import service_ctl
        from novel_cli.discovery import read_service, write_service

        winner_pid = os.getpid()
        write_service(
            self._tmp,
            ServiceInfo(
                host="127.0.0.1",
                port=18991,
                pid=winner_pid,
                managed_by="novel-mcp",
            ),
        )
        service_ctl._clear_service_if_not_live(self._tmp, expected_pid=winner_pid + 9999)
        kept = read_service(self._tmp)
        self.assertIsNotNone(kept)
        self.assertEqual(kept.pid, winner_pid)

        # expected_pid=None 时只要 cur.pid 存活同样应保留
        service_ctl._clear_service_if_not_live(self._tmp)
        self.assertIsNotNone(read_service(self._tmp))

        # 匹配 expected_pid 时应清理
        service_ctl._clear_service_if_not_live(self._tmp, expected_pid=winner_pid)
        self.assertIsNone(read_service(self._tmp))

    def test_stop_service_by_root_skips_mismatched_expected_pid(self):
        from novel_cli import service_ctl
        from novel_cli.discovery import read_service, write_service

        live_pid = os.getpid()
        write_service(
            self._tmp,
            ServiceInfo(
                host="127.0.0.1",
                port=18992,
                pid=live_pid,
                managed_by="novel-shell",
            ),
        )
        res = service_ctl.stop_service_by_root(self._tmp, expected_pid=live_pid + 12345)
        self.assertFalse(res["stopped"])
        self.assertTrue(res.get("skipped"))
        self.assertEqual(res.get("reason"), "pid_mismatch")
        kept = read_service(self._tmp)
        self.assertIsNotNone(kept)
        self.assertEqual(kept.pid, live_pid)

    def test_ensure_service_running_adopts_winner_on_race(self):
        from types import SimpleNamespace

        from novel_cli import service_ctl
        from novel_cli.discovery import write_service
        from novel_cli.io_utils import CommandError

        winner = ServiceInfo(
            host="127.0.0.1",
            port=18993,
            pid=os.getpid(),
            token="winner-tok",
            managed_by="novel-mcp",
        )

        def fail_and_write_winner(*_args, **_kwargs):
            write_service(self._tmp, winner)
            raise CommandError("模拟并发 .lock 竞态退出", kind="runtime", exit_code=1)

        args = SimpleNamespace(base_url=None, token=None)
        with (
            mock.patch.object(service_ctl, "start_background_service", side_effect=fail_and_write_winner),
            mock.patch.object(service_ctl.time, "sleep", return_value=None),
            mock.patch.object(Client, "health", return_value={"model": {"ready": False}}),
        ):
            info, started_by_us = service_ctl.ensure_service_running(args, self._tmp, managed_by="novel-mcp")
        self.assertFalse(started_by_us)
        self.assertEqual(info.port, 18993)
        self.assertEqual(info.pid, os.getpid())


class TestCliCoreHardeningRoundE(unittest.TestCase):
    """验证 HTTPS URL 保留、服务退出 PID 隔离、TOML/Shell 转义、env 优先与 doctor 二进制探测。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="cli_round_e_"))
        self.addCleanup(lambda: _isolation.remove_tree(self._tmp))

    def test_service_info_preserves_https_scheme(self):
        from types import SimpleNamespace

        from novel_cli.discovery import discover
        from novel_cli.io_utils import resolve_service_info

        info_disc, reason = discover(self._tmp, base_url="https://example.com:8443")
        self.assertEqual(reason, "")
        self.assertIsNotNone(info_disc)
        self.assertEqual(info_disc.base_url, "https://example.com:8443")

        resolved = resolve_service_info(
            SimpleNamespace(base_url="https://127.0.0.1:8443"),
            self._tmp,
        )
        self.assertEqual(resolved.base_url, "https://127.0.0.1:8443")

    def test_server_clear_service_file_preserves_other_live_pid(self):
        with _isolation.isolate_paths(self._tmp):
            svc_path = desktop_server._service_file_path()
            svc_path.parent.mkdir(parents=True, exist_ok=True)
            svc_path.write_text(
                json.dumps({"pid": os.getpid() + 1, "port": 18999}),
                encoding="utf-8",
            )
            with mock.patch.object(desktop_server, "_pid_is_alive", return_value=True):
                desktop_server.clear_service_file()
            self.assertTrue(svc_path.is_file(), "活跃其它进程的 service.json 不得被误删")

            svc_path.write_text(
                json.dumps({"pid": os.getpid(), "port": 18999}),
                encoding="utf-8",
            )
            desktop_server.clear_service_file()
            self.assertFalse(svc_path.exists())

    def test_mcp_config_shell_quote_and_toml_key_escaping(self):
        from novel_cli.domain_commands import build_mcp_client_config

        cfg = build_mcp_client_config(
            client_kind="claude-cli",
            server_name="my.exo",
            prefer_python=True,
        )
        self.assertIn('[mcp_servers."my.exo"]', cfg["toml_snippet"])
        self.assertIn('[mcp_servers."my.exo".env]', cfg["toml_snippet"])
        self.assertNotIn("\\\\", cfg["claude_cli_command"])

    def test_config_exoscribe_home_priority(self):
        exo_home = self._tmp / "exo_home"
        nld_home = self._tmp / "nld_home"
        for d in (exo_home, nld_home):
            (d / "gui").mkdir(parents=True, exist_ok=True)
        with mock.patch.dict(
            os.environ,
            {"EXOSCRIBE_HOME": str(exo_home), "NOVEL_LAB_HOME": str(nld_home)},
            clear=False,
        ):
            self.assertEqual(config._find_project_root(self._tmp), exo_home.resolve())

    def test_doctor_detects_venv_cli_executable(self):
        import shutil
        from types import SimpleNamespace

        from novel_cli import commands as cli_commands

        bin_dir = self._tmp / "fake_venv" / "Scripts"
        bin_dir.mkdir(parents=True, exist_ok=True)
        fake_py = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
        fake_exo = bin_dir / ("exoscribe.exe" if sys.platform == "win32" else "exoscribe")
        fake_py.write_text("", encoding="utf-8")
        fake_exo.write_text("", encoding="utf-8")
        with (
            mock.patch.object(shutil, "which", return_value=None),
            mock.patch.object(cli_commands.sys, "executable", str(fake_py)),
        ):
            res, _ = cli_commands.cmd_doctor(SimpleNamespace(token=None), self._tmp)
        checks = {c["check"]: c for c in res["checks"]}
        self.assertTrue(checks["cli_executables"]["ok"])
        self.assertIn("exoscribe", checks["cli_executables"]["detail"])

    def test_client_request_timeout_does_not_mutate_instance(self):
        import urllib.request

        client = Client(ServiceInfo(host="127.0.0.1", port=18999), timeout=30.0)
        seen: list[tuple[float | None, float]] = []

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return b'{"code": 0, "data": {"ok": true}}'

        def fake_urlopen(req, timeout=None):
            seen.append((timeout, client.timeout))
            return _FakeResp()

        with mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            res1 = client.get("/api/system/status", timeout=2.5)
            res2 = client.get("/api/system/status")
        self.assertEqual(res1, {"ok": True})
        self.assertEqual(res2, {"ok": True})
        self.assertEqual(seen, [(2.5, 30.0), (30.0, 30.0)])
        self.assertEqual(client.timeout, 30.0)

    def test_start_detached_service_overrides_inherited_exoscribe_env(self):
        from novel_cli import service_ctl
        from novel_cli.io_utils import CommandError

        captured: dict[str, Any] = {}

        def fake_popen(cmd, **kw):
            captured["env"] = dict(kw["env"])
            raise OSError("stop after capturing env")

        with (
            mock.patch.dict(
                os.environ,
                {
                    "EXOSCRIBE_HOST": "0.0.0.0",
                    "EXOSCRIBE_MANAGED_BY": "desktop",
                    "EXOSCRIBE_HOME": "/stale",
                },
                clear=False,
            ),
            mock.patch.object(service_ctl.subprocess, "Popen", side_effect=fake_popen),
        ):
            with self.assertRaises(CommandError):
                service_ctl.start_detached_service(
                    self._tmp, host="127.0.0.1", port=18999, managed_by="novel-cli",
                )

        env = captured["env"]
        self.assertEqual(env["EXOSCRIBE_HOST"], "127.0.0.1")
        self.assertEqual(env["NOVEL_LAB_HOST"], "127.0.0.1")
        self.assertEqual(env["EXOSCRIBE_MANAGED_BY"], "novel-cli")
        self.assertEqual(env["NOVEL_LAB_MANAGED_BY"], "novel-cli")
        self.assertEqual(env["EXOSCRIBE_HOME"], str(ROOT.resolve()))
        self.assertEqual(env["NOVEL_LAB_HOME"], str(ROOT.resolve()))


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
