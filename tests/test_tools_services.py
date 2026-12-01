"""离线工具引擎与资产端点单元测试（起名工坊、毒点避雷、实操资产库）。

覆盖：
1. gui.name_generator: 角色、势力、功法、法宝、战队、避难所、收容机构生成，去重与数量边界。
2. gui.poison_checker: 10 大核心毒点检测及干净文本置信度、行数截断安全。
3. gui.services: generate_names, scan_poison, get_goldfingers, get_hooks, get_taboos。
4. gui.router: /api/tools/* 路由分发、参数校验与响应包裹。

纯标准库，遵循铁红线与测试隔离。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import name_generator, poison_checker, services  # noqa: E402


class TestNameGenerator(unittest.TestCase):
    """起名工坊纯本地算法测试。"""

    def test_character_names_basic(self):
        names = name_generator.generate_character_names(style="xianxia", gender="male", count=10)
        self.assertEqual(len(names), 10)
        self.assertEqual(len(set(names)), 10)
        for n in names:
            self.assertGreaterEqual(len(n), 2)

    def test_character_names_gender_and_genre_variants(self):
        styles = ["xianxia", "dushi", "kehuan", "lishi", "wuxia"]
        for s in styles:
            female = name_generator.generate_character_names(style=s, gender="female", count=5)
            self.assertEqual(len(female), 5)
            neutral = name_generator.generate_character_names(style=s, gender="neutral", count=5)
            self.assertEqual(len(neutral), 5)

    def test_character_names_count_bounds(self):
        names_1 = name_generator.generate_character_names(style="xianxia", count=1)
        self.assertEqual(len(names_1), 1)
        names_50 = name_generator.generate_character_names(style="xianxia", count=50)
        self.assertEqual(len(names_50), 50)
        names_over = name_generator.generate_character_names(style="xianxia", count=100)
        self.assertEqual(len(names_over), 50)

    def test_sect_names(self):
        sects = name_generator.generate_sect_names(kind="sect", count=8)
        self.assertEqual(len(sects), 8)
        self.assertEqual(len(set(sects)), 8)

    def test_martial_art_names(self):
        skills = name_generator.generate_skill_names(count=8)
        self.assertEqual(len(skills), 8)
        self.assertEqual(len(set(skills)), 8)

    def test_artifact_names(self):
        artifacts = name_generator.generate_artifact_names(count=8)
        self.assertEqual(len(artifacts), 8)
        self.assertEqual(len(set(artifacts)), 8)

    def test_team_shelter_org_names(self):
        teams = name_generator.generate_team_names(count=8)
        self.assertEqual(len(teams), 8)
        self.assertEqual(len(set(teams)), 8)

        shelters = name_generator.generate_shelter_names(count=8)
        self.assertEqual(len(shelters), 8)
        self.assertEqual(len(set(shelters)), 8)

        orgs = name_generator.generate_org_names(count=8)
        self.assertEqual(len(orgs), 8)
        self.assertEqual(len(set(orgs)), 8)

    def test_shelter_names_have_no_duplicated_word(self):
        """避难所名称不得出现「避难所避难所」「地下城地下城」（2026-11-26 实测缺陷）。

        前缀表含「避难所」「地下城」，后缀表也含同名项，直接拼接会撞车。
        """
        for _ in range(5):
            names = name_generator.generate_shelter_names(count=50)
            for n in names:
                for w in ("避难所", "地下城"):
                    self.assertLessEqual(
                        n.count(w), 1, f"名称「{n}」重复了「{w}」")
            self.assertEqual(len(names), len(set(names)), "出现了重名")

    def test_generate_unified(self):
        res = name_generator.generate(kind="character", style="xianxia", gender="all", count=5)
        self.assertEqual(res["count"], 5)
        self.assertEqual(len(res["names"]), 5)

        for k in ("team", "shelter", "org"):
            r = name_generator.generate(kind=k, count=5)
            self.assertEqual(r["kind"], k)
            self.assertEqual(len(r["names"]), 5)

    def test_title_names(self):
        titles = name_generator.generate_title_names(style="xianxia", count=5)
        self.assertEqual(len(titles), 5)
        self.assertEqual(len(set(titles)), 5)
        for t in titles:
            self.assertTrue(t.startswith("《") and t.endswith("》"))

        res = name_generator.generate(kind="title", style="dushi", count=4)
        self.assertEqual(res["kind"], "title")
        self.assertEqual(len(res["names"]), 4)



class TestPoisonChecker(unittest.TestCase):
    """毒点避雷检测器纯本地算法测试。"""

    def test_clean_text(self):
        clean_text = "林轩运转九天玄雷诀，周身雷光炽盛，抬手一指便将挑衅的仇敌镇压在山门之下，群雄震颤。"
        res = poison_checker.check_poison(clean_text)
        self.assertEqual(res["score"], 0)
        self.assertEqual(res["total_issues"], 0)
        self.assertEqual(len(res["findings"]), 0)
        self.assertIn("安全", res["verdict"])

    def test_detect_suffering(self):
        text = "林轩任凭对方羞辱，低头不敢出声，受尽了百般刁难。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("excessive_suffering", types)

    def test_detect_enemy_mercy(self):
        text = "林轩叹了口气：得饶人处且饶人，这次就放你一马，你走吧。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("enemy_mercy", types)

    def test_detect_simp_behavior(self):
        text = "他甘愿做牛做马，只求你不要离开我，哪怕你多看我一眼。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("simp_behavior", types)

    def test_detect_contextual_enemy_mercy(self):
        text = "他明明知道对方是灭门仇人，却圣母般地原谅了对方，还把唯一救命情报送给敌人。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("enemy_mercy", types)

    def test_contextual_enemy_mercy_avoids_allies(self):
        text = "他宽恕已经悔过的仇人，并把公开路线交给盟友。"
        res = poison_checker.check_poison(text)
        self.assertEqual(res["score"], 0)
        self.assertEqual(res["total_issues"], 0)

    def test_detect_power_inconsistency(self):
        text = "刚入上界，林轩震惊地发现，元婴遍地走，曾经以为无敌的大帝如今只能守门。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("power_inconsistency", types)

    def test_detect_preachy_monologue(self):
        text = "其实人生就是这样，大道理人人都懂，在这个物欲横流的社会里我们每个人都应该明白。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("preachy_monologue", types)

    def test_detect_distress_trope(self):
        text = "反派冷笑道：不听劝告偷偷溜出，拿你的女人来换你的性命！"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("distress_trope", types)

    def test_detect_ntr_ambiguity(self):
        text = "她依偎在另一个男人怀里，眼神迷离地拉扯，毫无顾忌。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("ntr_ambiguity", types)

    def test_detect_nerfed_powers(self):
        text = "刚拿到至宝，便被宗门长辈强行收走，神级外挂被莫名封印。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("nerfed_powers", types)

    def test_detect_broken_promise(self):
        text = "他早就把当年的誓言忘得一干二净，随口答应的事从不兑现。"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("broken_promise", types)

    def test_detect_brainless_antagonist(self):
        text = "反派恶狠狠道：你找死！你找死！不知天高地厚的狗东西，跪下磕头饶你不死！"
        res = poison_checker.check_poison(text)
        self.assertGreater(res["score"], 0)
        types = [i["type"] for i in res["findings"]]
        self.assertIn("brainless_antagonist", types)

    def test_max_scan_lines_limit(self):
        # 构造超过 10000 行的文本，确保引擎不会崩溃且严格执行安全上限
        lines = ["正常行内容" for _ in range(10050)]
        # 在第 10020 行放入毒点，超出 MAX_SCAN_LINES 应被截断不触发
        lines[10020] = "他甘愿做牛做马，只求你不要离开我"
        text = "\n".join(lines)
        res = poison_checker.check_poison(text)
        self.assertEqual(res["score"], 0)
        self.assertEqual(res["total_issues"], 0)

    def test_detect_english_poison_patterns(self):
        # 英文毒点检测（出海网络文学反憋屈与反降智）
        texts = [
            ("He collapsed to the floor and begged for mercy while taking the insults.", "excessive_suffering"),
            ("Killing you would make me no better than you. I will spare your life this once.", "enemy_mercy"),
            ("He was willing to be her doormat, begging for a glance from the cold goddess.", "simp_behavior"),
            ("In the new divine realm, demigods are everywhere now, and legendary weapons are now garbage.", "power_inconsistency"),
            ("The author believes that in this capitalist society we must realize the harsh truth.", "preachy_monologue"),
            ("She sneaked out without listening to warnings, and the bandits shouted: exchange your woman for your life!", "distress_trope"),
            ("She cuddled in another man's arms, declaring that my body belongs to him.", "ntr_ambiguity"),
            ("In an instant, his system was inexplicably disabled and gods stripped away his powers.", "nerfed_powers"),
            ("He completely forgot the solemn vow and broke the sacred promise without a second thought.", "broken_promise"),
            ("The noble heir screamed: Courting death! Do you know who my father is? Kneel and kowtow!", "brainless_antagonist"),
        ]
        for text, expected_type in texts:
            res = poison_checker.check_poison(text)
            self.assertGreater(res["score"], 0, f"Expected penalty for {expected_type}")
            types = [i["type"] for i in res["findings"]]
            self.assertIn(expected_type, types, f"Expected {expected_type} in {types}")

    def test_clean_english_text(self):
        clean_en = "Jake gripped his bow tightly, letting his hunter instincts guide the arrow straight into the beast's skull."
        res = poison_checker.check_poison(clean_en)
        self.assertEqual(res["score"], 0)
        self.assertEqual(res["total_issues"], 0)
        self.assertEqual(len(res["findings"]), 0)
        self.assertIn("安全", res["verdict"])


class TestToolsServicesAndRoutes(unittest.TestCase):
    """服务层及 API 路由分发测试。"""

    def test_generate_names_service(self):
        data = services.generate_names(kind="character", style="xianxia", gender="all", count=5)
        self.assertIn("names", data)
        self.assertEqual(len(data["names"]), 5)

        sect_data = services.generate_names(kind="sect", count=3)
        self.assertEqual(len(sect_data["names"]), 3)

        team_data = services.generate_names(kind="team", count=3)
        self.assertEqual(len(team_data["names"]), 3)

        shelter_data = services.generate_names(kind="shelter", count=3)
        self.assertEqual(len(shelter_data["names"]), 3)

        org_data = services.generate_names(kind="org", count=3)
        self.assertEqual(len(org_data["names"]), 3)

        skill_data = services.generate_names(kind="skill", count=3)
        self.assertEqual(len(skill_data["names"]), 3)

        artifact_data = services.generate_names(kind="artifact", count=3)
        self.assertEqual(len(artifact_data["names"]), 3)

    def test_scan_poison_service(self):
        data = services.scan_poison("林轩运转神功，一剑破万法！")
        self.assertIn("score", data)
        self.assertIn("verdict", data)
        self.assertIn("findings", data)
        self.assertEqual(data["score"], 0)

    def test_get_goldfingers_service(self):
        data = services.get_goldfingers()
        self.assertIn("goldfingers", data)
        self.assertGreaterEqual(len(data["goldfingers"]), 10)

    def test_get_hooks_service(self):
        data = services.get_hooks()
        self.assertIn("hooks", data)
        self.assertGreaterEqual(len(data["hooks"]), 8)

    def test_get_taboos_service(self):
        data = services.get_taboos()
        self.assertIn("taboos", data)
        self.assertGreaterEqual(len(data["taboos"]), 8)

    def test_get_shuangdians_service(self):
        data = services.get_shuangdians()
        self.assertIn("shuangdians", data)
        self.assertGreaterEqual(len(data["shuangdians"]), 10)

    def test_get_worlds_service(self):
        data = services.get_worlds()
        self.assertIn("worlds", data)
        self.assertGreaterEqual(len(data["worlds"]), 8)

    def test_get_dialogues_service(self):
        data = services.get_dialogues()
        self.assertIn("dialogues", data)
        self.assertGreaterEqual(len(data["dialogues"]), 10)

    def test_router_dispatch_tools_routes(self):
        from gui import router

        # 1. GET /api/tools/names
        resp, _ = router.dispatch("GET", "/api/tools/names", {}, {"kind": "character", "style": "dushi", "count": 4})
        self.assertEqual(resp["code"], 0)
        self.assertEqual(len(resp["data"]["names"]), 4)

        # 2. POST /api/tools/poison-check
        resp, _ = router.dispatch("POST", "/api/tools/poison-check", {"text": "主角毫不留情镇压仇敌。"}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("score", resp["data"])
        self.assertIn("verdict", resp["data"])

        # 3. GET /api/tools/goldfingers
        resp, _ = router.dispatch("GET", "/api/tools/goldfingers", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("goldfingers", resp["data"])

        # 4. GET /api/tools/hooks
        resp, _ = router.dispatch("GET", "/api/tools/hooks", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("hooks", resp["data"])

        # 5. GET /api/tools/taboos
        resp, _ = router.dispatch("GET", "/api/tools/taboos", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("taboos", resp["data"])

        # 6. GET /api/tools/shuangdians
        resp, _ = router.dispatch("GET", "/api/tools/shuangdians", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("shuangdians", resp["data"])

        # 7. GET /api/tools/worlds
        resp, _ = router.dispatch("GET", "/api/tools/worlds", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("worlds", resp["data"])

        # 8. GET /api/tools/dialogues
        resp, _ = router.dispatch("GET", "/api/tools/dialogues", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("dialogues", resp["data"])

        # 9. GET /api/tools/characters
        resp, _ = router.dispatch("GET", "/api/tools/characters", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("characters", resp["data"])

        # 10. GET /api/tools/emotions
        resp, _ = router.dispatch("GET", "/api/tools/emotions", {}, {})
        self.assertEqual(resp["code"], 0)
        self.assertIn("emotions", resp["data"])


class TestCharacterAndEmotionServices(unittest.TestCase):
    """人物反差库与情绪通感库的服务层测试。"""

    def test_get_characters(self):
        res = services.get_characters()
        self.assertIn("characters", res)
        chars = res["characters"]
        self.assertGreaterEqual(len(chars), 12)
        sample = chars[0]
        for field in ("id", "name", "role_type", "surface_mask", "hidden_contrast", "core_motivation", "fatal_flaw", "anti_collapse_rule", "catchphrase", "arc_progression"):
            self.assertIn(field, sample)

    def test_get_emotions(self):
        res = services.get_emotions()
        self.assertIn("emotions", res)
        emotions = res["emotions"]
        self.assertGreaterEqual(len(emotions), 10)
        sample = emotions[0]
        for field in ("id", "emotion_scene", "category", "ai_cliche_example", "sensory_breakdown", "environmental_resonance", "master_prose_sample", "writing_rhythm_tip"):
            self.assertIn(field, sample)
        for s_field in ("vision", "physiology", "touch_and_temp", "sound_and_silence"):
            self.assertIn(s_field, sample["sensory_breakdown"])


class TestLibraryCache(unittest.TestCase):
    """内置库加载缓存（2026-10-12 性能优化）的正确性与性能守卫。

    背景：9 个 get_* / list_tropes 原本每次调用都读盘解析内置库 JSON。
    trope-library.json 实测 411KB、解析 3.07ms，是其余库（5-21KB）的 20 倍，
    /api/tropes 因此达 24.5ms。

    这些库是**只读内置数据**（全仓库无写路径），缓存键用 (大小, mtime_ns)：
    用户手工替换库文件时立即感知，无 TTL 滞后。
    """

    def setUp(self):
        import shutil
        import tempfile
        self._tmp = Path(tempfile.mkdtemp(prefix="libcache_"))
        self._saved_assets = services.config.ASSETS_ROOT
        self._saved_root = services.config.ROOT_DIR
        services.config.ASSETS_ROOT = self._tmp
        services.config.ROOT_DIR = self._tmp
        services.invalidate_library_cache()
        self._shutil = shutil

    def tearDown(self):
        services.config.ASSETS_ROOT = self._saved_assets
        services.config.ROOT_DIR = self._saved_root
        services.invalidate_library_cache()
        self._shutil.rmtree(self._tmp, ignore_errors=True)

    def _write_lib(self, name, data):
        import json as _json
        import os as _os
        p = self._tmp / name
        p.write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._mtime_seq = getattr(self, "_mtime_seq", 0) + 1
        try:
            st = p.stat()
            ns = st.st_mtime_ns + self._mtime_seq
            _os.utime(p, ns=(ns, ns))
        except OSError:
            pass

    def test_returns_data_and_caches(self):
        self._write_lib("hook-library.json", {"total_count": 1, "hooks": [{"id": "h1"}]})
        first = services.get_hooks()
        second = services.get_hooks()
        self.assertEqual(first, second)
        self.assertEqual(first["total_count"], 1)

    def test_missing_file_returns_empty_shape(self):
        """文件缺失时返回空结构（与各 get_* 原行为一致），不抛异常。"""
        r = services.get_hooks()
        self.assertEqual(r, {"total_count": 0, "hooks": []})

    def test_replaced_file_is_detected(self):
        """**替换库文件内容**必须被感知——缓存不能返回陈旧数据。

        这是本缓存最关键的守卫：指纹含 mtime_ns，改文件即失效。
        """
        self._write_lib("world-library.json", {"total_count": 1, "worlds": [{"id": "w1"}]})
        self.assertEqual(len(services.get_worlds()["worlds"]), 1)
        self._write_lib("world-library.json", {"total_count": 2, "worlds": [{"id": "w1"}, {"id": "w2"}]})
        after = services.get_worlds()
        self.assertEqual(len(after["worlds"]), 2, "替换文件后读到陈旧数据")

    def test_corrupt_file_raises_500(self):
        """库文件损坏应抛 ServiceError(500)，与各 get_* 原行为一致。"""
        (self._tmp / "hook-library.json").write_text("{not json", encoding="utf-8")
        services.invalidate_library_cache()
        with self.assertRaises(services.ServiceError) as ctx:
            services.get_hooks()
        self.assertEqual(ctx.exception.code, 500)

    def test_cache_actually_hits(self):
        """性能守卫：重复调用不得重复读盘解析。

        2026-12-01：原实现用**墙钟比值**断言（冷调用 > 热调用 ×10）。
        机器有负载时（全量跑从 100s 涨到 223s 那一轮）单次调度抖动就能让
        比值跌破 10x，测试随机变红——而缓存其实完全正常。
        墙钟比值测的是机器，不是代码。

        现在改为**确定性**断言：给 Path.read_text 挂计数器，冷调用必须读
        1 次（真正解析一次），随后 20 次热调用必须读 **0** 次。
        这才是「不重复解析」这个不变量的直接证据。
        """
        from unittest import mock

        big = {"total_count": 5000, "hooks": [
            {"id": f"h{i}", "name": f"钩子{i}", "desc": "说明" * 30} for i in range(5000)]}
        self._write_lib("hook-library.json", big)
        services.invalidate_library_cache()

        real_read_text = Path.read_text
        reads: list[str] = []

        def counting_read_text(self, *args, **kwargs):
            reads.append(self.name)
            return real_read_text(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", counting_read_text):
            services.get_hooks()
            cold_reads = len(reads)
            for _ in range(20):
                services.get_hooks()
            warm_reads = len(reads) - cold_reads

        self.assertEqual(cold_reads, 1,
                         f"冷调用应读盘 1 次，实际 {cold_reads} 次")
        self.assertEqual(warm_reads, 0,
                         f"热调用仍在读盘 {warm_reads} 次——库缓存未生效（每次都重新解析）")


if __name__ == "__main__":
    unittest.main()
