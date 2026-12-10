#!/usr/bin/env python3
"""统一章节加载器 — 确定性发现 + 备份目录排除 + 同章号冲突显式报错（纯标准库）

为什么需要它（2026-09-16）：
    `book_quality` / `qc` / `logic_check` 曾各自实现一套「递归扫 ``*.txt`` + 从文件名
    取数字」的加载逻辑，并且都写成 ``texts[num] = read_text()`` 直接赋值。后果有三：

      1. 章节目录下的 ``_备份/``、``备份/``、``backup/``、``.git/``、``build/``、
         ``dist/`` 里的旧稿会被当成正文参与质检，污染结论；
      2. 同一章号命中多个文件时（如 ``第001章.txt`` 与 ``chapter-001.txt`` 并存），
         按 ``sorted(rglob)`` 的遍历顺序静默覆盖——加载结果依赖文件名字典序，
         不可复现，且**不报错**；
      3. 三套实现细节不一致，修一处漏两处。

    本模块是章节发现的唯一事实来源：三个后端入口统一委托 ``load_chapter_texts()``。

规则（确定性）：
    - 单文件：直接读取；文件名取不到数字时按第 1 章兼容（沿用既有行为），
      取到 0（如 ``chapter-0.txt``）时**保留 0**，不伪装成第 1 章。
    - 目录：``*.txt`` 与 ``*.md`` 都算正文（与 gui/text_access.TEXT_SUFFIXES 对齐）；相对路径中任一 **父目录** 名 casefold 后命中
      ``EXCLUDED_DIR_NAMES`` 即跳过；文件名取不到数字则记入 ``ignored``。
    - 双根语义（保留旧 ``logic_check`` 的 ``[source, source/"chapters"]``）：
      常规嵌套 ``source/chapters/`` 已被 ``source`` 的递归扫描覆盖，只加载一次；
      仅当 ``source/chapters`` 指向 ``source`` **之外**（符号链接/junction）时才显式
      补扫第二根并合并——``rglob`` 默认不跟随符号链接，不补扫会静默漏章。
    - 同一**物理文件**（按 ``Path.resolve()`` 归一，含符号链接别名）只加载一次，
      既避免两根重复扫到造成假冲突，也避免别名重复计入。
    - 同一物理文件 + **同一章号**（第二根重复扫到、同名别名）→ 去重；
      同一物理文件 + **不同章号**（如 ``chapter-002.txt`` 指向 ``chapter-001.txt``）
      → 章号无法确定，抛 ``ChapterAliasError``（``ChapterLoadError`` 子类），
      既不把它当第 2 章加载，也不静默丢章。
    - 同一章号对应多个**不同物理文件** → 抛 ``ChapterLoadError``，错误信息含章号与
      全部候选相对路径，禁止按遍历顺序静默覆盖。
    - 返回 dict 按章号升序。
    - 读取失败抛 ``OSError`` / ``UnicodeError``，错误信息带出问题文件路径。

用法:
    from chapter_loader import load_chapter_texts, discover_chapter_files

    texts = load_chapter_texts("novel/某书")      # {1: "...", 2: "..."}
    diag = discover_chapter_files("novel/某书")   # 诊断：ignored / duplicates / aliases
"""
import os
import re
from pathlib import Path

__all__ = [
    "ChapterAliasError",
    "ChapterLoadError",
    "EXCLUDED_DIR_NAMES",
    "discover_chapter_files",
    "is_chapter_filename",
    "is_extra_filename",
    "load_chapter_texts",
    "read_text_file",
]

# 备份/构建产物目录名（比较时 casefold）：这些目录里的 .txt 一律不参与加载
EXCLUDED_DIR_NAMES = {"_备份", "备份", "backup", ".git", "build", "dist"}

class ChapterLoadError(ValueError):
    """章节加载失败：同一章号命中多个未被排除的候选文件。

    Attributes:
        source: 加载入口（章节目录或单章文件）的 Path，保持调用方传入的书写形式。
        chapter_number: 冲突的章号（int）。
        candidates: 冲突候选文件的**绝对路径**列表（已按路径排序）——即使 source
            传的是相对路径，candidates 也可直接用于定位/打开。
    """

    def __init__(self, source, chapter_number: int, candidates):
        self.source = Path(source)
        self.chapter_number = int(chapter_number)
        self.candidates = sorted(_absolute(Path(c)) for c in candidates)
        super().__init__(self._message())

    def _message(self) -> str:
        """错误文案。子类可覆盖——覆盖时须在调用 ``super().__init__`` 前备好自身属性。"""
        listed = "、".join(_display_path(p, self.source) for p in self.candidates)
        return (
            f"第{self.chapter_number}章存在 {len(self.candidates)} 个候选文件，"
            f"无法确定加载哪一个: {listed}（加载入口: {self.source}）"
        )


