#!/usr/bin/env python3
"""
逻辑合理性纯算法检测 — 跨章节硬矛盾检测（纯标准库，零第三方依赖）

检测四大类「硬矛盾」，全部用 regex 抽取 + 跨章 set 比较 + 单调性判断，
不依赖任何 LLM：

  1. 数字/年龄矛盾   — 同一实体年龄/年份/天数/金额/身高/手机号在不同章出现
                       互斥取值（例如 Ch1「唐雨 18 岁」、Ch3「唐雨 24 岁」）。
  2. 时间线矛盾       — 构建 ch→相对时间映射（昨天/今天/明天/第二天/次日/
                       第N天/N天后/N年前），检测相对时间单调性被破坏的章。
  3. 称呼矛盾         — 复用 entities.json 的 aliases，检测同一角色在相邻章节
                       被用不同称呼指代且无过渡标记。
  4. 状态矛盾         — 角色在场/位置/生死跨章冲突（例如 Ch3 死亡、Ch10 又出场
                       且无闪回标记）。

issue 统一结构：{"type", "severity", "chapter", "detail"}
severity 枚举：critical / high / medium / low

用法:
  python logic_check.py <novel_dir 或 章节目录> [--json]

entities.json 约定（novel_dir/settings/entities.json，可选）：
  {"characters": [{"name": "唐雨", "aliases": ["小雨"], "attributes": {"年龄": 18}}]}
缺失字段静默跳过。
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

# 闪回/回忆/梦境标记——出现在这些语境里的状态不作为硬矛盾（宽容处理）
FLASHBACK_MARKERS = [
    "回忆", "回想", "想起", "记得", "当年", "从前", "曾经", "那时", "那时候",
    "梦里", "梦境", "梦到", "梦见", "闪回", "倒叙", "过去", "以前", "往昔",
    "去年", "前年", "几年前", "多年前", "很久以前", "记起", "浮现",
]


def load_entities(novel_dir: Path) -> dict:
    """从 novel_dir/settings/entities.json 加载实体表。

    文件不存在或解析失败时返回空 dict（调用方静默跳过，不抛异常）。
    兼容传入章节目录（novel_dir 可能是 chapters 目录，此时向上探测父级）。

    Args:
        novel_dir: novel-writing 项目目录（或其 chapters 子目录）。

    Returns:
        dict: entities 内容；缺失/解析失败返回 {}。
    """
    if novel_dir is None:
        return {}
    novel_dir = Path(novel_dir)
    # 兼容：传入的是 chapters 目录时，向上探测 settings
    candidates = []
    if novel_dir.is_dir() and novel_dir.name == "chapters":
        candidates.append(novel_dir.parent / "settings" / "entities.json")
    candidates.append(novel_dir / "settings" / "entities.json")
    for candidate in candidates:
        if candidate.exists():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
    return {}


def _load_texts(source: Path) -> dict:
    """把章节目录/单章文件/novel_dir 归一为 {章号:int -> 文本:str}（兼容包装）。

    2026-09-16: 委托 `chapter_loader.load_chapter_texts()`（单一事实来源）。
    双根语义**保留**：传入 novel_dir 时，novel_dir 自身的 `*.txt` 与其 `chapters/`
    子目录下的章节都会加载（不会被简化为「只看 chapters」）。常规嵌套的 `chapters/`
    由 `rglob` 递归覆盖；仅当 `chapters` 指向 novel_dir 之外的符号链接时，loader 才
    显式补扫第二根并合并——同一物理文件只加载一次，不产生假冲突。冲突按 loader 规则
    抛错：同一物理文件被多个章号引用（别名）抛 `ChapterAliasError`，同章号多个不同
    物理文件抛 `ChapterLoadError`（两者都是 `ValueError` 子类），不再静默覆盖/丢章。

    路径不存在时返回空 dict（`main()` 据此报「未找到章节文件」并以非零退出）。
    """
    return chapter_loader.load_chapter_texts(Path(source), split_combined_file=True)


def _chapter_number(issue_chapter) -> int:
    """issue.chapter 可能是 int 或 'ChN' 字符串，统一归一为 int。"""
    if isinstance(issue_chapter, int):
        return issue_chapter
    if isinstance(issue_chapter, str):
        m = re.search(r'(\d+)', issue_chapter)
        if m:
            return int(m.group(1))
    return 0


# ---------------------------------------------------------------------------
# 1. 数字/年龄矛盾
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 中文数字支持（2026-09-16 新增）
# ---------------------------------------------------------------------------
# 旧实现只认阿拉伯数字，而中文小说里的年龄/天数/金额绝大多数写作汉字数字，
# 导致本项检测在中文长篇上「零覆盖」——报 0 问题并不代表一致，而是读不到数据。
# 现同时接受阿拉伯数字与汉字数字。

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}


def _cn_to_int(token: str):
    """把「十八」「二十三」「一百二十」等中文数字转为 int。

    Args:
        token: 阿拉伯数字串或中文数字串。

    Returns:
        int: 解析结果；无法解析时返回 None（调用方跳过）。
    """
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if any(ch not in _CN_DIGITS and ch not in _CN_UNITS for ch in token):
        return None
    total = section = number = 0
    for ch in token:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        else:
            unit = _CN_UNITS[ch]
            section += (number or 1) * unit
            number = 0
    return total + section + number


# 实体名候选里出现这些字，几乎可以断定不是人名（而是「已经不是」「我那时候」这类片段）
# 含「第」：防止「温霜禾第二天」被切成实体名「温霜禾第」（序号类时间词归时间线检测）
_NAME_STOP_CHARS = set(
    "的了着过是不没有在就也都很又再被把给对从和与而但却因为所以之其于则若即使得"
    "个些来去上下里外中间时候我你他她它这那们第"
    "零〇一二两三四五六七八九十百千"
)

# 2026-12-09（Round K 真实 36.8 万字长篇实测修复 E1）：
# 原实现只按单字停用集过滤，导致高频时间副词/计量副词/倒计时短语（如「整整八百九十五天」
# vs「整整十二天」、「整整四年」vs「整整七年」、「距高考192天」vs「距高考84天」）被抽成
# 实体名「整整」「距高考」，在总分 91.8 的完稿上误报 4 条 high 矛盾并将四层 QC 误判为 FAIL。
# 下面用「确切非实体高频词表 + 不可作人名首字的倒计时/计量前缀」双层过滤，
# 保留真人物数值矛盾（如「江春屿十八岁」vs「江春屿二十四岁」）100% 召回率。
_NON_NAME_EXACT = frozenset({
    "整整", "足足", "大约", "大概", "将近", "接近", "不到", "不足", "超过", "多达",
    "长达", "短至", "共计", "一共", "总共", "总计", "合计", "累计", "连续", "持续",
    "历时", "耗时", "经过", "历经", "相隔", "间隔", "相距", "距离", "还有", "还剩",
    "只剩", "仅剩", "已有", "已满", "刚满", "未满", "仅仅", "只有", "起码", "至少",
    "至多", "最多", "最少", "前后", "左右", "差不多", "快到", "将满", "整满", "满打",
    "不过", "刚好", "恰好", "正好", "足有", "约莫", "约有", "过去", "往后", "此后",
    "此前", "之前", "之后", "以前", "以后", "后来", "当初", "当年", "今天", "昨天",
    "明天", "今年", "去年", "明年", "大年", "过年", "腊月", "正月", "开春", "入冬",
    "整年", "全年", "半年", "每天", "天天", "整天", "全天", "白天", "半天", "那天",
    "当天", "次日", "隔天", "隔日", "高考", "中考", "期末", "期中", "开学", "放假",
    "毕业", "暑假", "寒假", "除夕", "春节", "国庆", "周末", "每月", "每周", "连熬",
    "失联", "被困", "拘禁", "等待", "苦等", "相伴", "并肩", "分别", "离开", "回来",
})

_NON_NAME_PREFIXES = (
    "距", "离", "整", "足", "逾", "仅", "剩", "耗", "约", "还", "已", "刚",
    "超", "每", "总", "累", "隔", "满", "将", "近", "差", "连",
)


def _looks_like_name(name: str) -> bool:
    """粗筛实体名候选：2-4 字、不含功能字、且非副词/计量/倒计时短语。"""
    if not name or not (2 <= len(name) <= 4):
        return False
    if name in _NON_NAME_EXACT:
        return False
    if name.startswith(_NON_NAME_PREFIXES):
        return False
    return not any(ch in _NAME_STOP_CHARS for ch in name)


# 同一实体 + 数值类别 的抽取模式：捕获 实体名 + 数值 + 单位
# （单位限定为年龄/年份/天数/金额/身高/手机号，避免把普通量词误判为矛盾）
# 实体名用非贪婪匹配，避免把紧随其后的汉字数字吞进名字里。
_NAME_CLS = r'[\u4e00-\u9fff]{2,4}?'
_NUM_CLS = r'(?:[0-9]+|[零〇一二两三四五六七八九十百千]+)'
_GAP_CLS = r'[\s，,、]{0,2}'

AGE_RE = re.compile(r'(' + _NAME_CLS + r')' + _GAP_CLS + r'(' + _NUM_CLS + r')\s*岁')
YEAR_RE = re.compile(r'(' + _NAME_CLS + r')' + _GAP_CLS + r'第?\s*(' + _NUM_CLS + r')\s*年')
DAY_RE = re.compile(r'(' + _NAME_CLS + r')' + _GAP_CLS + r'(' + _NUM_CLS + r')\s*天')
MONEY_RE = re.compile(r'(' + _NAME_CLS + r')' + _GAP_CLS + r'(' + _NUM_CLS + r')\s*[元块]')
HEIGHT_RE = re.compile(r'(' + _NAME_CLS + r')' + _GAP_CLS + r'(' + _NUM_CLS + r')\s*(?:cm|厘米)')
PHONE_RE = re.compile(r'(' + _NAME_CLS + r')' + _GAP_CLS + r'(?:电话|手机|号码|拨打|拨了)?\s*(\d{11})')

# 每个数值类别对应的抽取器与标签
_NUM_PATTERNS = [
    ("age", AGE_RE, "岁"),
    ("year", YEAR_RE, "年"),
    ("day", DAY_RE, "天"),
    ("money", MONEY_RE, "元"),
    ("height", HEIGHT_RE, "厘米"),
    ("phone", PHONE_RE, "手机号"),
]

# 类别名 -> (cat, pat, label) 元组查表，供矛盾信息生成时取 label（避免 dict() 从 3 元组构建崩溃）
_NUM_PATTERN_MAP = {t[0]: t for t in _NUM_PATTERNS}


def _check_number_contradictions(texts: dict) -> list:
    """检测同一实体数值类别在不同章出现互斥取值。

    2026-09-16：同时接受阿拉伯数字与汉字数字；实体名候选经 `_looks_like_name`
    粗筛（剔除「已经不是」「我那时候」这类非人名片段），避免汉字数字放开后误报激增。
    """
    issues = []
    # entity_name -> {类别: {取值(int): 首次出现章号}}
    entity_values = {}
    for ch in sorted(texts.keys()):
        text = texts[ch]
        # label 在下方按 cat 从 _NUM_PATTERN_MAP 权威回查，此处解包仅为对齐三元组
        for cat, pat, _label in _NUM_PATTERNS:
            for name, raw in pat.findall(text):
                name = name.strip()
                if not _looks_like_name(name):
                    continue
                val = _cn_to_int(raw.strip())
                if val is None:
                    continue
                rec = entity_values.setdefault(name, {}).setdefault(cat, {})
                if val not in rec:
                    rec[val] = ch
    for name, cats in entity_values.items():
        for cat, vals in cats.items():
            label = _NUM_PATTERN_MAP[cat][2]
            if len(vals) >= 2:
                # 数值互斥：同一实体同一类别出现 ≥2 个不同取值
                sorted_vals = sorted(vals.items(), key=lambda kv: _chapter_number(kv[1]))
                first_val, first_ch = sorted_vals[0]
                for val, ch in sorted_vals[1:]:
                    issues.append({
                        "type": "number_contradiction",
                        "severity": "high",
                        "chapter": ch,
                        "detail": f"实体「{name}」的{label}在 Ch{first_ch} 为 {first_val}，"
                                  f"Ch{ch} 变为 {val}，疑似矛盾",
                    })
    return issues


# ---------------------------------------------------------------------------
# 2. 时间线矛盾
# ---------------------------------------------------------------------------

# 对白（引号内）与比喻中的时间词不构成叙述时间锚点
_QUOTE_RE = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"')
_SIMILE_TIME_RE = re.compile(
    r'(?:好像|仿佛|如同|像是|似的|像)[^。！？\n]{0,6}?(?:昨天|今天|前天|明天)')

# 句首「第N天」：句中用法（如「哭完以后，第二天仍要起床」）属惯用语，不作锚点
_DAY_ORDINAL_RE = re.compile(
    r'(?:^|[。！？…\n])\s*第\s*([0-9]{1,3}|[零〇一二两三四五六七八九十百千]{1,3})\s*天')
# 同一枚举窗口：两次锚点相距超过该字数，视为不同场景，互不约束
_SAME_SCENE_WINDOW = 1000


def _narration_only(text: str) -> str:
    """剥离引号内对白与比喻中的时间词，只保留叙述骨架。"""
    cleaned = _QUOTE_RE.sub('', text or '')
    return _SIMILE_TIME_RE.sub('', cleaned)


def _extract_day_ordinals(text: str) -> list:
    """抽取「句首第N天」锚点，返回 [(N, 位置)]，按出现顺序。"""
    out = []
    for m in _DAY_ORDINAL_RE.finditer(_narration_only(text)):
        n = _cn_to_int(m.group(1))
        if n:
            out.append((n, m.start()))
    return out


def _check_timeline_contradictions(texts: dict) -> list:
    """章内「第N天」日序单调性检测（2026-09-16 重写）。

    为什么重写：
        旧实现把「昨天/今天/明天」也当作时间锚点，并以**全书不回落的最高水位线**
        逐章比较（`prev_max = max(prev_max, ch_max)`）。结果是：只要书中任意一章
        出现「明天」，此后**任何不含前瞻时间词的章节都会被判「时间线倒退」**。
        在一本 157 章的长篇上实测产生 33 条误报（占 21% 章节），并直接把
        「逻辑合理」维度打到 0 分、连带 QC 判定 FAIL。
        根因是把**相对指代**（昨天/明天是相对于本章当下，不是书内绝对位置）
        当成了**绝对位置**；且不区分对白与比喻。

    现在只保留可证明的信号：
        同一场景窗口（`_SAME_SCENE_WINDOW` 字）内的「句首第N天」日序必须单调。
        例如「第三天…第二天…第三天…」出现在同一段叙述里，即为编号错误。
        句中「第二天」、对白里的时间词、比喻（「好像昨天才见过」）一律不计入。

    Returns:
        list[dict]: issue 列表，type 固定为 `timeline_contradiction`。
    """
    issues = []
    for ch in sorted(texts.keys()):
        seq = _extract_day_ordinals(texts[ch])
        prev_n = prev_pos = None
        for n, pos in seq:
            if n == 1:
                # 「第一天」显式开启一次新的计数，不与之前的日序比较
                prev_n = prev_pos = None
                continue
            if (prev_n is not None and n < prev_n
                    and (pos - prev_pos) <= _SAME_SCENE_WINDOW):
                issues.append({
                    "type": "timeline_contradiction",
                    "severity": "medium",
                    "chapter": ch,
                    "detail": f"同一段叙述内先写「第{prev_n}天」、后写「第{n}天」"
                              f"（相距 {pos - prev_pos} 字），日序疑似编号错误",
                })
            prev_n, prev_pos = n, pos
    return issues


# ---------------------------------------------------------------------------
# 3. 称呼矛盾
# ---------------------------------------------------------------------------

def _check_appellation_contradictions(texts: dict, entities: dict) -> list:
    """复用 entities.json aliases，检测相邻章称呼切换无过渡。"""
    issues = []
    characters = (entities or {}).get("characters", []) if isinstance(entities, dict) else []
    if not characters:
        return issues

    # 构建 name + aliases 的全集（每个可指代该角色的称呼）
    name_aliases = []  # [(canonical_name, [称呼列表])]
    for c in characters:
        if not isinstance(c, dict):
            continue
        name = c.get("name", "")
        if not name:
            continue
        aliases = [a for a in (c.get("aliases", []) or []) if isinstance(a, str) and a]
        all_names = [name] + aliases
        name_aliases.append((name, all_names))

    chapters = sorted(texts.keys())
    # 记录每个角色上一章实际使用的称呼（首个出现者）
    prev_appellation = {}  # canonical_name -> 上一章称呼
    prev_ch = {}           # canonical_name -> 上一章章号
    for ch in chapters:
        text = texts[ch]
        for canonical, all_names in name_aliases:
            # 本章该角色实际出现的称呼（按文中首次出现顺序）
            present = []
            for nm in all_names:
                if nm and nm in text:
                    present.append((text.find(nm), nm))
            if not present:
                continue  # 本章该角色未出场
            present.sort()
            cur_app = present[0][1]
            if canonical in prev_appellation:
                prev_app = prev_appellation[canonical]
                # 相邻章称呼切换且无过渡（两个称呼都非全名：全名↔昵称属正常叙事，不误报）
                if (
                    prev_app != cur_app
                    and prev_app != canonical
                    and cur_app != canonical
                    and ch - prev_ch[canonical] <= 1
                ):
                    issues.append({
                        "type": "appellation_contradiction",
                        "severity": "medium",
                        "chapter": ch,
                        "detail": f"角色「{canonical}」Ch{prev_ch[canonical]} 用「{prev_app}」指代，"
                                  f"Ch{ch} 切换为「{cur_app}」且无过渡，称呼不一致",
                    })
            prev_appellation[canonical] = cur_app
            prev_ch[canonical] = ch
    return issues


# ---------------------------------------------------------------------------
# 4. 状态矛盾（在场/位置/生死）
# ---------------------------------------------------------------------------

DEATH_WORDS = ["死了", "去世", "牺牲", "遇难", "身亡", "丧生", "死亡", "咽气", "断气"]
ALIVE_WORDS = ["出场", "出现", "走来", "说话", "开口", "站起", "坐下", "抬头"]
_DEATH_PROXIMITY = 50  # 死亡词须出现在角色名附近 N 字内才判定该角色死亡
# 「X死了」夸张口语（饿死/累死/忙死…）不是角色死亡——2026-09-18 误报修复
_HYPERBOLE_BEFORE_SI = (
    "饿", "累", "忙", "急", "吓", "笑", "气", "开心", "高兴", "激动",
    "难受", "尴尬", "困", "冷", "热", "晕", "烦", "惨", "笨", "蠢", "傻",
    "想", "爱", "恨", "美", "帅", "甜", "咸", "撑", "疼", "痒",
)
# 死亡主体为亲属/他人时的紧邻前缀（「外婆去世」≠ 名字角色死亡）
_KIN_BEFORE_DEATH_RE = re.compile(
    r'(外婆|外公|爷爷|奶奶|祖父|祖母|父亲|母亲|爸爸|妈妈|爹娘|舅舅|叔叔|姑姑|'
    r'阿姨|姨妈|哥哥|姐姐|弟弟|妹妹|丈夫|妻子|儿子|女儿|老师|同学|朋友|同事)'
    r'(?:的)?\s*(?:去世|死了|死亡|身亡|病逝|牺牲|遇难|丧生|咽气|断气)'
)


def _is_hyperbolic_death(name: str, text: str, death_idx: int, death_word: str) -> bool:
    """判断 death_word 是否为夸张用法（如「我饿死了」），而非角色死亡。"""
    if death_word != "死了" and not death_word.endswith("死了"):
        # 仍检查亲属归属（去世/死亡等）
        pass
    else:
        # 「X死了」：看「死」字前一字是否为夸张程度词
        if death_idx >= 1:
            prev = text[death_idx - 1]
            if prev in _HYPERBOLE_BEFORE_SI:
                return True
        window = text[max(0, death_idx - 8):death_idx]
        if any(h in window for h in _HYPERBOLE_BEFORE_SI):
            return True
    # 死亡事件归属他人（外婆去世…）
    start = max(0, death_idx - 12)
    seg = text[start:death_idx + len(death_word) + 2]
    m = _KIN_BEFORE_DEATH_RE.search(seg)
    if m and name not in m.group(0):
        # 前缀是亲属称谓且不含当前角色名 → 不是该角色死亡
        if not name.startswith(m.group(1)) and m.group(1) not in name:
            return True
    return False


def _name_near_death(name: str, text: str) -> bool:
    """检查角色名附近（±_DEATH_PROXIMITY 字）是否有**真实**死亡词。"""
    m_start = 0
    while True:
        idx = text.find(name, m_start)
        if idx == -1:
            break
        window = text[max(0, idx - _DEATH_PROXIMITY): idx + len(name) + _DEATH_PROXIMITY]
        for d in DEATH_WORDS:
            pos = window.find(d)
            if pos == -1:
                continue
            # 映射回全文下标做夸张检测
            global_pos = max(0, idx - _DEATH_PROXIMITY) + pos
            if _is_hyperbolic_death(name, text, global_pos, d):
                continue
            return True
        m_start = idx + 1
    return False


def _check_state_contradictions(texts: dict, entities: dict) -> list:
    """检测角色生死/在场状态跨章冲突（无闪回标记）。"""
    issues = []
    characters = (entities or {}).get("characters", []) if isinstance(entities, dict) else []
    # 收集可检测的角色名（canonical + aliases）
    role_names = []
    for c in characters:
        if not isinstance(c, dict):
            continue
        name = c.get("name", "")
        if not name:
            continue
        for nm in [name] + [a for a in (c.get("aliases", []) or []) if isinstance(a, str) and a]:
            role_names.append((name, nm))

    chapters = sorted(texts.keys())
    death_ch = {}   # canonical_name -> 首次判定死亡章号
    for ch in chapters:
        text = texts[ch]
        for canonical, nm in role_names:
            if nm not in text:
                continue
            # HIGH：死亡判定改为角色名邻近窗口，不再整章一刀切
            is_death = _name_near_death(nm, text)
            is_flashback = any(m in text for m in FLASHBACK_MARKERS)
            # 该角色死亡章记录
            if is_death and canonical not in death_ch:
                death_ch[canonical] = ch
            # 若此前已判定死亡，本章仍出场且无闪回标记 → 矛盾
            if canonical in death_ch and ch > death_ch[canonical] and not is_flashback:
                # 出场证据：有生命活动词（可选，无则退化为「名字仍出现」）
                alive_evidence = any(a in text for a in ALIVE_WORDS)
                if alive_evidence:
                    issues.append({
                        "type": "state_contradiction",
                        "severity": "critical",
                        "chapter": ch,
                        "detail": f"角色「{canonical}」Ch{death_ch[canonical]} 已判定死亡，"
                                  f"Ch{ch} 却再次出场（无闪回标记），生死状态矛盾",
                    })
    return issues


# ---------------------------------------------------------------------------
# 检测覆盖率报告（2026-09-17 第二轮 Task B / 报告 P2-1）
# ---------------------------------------------------------------------------
# 「0 问题」既可能是「查过且没问题」，也可能是「根本没查」——缺
# settings/entities.json 时称呼/状态矛盾直接跳过，两者在输出里完全一致，
# 最容易误导使用者。logic_coverage() 把「哪些检测项可评估」显式报告出来。
# 纯加性：不参与任何评分、不改变 check_logic 的返回与判定。

# checks 的固定顺序（evaluable / skipped 均按此顺序输出，便于消费方稳定解析）
LOGIC_CHECK_ORDER = ("number", "timeline", "appellation", "state")

_ENTITIES_MISSING_REASON = "缺少 entities.json，称呼/状态矛盾无法检测"
_NO_CHAPTERS_REASON = "无章节文本"


def _entities_have_characters(entities) -> bool:
    """entities 是否为含非空 characters 列表的 dict（称呼/状态检测的前置条件）。"""
    if not isinstance(entities, dict):
        return False
    characters = entities.get("characters")
    return isinstance(characters, list) and bool(characters)


def logic_coverage(texts: dict, entities: dict = None) -> dict:
    """返回各检测项的「是否可评估」信息，用于区分「0 问题」与「没检查」。

    判定规则（与 check_logic 的实际执行分支一致）：
      - number / timeline：只要 texts 非空即可评估 → True；
      - appellation / state：需要 entities 为 dict 且 ``entities["characters"]``
        为非空列表 → 否则 False；
      - texts 为空：chapters=0，四项全 False，skipped_reason="无章节文本"。

    Args:
        texts: {章号:int -> 文本:str}（空值条目与 check_logic 同口径忽略）。
        entities: entities.json 解析结果（可选）。

    Returns:
        dict: 固定结构
            {"entities_loaded": bool, "chapters": int,
             "checks": {"number": bool, "timeline": bool,
                        "appellation": bool, "state": bool},
             "evaluable": [...], "skipped": [...], "skipped_reason": str}
            evaluable / skipped 按 ``LOGIC_CHECK_ORDER`` 固定顺序给出；
            skipped 为空时 skipped_reason 为 ""。
    """
    texts = {int(k): v for k, v in (texts or {}).items() if v}
    has_chapters = bool(texts)
    entities_loaded = _entities_have_characters(entities)

    checks = {
        "number": has_chapters,
        "timeline": has_chapters,
        "appellation": has_chapters and entities_loaded,
        "state": has_chapters and entities_loaded,
    }
    evaluable = [k for k in LOGIC_CHECK_ORDER if checks[k]]
    skipped = [k for k in LOGIC_CHECK_ORDER if not checks[k]]
    if not has_chapters:
        skipped_reason = _NO_CHAPTERS_REASON
    elif skipped:
        skipped_reason = _ENTITIES_MISSING_REASON
    else:
        skipped_reason = ""

    return {
        "entities_loaded": entities_loaded,
        "chapters": len(texts),
        "checks": checks,
        "evaluable": evaluable,
        "skipped": skipped,
        "skipped_reason": skipped_reason,
    }


def _format_coverage_warning(coverage: dict) -> str:
    """把覆盖率信息格式化为一行「⚠ 未评估: …（原因：…）」（skipped 为空返回 ""）。"""
    skipped = coverage.get("skipped") or []
    if not skipped:
        return ""
    return (f"⚠ 未评估: {'、'.join(skipped)}"
            f"（原因：{coverage.get('skipped_reason', '')}）")


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def check_logic(texts: dict, entities: dict = None, llm_hook=None) -> list:
    """逻辑合理性检测，返回 issue 列表。

    Args:
        texts: {章号:int -> 文本:str}。章号建议用正整数。
        entities: entities.json 解析结果（可选）。含 characters[].aliases 供称呼/
                  状态检测复用。缺失时仅做数字/时间线两类检测。
        llm_hook: Optional[Callable[[list[dict]], list[dict]]]，默认 None（纯算法）。
                  非 None 时对第一层检测结果做「LLM 因果合理性二次判定」：
                  入参为第一层完整 issue 列表，出参为过滤后 issue 列表。
                  若 llm_hook 抛异常，则捕获并回退返回纯算法结果（双保险）。

    Returns:
        list[dict]: issue 列表，每项 {"type", "severity", "chapter", "detail"}。
    """
    texts = {int(k): v for k, v in (texts or {}).items() if v}
    if not texts:
        return []

    issues = []
    issues.extend(_check_number_contradictions(texts))
    issues.extend(_check_timeline_contradictions(texts))
    if entities:
        issues.extend(_check_appellation_contradictions(texts, entities))
        issues.extend(_check_state_contradictions(texts, entities))

    # 第二层：LLM 因果合理性二次判定（仅当显式传入 callable 时启用）
    if llm_hook is not None:
        try:
            issues = llm_hook(issues)
        except Exception:
            # 防御兜底：即使传入的 hook 不健壮，也绝不让异常冒泡，回退纯算法结果
            pass
    return issues


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="逻辑合理性纯算法检测")
    ap.add_argument("source", help="novel_dir 或章节目录或单章 txt")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    source = Path(args.source)
    try:
        texts = _load_texts(source)
    except (OSError, UnicodeError, chapter_loader.ChapterLoadError) as exc:
        # 章节加载失败（同章号冲突/读取失败）：输出错误并非零退出，不静默产出空结果
        print(f"[X] {exc}", file=sys.stderr)
        return 1
    if not texts:
        print("[X] 未找到章节文件", file=sys.stderr)
        return 1
    entities = load_entities(source)
    issues = check_logic(texts, entities)
    coverage = logic_coverage(texts, entities)

    if args.json:
        print(json.dumps({"total_chapters": len(texts), "total_issues": len(issues),
                          "issues": issues, "coverage": coverage},
                         ensure_ascii=False, indent=2))
    else:
        print(f"逻辑合理性检测: {len(texts)} 章 / {len(issues)} 问题")
        print("=" * 50)
        for it in issues:
            icon = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}.get(it["severity"], "⚪")
            print(f"  {icon} [{it['severity']}] Ch{it['chapter']}: {it['detail']}")
        warning = _format_coverage_warning(coverage)
        if warning:
            print(warning)
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
