"""平台投稿格式化（``gui/platform_service.py``）回归测试。

2026-10-08 实测到的缺陷：稿子里的章节首行本来就写着"第1章 初见"，
`chapter_format` 再套一次模板就导出成"第1章 第1章 初见"。用户是拿这个
直接投稿的，重复章号等于交付物带脏字。这里钉住去重规则与它的边界：
模板不补 {num} 的平台（知乎盐言）绝不能剥前缀。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import platform_service  # noqa: E402


def _title(platform: str, num: int, title: str) -> str:
    return platform_service.format_chapter(
        platform, num, title, "正文内容")["formatted_title"]


class TestChapterTitleDedupe(unittest.TestCase):
    def test_existing_prefix_not_doubled(self):
        self.assertEqual(_title("qidian", 1, "第1章 初见"), "第1章 初见")
        self.assertEqual(_title("fanqie", 12, "第 12 章 夜袭"), "第12章 夜袭")

    def test_chinese_numeral_prefix_recognised(self):
        self.assertEqual(_title("qidian", 1, "第一章、起步"), "第1章 起步")

    def test_latin_chapter_prefix_recognised(self):
        self.assertEqual(_title("qidian", 1, "Chapter 3: Home"), "第1章 Home")

    def test_bare_title_still_gets_number(self):
        # 没写章号的标题必须补上——去重不能变成"少一章"
        self.assertEqual(_title("qidian", 7, "初见"), "第7章 初见")

    def test_title_that_is_only_a_number_not_duplicated(self):
        self.assertEqual(_title("qidian", 1, "第1章"), "第1章")

    def test_empty_title_has_no_trailing_space(self):
        # 模板 "第{num}章 {title}" 遇空标题会留下"第1章 "，投稿时是个显眼的脏尾巴
        got = _title("qidian", 1, "")
        self.assertEqual(got, "第1章")
        self.assertFalse(got.endswith(" "))

    def test_platform_without_num_keeps_title_untouched(self):
        # 知乎盐言模板是纯 "{title}"：剥前缀会把章号整个丢掉
        self.assertEqual(_title("zhihu", 1, "第1章 初见"), "第1章 初见")
        self.assertEqual(_title("zhihu", 1, "第三十二章 归途"), "第三十二章 归途")


class TestChapterNumberGuard(unittest.TestCase):
    """章号会拼进投稿标题，脏值必须在服务层就挡住，而不是贴到编辑眼前。"""

    def test_zero_and_negative_rejected(self):
        from gui.services import ServiceError
        for num in (0, -3):
            with self.assertRaises(ServiceError) as cm:
                platform_service.format_chapter("qidian", num, "标题", "正文")
            self.assertEqual(cm.exception.code, 400, num)
            self.assertIn("chapter_num", cm.exception.message)

    def test_bool_rejected(self):
        # True 是 int 的子类，直接格式化会产出"第1章"却没有任何调用方是想写 1 章
        from gui.services import ServiceError
        with self.assertRaises(ServiceError) as cm:
            platform_service.format_chapter("qidian", True, "标题", "正文")
        self.assertEqual(cm.exception.code, 400)


class TestExportChapterTitles(unittest.TestCase):
    """整本导出走的是同一套标题规则，章号来自文件排序而不是原标题。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="plat_export_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_export_titles_are_clean(self):
        (self.tmp / "第1章.txt").write_text("第1章 初见\n\n她推开门。\n", encoding="utf-8")
        (self.tmp / "第2章.txt").write_text("第2章 离别\n\n他没有回头。\n", encoding="utf-8")
        data = platform_service.export_book_for_platform("qidian", str(self.tmp))
        self.assertEqual(
            [c["title"] for c in data["chapters"]], ["第1章 初见", "第2章 离别"])

    def test_export_numbers_follow_file_order(self):
        # 文件名与首行章号不一致时以**文件名解析出的章号**为准，避免整本出现两个"第3章"
        (self.tmp / "01.txt").write_text("第一章 开端\n\n正文。\n", encoding="utf-8")
        (self.tmp / "02.txt").write_text("第一章 开端\n\n正文。\n", encoding="utf-8")
        data = platform_service.export_book_for_platform("qidian", str(self.tmp))
        self.assertEqual(
            [c["title"] for c in data["chapters"]], ["第1章 开端", "第2章 开端"])

    def test_export_uses_real_chapter_numbers_not_loop_index(self):
        """10 章以上章号必须按真实值，不得被字典序 + 循环序号打乱（2026-11-05）。

        原实现用 ``enumerate(chapter_files, 1)``，而文件按**文件名字典序**排——
        ``第10章`` 排在 ``第1章`` 前面，于是「第10章」被编成第 1 章。
        实测（第1/第2/第10/第11 章）::

            修前 [(1,'第1章 标题10'), (2,'第2章 标题11'), (3,'第3章 标题1'), (4,'第4章 标题2')]
            修后 [(1,'第1章 标题1'),  (2,'第2章 标题2'),  (10,'第10章 标题10'), (11,'第11章 标题11')]

        任何按「第N章.txt」命名的 10 章以上稿件，投稿后章号全错。
        """
        for n in (1, 2, 10, 11):
            (self.tmp / f"第{n}章.txt").write_text(
                f"第{n}章 标题{n}\n\n正文{n}。\n", encoding="utf-8")
        data = platform_service.export_book_for_platform("qidian", str(self.tmp))
        self.assertEqual([c["num"] for c in data["chapters"]], [1, 2, 10, 11])
        self.assertEqual([c["title"] for c in data["chapters"]],
                         ["第1章 标题1", "第2章 标题2",
                          "第10章 标题10", "第11章 标题11"])



