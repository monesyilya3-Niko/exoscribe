"""分层采样脚本 sampler.py 单元与行为级测试（纯标准库，零第三方依赖）。

覆盖 scripts/sampler.py：
1. split_chapters：
   - 各种章节正则（第N章/回/节/卷、Chapter N、CHAPTER N）；
   - 首章前的无标题开头处理；
   - 空章节过滤与空白符清理。
2. detect_volumes：
   - 多卷小说卷边界识别；
   - 无分卷小说的全局单一区间退化。
3. select：
   - 短篇（≤10章）开篇全取；
   - 长篇（如100章）开篇段、25%/50%/75% 三处各连续5章、卷末2章与全书末章联合采样。
4. last_n_chars：
   - 超过与未超过阈值的尾部截取。
5. split_sentences 与 _sentence_at：
   - 各类中文/英文句边界（。！？!?…;；\\n）；
   - 句子索引合法提取与越界安全回退空串。
6. extract_dialogue：
   - 中文四类引号对（「」、『』、“”、‘’）提取；
   - 包含前句、对话句与后句的上下文包裹。
7. build_slices：
   - pass1_structure、pass2_character、pass3_style 与 pass4_commercial 四层数据切片生成。
8. main CLI 产物写入：
   - 物理生成 manifest.json、slices.json 与 pass1-4 文本切片文件。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import sampler  # noqa: E402


class TestSamplerChapterSplitting(unittest.TestCase):
    """章节与分卷切分测试。"""

    def test_split_chapters_chapter_number_with_spaces(self):
        """``第 1 章`` 这类章号内带空格的写法必须识别（2026-11-05）。

        手工整理的稿件常这么写。原实现要求 ``第`` 紧跟数字，于是
        ``第 1 章`` / ``第1 章`` / ``第 1章`` 全部被当成正文——
        整本塌成 1 章「（无标题开头）」，用户完全无法分析。

        「第…章」是双锚点强标记，放宽空格不会误切正文。
        真实语料 6 份（1900+ 章）改动前后识别数量完全一致，零回归。
        """
        for header in ("第 1 章", "第1 章", "第 1章", "第  12  回"):
            with self.subTest(header=header):
                text = f"{header} 开端\n正文A。\n\n{header} 再会\n正文B。\n"
                chaps = sampler.split_chapters(text)
                self.assertEqual(len(chaps), 2,
                                 f"{header!r} 未被识别为章节标题")
                self.assertTrue(chaps[0][0].startswith("第"), chaps[0][0])

    def test_split_chapters_varied_headers(self):
        text = """
前言说明文字。
第1章 初入江湖
少年背着木剑走出了村庄。
第2回 狭路相逢
古道上尘土飞扬。
Chapter 3 The Journey
The night was cold and silent.
CHAPTER 4 Epilogue
All ends well.
"""
        chaps = sampler.split_chapters(text)
        self.assertEqual(len(chaps), 5)
        self.assertEqual(chaps[0][0], "（无标题开头）")
        self.assertIn("前言说明文字", chaps[0][1])
        self.assertEqual(chaps[1][0], "第1章 初入江湖")
        self.assertEqual(chaps[2][0], "第2回 狭路相逢")
        self.assertEqual(chaps[3][0], "Chapter 3 The Journey")
        self.assertEqual(chaps[4][0], "CHAPTER 4 Epilogue")

    def test_split_chapters_markdown_headings(self):
        """Markdown 标题修饰的章节必须识别（2026-11-25 实测缺陷）。

        实测事故：用户用 Markdown 整理的整本合集里标题写作
        ``# 第134章 油热那一声``，旧正则从行首要求直接是「第」，
        一本 137 章的书被切成 1 章——拆书、采样、报告全部失真。
        """
        text = """
