#!/usr/bin/env python3
"""Round K 硬化回归测试：纯 Agent 端执行模式 + 真书压力测试发现的 6 处长篇引擎缺陷（E1-E6）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (
    str(ROOT),
    str(ROOT / "scripts"),
    str(ROOT / "packages" / "novel-core" / "src"),
    str(ROOT / "packages" / "novel-cli" / "src"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import book_quality  # noqa: E402
import chapter_loader  # noqa: E402
import compliance  # noqa: E402
import logic_check  # noqa: E402
import qc  # noqa: E402
import report_craft  # noqa: E402
import sampler  # noqa: E402

from novel_cli import domain_commands  # noqa: E402
from novel_core import (  # noqa: E402
    config,
    db,
    essence_service,
    migrate,
    quality_service,
    services,
    system_service,
    writing_service,
)
from tests._isolation import isolate_paths, remove_tree  # noqa: E402


class TestRoundKLogicAndLoaderFixes(unittest.TestCase):
    """E1-E4 + E6：引擎纯算法与章节解析缺陷回归守卫。"""

    def test_e1_logic_check_ignores_adverbs_and_countdowns_but_catches_real_contradictions(self):
        texts = {
            1: "整整八百九十五天。距高考还有192天，距高考192天。江春屿十八岁。温霜禾五百元。",
            35: "整整十二天过去了。距高考84天。离毕业30天。",
            43: "整整四年没见，离毕业10天。",
            46: "整整七年以后，江春屿二十四岁。温霜禾一千二百元。",
        }
        issues = logic_check._check_number_contradictions(texts)
        details = [it["detail"] for it in issues]
        # 副词与倒计时绝不得误报
        for bad in ("整整", "距高考", "离毕业"):
            self.assertFalse(any(bad in d for d in details), f"不应把「{bad}」当实体误报: {details}")
        # 正对照：真实角色年龄与金额矛盾仍必须命中
        self.assertTrue(any("江春屿" in d and "18" in d and "24" in d for d in details), details)
        self.assertTrue(any("温霜禾" in d and "500" in d and "1200" in d for d in details), details)

    def test_e2_standalone_extras_dir_loads_without_breaking_mixed_dir(self):
        tmp = Path(tempfile.mkdtemp(prefix="rk_extras_"))
        try:
            # 1) 纯番外目录：应按番外编号加载
            ex_dir = tmp / "extras_only"
            ex_dir.mkdir()
            (ex_dir / "番外01_旧歌单.txt").write_text("晚自习放学铃响起，两人推车走在老街上。", encoding="utf-8")
            (ex_dir / "番外02_岁岁常暖.txt").write_text("十一月海风温润，家里炖着桂圆银耳汤。", encoding="utf-8")
            (ex_dir / "设定笔记.txt").write_text("非章节笔记", encoding="utf-8")

            diag = chapter_loader.discover_chapter_files(ex_dir)
            self.assertEqual(sorted(diag["files"].keys()), [1, 2])
            self.assertEqual(len(diag["ignored"]), 1)

            # 2) 混放目录：正文优先，番外仍不参与占号
            mix_dir = tmp / "mixed"
            mix_dir.mkdir()
            (mix_dir / "第1章_开端.txt").write_text("第一章正文", encoding="utf-8")
            (mix_dir / "番外01_旧歌单.txt").write_text("番外正文", encoding="utf-8")
            mix_diag = chapter_loader.discover_chapter_files(mix_dir)
            self.assertEqual(list(mix_diag["files"].keys()), [1])
            self.assertEqual(mix_diag["files"][1].name, "第1章_开端.txt")
            self.assertEqual(mix_diag["duplicates"], {})

            # 3) 纯笔记目录：仍返回空
            note_dir = tmp / "notes_only"
            note_dir.mkdir()
            (note_dir / "设定笔记.txt").write_text("纯笔记", encoding="utf-8")
            self.assertEqual(chapter_loader.discover_chapter_files(note_dir)["files"], {})
        finally:
            remove_tree(tmp)

    def test_e3_sampler_and_essence_filter_volume_dividers_and_prose_sentences(self):
        combined = (
            "========================================================\n"
            "第一卷 凛冬相逢（第1章—第2章）\n"
            "========================================================\n\n"
            "第1章 九百天前的信\n\n"
            "第一节晚自习下课铃刚响，雨丝便飘进了走廊。\n"
            "温霜禾攥着那张泛潮的药盒纸板站在屋檐下。\n\n"
            "========================================================\n"
            "番外篇（番外一—番外二）\n"
            "========================================================\n\n"
            "番外一 十七分钟的旧歌单\n\n"
            "晚自习放学铃刚落，老街的风带着槐花香。\n"
        )
        s_chaps = sampler.split_chapters(combined)
        self.assertEqual([t for t, _ in s_chaps], ["第1章 九百天前的信", "番外一 十七分钟的旧歌单"])

        e_chaps = essence_service.split_chapters_simple(combined)
        self.assertEqual([t for t, _ in e_chaps], ["第1章 九百天前的信", "番外一 十七分钟的旧歌单"])

    def test_e4_combined_single_file_splits_in_book_quality_and_qc_and_ignores_dividers(self):
        tmp = Path(tempfile.mkdtemp(prefix="rk_combined_"))
        try:
            divider = "=" * 56
            full_fp = tmp / "full_book.txt"
            full_fp.write_text(
                f"{divider}\n第一卷 起点\n{divider}\n\n"
                "第1章 初见\n\n"
                "清早的海风拂过榕树叶，温霜禾拎着保温杯走过校道，迎面遇见室友打招呼。\n"
                f"{divider}\n\n"
                "第2章 归途\n\n"
                "夜里老街亮着昏黄路灯，江春屿推着单车走在车道外侧，脚步沉稳安静。\n"
                f"{divider}\n{divider}\n",
                encoding="utf-8",
            )
            bq = book_quality.book_quality_check(str(full_fp))
            self.assertEqual(bq["total_chapters"], 2)
            self.assertFalse(
                any(it.get("type") in ("duplicate_paragraph", "paragraph_repeat") for it in bq.get("issues", [])),
                "纯分隔线不得被误报为跨章或章内重复段落",
            )

            report = qc.run_qc(str(full_fp))
            self.assertEqual(report.verdict, "PASS")

            # 单章文件保持 1 章兼容
            single_fp = tmp / "single.txt"
            single_fp.write_text("第1章 独章\n\n这是一段简短的单章正文。", encoding="utf-8")
            bq_single = book_quality.book_quality_check(str(single_fp))
            self.assertEqual(bq_single["total_chapters"], 1)
        finally:
            remove_tree(tmp)

    def test_e6_report_craft_heading_matches_ten_dimensions(self):
        md = report_craft.render_craft_report({
            "meta": {"source_title": "十维测试", "genre": "campus-redemption", "sample_chapters": [1, 2, 3], "confidence": 0.9},
            "craft_analysis": {"foreshadowing": {"techniques": [{"name": "旧物伏笔"}]}},
            "craft_summary": {"top_3_strengths": ["旧物伏笔"]},
        })
        self.assertIn("## 10 维技法深度拆解", md)


class TestRoundKAgentModeAndServiceFixes(unittest.TestCase):
    """纯 Agent 端全局执行模式 + E2 外部番外质检 + E5 组装自动洗原文。"""

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="round_k_"))
        self._ctx = isolate_paths(self._tmp)
        self._root = self._ctx.__enter__()
        db.init_schema()
        db.apply_migrations()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)
        remove_tree(self._tmp)

    def test_e2_quality_service_book_accepts_standalone_external_extras_dir(self):
        ext_tmp = Path(tempfile.mkdtemp(prefix="rk_ext_extras_"))
        try:
            (ext_tmp / "番外01_旧歌单.txt").write_text(
                "晚自习放学铃刚落，走廊声控灯亮起，两人并肩推出单车走出校门。", encoding="utf-8"
            )
            (ext_tmp / "番外02_岁岁常暖.txt").write_text(
                "十一月澜州晴夜微凉，客厅飘着甜糯桂圆汤香，老黄狗在阳台摇尾巴。", encoding="utf-8"
            )
            res = quality_service.book(target=str(ext_tmp))
            self.assertEqual(res["total_chapters"], 2)
            self.assertIn(res["verdict"], ("PASS", "WARN", "FAIL"))
        finally:
            remove_tree(ext_tmp)

    def test_e5_writing_service_assemble_cleans_verbatim_via_sqlite_source_path(self):
        ext_tmp = Path(tempfile.mkdtemp(prefix="rk_src_book_"))
        try:
            verbatim_line = "温霜禾拎着洗得发白的旧不锈钢保温杯拐进紫荆园收发室。"
            src_book = ext_tmp / "external_novel.txt"
            src_book.write_text(
                f"第1章 九百天前的信\n\n{verbatim_line}\n\n"
                "第2章 等雪化了\n\n大雪落满西北老街的青石板。\n\n"
                "第3章 草稿纸\n\n少年削尖木铅笔写下一行工整小字。\n",
                encoding="utf-8",
            )
            book_id = "extbook-rk01"
            with db.tx() as conn:
                migrate._upsert_book(conn, book_id, "外部试测书", str(src_book), "campus-redemption", "imported")

            raw_dir = config.CORPUS_DIR / "raw" / book_id
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / "pass1_structure.json").write_text(
                json.dumps({
                    "chapter_analyses": [
                        {"chapter": 1, "title": "第1章", "role": "爆发", "beats": ["收到求救信 → 立即报警"], "hook": {"type": "情感冲击", "strength": 9, "skeleton": "[旧物]+[冲击]"}},
                    ],
                    "aggregate": {"hook_type_freq": {"情感冲击": 1}, "hook_min_interval": 1, "climax_cycle": "每5章", "foreshadow_avg_span": 5, "foreshadow_max_span": 10, "foreshadow_concurrent_open": 2},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (raw_dir / "pass2_character.json").write_text(
                json.dumps({
                    "character_voices": [{
                        "name": "温霜禾",
                        "role": "女主",
                        "speech_signature": {
                            "avg_utterance_length": 15,
                            "verbal_tics": ["大姨", "别急"],
                            "refusal_pattern": "先礼貌道谢再摆证据，例如‘温霜禾拎着洗得发白的旧不锈钢保温杯拐进紫荆园收发室’",
                            "anger_pattern": "压低声线陈述日期事实",
                            "never_says": ["算了", "认命", "随便"],
                            "physical_habit": ["按保温杯贴纸"],
                        },
                        "arc": {"start_state": "怯懦", "end_state": "坚定", "turning_chapters": [1, 3], "arc_type": "正向成长"},
                    }],
                    "note": "样本充足",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (raw_dir / "pass3_style.json").write_text(
                json.dumps({
                    "narration": {
                        "pov": "第三人称限知",
                        "sentence_rhythm": {"avg_length": 19.5, "short_ratio": 0.4, "long_ratio": 0.1, "burst_pattern": "危机时短句"},
                        "paragraph": {"avg_lines": 3, "single_line_para_ratio": 0.15, "usage_of_single_line": "定格"},
                    },
                    "emotion_handling": {"mode": "体感式", "body_reaction_vocabulary": ["呼吸卡住", "眼眶发热"]},
                    "imagery": {"high_freq_metaphor_domains": ["南北气候", "日常旧物"], "sensory_preference": {"visual": 0.4, "auditory": 0.25, "tactile": 0.25, "olfactory": 0.05, "gustatory": 0.05}, "signature_devices": ["旧物叠印"]},
                    "dialogue": {"tag_style": "动作代标签", "subtext_level": "大量潜台词"},
                    "banned": {"never_used_words": ["邪魅一笑"], "avoided_structures": ["排比"], "genre_taboos": ["浪漫化犯罪"]},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (raw_dir / "pass4_commercial.json").write_text(
                json.dumps({
                    "payoff_density": {"per_thousand_words": 0.5, "payoff_types": [{"type": "情感回应", "ratio": 0.5, "buildup_length": 2000, "skeleton": "[隐忍]+[回应]"}], "dry_spell_tolerance": 3},
                    "opening_analysis": {
                        "chapter_1": {"first_300_words_task": "立悬念", "hook_position": 200, "protagonist_intro_method": f"例如“{verbatim_line}”", "conflict_intro_position": 400, "golden_finger_reveal": "无外挂"},
                        "chapter_2_3_task": "立羁绊",
                        "common_mistakes": ["避免前十章平淡"],
                    },
                    "paywall": {"position_chapter": 20, "cliffhanger_technique": "转折断章", "pre_paywall_buildup": "层层蓄势"},
                    "update_rhythm": {"chapters_per_day": 2, "burst_timing": "卷末连更"},
                    "retention_risk_points": [{"position": "第5章", "reason": "节奏放缓", "mitigation": "抛小钩子"}],
                }, ensure_ascii=False),
                encoding="utf-8",
            )

            asm = writing_service.assemble(book_id, "campus-redemption", skip_craft=True)
            self.assertGreaterEqual(asm.get("cleaned_verbatim", 0), 2)

            ngram = compliance.build_ngram_index(src_book.read_text(encoding="utf-8"))
            for suffix in ("voice-card", "commercial-obs"):
                card = json.loads((config.ASSETS_ROOT / f"{book_id}-{suffix}.json").read_text(encoding="utf-8"))
                errs, _warns = compliance.scan_asset(card, ngram)
                self.assertEqual(errs, [], f"{suffix} 组装后应已自动清洗 12-gram 原文重合: {errs}")
        finally:
            remove_tree(ext_tmp)

    def test_global_agent_direct_mode_overrides_ready_external_models(self):
        # 1. 设置页可读写 execution_mode，且非法值报 400
        self.assertEqual(system_service.get_settings()["execution_mode"], "auto")
        with self.assertRaises(services.ServiceError):
            system_service.update_settings({"execution_mode": "invalid_mode"})

        updated = system_service.update_settings({"execution_mode": "agent"})
        self.assertEqual(updated["execution_mode"], "agent_direct")
        self.assertTrue(config.is_agent_direct_forced())

        # 2. 即使本机存在已配置且 ready=True 的外部模型，全局纯 Agent 模式下仍强制 agent_direct 且 ready=False
        fake_models = [{"id": "m1", "model_name": "deepseek", "protocol": "openai", "has_key": True, "ready": True}]
        with (
            mock.patch.object(system_service.engine_adapter, "any_model_configured", return_value=True),
            mock.patch.object(system_service.engine_adapter, "any_model_ready", return_value=True),
            mock.patch.object(system_service.engine_adapter, "list_models", return_value=fake_models),
        ):
            st = system_service.system_status()
            self.assertEqual(st["model"]["execution_mode"], "agent_direct")
            self.assertFalse(st["model"]["ready"])
            self.assertTrue(st["model"]["external_models_disabled"])

            mi = system_service.model_info()
            self.assertEqual(mi["execution_mode"], "agent_direct")
            self.assertFalse(mi["ready"])
            self.assertTrue(mi["external_models_disabled"])

        # 3. 环境变量 EXOSCRIBE_EXECUTION_MODE 优先级高于 settings.json
        system_service.update_settings({"execution_mode": "auto"})
        self.assertFalse(config.is_agent_direct_forced())
        with mock.patch.dict(os.environ, {"EXOSCRIBE_EXECUTION_MODE": "agent"}):
            self.assertTrue(config.is_agent_direct_forced())
            self.assertEqual(config.resolve_execution_mode(), "agent_direct")

    def test_global_agent_direct_blocks_external_analysis_and_routes_writing_to_agent(self):
        system_service.update_settings({"execution_mode": "agent_direct"})

        # start_analysis 拒绝启动外部模型线程
        with (
            mock.patch.object(services, "_get_book_or_raise", return_value={"title": "t", "chapters": []}),
            mock.patch.object(services.engine_adapter, "any_model_configured", return_value=True),
        ):
            with self.assertRaises(services.ServiceError) as ctx:
                services.start_analysis("book-1", "campus-redemption")
            self.assertEqual(ctx.exception.code, 400)
            self.assertIn("纯 Agent 端模式", str(ctx.exception))

        # writing_service.generate 即使存在外部模型也直接返回 agent_direct 指引，不拉起 LLM 线程
        vc_fp = config.ASSETS_ROOT / "rk-voice-card.json"
        vc_fp.parent.mkdir(parents=True, exist_ok=True)
        vc_fp.write_text(
            json.dumps({
                "meta": {"source_title": "试测", "genre": "campus-redemption", "extracted_at": "2026-12-09", "sample_chapters": [1, 2, 3], "confidence": 0.9},
                "narration": {"pov": "第三人称限知", "sentence_rhythm": {"avg_length": 18, "short_ratio": 0.4, "long_ratio": 0.1}},
                "dialogue": {"character_voices": []},
                "emotion_handling": {"mode": "体感式"},
                "banned": {},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        with (
            mock.patch.object(writing_service.engine_adapter, "any_model_configured", return_value=True),
            mock.patch.object(writing_service.engine_adapter, "any_model_ready", return_value=True),
        ):
            res = writing_service.generate(
                voice="voice:rk-voice-card",
                project="rk_agent_proj",
                chapter_no=1,
                task="推进主角查明线索",
            )
            self.assertEqual(res["status"], "degraded")
            self.assertEqual(res["mode"], "no_model")
            self.assertEqual(res["execution_mode"], "agent_direct")
            self.assertTrue(res["external_models_disabled"])

    def test_cli_smart_analyze_mode_agent_and_external_disabled(self):
        class _FakeClient:
            def __init__(self):
                self.calls = []

            def get(self, path, params=None):
                self.calls.append(("GET", path, params))
                if path == "/api/config/models":
                    return {
                        "models": [{"id": "m1", "has_key": True, "ready": False}],
                        "any_configured": True,
                        "any_ready": False,
                        "execution_mode": "agent_direct",
                        "configured_execution_mode": "agent_direct",
                        "external_models_disabled": True,
                    }
                if path.startswith("/api/analyze/takeover/"):
                    if params and params.get("pass_name"):
                        return {"pass_name": params["pass_name"], "prompt_bundle": "PROMPT"}
                    return {
                        "book_id": "b1",
                        "sampled_ready": True,
                        "passes": [{"pass_name": "pass1_structure", "saved": False}],
                    }
                return {}

            def post(self, path, body=None):
                self.calls.append(("POST", path, body))
                if path == "/api/analyze/offline":
                    return {"book_id": "b1", "selected_count": 10}
                raise AssertionError(f"不应调用外部 API 端点: {path}")

        client = _FakeClient()
        avail = domain_commands.check_llm_availability(client)
        self.assertFalse(avail["ready"])
        self.assertEqual(avail["execution_mode"], "agent_direct")
        self.assertTrue(avail["external_models_disabled"])

        # mode="agent" 显式走 Agent 接管，不调 /api/analyze/start 或 full
        res_agent = domain_commands.run_smart_analyze(
            client, "b1", mode="agent", genre="campus-redemption", include_prompt=True
        )
        self.assertEqual(res_agent["execution_mode"], "agent_direct")
        self.assertFalse(res_agent["used_api_key"])
        self.assertIn("first_prompt", res_agent)

        # mode="auto" 在全局禁用外部模型时同样直接走 Agent 接管
        res_auto = domain_commands.run_smart_analyze(
            client, "b1", mode="auto", genre="campus-redemption", include_prompt=False
        )
        self.assertEqual(res_auto["execution_mode"], "agent_direct")
        self.assertTrue(res_auto["external_models_disabled"])
        self.assertFalse(res_auto["used_api_key"])


if __name__ == "__main__":
    unittest.main()