class ChapterAliasError(ChapterLoadError):
    """同一物理文件被多个章号的文件名指向（别名），章号无法确定。

    例：``chapter-002.txt`` 是指向 ``chapter-001.txt`` 的符号链接。此时既不能按第 2 章
    加载（内容其实是第 1 章），也不能静默丢弃（会丢章），只能显式失败。

    Attributes:
        source: 加载入口（章节目录或单章文件）的 Path。
        physical_path: 该物理文件的**绝对路径**（``Path.resolve()`` 结果）。
        chapter_numbers: 涉及的章号元组（升序），长度 ≥ 2。
        chapter_number / candidates: 继承自 `ChapterLoadError`，便于调用方统一处理
            （``chapter_number`` = 最小章号；``candidates`` = 各章号对应的候选路径，
            绝对路径、按路径排序）。
    """

    def __init__(self, source, physical_path, by_number):
        items = sorted(by_number.items())          # 章号升序 → 结果确定
        self.physical_path = _absolute(Path(physical_path))
        self.chapter_numbers = tuple(number for number, _ in items)
        self._alias_items = items
        super().__init__(source, items[0][0], [path for _, path in items])

    def _message(self) -> str:
        listed = "、".join(
            f"第{number}章 {_display_path(_absolute(Path(path)), self.source)}"
            for number, path in self._alias_items
        )
        return (
            f"同一物理文件被多个章号引用（别名），无法确定章号: {listed}"
            f"（物理路径: {self.physical_path}；加载入口: {self.source}）"
        )


def _absolute(path: Path) -> Path:
    """转为绝对路径；不解析符号链接（保留调用方书写形式，仅补全目录前缀）。"""
    return Path(os.path.abspath(path))


def _resolve_physical(path: Path) -> Path:
    """解析真实物理路径（符号链接/junction 归一到目标）；失败时回退原路径。"""
    try:
        return path.resolve()
    except OSError:
        return path


def _display_path(path: Path, source: Path) -> str:
    """优先展示相对 source 的路径，便于定位；不在 source 下时回退绝对路径。

    path 是绝对路径而 source 可能是相对路径（如 ``"书"``），故两种基准都试。
    """
    for base in (source, _absolute(source)):
        try:
            return str(path.relative_to(base))
        except ValueError:
            continue
    return str(path)


#: 章节号解析模式（**按优先级**尝试，2026-11-05 修）。
#:
#: 原实现是 ``re.compile(r'(\d+)')`` + ``search()``——取文件名里**第一个数字**，
#: 不做任何"这是不是章号"的判断。实测踩中：
#:
#:   2026-01-01.txt  → 章号 2026（本该是"没有章号"）
#:   2-第10章.txt    → 章号 2（真实是第 10 章）
#:   番外1.txt       → 章号 1（与「第1章.txt」撞号 → ChapterLoadError，整本质检失败）
#:
#: 网文几乎都有番外，所以第三条是"整本质检直接失败"级别的。
#:
#: 现在的顺序：显式章号标记 → 纯数字 → 数字+分隔符。取不到就算"没有章号"
#: （番外/序章/设定笔记走这条），而不是硬编一个错号。
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}


def _parse_cn_section(sec: str) -> int | None:
    """解析万以内的中文数词片段（支持纯数位串如「一零八」与带权位串如「两百五十六」）。"""
    if not sec:
        return None
    if all(ch in _CN_DIGITS for ch in sec):
        val = 0
        for ch in sec:
            val = val * 10 + _CN_DIGITS[ch]
        return val
    total = 0
    cur: int | None = None
    prev_unit = 10000
    for ch in sec:
        if ch in _CN_DIGITS:
            d = _CN_DIGITS[ch]
            if d == 0:
                cur = 0
            else:
                if cur not in (None, 0):
                    return None
                cur = d
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if unit >= prev_unit:
                return None
            if unit == 10 and cur in (None, 0):
                mult = 1
            elif cur in (None, 0):
                return None
            else:
                mult = cur
            total += mult * unit
            prev_unit = unit
            cur = None
        else:
            return None
    if cur is not None:
        total += cur
    return total