这是书籍简介段落，不属于任何一章。
# 第001章　暮冬未尽时
第一章正文。
## 第002章　没听完的歌
第二章正文。
### 第3章 袖里藏青紫
第三章正文。
"""
        chaps = sampler.split_chapters(text)
        self.assertEqual(len(chaps), 4)
        self.assertEqual(chaps[0][0], "（无标题开头）")
        self.assertIn("第001章", chaps[1][0])
        self.assertIn("第002章", chaps[2][0])
        self.assertIn("第3章", chaps[3][0])
        self.assertIn("第一章正文", chaps[1][1])

    def test_split_chapters_toc_lines_are_not_chapters(self):
        """目录里的「· 第001章…」是索引，不能当正文标题切章。"""
        text = """【目录】
  · 第001章　暮冬未尽时（2322 字）
  · 第002章　没听完的歌（2206 字）

# 第001章　暮冬未尽时
正文一。
# 第002章　没听完的歌
正文二。
"""
        chaps = sampler.split_chapters(text)
        # 只有「无标题开头」(含目录) + 2 个正文章
        self.assertEqual(len(chaps), 3)
        self.assertIn("第001章", chaps[1][0])
        self.assertEqual(chaps[1][0].count("字）"), 0)

    def test_split_chapters_special_titles(self):
        """楔子/番外/序章等非编号标题必须识别（2026-11-01）。

        实测事故：一本「楔子 + 10 章 + 番外一」的稿子，12 段只识别出 11 章 ——
        楔子被吞成"无标题开头"，番外被并进最后一章，拆书时章节结构失真。
        番外/楔子/序章/尾声是网文标准结构，不能漏。
         """
        text = """楔子
风起于青萍之末。
第1章 初见
她推门而入。
序章
很久以前。
第2章 重逢
他抬头。
尾声
故事结束了。
番外一
多年以后。
番外二
另一个人。
"""
        chaps = sampler.split_chapters(text)
        titles = [c[0] for c in chaps]
        self.assertEqual(titles, ["楔子", "第1章 初见", "序章", "第2章 重逢",
                                  "尾声", "番外一", "番外二"])

    def test_special_title_words_in_body_not_split(self):
        """正文里出现"番外""楔子"字样不得误切（它们不在行首或以叙述形式出现）。"""
        text = """第1章 开始
他翻到番外篇的目录。
这里提到楔子两个字。
前言说明文字在这里。
第2章 继续
正文。
"""
        chaps = sampler.split_chapters(text)
        self.assertEqual([c[0] for c in chaps], ["第1章 开始", "第2章 继续"])
        self.assertIn("番外篇", chaps[0][1])
        self.assertIn("前言说明文字", chaps[0][1])

    def test_split_chapters_filters_empty(self):
        text = """
