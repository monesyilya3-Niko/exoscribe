"""整书合并：craft_analysis 结构性字典不得被折成列表（2026-11-27）。

真机实测发现：pass5 每批产出 25–58KB 的十维笔法分析，但最终 craft-card 里
``craft_analysis`` 是 ``{}``——用户付了 token，拿到的笔法卡只剩摘要。

根因：``_merge`` 里把「值全是 dict」的键一律当成「以名称为键的容器」折算成
``[{name: 键, ...}]``。``craft_analysis`` 的键是**维度名**（foreshadowing /
pov_control / …）而不是条目名，被折成列表后 ``assemble_craft_card`` 看到
list 就整块丢弃（它的分支是 ``dict(raw_ca) if isinstance(raw_ca, dict) else {}``）。

修法：把 ``craft_analysis`` 登记为结构性字典键，按维度合并、技法列表拼接去重。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestCraftAnalysisStructuralMerge(unittest.TestCase):
    def test_craft_analysis_registered_as_struct_key(self):
        """登记表是契约本身：掉了这行，修复即失效。"""
        from gui import services

        self.assertIn("craft_analysis", services._MERGE_STRUCT_KEYS)

    def test_merge_keeps_dimensions_and_concats_techniques(self):
        from gui import services

        bucket: dict = {}
        batch1 = {
            "foreshadowing": {"techniques": [
                {"name": "废铁伏笔", "skeleton": "A"},
                {"name": "气味伏笔", "skeleton": "B"},
            ]},
            "pov_control": {"techniques": [{"name": "限知视角", "skeleton": "C"}]},
        }
        batch2 = {
            # 同一维度跨批出现：技法要拼接
            "foreshadowing": {"techniques": [
                {"name": "废铁伏笔", "skeleton": "A"},   # 完全重复 → 去重
                {"name": "回声伏笔", "skeleton": "D"},   # 新技法 → 追加
            ]},
            "scene_transition": {"techniques": [{"name": "硬切", "skeleton": "E"}]},
        }
        services._merge_struct_dict(bucket, batch1)
        services._merge_struct_dict(bucket, batch2)

        self.assertEqual(sorted(bucket), ["foreshadowing", "pov_control", "scene_transition"])
        names = [t["name"] for t in bucket["foreshadowing"]["techniques"]]
        self.assertEqual(names, ["废铁伏笔", "气味伏笔", "回声伏笔"],
                         "同维度跨批必须拼接，且完全重复的技法只留一份")
        self.assertEqual(len(bucket["pov_control"]["techniques"]), 1)
        self.assertEqual(len(bucket["scene_transition"]["techniques"]), 1)

    def test_merge_keeps_extra_dim_fields(self):
        """维度上除 techniques 之外的字段也要保留（如 dimension_note）。"""
        from gui import services

        bucket: dict = {}
        services._merge_struct_dict(bucket, {
            "rhythm_control": {"techniques": [], "dimension_note": "节拍偏慢"},
        })
        self.assertEqual(bucket["rhythm_control"]["dimension_note"], "节拍偏慢")

    def test_non_dict_value_falls_back_safely(self):
        from gui import services

        bucket: dict = {}
        services._merge_struct_dict(bucket, {"weird": "字符串而非对象"})
        self.assertEqual(bucket["weird"], "字符串而非对象")

    def test_empty_incoming_is_noop(self):
        from gui import services

        bucket = {"foreshadowing": {"techniques": [{"name": "已有"}]}}
        services._merge_struct_dict(bucket, {})
        self.assertEqual(len(bucket["foreshadowing"]["techniques"]), 1)


if __name__ == "__main__":
    unittest.main()