class TestExportReturnsManuscript(unittest.TestCase):
    """整书导出必须返回正文（2026-11-05）。

    format_chapter 早就产出 full_chapter，但 export_book_for_platform 只挑了
    标题/字数/合规，正文被丢弃。前端文案写着「导出合并稿」，用户实际拿不到
    任何稿子，只看到一行统计。
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="plat_manuscript_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "第1章.txt").write_text("第1章 开端\n正文一。", encoding="utf-8")
        (self.tmp / "第2章.txt").write_text("第2章 再会\n正文二。", encoding="utf-8")

    def test_chapters_carry_full_text(self):
        data = platform_service.export_book_for_platform("qidian", str(self.tmp))
        for ch in data["chapters"]:
            self.assertIn("full_chapter", ch)
            self.assertTrue(ch["full_chapter"].strip())

    def test_merged_text_contains_every_chapter(self):
        data = platform_service.export_book_for_platform("qidian", str(self.tmp))
        merged = data["merged_text"]
        self.assertIn("正文一", merged)
        self.assertIn("正文二", merged)

    def test_merged_text_equals_joined_chapters(self):
        data = platform_service.export_book_for_platform("qidian", str(self.tmp))
        expected = "\n\n".join(c["full_chapter"] for c in data["chapters"])
        self.assertEqual(data["merged_text"], expected)


class TestRoyalRoadControlChars(unittest.TestCase):
    """BBCode 输出必须过滤 XML/HTML 非法控制字符（2026-11-05）。

    BBCode 最终被 Royal Road 渲染成 HTML，C0 控制字符在 HTML 里同样非法。
    docx/epub/shunn 走 _escape_xml 已过滤，BBCode 路径漏了——同一个字符
    在不同导出格式里表现不一致。
    """

    def test_control_chars_removed(self):
        out = platform_service.format_royalroad_chapter(
            "标题\x0b", "正文\x0b垂直\x00空字符\x1f单元分隔")
        bad = [hex(ord(c)) for c in out
               if ord(c) < 0x20 and c not in "\n\t"]
        self.assertEqual(bad, [], f"仍含非法控制字符: {bad}")

    def test_newlines_preserved(self):
        out = platform_service.format_royalroad_chapter("标题", "第一段\n第二段")
        self.assertIn("\n", out)
        self.assertIn("第一段", out)
        self.assertIn("第二段", out)


class TestDiagnoseChapter(unittest.TestCase):
    """网文签约过稿深度诊断测试。"""

    def test_diagnose_normal_chapter_passes(self):
        text = "林轩拔剑，冷笑一声：“就凭你们这群鼠辈也配？”\n" + "剑光破空，群雄战栗。" * 200
        res = platform_service.diagnose_chapter("fanqie", text, "第1章 拔剑", chapter_num=1)
        self.assertIn(res["grade"], ("A", "B"))
        self.assertGreaterEqual(res["score"], 70)
        self.assertIn("signing_prob", res)


    def test_diagnose_short_chapter_penalized(self):
        text = "林轩拔剑冷笑。"
        res = platform_service.diagnose_chapter("fanqie", text, "第1章 拔剑", chapter_num=1)
        self.assertEqual(res["grade"], "C")
        self.assertTrue(any("字数不足" in r for r in res["veto_risks"]))

    def test_diagnose_opening_info_dump_penalized(self):
        text = "在这个世界，很久很久以前，力量体系分为七大境界……\n" + "他拔剑出招。" * 300
        res = platform_service.diagnose_chapter("qidian", text, "第1章", chapter_num=1)
        self.assertTrue(any("头号劝退点" in r for r in res["veto_risks"]))

    def test_diagnose_qidian_virgin_mary_penalized(self):
        text = "林轩叹了口气：“得饶人处且饶人，我原谅了他，饶他不死。”\n" + "他收剑入鞘，转身离去。" * 150
        res = platform_service.diagnose_chapter("qidian", text, "第1章 饶恕", chapter_num=1)
        self.assertTrue(any("主角出现无原则圣母行为" in r for r in res["veto_risks"]))

    def test_diagnose_jinjiang_greasy_and_emotion(self):
        text = "冷夜寒一把抓住她的手腕：“小妖精，女人你成功引起了我的注意。”\n" + "他霸道地将她推在墙上。" * 200
        res = platform_service.diagnose_chapter("jinjiang", text, "第1章 偶遇", chapter_num=1)
        self.assertTrue(any("油腻古早霸总" in r for r in res["veto_risks"]))

    def test_diagnose_qimao_insult_without_counter(self):
        text = "王琴破口大骂：“你这个上门女婿，窝囊废，穷光蛋，滚出我家！”\n" + "陈阳默默低头扫地，受尽欺凌。" * 100
        res = platform_service.diagnose_chapter("qimao", text, "第1章 受辱", chapter_num=1)
        self.assertTrue(any("七猫爽点脱节预警" in r for r in res["veto_risks"]))

    def test_list_platforms_includes_creative_params(self):
        platforms = platform_service.list_platforms()
        self.assertEqual(len(platforms), 8)
        platform_ids = {p["id"] for p in platforms}
        self.assertIn("royalroad", platform_ids)
        self.assertIn("amazon_kdp", platform_ids)
        self.assertIn("webnovel", platform_ids)
        for p in platforms:
            self.assertIn("climax_interval", p)
            self.assertIn("rhythm_type", p)

    def test_diagnose_royalroad_infodump_and_cliffhanger(self):
        bad_text = (
            "In this world, thousands of years ago, the history of the ancient empire was recorded. "
            + "He walked forward quietly into the forest. " * 80
        )
        res = platform_service.diagnose_chapter("royalroad", bad_text, "Chapter 1: The Beginning", chapter_num=1)
        self.assertTrue(any("Royal Road 读者大忌" in r for r in res["veto_risks"]))

        good_text = (
            '"Look out!" Lindon yelled as the iron blade whistled past his ear. He ducked! '
            + '"Hold the line!" the captain roared. ' * 30
            + "He swung the wooden staff with all his might. " * 30
            + "Suddenly, the heavy iron door creaked open, revealing a shadowy figure with glowing eyes..."
        )
        good_res = platform_service.diagnose_chapter("royalroad", good_text, "Chapter 1: Strike", chapter_num=1)
        self.assertGreaterEqual(good_res["score"], 80)

    def test_diagnose_amazon_kdp_wall_of_text_and_passive(self):
        wall_of_text = "He walked into the large room and looked around. " * 40  # >800 chars in one paragraph
        res = platform_service.diagnose_chapter("amazon_kdp", wall_of_text, "Chapter 1", chapter_num=1)
        self.assertTrue(any("Kindle 移动端阅读排版大忌" in r for r in res["veto_risks"]))

    def test_diagnose_webnovel_jargon_and_goldfinger(self):
        # 东方专有名词堆砌无解释
        jargon_text = (
            "His dantian was shattered, his qi sea drained of all essence. "
            "He bowed to shifu and called out to his martial nephew and daoist friend: "
            "'I shall seek the immortal venerable!' " * 30
        )
        res_jargon = platform_service.diagnose_chapter("webnovel", jargon_text, "Chapter 1: The Fall", chapter_num=1)
        self.assertTrue(any("Webnovel 出海读者门槛预警" in r for r in res_jargon["veto_risks"]))

        # 具备系统金手指与健康对白比例的快节奏开篇通过
        good_text = (
            "[Ding! The Supreme Alchemist System has awakened.] "
            '"Host, welcome to the mortal realm," the clear system chime echoed in his mind. '
            'Fang Yuan smiled coldly: "Let the slaughter begin." '
            "He drew his longsword and slashed forward with ruthless efficiency. " * 30
        )
        res_good = platform_service.diagnose_chapter("webnovel", good_text, "Chapter 1: Awakening", chapter_num=1)
        self.assertGreaterEqual(res_good["score"], 80)

    def test_litrpg_parse_stat_box(self):
        bracket_text = (
            "He tapped the blue floating screen before him.\n\n"
            "[Status Window]\n"
            "Name: Lindon\n"
            "Level: 14\n"
            "Class: Void Sage\n"
            "Health: 1,820 / 1,820\n"
            "Mana: 950 / 950\n\n"
            "He smiled with satisfaction."
        )
        boxes = platform_service.parse_stat_box(bracket_text)
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0]["title"], "Status Window")
        self.assertEqual(boxes[0]["fields"].get("Name"), "Lindon")
        self.assertEqual(boxes[0]["fields"].get("Level"), "14")
        self.assertEqual(boxes[0]["fields"].get("Class"), "Void Sage")

        ascii_text = (
            "+------------------------------------+\n"
            "| Status: Carl                       |\n"
            "| Level: 42                          |\n"
            "| Strength: 85                       |\n"
            "+------------------------------------+\n"
        )
        ascii_boxes = platform_service.parse_stat_box(ascii_text)
        self.assertEqual(len(ascii_boxes), 1)
        self.assertEqual(ascii_boxes[0]["fields"].get("Level"), "42")

    def test_format_royalroad_chapter(self):
        content = (
            "[Status Window]\n"
            "Level: 10\n"
            "HP: 100/100\n\n"
            "He charged into the dungeon."
        )
        formatted = platform_service.format_royalroad_chapter(
            "Chapter 1: First Blood",
            content,
            author_note_head="Welcome to my new LitRPG story!",
            author_note_foot="Thanks for reading, please favorite and rate!",
            wrap_stat_boxes=True,
        )
        self.assertIn("[b]Author's Note:[/b]\nWelcome to my new LitRPG story!", formatted)
        self.assertIn('[spoiler="Status Window"]', formatted)
        self.assertIn("[/spoiler]", formatted)
        self.assertIn("Thanks for reading", formatted)

    def test_diagnose_router_dispatch(self):
        from gui import router
        resp, _ = router.dispatch(
            "POST",
            "/api/platform/diagnose",
            {"platform_id": "fanqie", "chapter_text": "林轩拔剑，冷笑一声。" * 150, "chapter_num": 1},
            {}
        )
        self.assertEqual(resp["code"], 0)
        self.assertIn("grade", resp["data"])
        self.assertIn("score", resp["data"])

        # 测试 LitRPG 解析路由
        resp_stat, _ = router.dispatch(
            "POST",
            "/api/platform/litrpg/stat-box",
            {"text": "[Status Window]\nLevel: 12\nClass: Rogue\n\nHe hid."},
            {}
        )
        self.assertEqual(resp_stat["code"], 0)
        self.assertEqual(len(resp_stat["data"]["stat_boxes"]), 1)

        # 测试 Royal Road 格式化路由
        resp_rr, _ = router.dispatch(
            "POST",
            "/api/platform/royalroad/format",
            {"title": "Ch 1", "text": "He fought bravely.", "author_note_head": "Enjoy!"},
            {}
        )
        self.assertEqual(resp_rr["code"], 0)
        self.assertIn("Enjoy!", resp_rr["data"]["formatted"])




class TestFormatHandlerFieldContract(unittest.TestCase):
    """``/api/platform/format`` 必须与同组 /check、/diagnose 字段一致（2026-11-25）。

    实测事故：/check 与 /diagnose 用 ``chapter_text``，只有 /format 用
    ``content``。调用方按文档习惯传 chapter_text 时，正文被静默丢弃，
    返回 200 与只有标题的空壳稿——一个字都不报错，最坏会直接贴给编辑。
    """

    def setUp(self):
        from gui import router
        self.router = router

    def test_accepts_chapter_text_like_siblings(self):
        handler = self.router._h_format_chapter
        out = handler({}, {"platform_id": "fanqie", "chapter_num": 1,
                           "chapter_title": "暮冬未尽时",
                           "chapter_text": "正文内容。" * 50})
        data = out["data"]
        self.assertGreater(data["content_char_count"], 0)
        self.assertIn("正文内容", data["full_chapter"])
        self.assertEqual(data["formatted_title"], "第1章 暮冬未尽时")

    def test_still_accepts_legacy_content_field(self):
        handler = self.router._h_format_chapter
        out = handler({}, {"platform_id": "fanqie", "chapter_num": 2,
                           "title": "夜袭", "content": "旧字段正文。" * 20})
        self.assertIn("旧字段正文", out["data"]["full_chapter"])

    def test_empty_body_rejected_not_silently_empty(self):
        from gui.services import ServiceError
        handler = self.router._h_format_chapter
        with self.assertRaises(ServiceError) as ctx:
            handler({}, {"platform_id": "fanqie", "chapter_num": 1,
                         "chapter_title": "只有标题"})
        self.assertEqual(ctx.exception.code, 400)
        self.assertIn("chapter_text", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