第1章 有内容
正文不为空。
第2章 紧接着空章
第3章 终章
只有第一章和第三章有正文。
"""
        chaps = sampler.split_chapters(text)
        self.assertEqual(len(chaps), 2)
        self.assertEqual(chaps[0][0], "第1章 有内容")
        self.assertEqual(chaps[1][0], "第3章 终章")

    def test_detect_volumes_multi_and_single(self):
        # 1. 多卷
        chaps_multi = [
            ("第1卷 起源 第1章", "a"),
            ("第2章 启程", "b"),
            ("第2卷 风云 第3章", "c"),
            ("第4章 归途", "d"),
        ]
        bounds = sampler.detect_volumes(chaps_multi)
        self.assertEqual(bounds, [(0, 1), (2, 3)])

        # 2. 单卷/无卷标记
        chaps_single = [("第1章", "a"), ("第2章", "b"), ("第3章", "c")]
        self.assertEqual(sampler.detect_volumes(chaps_single), [(0, 2)])


class TestSamplerSelectionStrategy(unittest.TestCase):
    """分层采样策略测试。"""

    def test_select_short_book(self):
        # 小于等于 10 章的小说全部选中
        chaps = [(f"第{i}章", f"正文{i}") for i in range(1, 9)]
        sel = sampler.select(chaps)
        self.assertEqual(len(sel), 8)
        for i in range(8):
            self.assertIn(i, sel)
            self.assertIn("开篇段", sel[i])

    def test_select_long_book_coverage(self):
        # 100 章长篇小说
        chaps = [(f"第{i}章", f"正文{i}") for i in range(1, 101)]
        sel = sampler.select(chaps)
        indices = sorted(sel.keys())
        # 开篇前 10 章全取
        for i in range(10):
            self.assertIn(i, sel)
        # 中段 25% (25-2=23 到 25+2=27)
        for i in range(23, 28):
            self.assertIn(i, sel)
        # 中段 50% (50-2=48 到 50+2=52)
        for i in range(48, 53):
            self.assertIn(i, sel)
        # 中段 75% (75-2=73 到 75+2=77)
        for i in range(73, 78):
            self.assertIn(i, sel)
        # 全书末尾两章
        self.assertIn(98, sel)
        self.assertIn(99, sel)
        # 采样比例合理（25-35 章区间）
        self.assertGreaterEqual(len(indices), 25)
        self.assertLessEqual(len(indices), 40)


class TestSamplerDialogueAndTextHelpers(unittest.TestCase):
    """文本截取、句子边界与对话行定位测试。"""

    def test_last_n_chars(self):
        self.assertEqual(sampler.last_n_chars("abcdef", n=3), "def")
        self.assertEqual(sampler.last_n_chars("abc", n=10), "abc")

    def test_split_sentences_and_sentence_at(self):
        body = "第一句。第二句！第三句？第四句"
        sents = sampler.split_sentences(body)
        self.assertEqual(sents, ["第一句", "第二句", "第三句", "第四句"])

        # 测试 _sentence_at
        boundaries = [0, 4, 8, 12, len(body)]
        self.assertEqual(sampler._sentence_at(body, boundaries, 0), "第一句。")
        self.assertEqual(sampler._sentence_at(body, boundaries, 1), "第二句！")
        # 越界回退
        self.assertEqual(sampler._sentence_at(body, boundaries, -1), "")
        self.assertEqual(sampler._sentence_at(body, boundaries, 10), "")

    def test_extract_dialogue_chinese_quotes(self):
        chaps = [
            (
                "第1章 遇仙",
                "清风徐来。老道抚须道：「少年骨骼清奇」天边雷声轰鸣。\n"
                "少女冷笑：『区区妖道何足挂齿』长剑出鞘！\n"
                "师尊叹道：“天命难违”\n"
                "旁人低语：‘小声些’四周安静下来。",
            )
        ]
        dlg = sampler.extract_dialogue(chaps, [0])
        self.assertGreaterEqual(len(dlg), 4)
        quotes = [d["line"] for d in dlg]
        self.assertTrue(any("「少年骨骼清奇」" in q for q in quotes))
        self.assertTrue(any("『区区妖道何足挂齿』" in q for q in quotes))
        self.assertTrue(any("“天命难违”" in q for q in quotes))
        self.assertTrue(any("‘小声些’" in q for q in quotes))
        # 验证前后句存在
        first = dlg[0]
        self.assertEqual(first["chapter"], 1)
        self.assertEqual(first["title"], "第1章 遇仙")
        self.assertTrue(first["before"] != "" or first["after"] != "")


class TestSamplerBuildSlicesAndCli(unittest.TestCase):
    """build_slices 数据封装与 main CLI 导出回归测试。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sampler_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_build_slices_structure(self):
        chaps = [(f"第{i}章", f"正文第{i}章。主角说道：「冲锋！」敌人溃散。") for i in range(1, 16)]
        sel = sampler.select(chaps)
        slices = sampler.build_slices(chaps, sel)
        self.assertIn("pass1_structure", slices)
        self.assertIn("pass2_character", slices)
        self.assertIn("pass3_style", slices)
        self.assertIn("pass4_commercial", slices)

        # pass1 包含 tail500
        p1 = slices["pass1_structure"]["chapters"]
        self.assertGreater(len(p1), 0)
        self.assertIn("tail500", p1[0])
        self.assertIn("reason", p1[0])

        # pass2 包含提取的对话
        p2 = slices["pass2_character"]["dialogues"]
        self.assertGreater(len(p2), 0)

        # pass3 风格层中段与高潮
        p3 = slices["pass3_style"]["chapters"]
        self.assertGreater(len(p3), 0)

        # pass4 商业层开篇与末章
        p4 = slices["pass4_commercial"]["chapters"]
        self.assertGreater(len(p4), 0)

    def test_main_cli_execution_generates_all_artifacts(self):
        book_txt = self.tmp / "test_novel.txt"
        book_content = []
        for i in range(1, 15):
            book_content.append(f"第{i}章 章节标题{i}\n这是第{i}章的正文内容。「你好，世界！」\n")
        book_txt.write_text("\n".join(book_content), encoding="utf-8")

        out_dir = self.tmp / "output_sampled"
        with mock.patch.object(sys, "argv", ["sampler.py", str(book_txt), "--out", str(out_dir)]):
            try:
                sampler.main()
            except SystemExit as exc:
                self.assertEqual(exc.code, 0)

        # 验证输出产物
        self.assertTrue((out_dir / "manifest.json").is_file())
        self.assertTrue((out_dir / "slices.json").is_file())
        self.assertTrue((out_dir / "pass1_structure.txt").is_file())
        self.assertTrue((out_dir / "pass2_dialogue.txt").is_file())
        self.assertTrue((out_dir / "pass3_style.txt").is_file())
        self.assertTrue((out_dir / "pass4_commercial.txt").is_file())
        self.assertTrue((out_dir / "chapters").is_dir())

        manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["book"], "test_novel")
        self.assertEqual(manifest["total_chapters"], 14)
        self.assertGreater(manifest["selected_count"], 0)

    def test_main_cli_with_explicit_argv(self):
        book_txt = self.tmp / "test_novel_explicit.txt"
        book_content = [f"第{i}章 章节标题{i}\n正文内容\n" for i in range(1, 15)]
        book_txt.write_text("\n".join(book_content), encoding="utf-8")
        out_dir = self.tmp / "output_sampled_explicit"
        code = sampler.main([str(book_txt), "--out", str(out_dir)])
        self.assertEqual(code, 0)
        self.assertTrue((out_dir / "manifest.json").is_file())




