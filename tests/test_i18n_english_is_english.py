"""守卫：en-US 词条不得是中文（同一类 i18n 缺口的第三种形态）。

三种形态互补
------------
1. 代码 t('key') 用了但翻译表没登记 → 退回中文默认（test_i18n_completeness）
2. 界面直接写死中文，没走 t()                → 英文界面显示中文（test_i18n_no_hardcoded_zh）
3. **登记了，但 en-US 里还是中文**            → 本文件

2026-11-29 实测：1520 条词条里只有 2 条的 en-US 含中文，且**都是有意为之**，
已进白名单并写明理由——不再新增未翻译条目。

白名单里的两条为什么不算缺陷
----------------------------
- ``toggle_language``：语言切换按钮要**用目标语言写目标语言**（"切换到中文"），
  这是 UI 惯例，翻译成英文反而看不懂。
- ``admin_login_notice``：里面含真实文件名 ``admin-初始密码.txt``，那是磁盘上
  的文件名，翻译了用户就找不到文件。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TRANSLATIONS = ROOT / "gui" / "web" / "src" / "i18n" / "translations.ts"
CJK = re.compile(r"[\u4e00-\u9fa5]")

_ENTRY = re.compile(
    r"^\s{2}([a-zA-Z0-9_]+):\s*\{\s*\n"
    r"\s*'zh-CN':\s*(['\"])(.*?)\2,\s*\n"
    r"\s*'en-US':\s*(['\"])(.*?)\4,\s*\n",
    re.M | re.S,
)

#: 允许 en-US 含中文的词条 → 理由
ALLOWED_EN_CJK: dict[str, str] = {
    "toggle_language": "语言切换按钮要用目标语言写目标语言（切到中文 = 显示「切换到中文」）",
    "admin_login_notice": "含真实文件名 admin-初始密码.txt，翻译了用户找不到文件",
}


def parse_entries() -> list[tuple[str, str, str]]:
    """返回 [(key, zh, en)]。"""
    text = TRANSLATIONS.read_text(encoding="utf-8")
    return [(m.group(1), m.group(3), m.group(5)) for m in _ENTRY.finditer(text)]


class TestEnglishTranslationsAreEnglish(unittest.TestCase):
    def test_no_chinese_left_in_english_entries(self):
        entries = parse_entries()
        self.assertGreater(len(entries), 1000,
                           f"只解析到 {len(entries)} 条词条，解析规则失效了")

        offenders = {
            key: en for key, _zh, en in entries
            if CJK.search(en) and key not in ALLOWED_EN_CJK
        }
        self.assertEqual(
            offenders, {},
            "以下词条的 en-US 仍含中文，英文用户会看到中文；"
            f"请补英文翻译（有意保留的请加进 ALLOWED_EN_CJK 并写明理由）："
            f"{ {k: v[:60] for k, v in offenders.items()} }")

    def test_allowlist_is_not_stale(self):
        """白名单里的条目若已被翻译掉，就该从白名单删掉（避免它掩盖新问题）。"""
        entries = {k: (zh, en) for k, zh, en in parse_entries()}
        stale = [k for k in ALLOWED_EN_CJK if k not in entries]
        self.assertEqual(stale, [], f"白名单里的词条已不存在：{stale}")

        translated = [k for k in ALLOWED_EN_CJK
                      if k in entries and not CJK.search(entries[k][1])]
        self.assertEqual(
            translated, [],
            f"这些词条已经翻译好了，请从 ALLOWED_EN_CJK 移除：{translated}")

    def test_detector_finds_cjk(self):
        """检测器自检：确实能识别中文，且白名单确实被用上。"""
        self.assertTrue(CJK.search("中文"))
        self.assertIsNone(CJK.search("plain english"))
        entries = {k: en for k, _zh, en in parse_entries()}
        for key in ALLOWED_EN_CJK:
            self.assertIn(key, entries, f"白名单条目 {key} 不在词条表里")
            self.assertTrue(CJK.search(entries[key]),
                            f"白名单条目 {key} 的英文已不含中文，白名单该清理了")


if __name__ == "__main__":
    unittest.main()