def _parse_cn_int(s: str) -> int | None:
    """将阿拉伯数字或中文数词（零〇一二两三四五六七八九十百千万）解析为非负整数。"""
    if not isinstance(s, str):
        return None
    token = s.strip()
    if not token:
        return None
    if token.isascii() and token.isdigit():
        return int(token)
    if any(ch not in _CN_DIGITS and ch not in _CN_UNITS and ch != "万" for ch in token):
        return None
    if token.count("万") > 1:
        return None
    if "万" in token:
        high_s, low_s = token.split("万", 1)
        high = 1 if high_s == "" else _parse_cn_section(high_s)
        if high is None:
            return None
        low = 0 if low_s == "" else _parse_cn_section(low_s)
        if low is None:
            return None
        return high * 10000 + low
    return _parse_cn_section(token)


_AUX_STEM_RE = re.compile(r"番外|楔子|序章|设定|大纲|前言|后记")

_EXTRA_NO_PATTERNS = (
    re.compile(r"(?:番外|外传|附录)\s*([0-9零〇一二两三四五六七八九十百千万]+)"),
    re.compile(r"^(\d{1,4})[-_. ].*(?:番外|外传|附录)"),
)

_CHAPTER_NO_PATTERNS = (
    re.compile(r"第\s*([0-9零〇一二两三四五六七八九十百千万]+)\s*[章回节]"),  # 第1章 / 第一百零一章 / 第 12 回
    re.compile(r"chapter[-_ ]?(\d+)", re.I),      # chapter-001 / Chapter 1
    re.compile(r"^ch[-_ ]?(\d+)", re.I),          # ch1 / ch-001
    re.compile(r"^(\d+)$"),                        # 001 / 12
    # 数字 + 分隔符：只认**不超过 4 位**的编号。日期前缀（2026-01-01）会被
    # `^(\d+)[-_. ]` 匹配成年份 2026，所以先按"整段是不是日期"排除掉。
    re.compile(r"^(\d{1,4})[-_. ](?!\d{1,2}[-_. ]\d{1,2})"),
)


def _extra_number(path: Path):
    """从独立番外文件名提取编号（仅在目录内无任何正文章节时作回退，避免与正文撞号）。"""
    stem = path.stem
    for pat in _EXTRA_NO_PATTERNS:
        m = pat.search(stem)
        if m:
            num = _parse_cn_int(m.group(1))
            if num is not None:
                return num
    return None


def is_extra_filename(name: str) -> bool:
    """文件名是否像带编号的独立番外文件（如 ``番外01_旧歌单.txt``）。"""
    path = Path(name)
    if path.suffix.lower() not in {".txt", ".md"}:
        return False
    return _extra_number(path) is not None


def _chapter_number(path: Path):
    """从文件名（不含扩展名）提取章号；取不到返回 None。

    按 ``_CHAPTER_NO_PATTERNS`` 的优先级逐个尝试——``第10章`` 必须解析成 10，
    而 ``番外1`` / ``01_番外`` 不该被当成第 1 章。
    """
    stem = path.stem
    for idx, pat in enumerate(_CHAPTER_NO_PATTERNS):
        if idx == 4 and _AUX_STEM_RE.search(stem):
            continue
        m = pat.search(stem)
        if m:
            num = _parse_cn_int(m.group(1))
            if num is not None:
                return num
    # 所有模式都没命中 → 无章号（番外 / 设定笔记 / 日期前缀文件都走这里）。
    # 不猜：硬编一个数字会和真正的第 N 章撞号（原实现让 番外1 与 第1章 冲突，
    # 抛 ChapterLoadError 使整本质检失败）。
    return None


def is_chapter_filename(name: str) -> bool:
    """文件名是否像「章节文件」：正文扩展名 + 能解析出章号。

    2026-11-04：给 gui 层的工具（质检外部目录隔离复制）复用同一个判断，
    避免它在 gui 里另写一套扩展名/章号规则。只按扩展名筛会把 ``设定.md``
    ``readme.md`` 这类笔记一起复制进去——它们没有章号，加载器根本不读。
    """
    path = Path(name)
    if path.suffix.lower() not in {".txt", ".md"}:
        return False
    return _chapter_number(path) is not None


