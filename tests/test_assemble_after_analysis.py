"""分析结束后整书资产卡组装（2026-11-05 补测）。

背景：GUI 分析只落批级 ``assets/{book_id}/cN-bM-passK.json``，而结果页与报告
读的是整书卡 ``assets/{book_id}-voice-card.json``。原实现**没有任何代码生成
它们**——用户看到「分析完成」，结果页资产全空、报告 0 字、铁律二必然判失败。

``_assemble_after_analysis`` 负责合并批级产物。此前**零测试覆盖**，
因此这里用真实批级文件形态做端到端验证。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import _isolation  # noqa: E402


class TestAssembleAfterAnalysis(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="nl-assemble-")
        self._ctx = _isolation.isolate_paths(Path(self._tmp))
        self._ctx.__enter__()
        from gui import config, migrate, services, state_store
        self.config = config
        self.services = services
        self.state_store = state_store
        # 本文件只验证「合并批级产物 → 组装整书卡 → 校验 → 原子落盘」，
        # 落盘后的 SQLite 重索引（migrate.sync_asset）是另一条能力，有 68 条
        # 专属测试（test_migrate / test_asset_sync_and_backfill / test_builtin_sync）。
        #
        # 这里把重索引用 no-op 顶掉，理由是可移植性：每个用例都 init_schema()
        # 建一次库，再随隔离目录整棵回收，会反复触发 gui.db 的「路径变化→关闭
        # 全部连接→重建」路径。实测在 GitHub Actions 的 Ubuntu + Python 3.13
        # 组合下，累积到 ~1100 个用例后会 Segfault（exit 139）；同一提交在
        # 3.11 / 3.12 / Windows 上全绿。减少无谓的全局连接池抖动比"顺带测到
        # 重索引"更有价值。
        self._sync_calls: list[str] = []
        self._patch = mock.patch.object(
            migrate, "sync_asset",
            side_effect=lambda fp: self._sync_calls.append(str(fp)) or True)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.book_id = "assemble-book"
        self.batch_dir = config.ASSETS_ROOT / self.book_id
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        # 注册一本带 metrics 的书：生产里 _books_get 会返回实测指标，
        # assemble 的 _backfill_rhythm 靠它把句长三项填成真实值。
        src = Path(self._tmp) / "source.txt"
        src.write_text("占位", encoding="utf-8")
        with services._books_lock:
            services._books_put_locked(
                self.book_id,
                {
                    "title": "测试书",
                    "source_path": str(src),
                    "chapters": [("第1章", "正文")],
                    "metrics": {
                        "total_chars": 60000,
                        "sentence_count": 2400,
                        "avg_sentence_len": 18.5,
                        "short_ratio": 0.34,
                        "long_ratio": 0.12,
                        "paragraph_count": 520,
                    },
                },
            )

    def tearDown(self):
        try:
            with self.services._books_lock:
                self.services._BOOKS.pop(self.book_id, None)
                self.services._BOOK_INDEX.pop(self.book_id, None)
            self._ctx.__exit__(None, None, None)
        finally:
            _isolation.remove_tree(Path(self._tmp))

    def _write_batch(self, chapter: int, batch: int, pass_name: str, payload: dict):
        fp = self.batch_dir / f"c{chapter}-b{batch}-{pass_name}.json"
        fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return fp

    def _state(self) -> dict:
        return {"book_id": self.book_id, "title": "测试书", "status": "done"}

    def _rich_pass3(self) -> dict:
        """一份能过校验的 pass3 形态（含实测口径的句长/段落数值）。"""
        return {
            "narration": {
                "pov": "third_limited",
                "burst_pattern": "短句收束，长句铺陈",
                "sentence_rhythm": {
                    "avg_length": 18.5, "short_ratio": 0.34, "long_ratio": 0.12,
                },
                "paragraph": {"avg_lines": 4.2, "chars_per_para": 96.0},
            },
            "dialogue": {"dialogue_ratio": 0.32, "tags": ["短促", "带刺"]},
            "emotion": {"direct_statement_ratio": 0.2, "show_dont_tell": "以动作替代直陈"},
            "imagery": {"domains": ["水", "灯"], "examples": ["灯芯爆了一下"]},
            "banned": {"words": ["不禁", "竟然"], "phrases": ["不由得"]},
        }

    def _chapters(self, n: int = 3) -> list:
        return [(f"第{i}章", f"正文{i}" * 100) for i in range(1, n + 1)]

    def test_no_batch_files_returns_empty(self):
        """没有任何批级产物时不得崩，也不得产出空卡。"""
        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(), self._state())
        self.assertEqual(written, [])

    def test_written_cards_trigger_reindex(self):
        """契约：每张成功落盘的卡都要触发一次 SQLite 重索引。

        只写文件不重索引，资产库里搜不到这张卡——文件在磁盘上却"不存在"，
        用户只能通过重新迁移才看得见。
        """
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角"}],
        })
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(), self._state())

        self.assertTrue(written, "前置条件：应至少产出一张卡")
        indexed = {Path(p).name for p in self._sync_calls}
        self.assertEqual(
            indexed, set(written),
            "落盘的卡与触发重索引的卡必须一一对应（写盘了却漏索引 = 资产库看不见）")

    def test_manifest_carries_sample_chapters(self):
        """回归：manifest 缺 selected_indices → sample_chapters=[] → 校验必失败。

        这是「组装函数写了但卡永远出不来」的直接原因：validate_voice_card 要求
        meta.sample_chapters ≥3 项，空列表必然 ERR，_write 于是静默跳过落盘。
        结果页资产全空、报告 0 字、铁律二必判失败，日志里只有一行 warning。
        """
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角", "traits": ["冷静"]}],
        })
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())

        self.assertIn(f"{self.book_id}-voice-card.json", written,
                      "voice-card 未能落盘——manifest 的 sample_chapters 口径可能又断了")
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(card["meta"]["sample_chapters"], [1, 2, 3])

    def test_sample_chapters_inferred_from_batch_keys_when_chapters_absent(self):
        """chapters 参数为空时，用 chapter_states 的 cN 反推章节数。"""
        state = self._state()
        state["chapter_states"] = {"c1-b0": {"status": "success"},
                                   "c2-b0": {"status": "success"},
                                   "c4-b0": {"status": "success"}}
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角"}],
        })
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", [], state)
        self.assertIn(f"{self.book_id}-voice-card.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(card["meta"]["sample_chapters"], [1, 2, 3, 4])

    def test_merges_pass2_across_batches(self):
        """pass2 跨批合并：两个批的角色都出现在 voice-card 里（不丢、不覆盖）。"""
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角", "traits": ["冷静"]}],
        })
        self._write_batch(1, 1, "pass2_character", {
            "characters": [{"name": "沈砚", "role": "配角", "traits": ["隐忍"]}],
        })
        self._write_batch(1, 1, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())

        self.assertIn(f"{self.book_id}-voice-card.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8"))
        names = {v.get("name") for v in
                 (card.get("dialogue", {}).get("character_voices") or [])}
        self.assertEqual(names, {"林昭", "沈砚"},
                         "两批的角色必须都进 voice-card，合并时不能互相覆盖")

    def test_mixed_dict_and_list_batches_are_merged(self):
        """同一键一批是 dict、一批是 list 时必须合并，不能覆盖（2026-11-05）。

        模型有时写 {"characters": {"唐雨": {...}}}，有时写
        {"characters": [{"name": "边炀"}]}。原实现先收集 lists、再用
        merged.update(lists) 覆盖——实测前一批的唐雨整个消失，只剩边炀。
        """
        self._write_batch(1, 0, "pass2_character", {
            "characters": {"唐雨": {"role": "主角"}},
        })
        self._write_batch(1, 1, "pass2_character", {
            "characters": [{"name": "边炀", "role": "配角"}],
        })
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertIn(f"{self.book_id}-voice-card.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8-sig"))
        names = {v.get("name") for v in
                 (card.get("dialogue", {}).get("character_voices") or [])}
        self.assertEqual(names, {"唐雨", "边炀"},
                         "dict 形态的批次被 list 形态覆盖了")

    def test_string_lists_are_not_wrapped_as_named_entries(self):
        """banned.words 这种字符串列表不能被包装成 {name: ...}（2026-11-05）。

        否则校验器会报「条目应为非空字符串」——整张卡落不了盘。
        """
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角"}]})
        p3 = self._rich_pass3()
        p3["banned"] = {"words": ["不禁", "竟然"]}
        self._write_batch(1, 0, "pass3_style", p3)

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertIn(f"{self.book_id}-voice-card.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8-sig"))
        words = card["banned"]["never_used_words"]
        self.assertTrue(all(isinstance(w, str) and w for w in words), words)

    def test_batch_order_is_numeric_not_lexicographic(self):
        """c10-b0 必须排在 c2-b0 之后（字典序会把 10 排到 2 前面）。"""
        from gui.services import _batch_sort_key
        names = ["c10-b0-pass1_structure.json", "c2-b0-pass1_structure.json",
                 "c1-b0-pass1_structure.json"]
        self.assertEqual(sorted(names, key=_batch_sort_key),
                         ["c1-b0-pass1_structure.json",
                          "c2-b0-pass1_structure.json",
                          "c10-b0-pass1_structure.json"])

    def test_meta_and_model_keys_are_not_merged_into_card(self):
        """批级的 _meta / model / tokens 是元信息，不能混进资产卡。"""
        self._write_batch(1, 0, "pass1_structure", {
            "chapter_analyses": [
                {"chapter": str(i), "role": "铺垫", "beats": ["起"], "hook": "悬念",
                 "foreshadow": "玉佩"}
                for i in (1, 2, 3)
            ],
            "aggregate": {
                "hook_type_freq": {"悬念": 0.6},
                "hook_min_interval": 1,
                "foreshadow_avg_span": 2.0,
                "foreshadow_max_span": 4,
                "foreshadow_concurrent_open": 1,
            },
            "_meta": {"pass": "pass1_structure"},
            "model": "deepseek-4.1-flash",
            "tokens": 1234,
        })
        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertIn(f"{self.book_id}-structure-obs.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-structure-obs.json")
            .read_text(encoding="utf-8"))
        blob = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("deepseek-4.1-flash", blob)
        self.assertNotIn('"tokens"', blob)

    def test_corrupt_batch_file_is_skipped_not_fatal(self):
        """一个批文件损坏不得让整次组装失败——其余批仍要进卡。"""
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角"}]})
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())
        bad = self.batch_dir / "c1-b1-pass2_character.json"
        bad.write_text("{ 这不是 JSON", encoding="utf-8")

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertIn(f"{self.book_id}-voice-card.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8"))
        names = {v.get("name") for v in
                 (card.get("dialogue", {}).get("character_voices") or [])}
        self.assertIn("林昭", names, "坏文件只应被跳过，不能拖垮整卡")

    def test_refusal_only_batches_produce_no_voice_card(self):
        """整批都是拒答（characters 为空）时不得写出空 voice-card。

        这正是 2026-11-05 修的 pipeline 缺陷在生产里留下的形态：批次被误判
        success，落盘的全是 ``{"status": "no_input", "characters": []}``。
        """
        for b in range(3):
            self._write_batch(1, b, "pass2_character", {
                "status": "no_input",
                "message": "未收到任何对话切片文本",
                "characters": [],
            })
        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertNotIn(f"{self.book_id}-voice-card.json", written)

    def test_craft_card_keeps_craft_analysis_from_all_batches(self):
        """craft-card 的 craft_analysis 不能被合并流程吃掉（2026-11-27 真机回归）。

        实测：pass5 每批产出 25–58KB 的十维笔法分析，但组装出的 craft-card
        里 ``craft_analysis`` 是 ``{}``——用户付了 token 只拿到一段摘要，
        连带「万字笔法分析报告」也生成不出来（铁律二字数门槛直接判失败）。

        根因是 ``_merge`` 把「值全是 dict」的键一律折成 ``[{name: 键, ...}]``，
        而 craft_analysis 的键是**维度名**不是条目名；折成 list 后
        ``assemble_craft_card`` 的 ``isinstance(raw_ca, dict)`` 分支不成立，
        整块归零。

        这条用例走的是真实链路：批级文件 → _merge → assemble_craft_card → 落盘。
        """
        def pass5_batch(dim: str, tech: dict) -> dict:
            return {"craft_analysis": {dim: {"techniques": [tech]}},
                    "craft_summary": {"top_3_strengths": [tech["name"]]}}

        t1 = {"name": "废铁形态的宝物伏笔", "skeleton": "日常物件→残缺外观→触发→只改一个属性",
              "effect": "降低捡宝的巧合感", "description": "先让断剑锈蚀出现",
              "anti_pattern": "不会一出现就完整华美"}
        t2 = {"name": "限知视角的信息滞后", "skeleton": "读者与主角同步不解",
              "effect": "把爽感转成追问", "description": "主角只看懂一半",
              "anti_pattern": "不写全知旁白"}
        t3 = {"name": "同一维度的第二条技法", "skeleton": "回声伏笔",
              "effect": "跨批补齐", "description": "第三章回声",
              "anti_pattern": "不重复"}
        self._write_batch(1, 0, "pass5_craft", pass5_batch("foreshadowing", t1))
        self._write_batch(2, 0, "pass5_craft", pass5_batch("pov_control", t2))
        # 同一维度跨批出现：必须拼接而不是覆盖
        self._write_batch(3, 0, "pass5_craft", pass5_batch("foreshadowing", t3))

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())

        self.assertIn(f"{self.book_id}-craft-card.json", written,
                      "craft-card 没落盘")
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-craft-card.json")
            .read_text(encoding="utf-8-sig"))
        analysis = card.get("craft_analysis") or {}
        self.assertIsInstance(analysis, dict, "craft_analysis 必须是字典，被折成列表了")
        self.assertEqual(sorted(analysis), ["foreshadowing", "pov_control"],
                         f"维度应来自全部批次，实际 {sorted(analysis)}")
        names = [t.get("name") for t in analysis["foreshadowing"]["techniques"]]
        self.assertEqual(names, ["废铁形态的宝物伏笔", "同一维度的第二条技法"],
                         "同维度跨批的技法必须拼接")
        self.assertEqual(
            [t.get("name") for t in analysis["pov_control"]["techniques"]],
            ["限知视角的信息滞后"])
        # summary 也要在（它走的是普通 dict 合并分支）
        self.assertTrue(card.get("craft_summary"))


    def test_voice_card_carries_measured_dialogue_ratio(self):
        """voice-card 的 dialogue_ratio 必须取实测指标（2026-11-27）。

        CLI（scripts/assemble.py main）一直有这行回填，GUI 路径漏了：
        实测 voice-card 里 dialogue_ratio 恒为 0，于是
          · 拆书报告「对白占比」永远不渲染（section_style 要求 ratio > 0）
          · 写作注入拿不到真实对白占比
        与 2026-10-29 在 CLI 修过的「数据断流」是同一处，GUI 这条没跟上。
        """
        # 重新登记本书，带上实测对白占比
        src = Path(self._tmp) / "source.txt"
        with self.services._books_lock:
            self.services._books_put_locked(self.book_id, {
                "title": "测试书",
                "source_path": str(src),
                "chapters": [("第1章", "正文")],
                "metrics": {
                    "total_chars": 60000,
                    "sentence_count": 2400,
                    "avg_sentence_len": 18.5,
                    "short_ratio": 0.34,
                    "long_ratio": 0.12,
                    "paragraph_count": 520,
                    "dialogue_ratio": 0.1532,
                },
            })
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角"}]})
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())

        self.assertIn(f"{self.book_id}-voice-card.json", written)
        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8-sig"))
        ratio = (card.get("dialogue") or {}).get("dialogue_ratio")
        self.assertAlmostEqual(
            float(ratio or 0), 0.1532, places=4,
            msg="GUI 组装没把实测 dialogue_ratio 写进 voice-card——"
                "报告里「对白占比」会永远缺失、写作注入也拿不到真实值")


    def test_cards_are_cleaned_of_verbatim_source_text(self):
        """落盘前必须清洗模型照抄的原文引用（2026-11-27）。

        CLI（assemble.py）与 pipeline.py 组装后都会调 _clean_verbatim，只有 GUI
        这条路没做——而它是绝大多数用户实际走的。不清洗的后果（2026-11-25 实测）：
        模型把原文对白当「声线证据」抄进 refusal_pattern / anger_pattern，
        compliance 判「连续 12 字匹配原文」REJECT，关键资产整批入不了库。
        """
        # 造一个有辨识度的原文，并让 pass2 以「引号内示例」形态抄进去
        # （clean_verbatim 的契约就是清引号内片段：裸文本不删，避免误伤常见短语）
        verbatim = "他把刀往桌上一搁，铜钱滚了一地，有两枚掉进了砖缝里再也没有捡起来。"
        copied = f"例如「{verbatim}」"
        src = Path(self._tmp) / "source_clean.txt"
        src.write_text("第1章\n\n" + verbatim + "\n\n" + "正文。" * 50, encoding="utf-8")
        with self.services._books_lock:
            self.services._books_put_locked(self.book_id, {
                "title": "测试书",
                "source_path": str(src),
                "chapters": [("第1章", verbatim)],
                # 必须带齐句长三项：校验器会拦「narration 三项全为 0 却标高置信度」
                "metrics": {
                    "total_chars": 60000,
                    "sentence_count": 2400,
                    "avg_sentence_len": 18.5,
                    "short_ratio": 0.34,
                    "long_ratio": 0.12,
                    "paragraph_count": 520,
                    "dialogue_ratio": 0.2,
                },
            })

        self._write_batch(1, 0, "pass2_character", {
            "characters": [{
                "name": "林昭",
                "role": "主角",
                "speech_signature": {"refusal_pattern": copied},   # 原文照抄（带引号）
            }],
        })
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertIn(f"{self.book_id}-voice-card.json", written)

        raw = (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json").read_text(
            encoding="utf-8-sig")
        self.assertNotIn(
            verbatim, raw,
            "原文整句被原样写进了 voice-card——compliance 会判「连续 12 字匹配原文」REJECT")


    def test_all_four_cards_keep_the_fields_downstream_actually_reads(self):
        """整卡完整性契约：四张卡里「下游真的会读」的字段不得为空。

        2026-11 连续踩到三次同形态缺陷——CLI 有某步、GUI 没有，字段被静默丢掉：
          · craft_analysis（十维笔法）被 _merge 折成列表后整块丢弃 → 笔法卡只剩摘要
          · dialogue.dialogue_ratio 没回填 → 报告「对白占比」永远不渲染
          · 原文清洗缺失 → 合规 REJECT（潜在风险）
        这条用例把「四张卡各自的招牌字段」钉死，任何一个再次被静默丢弃都会红。
        """
        # 完整的一套 pass 产出
        # 重新登记本书，带上实测 dialogue_ratio（setUp 里的默认 metrics 没有该字段）
        with self.services._books_lock:
            self.services._books_put_locked(self.book_id, {
                "title": "测试书",
                "source_path": str(Path(self._tmp) / "source.txt"),
                "chapters": [("第1章", "正文")],
                "metrics": {
                    "total_chars": 60000,
                    "sentence_count": 2400,
                    "avg_sentence_len": 18.5,
                    "short_ratio": 0.34,
                    "long_ratio": 0.12,
                    "paragraph_count": 520,
                    "dialogue_ratio": 0.1532,
                },
            })
        self._write_batch(1, 0, "pass1_structure", {
            "chapter_analyses": [{
                "chapter": 1, "title": "第1章", "role": "转折",
                "beats": ["起", "承"], "hook": {"type": "悬念揭示"},
                "foreshadow": {"planted": ["残剑"]},
            }],
            "aggregate": {
                # 校验器要求这组字段齐全（真实 pass1 产出也是这个形态）
                "hook_type_freq": {"悬念揭示": 1},
                "hook_min_interval": 0,
                "climax_cycle": "样本仅 1 章，暂无法判定",
                "foreshadow_avg_span": 0,
                "foreshadow_max_span": 0,
                "foreshadow_concurrent_open": 1,
            },
        })
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角",
                            "speech_signature": {"never_says": ["本座"]}}],
        })
        self._write_batch(1, 0, "pass3_style", self._rich_pass3())
        self._write_batch(1, 0, "pass4_commercial", {
            "payoff_density": {"per_thousand_words": 1.5, "payoff_types": []},
            "opening_analysis": {"chapter_1": {"hook_position": 200}},
            "paywall": {"position_chapter": 12},
            "update_rhythm": {"chapters_per_day": 2},
            "retention_risk_points": [{"position": "第3章", "reason": "节奏慢"}],
        })
        self._write_batch(1, 0, "pass5_craft", {
            "craft_analysis": {"foreshadowing": {"techniques": [
                {"name": "废铁伏笔", "skeleton": "S", "effect": "E",
                 "description": "D", "anti_pattern": "A"}]}},
            "craft_summary": {"top_3_strengths": ["废铁伏笔"]},
        })

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertEqual(len(written), 4, f"四张卡应全部产出，实际 {written}")

        root = self.config.ASSETS_ROOT

        def card(kind: str) -> dict:
            return json.loads((root / f"{self.book_id}-{kind}.json")
                              .read_text(encoding="utf-8-sig"))

        voice = card("voice-card")
        self.assertTrue((voice.get("dialogue") or {}).get("character_voices"),
                        "voice-card 丢了 character_voices")
        self.assertAlmostEqual(
            float((voice.get("dialogue") or {}).get("dialogue_ratio") or 0),
            0.1532, places=4, msg="voice-card 丢了实测 dialogue_ratio")
        rhythm = ((voice.get("narration") or {}).get("sentence_rhythm") or {})
        self.assertTrue(any(rhythm.values()), "voice-card 的句长三项全为 0")

        structure = card("structure-obs")
        self.assertTrue(structure.get("chapter_analyses"),
                        "structure-obs 丢了 chapter_analyses")

        commercial = card("commercial-obs")
        self.assertTrue((commercial.get("payoff_density") or {}),
                        "commercial-obs 丢了 payoff_density")
        self.assertTrue(commercial.get("retention_risk_points"),
                        "commercial-obs 丢了 retention_risk_points")

        craft = card("craft-card")
        analysis = craft.get("craft_analysis") or {}
        self.assertIsInstance(analysis, dict, "craft_analysis 不是字典（被折成列表了）")
        self.assertTrue(analysis, "craft-card 的 craft_analysis 为空——十维笔法整块丢失")
        self.assertTrue(
            sum(len((v or {}).get("techniques") or [])
                for v in analysis.values() if isinstance(v, dict)) > 0,
            "craft-card 里一条技法都没有")
        self.assertTrue(craft.get("craft_summary"), "craft-card 丢了 craft_summary")


    def test_dialogue_with_only_string_fields_is_not_flattened(self):
        """dialogue 里全是字符串时，不得被当成「名称容器」折成列表（2026-11-27）。

        真机实测：三批 pass3 的 ``dialogue.tag_style`` 都有内容，但组装出的
        voice-card 里它是空串。原因是 ``_merge`` 的旧启发式发现 dialogue 的值
        （subtext_level / tag_style）**全是字符串**，就当成 ``{"唐雨": {...}}``
        那种以名称为键的容器，折成了
        ``[{name: "subtext_level", value: ...}, {name: "tag_style", value: ...}]``。
        normalize_pass3 只认 dict 形态，于是字段全丢。

        改成白名单后这类键按 dict 合并，tag_style 恢复正常。
        """
        p3 = self._rich_pass3()
        # 只留字符串字段：这正是旧代码会误判的形状
        p3["dialogue"] = {
            "tag_style": "以动作/神态引出对话为主（抱臂冷笑、抚掌大笑）",
            "subtext_level": "克制",
        }
        self._write_batch(1, 0, "pass2_character", {
            "characters": [{"name": "林昭", "role": "主角"}]})
        self._write_batch(1, 0, "pass3_style", p3)

        written = self.services._assemble_after_analysis(
            self.book_id, "urban", self._chapters(3), self._state())
        self.assertIn(f"{self.book_id}-voice-card.json", written)

        card = json.loads(
            (self.config.ASSETS_ROOT / f"{self.book_id}-voice-card.json")
            .read_text(encoding="utf-8-sig"))
        dl = card.get("dialogue") or {}
        self.assertEqual(
            dl.get("tag_style"), "以动作/神态引出对话为主（抱臂冷笑、抚掌大笑）",
            "dialogue.tag_style 被合并流程丢了——全字符串的 dict 被折成列表了")
        # subtext_level 归一到固定词表（直白/偶有潜台词/大量潜台词），
        # 所以这里只断言「非空」，不断言原值
        self.assertTrue(dl.get("subtext_level"),
                        "dialogue.subtext_level 丢了")


if __name__ == "__main__":
    unittest.main()
