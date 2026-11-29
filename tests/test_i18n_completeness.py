"""i18n 完整性守卫：代码里 t('key') 用到的词条，翻译表里必须有。

为什么值得守
------------
缺词条不会报错——英文界面下会退回代码里的中文默认值，用户看到中英混杂。
这类问题只在切到英文时才暴露，自动化测试里没人会手动切一遍。

实测发现一处真缺失：`qc_vis_empty`（质量检验雷达图的空状态提示）从来没登记，
而同一个 qc_vis_* 家族其他键都在——典型的"新加文案忘了同步词条"。

实现要点
--------
- 扫描 .tsx/.ts 里的 `t('some_key'` 字面量
- **必须跳过注释**：`InlineGuide.tsx` 的文档注释里写着 `t('key')` 作示例，
  不跳过就会把它当成真实调用，报一条永假的缺失
- 已知词条从 translations.ts 的顶层键里取（`^\\s{2}name: {`）
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SRC = ROOT / "gui" / "web" / "src"
TRANSLATIONS = SRC / "i18n" / "translations.ts"

_CALL_RE = re.compile(r"""\bt\(\s*['"]([A-Za-z0-9_.]+)['"]""")
_TOP_KEY_RE = re.compile(r"^\s{2}([a-zA-Z0-9_]+):\s*\{", re.M)


def _strip_comments(text: str) -> str:
    """去掉 // 行注释与 /* */ 块注释（保留字符串内容不受影响的程度即可）。

    只处理单行 // 与块注释：本项目里 `t('key')` 出现在注释中的情况都是文档示例。
    行内 `//` 可能出现在字符串里（如 URL），这里要求 // 前不是 ':'，
    避免把 `https://…` 误删。
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = []
    for line in text.splitlines():
        m = re.search(r"(?<!:)//", line)
        if m:
            line = line[:m.start()]
        out.append(line)
    return "\n".join(out)


def used_keys() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for pattern in ("*.tsx", "*.ts"):
        for fp in SRC.rglob(pattern):
            if ".test." in fp.name:
                continue
            text = _strip_comments(fp.read_text(encoding="utf-8"))
            keys = set(_CALL_RE.findall(text))
            if keys:
                found[str(fp.relative_to(SRC))] = keys
    return found


def known_keys() -> set[str]:
    return set(_TOP_KEY_RE.findall(TRANSLATIONS.read_text(encoding="utf-8")))


class TestI18nCompleteness(unittest.TestCase):
    def test_all_used_keys_are_translated(self):
        used = used_keys()
        known = known_keys()
        self.assertGreater(len(known), 1000, "翻译表解析异常，键数太少")

        missing: dict[str, list[str]] = {}
        for fname, keys in used.items():
            gap = sorted(keys - known)
            if gap:
                missing[fname] = gap

        self.assertEqual(
            missing, {},
            "以下词条在代码里被使用、翻译表里没有登记——英文界面会退回中文默认值："
            f"{missing}")

    def test_detector_is_not_vacuous(self):
        """双自检：确实扫到了大量词条，且注释里的示例不算调用。"""
        used = used_keys()
        total = set().union(*used.values()) if used else set()
        self.assertGreater(len(total), 1000, f"只扫到 {len(total)} 个词条，检测器失效了")
        # InlineGuide 的文档注释里写着 t('key')，跳过注释后不该出现裸 'key'
        self.assertNotIn("key", total,
                         "注释里的示例被当成真实调用了——_strip_comments 失效")


if __name__ == "__main__":
    unittest.main()
