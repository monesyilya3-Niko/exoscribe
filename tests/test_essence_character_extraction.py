"""精华库人物提取：真实正文上必须提取到真人名（2026-11-29）。

缺陷实测
--------
旧实现用「动作词前 2~3 字」当人名，在 `samples/示例-仙侠.txt` 上返回：
    ['瞧瞧', '亮剑', '眯起眼', '捋须不', '长身而', '亲收弟']
**全是动词短语**，而真正的主角「沈青砚」在正文里出现 40 次、一次都没提出来。
用户在「核心人物关系反差卡」里看到的就是这种垃圾（甚至空壳）。

旧实现还依赖「X道：\"…\"」说话标签，而现代网文大量直接写「“……”」不加归属。

现在改为**姓氏 + 频率 + 上下文**识别：
  1. 常见姓氏 + 1~2 字候选
  2. 频次门槛（歧义姓氏更高门槛）
  3. 尾字不得是量词/助词/物名后缀（金丹、法宝这类）
  4. 至少一次「像主语」的用法：名字后紧跟动作字或称谓
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui.essence_service import extract_characters_from_text  # noqa: E402

SAMPLE = ROOT / "samples" / "示例-仙侠.txt"

#: 旧实现产出的垃圾（回归重点：不能再出现）
LEGACY_GARBAGE = ("瞧瞧", "亮剑", "眯起眼", "捋须不", "长身而", "亲收弟")


class TestCharacterExtractionOnRealText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SAMPLE.is_file():
            raise unittest.SkipTest(f"缺少示例语料: {SAMPLE}")
        cls.text = SAMPLE.read_text(encoding="utf-8")
        cls.names = [p["name"] for p in extract_characters_from_text(cls.text, top_n=6)]

    def test_leading_characters_are_extracted(self):
        self.assertIn("沈青砚", self.names,
                      f"主角「沈青砚」未被提取（正文出现 40 次）：{self.names}")
        self.assertIn("周远山", self.names,
                      f"主要反派「周远山」未被提取（正文出现 18 次）：{self.names}")

    def test_protagonist_ranks_first(self):
        self.assertEqual(self.names[0], "沈青砚",
                         f"出现 40 次的主角应排第一，实际顺序：{self.names}")

    def test_legacy_garbage_is_gone(self):
        for junk in LEGACY_GARBAGE:
            self.assertNotIn(junk, self.names,
                             f"旧实现的动词短语「{junk}」又被当成人名了：{self.names}")

    def test_object_nouns_are_not_characters(self):
        """丹药/法宝这类物名不该出现在人物卡里。"""
        for obj in ("金丹", "灵剑", "法器"):
            self.assertNotIn(obj, self.names, f"物名「{obj}」被当成人名：{self.names}")

    def test_frequency_matches_actual_occurrences(self):
        counts = {p["name"]: p["frequency"] for p in
                  extract_characters_from_text(self.text, top_n=6)}
        self.assertGreaterEqual(counts.get("沈青砚", 0), 10,
                                "频次明显偏低，说明统计口径有问题")

    def test_empty_and_short_text_survive(self):
        """空文本/短文本不得抛异常（它们会走同一条链路）。"""
        self.assertEqual(extract_characters_from_text(""), [])
        self.assertEqual(extract_characters_from_text("短。"), [])


if __name__ == "__main__":
    unittest.main()
