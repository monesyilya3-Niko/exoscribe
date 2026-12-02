"""导出字数口径必须跨格式一致（2026-12-01 实测缺陷）。

缺陷
----
同一本书导出五种格式，返回的 ``words`` 各不相同：

    txt  187,027
    md   187,015
    docx 187,015
    epub 187,015
    shunn 165,013   ← 少 12%

根因是两套统计混用：
- ``count_words``：去空白后的全部字符数（含标点）＝中文网文/番茄起点惯例
- ``count_words_i18n(auto)``：CJK 字符数 + 西文单词数（**不含标点**）

用户在导出面板看到"字数"随格式跳变，会以为导出丢了内容。

修法：新增 ``export_word_count`` 作为**唯一口径**——中文按网文惯例、
西文按单词数，五种导出格式全部改用它。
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
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

import _isolation  # noqa: E402

from novel_core import db, writing_extra, writing_service  # noqa: E402

FORMATS = ("txt", "md", "docx", "epub", "shunn")

CN_CHAPTER = "雨停了三日，旧街石板缝里还汪着水。他推门进去，屋里很冷。\n"
EN_CHAPTER = "The rain had stopped for three days. He pushed the door open and went in.\n"


class TestExportWordCount(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="export_words_"))
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        db.init_schema()
        db.apply_migrations()

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)
        __import__("shutil").rmtree(self._tmp, ignore_errors=True)

    # -- 口径函数 -----------------------------------------------------------

    def test_chinese_counts_characters_including_punctuation(self):
        one = "雨停了三日，旧街石板缝里还汪着水。"
        self.assertEqual(writing_extra.export_word_count(one),
                         writing_extra.count_words(one))
        # 标点必须计入（网文平台口径）
        self.assertGreater(writing_extra.export_word_count(one),
                           writing_extra.count_words_i18n(one)["total"])

    def test_english_counts_words_not_letters(self):
        text = "one two three four five"
        self.assertEqual(writing_extra.export_word_count(text), 5)
        self.assertNotEqual(writing_extra.export_word_count(text),
                            writing_extra.count_words(text))

    def test_empty_is_zero(self):
        self.assertEqual(writing_extra.export_word_count(""), 0)

    # -- 跨格式一致性 -------------------------------------------------------

    def _make_project(self, name: str, chapter: str, n: int = 3) -> str:
        writing_service.create_project(name)
        for no in range(1, n + 1):
            writing_service.import_chapter(project=name, chapter_no=no,
                                           content=chapter * 20)
        return name

    def test_all_formats_report_same_chapters_and_words(self):
        project = self._make_project("跨格式中文", CN_CHAPTER)
        results = {fmt: writing_extra.export_project(project, fmt) for fmt in FORMATS}
        pairs = {(r["chapters"], r["words"]) for r in results.values()}
        self.assertEqual(
            len(pairs), 1,
            "同一本书不同导出格式报告的字数不一致：" +
            str({fmt: (r["chapters"], r["words"]) for fmt, r in results.items()}))
        self.assertGreater(results["txt"]["words"], 0)

    def test_english_project_reports_word_units(self):
        """西文项目应报单词数，而不是字母数（否则数字荒谬地大）。"""
        project = self._make_project("english_project", EN_CHAPTER)
        res = writing_extra.export_project(project, "txt")
        en_words = writing_extra.count_words_i18n(EN_CHAPTER * 20)["en_words"] * 3
        self.assertEqual(res["words"], en_words,
                         f"西文项目字数应为单词数 {en_words}，实际 {res['words']}")


if __name__ == "__main__":
    unittest.main()