def _is_excluded(relative_parts) -> bool:
    """相对路径的父目录部分是否命中排除集合（大小写不敏感）。"""
    return any(part.casefold() in EXCLUDED_DIR_NAMES for part in relative_parts)


def _is_covered_by(child: Path, parent: Path) -> bool:
    """child 的物理位置是否已位于 parent 之下（即 parent 的 rglob 能扫到它）。"""
    try:
        _resolve_physical(child).relative_to(_resolve_physical(parent))
    except ValueError:
        return False
    return True


def _scan_roots(source: Path) -> list:
    """返回需要扫描的根目录列表（旧 ``[source, source/"chapters"]`` 双根语义）。

    ``rglob`` 会递归普通子目录，因此常规嵌套结构下 ``source/chapters/`` 已被第一根
    覆盖，再扫第二根只会把同一物理文件算成两个候选（假冲突），故不再重复扫描。
    但当 ``source/chapters`` 指向 source **之外**（符号链接/junction）时，``rglob``
    默认不跟随符号链接（Python 3.13 ``recurse_symlinks=False``），必须显式补扫，
    否则外部章节目录会被静默漏掉——这正是旧双根语义存在的实质理由。
    """
    roots = [source]
    chapters_dir = source / "chapters"
    if chapters_dir.is_dir() and not _is_covered_by(chapters_dir, source):
        roots.append(chapters_dir)
    return roots


def discover_chapter_files(source) -> dict:
    """扫描 source，返回诊断结构（不读取文件内容）。

    Args:
        source: 章节目录、单章 txt 文件路径；不存在时返回空结构。

    Returns:
        dict: ``{"files": {章号: Path}, "ignored": [Path], "duplicates": {章号: [Path]},
        "aliases": {物理路径: {章号: Path}}}``

        - ``files``：章号唯一、可直接加载的文件（按章号升序）。冲突章号（``duplicates``
          或 ``aliases`` 涉及者）不会出现在这里。
        - ``ignored``：扫描到但未加载的文件（位于排除目录内，或文件名不含章号）。
        - ``duplicates``：同章号命中多个**不同物理文件**。
        - ``aliases``：同一物理文件被多个章号引用（别名，如 ``chapter-002.txt`` 指向
          ``chapter-001.txt``）——物理路径 → {章号: 候选路径}。`load_chapter_texts`
          据此抛 `ChapterAliasError`，不静默丢章。
    """
    source = Path(source)
    result = {"files": {}, "ignored": [], "duplicates": {}, "aliases": {}}

    if source.is_file():
        number = _chapter_number(source)
        # 只有取不到数字才回退第 1 章；chapter-0.txt 的 0 必须保留（0 是合法章号）
        result["files"] = {1 if number is None else number: source}
        return result
    if not source.is_dir():
        return result

    candidates = {}       # 章号 → {物理路径: 候选路径}
    aliases = {}          # 物理路径 → {章号: 候选路径}
    ignored = []
    ignored_seen = set()
    accepted = {}         # 物理路径 → (已接受章号, 候选路径)
    for root in _scan_roots(source):
        # 2026-11-04：与 gui/text_access.TEXT_SUFFIXES 对齐，.md 也算正文。
        # 此前只扫 *.txt，导入侧却接受 .md——.md 稿子能导入、能打分，
        # 一旦进质检就**整本静默消失**（不是报错，是根本没有章节）。
        for path in sorted(root.rglob("*")):
            if path.suffix.lower() not in {".txt", ".md"} or not path.is_file():
                continue
            relative = path.relative_to(root)
            number = None if _is_excluded(relative.parts[:-1]) else _chapter_number(path)
            resolved = _resolve_physical(path)
            if number is None:
                if resolved not in ignored_seen:
                    ignored_seen.add(resolved)
                    ignored.append(path)
                continue
            known = accepted.get(resolved)
            if known is not None:
                known_number, known_path = known
                if known_number == number:
                    # 同一物理文件 + 同一章号（第二根重复扫到、同名别名）→ 去重
                    continue
                # 同一物理文件映射到不同章号：章号无法确定，显式记录（禁止静默丢章）
                aliases.setdefault(resolved, {known_number: known_path})[number] = path
                continue
            accepted[resolved] = (number, path)
            candidates.setdefault(number, {})[resolved] = path

    files = {}
    duplicates = {}
    for number in sorted(candidates):
        paths = sorted(candidates[number].values())
        if len(paths) > 1:
            duplicates[number] = paths
        else:
            files[number] = paths[0]

    # 别名冲突涉及的章号一律从 files 移除：加载会整体失败，不给调用方「可加载」的假象
    for number in {n for by_number in aliases.values() for n in by_number}:
        files.pop(number, None)

    # 2026-12-09（Round K 实测修复 E2）：若目录内没有任何常规正文章节，
    # 但存在带编号的独立番外文件（如 02_番外10篇_纯享直传/番外01_...txt），
    # 回退按番外编号加载。与正文混放时本分支绝不触发，零撞号风险。
    if not files and not duplicates and not aliases:
        extra_candidates = {}
        extra_aliases = {}
        extra_accepted = {}
        extra_ignored = []
        extra_ignored_seen = set()
        for root in _scan_roots(source):
            for path in sorted(root.rglob("*")):
                if path.suffix.lower() not in {".txt", ".md"} or not path.is_file():
                    continue
                relative = path.relative_to(root)
                number = None if _is_excluded(relative.parts[:-1]) else _extra_number(path)
                resolved = _resolve_physical(path)
                if number is None:
                    if resolved not in extra_ignored_seen:
                        extra_ignored_seen.add(resolved)
                        extra_ignored.append(path)
                    continue
                known = extra_accepted.get(resolved)
                if known is not None:
                    known_number, known_path = known
                    if known_number == number:
                        continue
                    extra_aliases.setdefault(resolved, {known_number: known_path})[number] = path
                    continue
                extra_accepted[resolved] = (number, path)
                extra_candidates.setdefault(number, {})[resolved] = path
        if extra_candidates or extra_aliases:
            files = {}
            duplicates = {}
            for number in sorted(extra_candidates):
                paths = sorted(extra_candidates[number].values())
                if len(paths) > 1:
                    duplicates[number] = paths
                else:
                    files[number] = paths[0]
            for number in {n for by_number in extra_aliases.values() for n in by_number}:
                files.pop(number, None)
            aliases = extra_aliases
            ignored = extra_ignored

    result["files"] = files
    result["ignored"] = ignored
    result["duplicates"] = duplicates
    result["aliases"] = {
        physical: dict(sorted(by_number.items()))
        for physical, by_number in sorted(aliases.items(), key=lambda item: str(item[0]))
    }
    return result


