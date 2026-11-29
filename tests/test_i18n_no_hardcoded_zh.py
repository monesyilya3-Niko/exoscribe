"""守卫：界面里不得直接写死中文（必须走 t()）。

为什么值得守
------------
本项目是中英双语 UI（translations.ts 有 1600+ 词条）。一旦某处直接把中文写进
JSX 文本或 placeholder/title/label 属性，英文用户就会看到中文——不报错、
不影响功能，只在切英文时暴露，人工评审很难每次都盯住。

实测清理前有 18 处（写作台 10 + 精华库 8）：例如
  「手动入库（无模型时贴回正文）」「全部精华资产」「例如：男主身世玉佩…」
清理后归零，这条用例防止回潮。

检测要点（踩过的坑）
--------------------
- 必须跳过注释：文档注释里会写 t('key') 作示例
- 必须跳过 t(...) 调用内部：那正是"已国际化"的正确写法
- 只查高置信度位置：JSX 文本节点 + title/label/placeholder/helperText/
  aria-label/alt 属性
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
CJK = re.compile(r"[\u4e00-\u9fa5]")

TEXT_ATTR = re.compile(
    r"""(title|label|placeholder|helperText|aria-label|alt)\s*=\s*"""
    r"""(?:"([^"]*)"|'([^']*)'|\{\s*"([^"]*)"\s*\}|\{\s*'([^']*)'\s*\})"""
)
JSX_TEXT = re.compile(r">([^<>{}]*[\u4e00-\u9fa5][^<>{}]*)<")


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = []
    for line in text.splitlines():
        m = re.search(r"(?<!:)//", line)
        out.append(line[:m.start()] if m else line)
    return "\n".join(out)


def strip_t_calls(text: str) -> str:
    """把 t(...) 调用整段清掉（按括号配平）。"""
    out, i, call = [], 0, re.compile(r"\bt\(")
    while True:
        m = call.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i:m.start()])
        depth, j = 0, m.end() - 1
        while j < len(text):
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        i = j
    return "".join(out)


def scan_file(text: str) -> list[tuple[int, str, str]]:
    """返回 [(行号, 类型, 内容)]。传入原始文件内容。"""
    cleaned = strip_t_calls(strip_comments(text))
    hits: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(cleaned.splitlines(), start=1):
        for m in TEXT_ATTR.finditer(line):
            val = next((g for g in m.groups()[1:] if g), "")
            if val and CJK.search(val):
                hits.append((lineno, "attr:" + m.group(1), val.strip()[:60]))
        for m in JSX_TEXT.finditer(line):
            val = m.group(1).strip()
            if CJK.search(val) and len(val) >= 2:
                hits.append((lineno, "jsx", val[:60]))
    return hits


def scan_all() -> dict[str, list[tuple[int, str, str]]]:
    found: dict[str, list[tuple[int, str, str]]] = {}
    for fp in SRC.rglob("*.tsx"):
        if ".test." in fp.name:
            continue
        hits = scan_file(fp.read_text(encoding="utf-8"))
        if hits:
            found[str(fp.relative_to(SRC))] = hits
    return found


class TestNoHardcodedChinese(unittest.TestCase):
    def test_no_hardcoded_chinese_in_ui(self):
        found = scan_all()
        self.assertEqual(
            found, {},
            "以下位置的界面文案直接写死了中文，英文界面会原样显示中文；"
            f"请改为 t('key', '中文默认')：{ {k: v[:3] for k, v in found.items()} }")

    def test_scanner_actually_scans(self):
        """防"检测器失效后永远通过"：必须真的扫过一批文件。"""
        count = sum(1 for fp in SRC.rglob("*.tsx") if ".test." not in fp.name)
        self.assertGreater(count, 20, f"只找到 {count} 个 tsx 文件，扫描路径不对")

    def test_scanner_detects_synthetic_leaks(self):
        """检测器对三个典型泄漏位置都要报出来（否则上面的'零命中'不可信）。"""
        sample = """
        <Typography>手动入库（无模型时贴回正文）</Typography>
        <TextField placeholder="例如：男主身世玉佩" />
        <Button title={'确定要删除吗'}>x</Button>
        """
        kinds = {k for _n, k, _v in scan_file(sample)}
        self.assertIn("jsx", kinds)
        self.assertIn("attr:placeholder", kinds)
        self.assertIn("attr:title", kinds)

    def test_scanner_ignores_translated_and_comments(self):
        """已国际化的写法与注释都不该被误报。"""
        sample = """
        // 这里写 t('key') 只是文档示例
        {/* 块注释里的中文也不该算 */}
        <Typography>{t('some_key', '中文默认值')}</Typography>
        <TextField placeholder={t('ph_key', '中文占位')} />
        """
        self.assertEqual(scan_file(sample), [])


if __name__ == "__main__":
    unittest.main()
