#!/usr/bin/env python3
"""
分层采样脚本 — 纯标准库，零依赖

解决「整本书塞不进上下文」的根本问题：
把整本 TXT 切成章节，按策略采样 ~25-35 章，输出带标记的分片，
供四遍扫描各自取用不同切片。

用法:
  python sampler.py <corpus/book.txt> [--out corpus/sampled/<name>]
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chapter_loader

# 章节标题识别：第X章 / 第X回 / 第X节 / 第X卷 / Chapter N
# 2026-11-01 补：网文常见的非编号章节标题。此前只认编号式，导致
# 「楔子」「番外一」「序章」「尾声」被并进相邻章节或算作"无标题开头"
# ——实测一本含楔子+10章+番外的稿子，12 段只识别出 11 章，
# 楔子被吞进前文、番外被并入最后一章，拆书时的章节结构因此失真。
SPECIAL_TITLES = (
    r'楔子|序章|序言|引子|序幕|前言|尾声|后记|终章|番外|外传|附录|完本感言'
)
# 特殊标题可带中文序号（番外一 / 番外二）或阿拉伯数字（番外1），
# 也允许直接跟空白/标点/正文（楔子\n 或 楔子：xxx）。
# 关键边界：序号之后必须**不再接汉字**，否则「番外一二三」这类
# 连续叙述会被误切。
# 2026-11-05：章号内允许空白（``第 1 章`` / ``第1 章`` / ``第 1章``）。
# 这类写法在手工整理的稿件里很常见，且「第…章」是双锚点强标记，不会误切正文
# ——原先这些全被识别为「（无标题开头）」，整本塌成 1 章。
CHAPTER_RE = re.compile(
    r'^\s*'
    # 2026-11-25 实测缺陷：用户用 Markdown 整理的整本合集，章节标题写作
    # ``# 第134章 油热那一声``，旧正则从行首要求直接是「第」，
    # 于是一本 137 章的书被切成 1 章。只放行 Markdown 标题标记（#），
    # 不放行列表符号（· - *）——目录里的「· 第001章…」是索引不是正文标题，
    # 放行会让目录项被当成空章。
    r'(?:#{1,6}\s*)?'
    r'('
    r'第\s*[一二三四五六七八九十百千零0-9]+\s*[章回节卷]'
    r'|Chapter\s*\d+|CHAPTER\s*\d+'
    rf'|(?:{SPECIAL_TITLES})(?:[一二三四五六七八九十0-9]+)?'
    r')(?=$|\s|[:：、.．]|(?<=[一-鿿])[^一-鿿])'
)
# 2026-11-03 补：标题后**直接接正文**的中文写法（``第1章开端``）。
# 之前靠上面的 CHAPTER_RE 匹配不到（它要求标题后必须跟分隔符），
# 实测这类稿件会被切成「（无标题开头）」，第一章标题丢失。
#
# 单独一条更严格的规则，避免与上面的宽松规则合并后误切正文：
#   - 必须从行首开始，``第+数字+章/回/节``，后面紧跟汉字
#   - 整行长度 ≤ 40（章节标题不会太长；正文句子会）
#   - 行内不能再出现句末标点（。！？），否则那是叙述句
#   - 章号后不能是「节/章」等重复量词
_NO_SPACE_TITLE_RE = re.compile(
    r'^\s*第\s*[一二三四五六七八九十百千零0-9]+\s*[章回节](?=[^\s:：、.．\n])'
)
VOLUME_RE = re.compile(r'第[一二三四五六七八九十百千零0-9]+卷')
# 仅用中文引号对，避免 ASCII 直引号在正文里误匹配/贪婪跨越
QUOTE_PAIRS = [('「', '」'), ('『', '』'), ('“', '”'), ('‘', '’')]
# 句子边界（用于定位对话上下文）
SENT_RE = re.compile(r'[。！？!?…;；\n]')


def _is_no_space_title(line: str) -> bool:
    """判定「第N章标题」这种标题与正文之间没有空格的写法。

    只在**看起来确实是标题**时才认（见 _NO_SPACE_TITLE_RE 的约束），
    宁可漏认也不要误把正文叙述句切成章节。
    """
    s = line.strip()
    if not s or len(s) > 40:
        return False
    if not _NO_SPACE_TITLE_RE.match(s):
        return False
    # 标题不含句末标点；含句号/问号/感叹号的是叙述句
    return not any(ch in s for ch in "。！？；…")


def _clean_title(raw: str) -> str:
    """规范章节标题：去掉 Markdown 标记与首尾全角空格。

    2026-11-25 实测：``# 第001章　暮冬未尽时`` 被原样当作标题存进状态与
    章节列表，界面与导出里就带着 ``#`` 和全角空格（U+3000）——
    ``第001章　暮冬未尽时`` 里的宽空格还会让字数统计与标题匹配出错。
    这里只做**展示口径**的规范化，不改正文。
    """
    s = str(raw or "")
    # 去掉行首 Markdown 标题标记（#、## …）与紧随的空格
    s = re.sub(r"^\s*#{1,6}\s*", "", s)
    # 全角空格 / 不间断空格 → 普通空格，再压缩连续空白
    s = s.replace("　", " ").replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip()


def split_chapters_all(text):
    """切章但**保留空章**（正文为空也返回），返回全部 (标题, 正文)。

    2026-11-04 新增。``split_chapters`` 会过滤正文为空的章——这对拆书分析
    是正确的（空章无从分析），但用户「导入了 50 章却只看到 48 章」时
    没有任何解释。导入报告用本函数统计被跳过了几章。
    """
    chapters = []
    cur_title, cur_body = "（无标题开头）", []
    for ln in text.splitlines():
        if CHAPTER_RE.match(ln) or _is_no_space_title(ln):
            if cur_body or cur_title != "（无标题开头）":
                chapters.append((_clean_title(cur_title), "\n".join(cur_body).strip()))
            cur_title, cur_body = ln.strip(), []
        else:
            cur_body.append(ln)
    if cur_body:
        chapters.append((_clean_title(cur_title), "\n".join(cur_body).strip()))
    return chapters


_DIVIDER_LINE_RE = re.compile(r"^[\s=\-*_~—–·•#]+$")


def _has_substantive_body(body: str) -> bool:
    """判断正文块是否包含实质文本（排除空串及纯分隔线卷标块，如 ``======``）。

    2026-12-09（Round K 实测修复 E3）：全本合集常见的分卷标题与番外总标题
    （如 ``第一卷 凛冬相逢`` / ``番外篇（番外一—番外十）``）下方往往只有一条
    ``====`` 分隔线，旧版仅判 ``b.strip()`` 会把 4 个卷标块误留成独立章节。
    """
    if not body or not body.strip():
        return False
    for ln in body.splitlines():
        s = ln.strip()
        if s and not _DIVIDER_LINE_RE.match(s):
            return True
    return False


def split_chapters(text):
    """把整本文本切成 (标题, 正文) 列表，过滤空章与纯分隔线卷标块。"""
    return [(t, b) for t, b in split_chapters_all(text) if _has_substantive_body(b)]


def detect_volumes(chapters):
    """按『第X卷』切分卷边界，返回 [(start, end), ...] 索引对。"""
    bounds, start = [], 0
    for i, (title, _) in enumerate(chapters):
        if VOLUME_RE.search(title):
            if start != i:
                bounds.append((start, i - 1))
            start = i
    bounds.append((start, len(chapters) - 1))
    return bounds


def select(chapters):
    """核心采样策略：开篇全取 + 中段三处连续5章 + 卷末 + 全书末章。"""
    n = len(chapters)
    sel = {}
    # 开篇段 1-10 章全取（商业价值最高）
    for i in range(0, min(10, n)):
        sel[i] = "开篇段(1-10章全取)"
    # 中段 25%/50%/75% 各连续 5 章（必须连续，否则看不出节奏）
    for p in (0.25, 0.5, 0.75):
        c = int(n * p)
        for i in range(max(0, c - 2), min(n - 1, c + 2) + 1):
            sel.setdefault(i, f"中段({int(p * 100)}%位置连续5章)")
    # 每卷末 2 章（与日常章成对对比）
    for (s, e) in detect_volumes(chapters):
        for i in range(max(s, e - 1), e + 1):
            sel.setdefault(i, "卷末高潮段(末2章)")
    # 全书末 2 章（收尾）
    for i in range(max(0, n - 2), n):
        sel.setdefault(i, "全书末章(收尾)")
    return sel


def last_n_chars(text, n=500):
    return text[-n:]


def split_sentences(text):
    return [s for s in re.split(r'[。！？!?…;；\n]', text) if s.strip()]


def _sentence_at(body, boundaries, k):
    """按句子边界取第 k 句；越界返回空串。

    刻意提为模块级函数并显式接收 body/boundaries：原实现是循环内闭包，
    虽然每轮都立即调用（当前无 bug），但闭包按引用延迟绑定循环变量——
    一旦将来有人把它存到循环外或延后调用，就会静默拿到最后一轮的数据。
    """
    if k < 0 or k >= len(boundaries) - 1:
        return ""
    return body[boundaries[k]:boundaries[k + 1]].strip()


def extract_dialogue(chapters, indices):
    """抽取选中章里的对话行 + 前后各一句（数据量降到约 20%）。

    2026-11-04 修复：``line`` 此前用「包含引号起点的那一句」，而句子边界
    ``SENT_RE`` 把 ``。`` 也算边界——引号对内部的句号会把对话劈成两半，
    实测 ``「你来了。」她说`` 抽出来是 ``对话: 「你来了`` / ``后: 」她说``，
    碎片既不是完整对话也不像上下文。pass2 拿这种输入自然认不出角色
    （实测 GUI 下 pass2 连续三次返回「仅提取到 0 个角色」）。

    现在 ``line`` 直接取**引号对本身**（完整对话），``before`` / ``after``
    取引号之外相邻的两句。
    """
    out = []
    for i in indices:
        title, body = chapters[i]
        # 句子边界（带字符偏移），用于定位上下文
        boundaries = [m.start() for m in SENT_RE.finditer(body)] + [len(body)]

        def _context_before(text: str, pos: int) -> str:
            """引号之前、把引号内容当成整体后的最后一句。

            直接把 pos 之前的内容按句边界切，取最后一段；若这段只剩引号碎片
            （例如 ``。「``）就再往前取一段。

            text 显式传参而不是捕获外层 ``body``——闭包按引用延迟绑定循环变量，
            一旦延后调用就会静默拿到下一章的数据（ruff B023 也会拦）。
            """
            seg = text[:pos]
            parts = [p for p in re.split(SENT_RE, seg) if p.strip()]
            for cand in reversed(parts):
                # 只含标点/引号符号的碎片不算有效上下文
                if re.search(r"[^\s。！？!?…;；\n「」『』“”‘’\"']", cand):
                    return cand.strip()
            return ""

        def _context_after(text: str, pos: int) -> str:
            """引号之后的第一句（把引号内容当成整体）。"""
            seg = text[pos:]
            parts = [p for p in re.split(SENT_RE, seg) if p.strip()]
            for cand in parts:
                if re.search(r"[^\s。！？!?…;；\n「」『』“”‘’\"']", cand):
                    return cand.strip()
            return ""

        for op, cl in QUOTE_PAIRS:
            pat = re.escape(op) + r'(?:[^' + re.escape(cl) + r']*)' + re.escape(cl)
            for m in re.finditer(pat, body):
                quote = m.group(0).strip()
                out.append({
                    "chapter": i + 1,
                    "title": title,
                    "before": _context_before(body, m.start()),
                    "line": quote,
                    "after": _context_after(body, m.end()),
                })
        # 补充单行内 ASCII 成对直双引号（英文语料或直引号排版的中文网文，限制不跨换行防误吞整章）
        for m in re.finditer(r'"([^"\r\n]{2,300})"', body):
            quote = m.group(0).strip()
            out.append({
                "chapter": i + 1,
                "title": title,
                "before": _context_before(body, m.start()),
                "line": quote,
                "after": _context_after(body, m.end()),
            })
    return out


def build_slices(chapters, sel):
    n = len(chapters)
    if n == 0:
        return {
            "pass1_structure": {"note": "结构层：采样章全本 + 章末500字原文", "chapters": []},
            "pass2_character": {"note": "人物层：对话行 + 前后各一句", "dialogues": []},
            "pass3_style": {"note": "文风层：中段连续3章全文 + 1章高潮全文", "chapters": []},
            "pass4_commercial": {"note": "商业层：前10章全文 + 卷末 + 全书末章", "chapters": []},
        }
    indices = sorted(i for i in sel if 0 <= i < n)
    mid_center = int(n * 0.5)
    style_idx = list(range(max(0, mid_center - 1), min(n - 1, mid_center + 1) + 1))[:3]
    climax_idx = [n - 1]
    opening_idx = list(range(0, min(10, n)))

    vol_ends = []
    for (s, e) in detect_volumes(chapters):
        vol_ends.extend([max(s, e - 1), e])
    commercial_idx = sorted(set(opening_idx + vol_ends + [n - 2, n - 1]))
    commercial_idx = [i for i in commercial_idx if 0 <= i < n]

    slices = {
        "pass1_structure": {
            "note": "结构层：采样章全本 + 章末500字原文（供 LLM 写章节摘要+结构）",
            "chapters": [{
                "index": i + 1, "title": chapters[i][0],
                "text": chapters[i][1],
                "tail500": last_n_chars(chapters[i][1]),
                "reason": sel[i],
            } for i in indices],
        },
        "pass2_character": {
            "note": "人物层：对话行 + 前后各一句（数据量降到约20%）",
            "dialogues": extract_dialogue(chapters, indices),
        },
        "pass3_style": {
            "note": "文风层：中段连续3章全文 + 1章高潮全文",
            "chapters": [{"index": i + 1, "title": chapters[i][0], "text": chapters[i][1]}
                         for i in sorted(set(style_idx + climax_idx))],
        },
        "pass4_commercial": {
            "note": "商业层：前10章全文 + 卷末 + 全书末章",
            "chapters": [{"index": i + 1, "title": chapters[i][0], "text": chapters[i][1]}
                         for i in commercial_idx],
        },
    }
    return slices


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="分层采样：整本 TXT → 带标记分片")
    ap.add_argument("book", help="整本小说 TXT 路径")
    ap.add_argument("--out", help="输出目录，默认 corpus/sampled/<书名>")
    args = ap.parse_args(argv)

    src = Path(args.book)
    text = chapter_loader.read_text_file(src)
    chapters = split_chapters(text)
    sel = select(chapters)
    slices = build_slices(chapters, sel)
    indices = sorted(sel)

    name = src.stem
    out = Path(args.out) if args.out else Path("corpus") / "sampled" / name
    out.mkdir(parents=True, exist_ok=True)

    # 章节全文
    ch_dir = out / "chapters"
    ch_dir.mkdir(exist_ok=True)
    for i in indices:
        (ch_dir / f"{i + 1:03d}.txt").write_text(chapters[i][1], encoding="utf-8")

    sample_words = sum(
        len(str(c.get("text", "")).replace("\n", "").replace(" ", ""))
        for c in slices.get("pass1_structure", {}).get("chapters", [])
    )
    manifest = {
        "book": name,
        "total_chapters": len(chapters),
        "selected_count": len(indices),
        "selected_indices": [i + 1 for i in indices],
        "sample_words": sample_words,
        "reasons": {str(i + 1): sel[i] for i in indices},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    (out / "pass1_structure.txt").write_text(
        "\n\n".join(f"## 第{c['index']}章 {c['title']}\n{c['text']}\n【章末500字】\n{c['tail500']}"
                    for c in slices["pass1_structure"]["chapters"]), encoding="utf-8")
    dlg = slices["pass2_character"]["dialogues"]
    (out / "pass2_dialogue.txt").write_text(
        "\n".join(f"[第{d['chapter']}章 {d['title']}] 前:{d['before']} | 对话:{d['line']} | 后:{d['after']}"
                  for d in dlg), encoding="utf-8")
    (out / "pass3_style.txt").write_text(
        "\n\n".join(f"## 第{c['index']}章 {c['title']}\n{c['text']}"
                    for c in slices["pass3_style"]["chapters"]), encoding="utf-8")
    (out / "pass4_commercial.txt").write_text(
        "\n\n".join(f"## 第{c['index']}章 {c['title']}\n{c['text']}"
                    for c in slices["pass4_commercial"]["chapters"]), encoding="utf-8")
    (out / "slices.json").write_text(json.dumps(slices, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[OK] {name}: 共 {len(chapters)} 章，采样 {len(indices)} 章")
    print(f"  pass2 抽取对话 {len(dlg)} 条")
    print(f"  输出目录: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