def read_text_file(path: Path) -> str:
    """读取正文文件；失败时抛出带出问题文件路径的 OSError / UnicodeError。

    先按 UTF-8 解，失败退 GBK——与 ``gui/services._secure_read_text``（拆书导入）
    的解码口径一致。国内用户的 `.txt` 相当一部分是 GBK/GB2312，只认 UTF-8 会让
    整本质检在真稿上报"解码失败"，看上去像路径问题，其实是编码问题。

    **BOM 剥离**（2026-10-12 补）：Windows 记事本「另存为 UTF-8」会写入 BOM
    （EF BB BF），这是国内作者的高频操作。BOM 若留在正文首字符，会让首章标题
    匹配失败——实测 ``\\ufeff第一章 初见`` 被切章器识别为「（无标题开头）」，
    章节标题丢失并连锁影响导航显示与报告章节名。
    与 ``scripts/assemble.py`` 读 JSON 用 ``utf-8-sig`` 的口径保持一致。

    措辞用"正文文件"而不是"章节文件"：这个入口也用于整本书（`--book`）。
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise OSError(f"正文文件读取失败: {path} — {exc}") from exc
    # 2026-11-03：解码顺序扩展为 UTF-8(BOM) → GB18030 → GBK → UTF-16。
    #
    # - GB18030 是 GBK 的超集（多覆盖生僻字与 4 字节区），国内老稿子里
    #   确实存在；先试 GB18030 再退 GBK，对纯 GBK 文件结果完全一致。
    # - UTF-16 由 Windows 记事本「Unicode」另存产生，带 BOM（FF FE / FE FF），
    #   没有 BOM 的 UTF-16 无法可靠识别，故只认带 BOM 的。
    # 顺序理由：UTF-8 严格（非法字节即失败），不会误吞其它编码；
    # GB18030/GBK 几乎任何字节序列都能"解出"东西，所以放最后且前面已排除。
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeError:
            pass  # 带 BOM 但内容非法，继续往下走
    try:
        return data.decode("utf-8-sig")   # utf-8-sig 解普通 UTF-8 同样正确，仅额外剥 BOM
    except UnicodeError:
        pass
    for enc in ("gb18030", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    raise UnicodeError(
        f"正文文件编码无法识别（支持 UTF-8 / GBK / GB18030 / UTF-16）: {path}")


def _first_alias(aliases: dict):
    """从诊断结果里挑一个确定性的别名冲突（最小章号优先，其次物理路径）。"""
    return min(aliases.items(), key=lambda item: (min(item[1]), str(item[0])))


def _split_single_combined_text(text: str) -> dict | None:
    """若单个文本文件包含 >=2 个实质章节标题，按章节拆分为 ``{1: ..., 2: ...}``。

    2026-12-09（Round K 实测修复 E4）：整本合集 TXT 直接传入全书质检/QC 时，
    旧实现将其整本作为 Ch1 单章处理，触发虚假时间线与整段重复告警。
    单章文件（0 或 1 个章标）返回 None，保持原有单章行为不变。
    """
    try:
        import sampler as _sampler
    except ImportError:  # pragma: no cover
        from scripts import sampler as _sampler
    parsed = _sampler.split_chapters(text)
    named = [(t, b) for t, b in parsed if t != "（无标题开头）"]
    if len(named) < 2:
        return None
    return {
        idx: (f"{title}\n\n{body}" if title else body)
        for idx, (title, body) in enumerate(named, start=1)
    }


def load_chapter_texts(source, *, split_combined_file: bool = False) -> dict:
    """把章节目录 / 单章文件归一为 ``{章号: 文本}``（按章号升序）。

    Args:
        source: 章节目录、单章 txt 文件路径；不存在时返回空 dict。
        split_combined_file: 为 True 且 source 为包含 >=2 个显式章节标题的单个全本
            合集文件时，自动按章拆分返回 ``{1: ..., 2: ...}``；单章文件不受影响。

    Returns:
        dict[int, str]: 章号 → 正文。传入 novel_dir 时，novel_dir 自身的 ``*.txt``
        与其 ``chapters/`` 子目录（含指向外部的符号链接）下的章节一并加载，
        同一物理文件只加载一次。

    Raises:
        ChapterAliasError: 同一物理文件被多个章号引用（别名），章号无法确定
            （`ChapterLoadError` 子类，信息含物理路径与全部章号）。优先于下面一条检查。
        ChapterLoadError: 同一章号命中多个不同物理文件（信息含全部候选路径）。
        OSError / UnicodeError: 文件读取或解码失败（信息含问题文件路径）。
    """
    src_path = Path(source)
    diagnostic = discover_chapter_files(src_path)
    if diagnostic["aliases"]:
        physical, by_number = _first_alias(diagnostic["aliases"])
        raise ChapterAliasError(src_path, physical, by_number)
    if diagnostic["duplicates"]:
        number = min(diagnostic["duplicates"])
        raise ChapterLoadError(src_path, number, diagnostic["duplicates"][number])
    texts = {number: read_text_file(path)
             for number, path in diagnostic["files"].items()}
    if split_combined_file and src_path.is_file() and len(texts) == 1:
        single_text = next(iter(texts.values()))
        split_map = _split_single_combined_text(single_text)
        if split_map:
            return split_map
    return texts


if __name__ == "__main__":  # pragma: no cover - 诊断入口
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "."
    diag = discover_chapter_files(target)
    print(f"章节目录: {target}")
    print(f"  可加载章节: {len(diag['files'])} → {sorted(diag['files'])}")
    print(f"  忽略文件: {len(diag['ignored'])}")
    for p in diag["ignored"][:20]:
        print(f"    - {p}")
    print(f"  同章号冲突: {len(diag['duplicates'])}")
    for number, paths in diag["duplicates"].items():
        print(f"    第{number}章:")
        for p in paths:
            print(f"      * {p}")
    print(f"  物理别名冲突: {len(diag['aliases'])}")
    for physical, by_number in diag["aliases"].items():
        print(f"    {physical}")
        for number, p in by_number.items():
            print(f"      第{number}章 → {p}")