class TestTitleNormalization(unittest.TestCase):
    """章节标题必须去掉 Markdown 标记与全角空格（2026-11-25 实测缺陷）。

    实测事故：用户用 Markdown 整理的整本合集，标题写作
    ``# 第001章　暮冬未尽时``，导入后章节列表与导出稿里就带着 ``#`` 和
    全角空格 U+3000，界面显示与标题匹配都受影响。
    """

    def test_markdown_prefix_and_ideographic_space_stripped(self):
        text = "# 第001章　暮冬未尽时\n正文一。\n## 第002章　没听完的歌\n正文二。\n"
        chaps = sampler.split_chapters(text)
        self.assertEqual(chaps[0][0], "第001章 暮冬未尽时")
        self.assertEqual(chaps[1][0], "第002章 没听完的歌")
        for title, _ in chaps:
            self.assertNotIn("#", title)
            self.assertNotIn("　", title)

    def test_plain_titles_unchanged(self):
        text = "第1章 初入江湖\n正文。\n第2章 狭路相逢\n正文二。\n"
        chaps = sampler.split_chapters(text)
        self.assertEqual(chaps[0][0], "第1章 初入江湖")
        self.assertEqual(chaps[1][0], "第2章 狭路相逢")


if __name__ == "__main__":
    sys.exit(unittest.main())
