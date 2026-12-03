"""写作增值功能服务层（v2.0.2）：大纲 / 人物卡 / 灵感便签 / 码字统计 / 导出。

分层边界：
- 只经 ``gui.db`` 触碰 SQLite（本模块不直接 import sqlite3）。
- 章节文件只读 ``config.NOVEL_DIR/<project>/chapters/arc-N/chapter-NNN.txt``
  （与 writing_service / scripts/write.py 的落盘约定一致）。
- 项目名校验与 writing_service._sanitize_project 同规则（防路径穿越），
  此处独立实现以避免跨模块私函数耦合。
"""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
import uuid
import xml.sax.saxutils
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config, db, engine_adapter
from .logging_setup import get_logger
from .services import ServiceError

_log = get_logger("writing_extra")

def _clamp_int_range(raw: Any, field: str, default: int = 10) -> int:
    """Clamp integer param to [3,20] with strict validation.

    - None → default (10)
    - bool → 400 (explicit reject)
    - else try int(raw); on ValueError/TypeError → 400
    - then clamp to [3,20]
    """
    if raw is None:
        n = default
    else:
        if isinstance(raw, bool):
            raise ServiceError(f"{field} 必须为 3..20 的整数", 400)
        try:
            n = int(raw)
        except (ValueError, TypeError) as exc:
            raise ServiceError(f"{field} 必须为 3..20 的整数", 400) from exc
    return max(3, min(20, n))



_WS_RE = re.compile(r"\s+")
# XML 1.0 合法字符过滤：剔除 \x00-\x08, \x0b, \x0c, \x0e-\x1f, \ufffe, \uffff 等非法控制字符
_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _escape_xml(text: str) -> str:
    """过滤 XML 1.0 非法字符与孤立代理字符，并转义实体字符 (&, <, >, ", ')。"""
    if not text:
        return ""
    cleaned = _ILLEGAL_XML_CHARS_RE.sub("", text)
    # 孤立代理（U+D800–U+DFFF）必须在 escape 之前剔掉：saxutils.escape 不做
    # 编码检查，产出的字符串到序列化阶段才炸（surrogates not allowed），
    # 那时已无从定位是哪一章（2026-11-05）。
    cleaned = re.sub(r"[\ud800-\udfff]", "", cleaned)
    return xml.sax.saxutils.escape(cleaned, {'"': "&quot;", "'": "&apos;"})


_OUTLINE_KINDS = frozenset({"volume", "chapter"})
_OUTLINE_STATUSES = frozenset({"planned", "writing", "done"})


def count_words(text: str) -> int:
    """中文网文字数：去掉全部空白字符后的字符数。"""
    if not text:
        return 0
    return len(_WS_RE.sub("", text))


# CJK 统一表意文字及扩展区、兼容字、假名、谚文
_CJK_CHAR_RE = re.compile(
    r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]"
)
# 英文/西文独立单词（支持中划线连词如 state-of-the-art，撇号缩写如 it's, don't）
_EN_WORD_RE = re.compile(r"\b[a-zA-Z0-9]+(?:[-'][a-zA-Z0-9]+)*\b")


def export_word_count(text: str) -> int:
    """导出字数口径（**所有导出格式必须共用**）。

    2026-12-01 实测缺陷：同一本书导出 txt 报 187,027 字、md/docx 报 187,015、
    shunn 只报 165,013。原因是各导出器用了两套统计：
    - ``count_words``：去空白后的全部字符数（含标点）= 中文网文/番茄起点惯例
    - ``count_words_i18n(auto)``：CJK 字符数 + 西文单词数（**不含标点**）

    用户在导出面板看到的"字数"会随格式跳变，误以为导出丢了内容。
    现在统一：
    - 中文作品按网文惯例（去空白字符数）
    - 西文作品按单词数

    判断依据是文本主导语言，与 ``export_project_epub`` 原有逻辑一致。
    """
    stats = count_words_i18n(text, mode="auto")
    if stats.get("primary_language") == "en":
        return int(stats.get("en_words") or 0)
    return count_words(text)


def count_words_i18n(text: str, mode: str = "auto") -> dict[str, Any]:
    """多语言 / 跨语种自适应字数与阅读时长统计引擎（Exoscribe 双语核心底座）。

    参数:
        text: 待统计文本。
        mode: 统计模式。
            - "auto": 默认自适应混合模式。CJK 按单字计，西文按单词正则切分计词数，
                      总数 = CJK 字符数 + 西文单词数。
            - "zh" / "cjk": 中文网文传统口径，全等同于 ``count_words(text)``（去空白字符数）。
            - "en": 纯西文统计口径，仅提取有效西文单词数。

    返回:
        dict:
            - total: int, 选定口径下的总字数/词数。
            - cjk_chars: int, 文本包含的 CJK 字符数。
            - en_words: int, 文本包含的英文/西文单词数。
            - reading_time_minutes: float, 预估阅读耗时（分钟，保留 1 位小数；中文 400 字/分，英文 220 词/分）。
            - primary_language: str, 主导语言 ("zh" | "en" | "unknown")。
    """
    if not text or not isinstance(text, str):
        return {
            "total": 0,
            "cjk_chars": 0,
            "en_words": 0,
            "reading_time_minutes": 0.0,
            "primary_language": "unknown",
        }

    cjk_matches = _CJK_CHAR_RE.findall(text)
    cjk_count = len(cjk_matches)
    en_matches = _EN_WORD_RE.findall(text)
    en_count = len(en_matches)

    # 确定主导语言
    if cjk_count == 0 and en_count == 0:
        primary_lang = "unknown"
    elif cjk_count >= en_count:
        primary_lang = "zh"
    else:
        primary_lang = "en"

    normalized_mode = (mode or "auto").strip().lower()
    if normalized_mode in ("zh", "cjk"):
        total = count_words(text)
        mins = total / 400.0
    elif normalized_mode == "en":
        total = en_count
        mins = en_count / 220.0
    else:  # auto
        total = cjk_count + en_count
        mins = (cjk_count / 400.0) + (en_count / 220.0)

    # 预估阅读时间归一化：有文本时最小 0.1 分钟（约 6 秒），无内容则 0.0
    if total > 0:
        reading_time = round(mins, 1)
        if reading_time == 0.0:
            reading_time = 0.1
    else:
        reading_time = 0.0

    return {
        "total": total,
        "cjk_chars": cjk_count,
        "en_words": en_count,
        "reading_time_minutes": reading_time,
        "primary_language": primary_lang,
    }


# ---------------------------------------------------------------------------
# 章节张力与黄金三章情绪波形动态分析模型（Tension & Emotion Wave Model）
# ---------------------------------------------------------------------------

_CONFLICT_KEYWORDS = frozenset({
    "生死", "性命", "杀", "斩", "死", "亡", "血", "逃", "截杀", "绝境", "毁灭", "危机",
    "暴怒", "轰", "爆", "崩", "撕裂", "剧毒", "敌", "剑芒", "枪声", "炸裂", "重伤",
    "断臂", "倒塌", "杀机", "狂暴", "破裂", "刺穿", "震颤", "怒吼", "咆哮", "搏杀",
    "陷阱", "阴谋", "绝望", "灭门", "血泊", "伏击", "反扑", "突变", "死绝", "屠戮",
})

_EMOTION_TENSION_KEYWORDS = frozenset({
    "冷汗", "窒息", "心脏狂跳", "剧痛", "发麻", "颤抖", "瞳孔紧缩", "目眦欲裂", "咬牙",
    "倒吸一口凉气", "紧绷", "煞白", "狂跳", "冷笑", "杀意", "惊恐", "骇然", "惨白",
    "青筋暴起", "汗毛倒竖", "惊悚", "心惊肉跳", "毛骨悚然", "慌乱", "狂怒", "暴躁",
})

_CONFRONTATION_DIALOGUE_KEYWORDS = frozenset({
    "你敢", "凭什么", "找死", "休想", "住手", "滚", "闭嘴", "为何", "不可", "绝不",
    "狂妄", "放肆", "纳命来", "受死", "交出来", "妄想", "谁给你的胆子", "饶命",
})

_BENCHMARK_PROFILES: dict[str, list[int]] = {
    # 经典起承转合黄金波形（开局抓人、中段铺垫蓄势、后段高潮爆发、末尾强留白）
    "classic": [35, 45, 52, 68, 60, 82, 92, 70, 86, 95],
    # 黄金三秒强入局波形（开篇即极端生死/悬疑危机，高压推行）
    "fast_hook": [82, 88, 65, 70, 75, 82, 90, 78, 88, 96],
    # 稳健发育层层递进波形（凡人流/修真升级，节奏厚重扎实）
    "steady": [25, 32, 42, 52, 62, 72, 82, 90, 95, 75],
    # 极限压抑逆袭反杀波形（退婚/受辱/逆袭，先抑后扬大爆发）
    "face_slap": [30, 22, 18, 28, 48, 65, 88, 96, 98, 75],
}

_BENCHMARK_NAMES = {
    "classic": "经典起承转合标杆",
    "fast_hook": "黄金三秒强入局标杆",
    "steady": "稳健递进厚积薄发标杆",
    "face_slap": "极限压抑逆袭打脸标杆",
}

_GOLDEN_THREE_BENCHMARK_PROFILES: dict[str, list[list[int]]] = {
    # 经典商业递进三章标杆（第1章抓人留钩，第2章承接发酵防塌陷，第3章爆发首卷高潮）
    "classic": [
        [45, 55, 62, 70, 65, 58, 68, 75, 82, 88],
        [65, 60, 55, 68, 72, 78, 75, 82, 85, 86],
        [70, 75, 80, 85, 90, 95, 92, 88, 92, 96],
    ],
    # 升级爽文逆袭打脸标杆（第1章低谷压抑退婚，第2章金手指激活底牌展现，第3章首次正面反打碾压打脸）
    "upgrade_shuangwen": [
        [50, 40, 35, 30, 45, 60, 68, 75, 82, 88],
        [70, 65, 60, 68, 75, 80, 84, 86, 88, 90],
        [75, 82, 88, 92, 96, 98, 94, 90, 93, 97],
    ],
    # 快穿生死时速高压标杆（第1章生死线逃亡，第2章紧迫博弈背水一战，第3章绝地反转引爆连环反杀）
    "fast_hook": [
        [85, 90, 82, 78, 80, 85, 88, 85, 90, 95],
        [75, 70, 75, 80, 85, 88, 85, 88, 90, 92],
        [80, 85, 90, 92, 95, 98, 95, 90, 94, 98],
    ],
    # 悬疑无限流惊悚标杆（第1章诡异异象初探，第2章规则博弈人心险恶，第3章生死反抗毛骨悚然断章）
    "suspense_mystery": [
        [60, 65, 70, 75, 68, 72, 80, 85, 88, 92],
        [72, 70, 74, 78, 82, 85, 82, 86, 88, 90],
        [78, 82, 86, 90, 94, 96, 92, 88, 92, 98],
    ],
}
_GOLDEN_THREE_BENCHMARKS = _GOLDEN_THREE_BENCHMARK_PROFILES

_GOLDEN_THREE_BENCHMARK_NAMES: dict[str, str] = {
    "classic": "经典商业递进三章标杆",
    "upgrade_shuangwen": "升级爽文逆袭打脸标杆",
    "fast_hook": "快穿生死时速高压标杆",
    "suspense_mystery": "悬疑无限流惊悚标杆",
}

_DEFAULT_10_LABELS = [
    "开端 (0-10%)", "伏笔 (10-20%)", "微冲突 (20-30%)", "试探 (30-40%)", "积蓄 (40-50%)",
    "爆发 (50-60%)", "高潮 (60-70%)", "喘息 (70-80%)", "反扑 (80-90%)", "收束 (90-100%)",
]


def _resample_curve(profile: list[int], target_len: int) -> list[int]:
    """对标杆曲线进行线性重采样，自适应目标分段数量。"""
    if target_len == len(profile):
        return list(profile)
    res: list[int] = []
    n = len(profile)
    for i in range(target_len):
        pos = i * (n - 1) / max(target_len - 1, 1)
        low = int(pos)
        high = min(low + 1, n - 1)
        weight = pos - low
        val = int(round(profile[low] * (1 - weight) + profile[high] * weight))
        res.append(max(0, min(100, val)))
    return res


def _split_into_segments(text: str, n: int) -> list[str]:
    """将篇章文本均分为 n 段，优先在换行与句尾标点处安全切分。"""
    clean_text = text.strip()
    if not clean_text:
        return [""] * n
    total_len = len(clean_text)
    if total_len <= n:
        return [clean_text[i:i + 1] for i in range(total_len)] + [""] * (n - total_len)

    step = total_len / n
    segments: list[str] = []
    prev_idx = 0
    for i in range(1, n):
        target_idx = int(round(i * step))
        search_start = max(prev_idx + 1, target_idx - 60)
        search_end = min(total_len - 1, target_idx + 60)
        window = clean_text[search_start:search_end]
        cut_candidates = [
            m.start() + search_start + 1
            for m in re.finditer(r"[\n。！？!?]", window)
        ]
        if cut_candidates:
            best_cut = min(cut_candidates, key=lambda pos: abs(pos - target_idx))
            if best_cut <= prev_idx or best_cut >= total_len:
                best_cut = target_idx
        else:
            best_cut = target_idx
        segments.append(clean_text[prev_idx:best_cut].strip())
        prev_idx = best_cut
    segments.append(clean_text[prev_idx:].strip())
    return segments


def _calculate_segment_tension(seg_text: str) -> int:
    """计算单个文本切片的张力指数（15-98 分区间）。"""
    if not seg_text or not seg_text.strip():
        return 20

    c = len(_WS_RE.sub("", seg_text))
    if c == 0:
        return 20

    # 1. 句子节奏与长短句爆发
    sentences = engine_adapter.split_sentences(seg_text)
    s_count = max(len(sentences), 1)
    avg_len = c / s_count

    pace_bonus = 0.0
    if avg_len < 12:
        pace_bonus = 10.0
    elif avg_len < 18:
        pace_bonus = 5.0
    elif avg_len > 35:
        pace_bonus = -8.0

    # 2. 感叹号与语气符号密集度
    exc_count = seg_text.count("！") + seg_text.count("!") + seg_text.count("？") + seg_text.count("?")
    exc_density = (exc_count / c) * 500
    punctuation_boost = min(15.0, exc_density * 6.0)

    # 3. 词汇特征命中
    conflict_hits = sum(seg_text.count(w) for w in _CONFLICT_KEYWORDS)
    emotion_hits = sum(seg_text.count(w) for w in _EMOTION_TENSION_KEYWORDS)
    dialogue_hits = sum(seg_text.count(w) for w in _CONFRONTATION_DIALOGUE_KEYWORDS)

    conflict_score = (conflict_hits / c) * 500 * 8.0
    emotion_score = (emotion_hits / c) * 500 * 7.0
    dialogue_score = (dialogue_hits / c) * 500 * 6.0

    has_tension_signal = (conflict_hits + emotion_hits + dialogue_hits + exc_count) > 0
    if not has_tension_signal:
        effective_pace = min(0.0, pace_bonus)
        raw_tension = 22.0 + effective_pace
    else:
        raw_tension = 35.0 + pace_bonus + punctuation_boost + conflict_score + emotion_score + dialogue_score
    return max(15, min(98, int(round(raw_tension))))


def analyze_tension_curve(
    text: str,
    benchmark: str = "classic",
    segments_count: int = 10,
) -> dict[str, Any]:
    """基于网文张力数学模型分析章节情绪张力起伏波形，并与神作标杆曲线比对。"""
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)

    # 限制切片数量范围在 3 到 20 之间
    n = _clamp_int_range(segments_count, "segments_count")

    # 规范化标杆类型（严格校验：未知 benchmark 必须 400 而非静默回退）
    if not isinstance(benchmark, str):
        raise ServiceError("benchmark 必须为字符串", 400)
    bm_key = benchmark.strip().lower()
    if bm_key not in _BENCHMARK_PROFILES:
        raise ServiceError(f"未知 benchmark: {bm_key}", 400)
    raw_bm_profile = _BENCHMARK_PROFILES[bm_key]
    benchmark_curve = _resample_curve(raw_bm_profile, n)
    bm_name = _BENCHMARK_NAMES.get(bm_key, "经典起承转合标杆")

    # 构建分段标签
    if n == 10:
        labels = list(_DEFAULT_10_LABELS)
    else:
        labels = [f"第{i + 1}段 ({int(round(i * 100 / n))}-{int(round((i + 1) * 100 / n))}%)" for i in range(n)]

    if not text.strip():
        return {
            "segments": labels,
            "tension_curve": [0] * n,
            "benchmark_curve": benchmark_curve,
            "benchmark_name": bm_name,
            "climax_index": 0,
            "climax_segment": labels[0],
            "max_tension": 0,
            "avg_tension": 0.0,
            "tension_variance": 0.0,
            "benchmark_alignment_score": 0,
            "flat_zones": [],
            "pacing_feedback": ["文本内容为空，无法计算张力曲线与节奏节拍。"],
        }

    # 切分文本段落并计算张力
    segments_text = _split_into_segments(text, n)
    tension_curve = [_calculate_segment_tension(seg) for seg in segments_text]

    # 极值与统计指标
    climax_idx = max(range(n), key=lambda i: tension_curve[i])
    max_t = tension_curve[climax_idx]
    avg_t = round(sum(tension_curve) / n, 1)
    variance = round((sum((t - avg_t) ** 2 for t in tension_curve) / n) ** 0.5, 1)

    # 平淡期检测（张力 < 35 且相邻仍 < 35）
    flat_zones = []
    for i, t in enumerate(tension_curve):
        is_flat = t < 35 and (
            (i > 0 and tension_curve[i - 1] < 35) or
            (i < n - 1 and tension_curve[i + 1] < 35)
        )
        if is_flat:
            flat_zones.append({
                "segment_index": i,
                "label": labels[i],
                "tension": t,
            })

    # 标杆拟合度得分 (100 - mean_absolute_error)
    diffs = [abs(t - b) for t, b in zip(tension_curve, benchmark_curve, strict=False)]
    mean_diff = sum(diffs) / len(diffs) if diffs else 0
    alignment_score = max(0, min(100, int(round(100 - mean_diff))))

    # 智能策展编辑建议反馈
    feedback: list[str] = []

    # 1. 开篇入局评价
    first_t = tension_curve[0]
    if first_t >= 65:
        feedback.append(f"【黄金开局】开篇第 1 段张力达 {first_t} 分，危机与冲突前置，具备出色的黄金三秒抓人效应。")
    elif first_t < 38:
        feedback.append(f"【开局平缓】开篇第 1 段张力为 {first_t} 分，起笔较为平静。若为商业网络小说连载首章，建议适度前置微冲突或悬念钩子。")

    # 2. 高潮位置评价
    if climax_idx in (n - 4, n - 3, n - 2, n - 1):
        feedback.append(f"【节奏合拍】全章最高潮出现在第 {climax_idx + 1} 段（{labels[climax_idx]}，张力 {max_t} 分），处于后半程蓄势爆发黄金区间。")
    elif climax_idx <= 1:
        feedback.append(f"【高潮前置】全章最高潮极度靠前（第 {climax_idx + 1} 段，张力 {max_t} 分），后半段若缺乏次级冲突承接，容易给读者造成'高开低走'之感。")

    # 3. 平淡期警戒
    if flat_zones:
        flat_labels = "、".join(z["label"].split()[0] for z in flat_zones[:3])
        feedback.append(f"【平淡区间】检测到 {len(flat_zones)} 处低张力连续平推区间（如 {flat_labels}），读者易产生疲倦，建议穿插环境压迫、人物机锋或暗线情报。")

    # 4. 动态波形跨度
    if variance < 8.0:
        feedback.append(f"【张力平稳】全章张力波动幅度较小（起伏标准差 {variance}），波峰与波谷对比不够鲜明，建议拉大'抑'与'扬'的反差。")
    else:
        feedback.append(f"【起伏鲜明】全章情绪张力波动起伏鲜明（起伏标准差 {variance}），具有清晰的起承转合层次。")

    return {
        "segments": labels,
        "tension_curve": tension_curve,
        "benchmark_curve": benchmark_curve,
        "benchmark_name": bm_name,
        "climax_index": climax_idx,
        "climax_segment": labels[climax_idx],
        "max_tension": max_t,
        "avg_tension": avg_t,
        "tension_variance": variance,
        "benchmark_alignment_score": alignment_score,
        "flat_zones": flat_zones,
        "pacing_feedback": feedback,
    }


def analyze_golden_three_tension(
    chapters: list[str],
    benchmark: str = "classic",
    points_per_chapter: int = 10,
) -> dict[str, Any]:
    """多章黄金三章张力曲线重叠比对引擎（Multi-Chapter Golden Three Tension Comparator）。

    支持对前三章（或任意多章）文本进行细粒度情绪张力计算，
    比对神作标杆曲线，检测中段失速、首章钩子、断章力度与跨章过渡断崖。
    """
    if not isinstance(chapters, (list, tuple)):
        raise ServiceError("chapters 必须为非空字符串列表", 400)
    if len(chapters) == 0:
        raise ServiceError("chapters 必须为非空字符串列表", 400)
    for idx, ch in enumerate(chapters):
        if not isinstance(ch, str):
            raise ServiceError(f"第 {idx + 1} 章内容必须为字符串", 400)

    # 规范化点数与标杆（严格校验：未知 benchmark 必须 400 而非静默回退）
    pts = _clamp_int_range(points_per_chapter, "points_per_chapter")
    if not isinstance(benchmark, str):
        raise ServiceError("benchmark 必须为字符串", 400)
    bm_key = benchmark.strip().lower()
    if bm_key not in _GOLDEN_THREE_BENCHMARK_PROFILES:
        raise ServiceError(f"未知 benchmark: {bm_key}", 400)
    bm_templates = _GOLDEN_THREE_BENCHMARK_PROFILES[bm_key]
    bm_name = _GOLDEN_THREE_BENCHMARK_NAMES.get(bm_key, "经典商业递进三章标杆")

    total_chapters = len(chapters)
    chapters_metrics: list[dict[str, Any]] = []

    for i, ch_text in enumerate(chapters):
        ch_num = i + 1
        clean_text = ch_text.strip()
        char_count = len(_WS_RE.sub("", ch_text))

        # 获取当前章对应的标杆模板
        tpl = bm_templates[min(i, len(bm_templates) - 1)]
        bm_curve = _resample_curve(tpl, pts)

        # 构建本章分段标签
        labels = [f"第{ch_num}章第{p + 1}段 ({int(round(p * 100 / pts))}-{int(round((p + 1) * 100 / pts))}%)" for p in range(pts)]

        if not clean_text:
            ch_curve = [0] * pts
            max_t = 0
            avg_t = 0.0
            variance = 0.0
            climax_idx = 0
            opening_score = 0
            hook_score = 0
            flat_zones: list[dict[str, Any]] = []
            verdict = "章节为空"
        else:
            segments = _split_into_segments(clean_text, pts)
            ch_curve = [_calculate_segment_tension(s) for s in segments]
            climax_idx = max(range(pts), key=lambda idx: ch_curve[idx])
            max_t = ch_curve[climax_idx]
            avg_t = round(sum(ch_curve) / pts, 1)
            variance = round((sum((t - avg_t) ** 2 for t in ch_curve) / pts) ** 0.5, 1)
            opening_score = ch_curve[0]
            hook_score = ch_curve[-1]

            flat_zones = []
            for p, t in enumerate(ch_curve):
                if t < 35 and ((p > 0 and ch_curve[p - 1] < 35) or (p < pts - 1 and ch_curve[p + 1] < 35)):
                    flat_zones.append({
                        "segment_index": p,
                        "label": labels[p],
                        "tension": t,
                    })

            # 单章评价
            if i == 0:
                if opening_score >= 60 and hook_score >= 65:
                    verdict = "黄金开局，首尾张力强劲"
                elif hook_score < 40:
                    verdict = "开篇平缓，章尾断章钩子偏弱"
                else:
                    verdict = "开篇及格，节奏平稳"
            elif i == 1:
                if avg_t >= 50 and max_t >= 65:
                    verdict = "承接有力，防失速良好"
                elif avg_t < 38:
                    verdict = "中段失速，存在跳读弃书风险"
                else:
                    verdict = "过渡平稳，张力均衡"
            elif i == 2:
                if max_t >= 80 and hook_score >= 70:
                    verdict = "首轮高潮爆发充分，断章吸睛"
                elif max_t < 60:
                    verdict = "高潮力度偏弱，反差爽点不足"
                else:
                    verdict = "首卷收束及格"
            else:
                verdict = "后续连载推进"

        chapters_metrics.append({
            "chapter_index": ch_num,
            "char_count": char_count,
            "segments": labels,
            "tension_curve": ch_curve,
            "benchmark_curve": bm_curve,
            "max_tension": max_t,
            "avg_tension": avg_t,
            "tension_variance": variance,
            "climax_index": climax_idx,
            "climax_segment": labels[climax_idx],
            "opening_score": opening_score,
            "hook_score": hook_score,
            "flat_zones": flat_zones,
            "chapter_verdict": verdict,
        })

    # 跨章连接过渡 (Handoffs)
    handoffs: list[dict[str, Any]] = []
    has_cliff_drop = False
    for i in range(total_chapters - 1):
        c1 = chapters_metrics[i]
        c2 = chapters_metrics[i + 1]
        end_t = c1["hook_score"]
        start_t = c2["opening_score"]
        drop = end_t - start_t
        if drop > 35:
            status = "CLIFF_DROP"
            comment = f"第 {i + 1} 章末尾张力 ({end_t}) 至第 {i + 2} 章开头 ({start_t}) 骤降 {drop} 分，存在断崖失速风险，读者容易在此处弃读。"
            has_cliff_drop = True
        elif drop < -30:
            status = "SUDDEN_JUMP"
            comment = f"第 {i + 1} 章至第 {i + 2} 章张力骤增 {-drop} 分，开局极度紧迫，注意铺垫前置逻辑。"
        elif end_t < 40:
            status = "WEAK_HOOK"
            comment = f"第 {i + 1} 章章末张力仅为 {end_t} 分，断章缺乏足够追读勾连，读者翻页意愿可能偏低。"
        else:
            status = "SMOOTH"
            comment = f"第 {i + 1} 章至第 {i + 2} 章张力承接自然（落差 {drop} 分），具有良好的连续追读节奏。"

        handoffs.append({
            "from_chapter": i + 1,
            "to_chapter": i + 2,
            "end_tension": end_t,
            "start_tension": start_t,
            "drop": drop,
            "status": status,
            "comment": comment,
        })

    # 全局联合曲线
    combined_curve: list[int] = []
    combined_benchmark: list[int] = []
    for cm in chapters_metrics:
        combined_curve.extend(cm["tension_curve"])
        combined_benchmark.extend(cm["benchmark_curve"])

    diffs = [abs(t - b) for t, b in zip(combined_curve, combined_benchmark, strict=False)]
    mean_diff = sum(diffs) / len(diffs) if diffs else 0
    alignment_score = max(0, min(100, int(round(100 - mean_diff))))

    # 全局高潮
    if combined_curve and max(combined_curve) > 0:
        global_max_idx = max(range(len(combined_curve)), key=lambda idx: combined_curve[idx])
        global_max_tension = combined_curve[global_max_idx]
        global_climax_chapter = (global_max_idx // pts) + 1
        global_climax_segment = (global_max_idx % pts) + 1
    else:
        global_max_tension = 0
        global_climax_chapter = 1
        global_climax_segment = 1

    # 综合裁决判定
    all_flat = all(cm["avg_tension"] < 38 for cm in chapters_metrics)
    if has_cliff_drop:
        overall_verdict = "WARNING_DROP"
        verdict_title = "黄金三章成色：警惕中段失速 (跨章存在落差过大塌陷)"
    elif all_flat or global_max_tension < 50:
        overall_verdict = "WARNING_FLAT"
        verdict_title = "黄金三章成色：整体偏平缓 (缺乏强冲突与首轮高潮)"
    elif alignment_score >= 75 and global_max_tension >= 75:
        overall_verdict = "EXCELLENT"
        verdict_title = "黄金三章成色：极佳 (高留存潜力，起承转合鲜明)"
    elif alignment_score >= 60:
        overall_verdict = "GOOD"
        verdict_title = "黄金三章成色：良好 (节奏达标，局部可微调)"
    else:
        overall_verdict = "FAIR"
        verdict_title = "黄金三章成色：及格 (建议根据标杆针对性优化)"

    # 最后一章断章钩子评价
    last_hook = chapters_metrics[-1]["hook_score"]
    if last_hook >= 80:
        cliffhanger_rating = "STRONG"
    elif last_hook >= 50:
        cliffhanger_rating = "MODERATE"
    else:
        cliffhanger_rating = "WEAK"

    # 生成修改建议
    recommendations: list[str] = []
    if chapters_metrics[0]["opening_score"] < 40:
        recommendations.append(
            f"【首章开局抓人】第 1 章前 10% 张力较低（{chapters_metrics[0]['opening_score']} 分），商业网文读者前三千字极易弃读，建议在开篇 500 字内迅速抛出核心困境或强设定钩子。"
        )
    if chapters_metrics[0]["hook_score"] < 45:
        recommendations.append(
            f"【首章断章钩子】第 1 章末尾情绪回落明显（{chapters_metrics[0]['hook_score']} 分），缺乏'引而不发'的悬念，建议在章末卡在危机触发或关键人物登场的瞬间。"
        )
    if total_chapters >= 2 and chapters_metrics[1]["avg_tension"] < 40:
        recommendations.append(
            f"【第二章防失速】第 2 章整章平均张力偏低（{chapters_metrics[1]['avg_tension']} 分），网文常有'第二章弃书潮'，应避免在此处长篇大论介绍背景设定，建议借事件冲突带出金手指与世界观。"
        )
    if has_cliff_drop:
        recommendations.append(
            "【跨章断崖失速】检测到跨章张力骤降超过 35 分，前一章好不容易调动起的情绪在下一章开头被泼冷水，建议平滑过渡或直接承接上一章悬念。"
        )
    if total_chapters >= 3 and chapters_metrics[2]["max_tension"] < 70:
        recommendations.append(
            f"【第三章首轮高潮】第 3 章峰值张力未达 70 分（实测 {chapters_metrics[2]['max_tension']} 分），首卷未能形成第一个小高潮闭环，建议强化反派施压与主角正面破局/反击爽感。"
        )
    total_flat_count = sum(len(cm["flat_zones"]) for cm in chapters_metrics)
    if total_flat_count >= 3:
        recommendations.append(
            f"【多处平推注水】全篇检测到 {total_flat_count} 处连续平淡区间，建议压缩日常寒暄或纯说明性文段，提升信息密度。"
        )
    if cliffhanger_rating == "WEAK":
        recommendations.append(
            f"【末尾断章乏力】黄金三章终局张力仅 {last_hook} 分，难以吸引读者继续付费订阅或加入书架，建议章末设置'致命悬念'或'重大转折'。"
        )
    if alignment_score >= 80 and not recommendations:
        recommendations.append(
            f"【标杆拟合优异】三章节奏推进与【{bm_name}】高度契合（拟合度 {alignment_score}%），情绪蓄势、矛盾递进与高潮释放层次分明。"
        )

    return {
        "benchmark": bm_key,
        "benchmark_name": bm_name,
        "points_per_chapter": pts,
        "total_chapters": total_chapters,
        "total_chars": sum(cm["char_count"] for cm in chapters_metrics),
        "chapters_metrics": chapters_metrics,
        "handoffs": handoffs,
        "combined_curve": combined_curve,
        "combined_benchmark_curve": combined_benchmark,
        "combined_alignment_score": alignment_score,
        "global_climax": {
            "chapter_index": global_climax_chapter,
            "segment_index": global_climax_segment,
            "max_tension": global_max_tension,
        },
        "verdict": overall_verdict,
        "verdict_title": verdict_title,
        "cliffhanger_rating": cliffhanger_rating,
        "recommendations": recommendations,
    }


def estimate_reader_retention(
    chapters: list[str],
    benchmark: str = "classic",
    points_per_chapter: int = 10,
) -> dict[str, Any]:
    """商业网文读者留存流失预测模型（Reader Churn & Drop-off Estimator）。

    基于黄金三章细粒度情绪张力、首章入局速度、平淡注水期密度、跨章过渡落差与末尾留钩，
    量化推导各章节读者留存率衰减曲线、定位跳出高危风险点并给出挽留优化建议。
    """
    # Validate points_per_chapter at service layer (None→default, bool/type errors→400)
    _clamp_int_range(points_per_chapter, "points_per_chapter")
    base_data = analyze_golden_three_tension(chapters, benchmark=benchmark, points_per_chapter=points_per_chapter)
    pts = base_data["points_per_chapter"]
    total_chapters = base_data["total_chapters"]
    combined_curve = base_data["combined_curve"]
    handoffs = base_data["handoffs"]
    chapters_metrics = base_data["chapters_metrics"]

    total_segments = len(combined_curve)
    retention_curve: list[float] = [100.0]
    segment_drops: list[dict[str, Any]] = []
    dropoff_hotspots: list[dict[str, Any]] = []

    current_retention = 100.0

    for i in range(total_segments):
        ch_idx = i // pts
        seg_idx = i % pts
        ch_num = ch_idx + 1
        seg_num = seg_idx + 1
        tension = combined_curve[i]
        label = f"第{ch_num}章第{seg_num}段 ({int(round(seg_idx * 100 / pts))}-{int(round((seg_idx + 1) * 100 / pts))}%)"

        # 1. 基础自然流失率（按章节递减）
        if ch_idx == 0:
            base_drop = 3.5 if seg_idx == 0 else 1.2
        elif ch_idx == 1:
            base_drop = 2.2 if seg_idx == 0 else 0.8
        elif ch_idx == 2:
            base_drop = 1.6 if seg_idx == 0 else 0.6
        else:
            base_drop = 0.5

        # 2. 动态调节因子
        modifier = 0.0
        reasons: list[str] = []

        # (a) 首章第一切片入局效应
        if i == 0:
            if tension < 35:
                modifier += 8.5
                reasons.append("首章开局过于平缓，缺乏即时悬念刺激")
            elif tension < 45:
                modifier += 4.0
                reasons.append("开局入局较慢")
            elif tension >= 65:
                modifier -= 2.5

        # (b) 跨章承接失速效应
        if seg_idx == 0 and ch_idx > 0 and ch_idx - 1 < len(handoffs):
            h = handoffs[ch_idx - 1]
            if h["status"] == "CLIFF_DROP":
                drop_val = h["drop"]
                penalty = min(15.0, max(8.0, 8.0 + (drop_val - 35) * 0.35))
                modifier += penalty
                reasons.append(f"承接前章张力骤降 {drop_val} 分，引发断崖式失速")
            elif h["status"] == "WEAK_HOOK":
                modifier += 4.5
                reasons.append("前章章尾缺乏追读钩子，读者翻页意愿低迷")
            elif h["status"] == "SMOOTH":
                modifier -= 1.5

        # (c) 平淡注水期惩罚
        is_flat = tension < 35 and (
            (i > 0 and combined_curve[i - 1] < 35) or
            (i + 1 < total_segments and combined_curve[i + 1] < 35)
        )
        if is_flat:
            modifier += 3.2
            reasons.append("陷入低张力连续平淡期，易引起疲劳跳读")

        # (d) 高潮爽点与宣泄留存加成
        if tension >= 85:
            modifier -= 2.8
        elif tension >= 75:
            modifier -= 1.4
        elif tension < 30 and not is_flat:
            modifier += 1.8

        # (e) 章末断章悬念效应
        if seg_idx == pts - 1:
            if tension >= 75:
                modifier -= 2.2
            elif tension < 40:
                modifier += 3.5
                reasons.append("章末收束偏平，缺乏驱动翻页的强力留白")

        # (f) 章节内容缺失/字数过短严重惩罚
        if chapters_metrics[ch_idx]["char_count"] < 30 and seg_idx == 0:
            modifier += 10.0
            reasons.append("章节字数过短或为空，读者跳出率极高")

        # 计算切片综合流失率 (0.2% - 22.0%)
        effective_drop = max(0.2, min(22.0, round(base_drop + modifier, 2)))
        current_retention = max(0.1, min(100.0, round(current_retention * (1.0 - effective_drop / 100.0), 2)))
        # 章节过短的整章额外留存惩罚（按章一次，避免 per-segment 10x 放大）
        if seg_idx == pts - 1 and chapters_metrics[ch_idx]["char_count"] < 30:
            current_retention = max(0.1, round(current_retention * 0.82, 2))
        retention_curve.append(current_retention)

        segment_drops.append({
            "segment_index": i,
            "chapter_index": ch_num,
            "label": label,
            "tension": tension,
            "drop_pct": effective_drop,
            "retention_after": current_retention,
        })

        # 识别流失高危点 (Hotspot)
        if effective_drop >= 5.0 or reasons:
            risk_level = "CRITICAL" if effective_drop >= 9.0 else "HIGH" if effective_drop >= 5.5 else "MEDIUM"
            primary_reason = "、".join(reasons) if reasons else "自然流失率偏高"

            # 生成可落地的修复策略
            if "断崖式失速" in primary_reason:
                fix = "避免在章首平推大段背景或修炼设定，直接切入前章遗留的即时危机或次级冲突"
            elif "开局过于平缓" in primary_reason:
                fix = "前置主角核心危机、紧迫倒计时或强设定金手指，让读者在前三分钟产生共鸣"
            elif "连续平淡期" in primary_reason:
                fix = "压缩纯说明性描写与寒暄，穿插角色微表情博弈、环境压迫或暗线线索"
            elif "章末收束偏平" in primary_reason:
                fix = "重构断章切片，将结尾卡在人物揭面、危机突现或反派挑衅的最高点"
            elif "章节字数过短" in primary_reason:
                fix = "补充完整章节正文情节与细节描写，避免章节内容缺失"
            else:
                fix = "加快剧情推进节奏，精简冗余字数"

            dropoff_hotspots.append({
                "chapter_index": ch_num,
                "segment_index": seg_idx,
                "segment_label": label,
                "risk_level": risk_level,
                "estimated_drop_pct": effective_drop,
                "reason": primary_reason,
                "fix_suggestion": fix,
            })

    # 计算各章节汇总保留数据
    chapters_retention: list[dict[str, Any]] = []
    for c_idx in range(total_chapters):
        c_num = c_idx + 1
        c_start = retention_curve[c_idx * pts]
        c_end = retention_curve[(c_idx + 1) * pts]
        c_churn = round(c_start - c_end, 2)
        c_rate = round((c_end / c_start) * 100.0, 1) if c_start > 0 else 0.0
        c_hotspots = [h for h in dropoff_hotspots if h["chapter_index"] == c_num]

        chapters_retention.append({
            "chapter_index": c_num,
            "char_count": chapters_metrics[c_idx]["char_count"],
            "start_retention": round(c_start, 1),
            "end_retention": round(c_end, 1),
            "chapter_churn_pct": c_churn,
            "retention_rate": c_rate,
            "hotspots_count": len(c_hotspots),
            "avg_tension": chapters_metrics[c_idx]["avg_tension"],
            "max_tension": chapters_metrics[c_idx]["max_tension"],
        })

    final_retention = round(retention_curve[-1], 1)
    total_drop = round(100.0 - final_retention, 1)

    # 商业成色评级
    if final_retention >= 68.0:
        grade = "S"
        grade_desc = "神作级黄金三章：读者黏性极高，高潮与钩子层层递进，追读流失极小"
    elif final_retention >= 52.0:
        grade = "A"
        grade_desc = "优质商业级三章：节奏张弛有度，核心看点明确，具备出色的首轮签约过审与入架率"
    elif final_retention >= 38.0:
        grade = "B"
        grade_desc = "及格线三章：整体尚可但存在局部失速漏斗，需重点修补流失高危点"
    else:
        grade = "C"
        grade_desc = "高危预警三章：读者流失过半，多处断崖失速或平淡注水，弃书风险极高"

    # 战略修改与挽留建议
    advice: list[str] = []
    if dropoff_hotspots:
        top_hotspots = sorted(dropoff_hotspots, key=lambda h: h["estimated_drop_pct"], reverse=True)[:3]
        for h in top_hotspots:
            advice.append(f"【重点挽留 · {h['segment_label']}】预估跳出 {h['estimated_drop_pct']}%（{h['risk_level']}）。原因：{h['reason']}。改法：{h['fix_suggestion']}。")

    if total_chapters >= 2 and chapters_retention[1]["chapter_churn_pct"] > 25.0:
        advice.append(f"【第二章弃书潮警惕】第 2 章单章流失高达 {chapters_retention[1]['chapter_churn_pct']}%，是整部作品最大的跳出漏斗，建议彻底重组该章前半部分节奏。")

    if final_retention >= 65.0 and not advice:
        advice.append("【留存结构健康】前三章未发现致命跳出漏斗，节奏递进契合商业网文黄金模型，建议保持当前文风并稳步推进第四章。")

    return {
        "overall_grade": grade,
        "grade_description": grade_desc,
        "final_retention_rate": final_retention,
        "total_drop_rate": total_drop,
        "total_chapters": total_chapters,
        "total_segments": total_segments,
        "chapters_retention": chapters_retention,
        "dropoff_hotspots": dropoff_hotspots,
        "retention_curve": retention_curve,
        "retention_advice": advice,
    }


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _today_str() -> str:
    return date.today().isoformat()


def _sanitize_project_base(project: str, *, allow_default: bool = False) -> str:
    """统一项目名安全校验（与 writing_service._sanitize_project 对齐，阻断盘符穿越与保留名）。"""
    from . import text_access

    if not isinstance(project, str):
        raise ServiceError("project 必须为字符串", 400)
    if not project or not project.strip():
        raise ServiceError("project 不能为空", 400)
    p = project.strip()
    if p == "default":
        if allow_default:
            return p
        raise ServiceError("default 为 CLI 只读项目", 400)
    if (p in (".", "..") or p.endswith(".")
            or any(ch in p for ch in ("/", "\\", "..", ":", "\x00", "\n", "\r"))
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in p)):
        raise ServiceError(f"非法项目名: {project!r}", 400)
    bad = sorted(set(p) & text_access.WIN_ILLEGAL_CHARS)
    if bad:
        raise ServiceError(f"项目名不能包含 {' '.join(bad)}（Windows 文件名非法字符）", 400)
    if p.split(".")[0].upper() in text_access.WIN_RESERVED_NAMES:
        raise ServiceError(f"项目名不能使用 Windows 保留名 {p!r}", 400)
    if len(p) > 64:
        raise ServiceError(f"项目名过长（{len(p)} 字符，上限 64）", 400)
    nd = config.NOVEL_DIR
    try:
        resolved = (nd / p).resolve()
        if not resolved.is_relative_to(nd.resolve()):
            raise ServiceError(f"非法项目名: {project!r}", 400)
    except OSError as exc:
        raise ServiceError(f"非法项目名: {exc}", 400) from exc
    return p


def _require_project(project: str) -> str:
    """可写项目名校验（禁止 default）。"""
    return _sanitize_project_base(project, allow_default=False)


#: 删除项目时需要一并清理的关联表（列名都是 project）。
_PROJECT_SCOPED_TABLES = (
    "writing_outlines",
    "writing_characters",
    "writing_notes",
    "writing_daily_stats",
    "writing_projects_meta",
)


def delete_project(project: str) -> dict[str, Any]:
    """彻底删除一个写作项目：目录 + 库里全部关联记录（2026-12-01 新增）。

    为什么需要：写作项目建出来就是一个目录，但此前**没有任何删除/重命名入口**
    ——项目名拼错、或建了个试验项目之后，列表里永远挂着它，目录与
    outlines/characters/notes/daily_stats/meta 五张表的行也一直在。

    安全：
    - ``default``（CLI 只读项目）拒绝删除
    - 项目名走 ``_sanitize_project_base``，并再 resolve 一次确认父目录就是
      ``NOVEL_DIR``，防路径穿越
    - 目录不存在 → 404，不静默成功
    """
    clean = _require_project(project)

    novel_root = config.NOVEL_DIR
    try:
        resolved_root = novel_root.resolve()
    except OSError:
        resolved_root = novel_root
    target = novel_root / clean
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise ServiceError(f"项目路径无法解析: {exc}", 400) from exc
    if resolved.parent != resolved_root:
        raise ServiceError("非法项目名", 400)
    if not target.is_dir():
        raise ServiceError(f"项目不存在: {clean}", 404)

    # 统计删除体量（给用户回执，也让「真删了」可核对）
    chapters_removed = 0
    chapter_dir = target / "chapters"
    if chapter_dir.is_dir():
        chapters_removed = sum(1 for _ in chapter_dir.rglob("*.txt"))

    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise ServiceError(f"删除项目目录失败：{exc}", 500) from exc

    purged: dict[str, int] = {}
    for table in _PROJECT_SCOPED_TABLES:
        if not db.table_exists(table):
            continue
        try:
            with db.tx() as conn:
                cur = conn.execute(f"DELETE FROM {table} WHERE project = ?", (clean,))
                purged[table] = cur.rowcount
        except db.sqlite3.Error as exc:  # pragma: no cover - 表结构异常时给出可读错误
            raise ServiceError(f"清理项目数据失败（{table}）：{exc}", 500) from exc

    _log.info("已删除写作项目 %s（章节 %d，清理记录 %s）",
              clean, chapters_removed, purged)
    return {
        "deleted": True,
        "project": clean,
        "chapters_removed": chapters_removed,
        "purged": purged,
    }


def _novel_dir(project: str, *, allow_default: bool = False) -> Path:
    p = _sanitize_project_base(project, allow_default=allow_default)
    if p == "default":
        return config.NOVEL_DIR
    return config.NOVEL_DIR / p


# ---------------------------------------------------------------------------
# 大纲
# ---------------------------------------------------------------------------

def list_outlines(project: str) -> list[dict[str, Any]]:
    project = _require_project(project)
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, project, kind, title, summary, status, sort_order,"
        " created_at, updated_at FROM writing_outlines"
        " WHERE project = ? ORDER BY sort_order ASC, id ASC",
        (project,),
    ).fetchall()
    return [db.row_to_dict(r) for r in rows]


def _strict_int(val: Any, field: str) -> int:
    if isinstance(val, (bool, float)):
        raise ServiceError(f"{field} 必须为整数", 400)
    try:
        return int(val)
    except (ValueError, TypeError) as exc:
        raise ServiceError(f"{field} 必须为整数", 400) from exc


def create_outline(project: str, kind: str = "chapter", title: str = "",
                   summary: str = "", status: str = "planned",
                   sort_order: int = 0) -> dict[str, Any]:
    project = _require_project(project)
    # kind/status strict validation: invalid values must 400, not silent fallback
    if kind is not None and not isinstance(kind, str):
        raise ServiceError("kind 必须为字符串", 400)
    if status is not None and not isinstance(status, str):
        raise ServiceError("status 必须为字符串", 400)
    if not isinstance(title, str):
        raise ServiceError("title 必须为字符串", 400)
    if summary is not None and not isinstance(summary, str):
        raise ServiceError("summary 必须为字符串", 400)
    clean_sort = _strict_int(sort_order, "sort_order") if sort_order is not None else 0
    if kind not in _OUTLINE_KINDS:
        raise ServiceError(f"非法 kind: {kind}", 400)
    if status not in _OUTLINE_STATUSES:
        raise ServiceError(f"非法 status: {status}", 400)
    if not title or not title.strip():
        raise ServiceError("大纲标题不能为空", 400)
    now = _now_iso()
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO writing_outlines"
            " (project, kind, title, summary, status, sort_order, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project, kind, title.strip(), summary or "", status,
             clean_sort, now, now),
        )
        new_id = cur.lastrowid
        row = conn.execute(
            "SELECT id, project, kind, title, summary, status, sort_order,"
            " created_at, updated_at FROM writing_outlines WHERE id = ?",
            (new_id,),
        ).fetchone()
    return db.row_to_dict(row)


def update_outline(outline_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {"kind", "title", "summary", "status", "sort_order"}
    sets: list[str] = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k not in allowed or v is None:
            continue
        if k == "kind":
            if not isinstance(v, str) or v not in _OUTLINE_KINDS:
                raise ServiceError(f"非法 kind: {v}", 400)
        elif k == "status":
            if not isinstance(v, str) or v not in _OUTLINE_STATUSES:
                raise ServiceError(f"非法 status: {v}", 400)
        elif k == "title":
            if not isinstance(v, str):
                raise ServiceError("title 必须为字符串", 400)
            if not v.strip():
                raise ServiceError("大纲标题不能为空", 400)
            v = v.strip()
        elif k == "summary":
            if not isinstance(v, str):
                raise ServiceError("summary 必须为字符串", 400)
        elif k == "sort_order":
            v = _strict_int(v, "sort_order")
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        raise ServiceError("没有可更新的字段", 400)
    vals.append(_now_iso())
    vals.append(int(outline_id))
    with db.tx() as conn:
        cur = conn.execute(
            f"UPDATE writing_outlines SET {', '.join(sets)}, updated_at = ? WHERE id = ?",
            vals,
        )
        if cur.rowcount == 0:
            raise ServiceError(f"大纲不存在: {outline_id}", 404)
        row = conn.execute(
            "SELECT id, project, kind, title, summary, status, sort_order,"
            " created_at, updated_at FROM writing_outlines WHERE id = ?",
            (int(outline_id),),
        ).fetchone()
    return db.row_to_dict(row)


def delete_outline(outline_id: int) -> None:
    with db.tx() as conn:
        cur = conn.execute("DELETE FROM writing_outlines WHERE id = ?",
                           (int(outline_id),))
        if cur.rowcount == 0:
            raise ServiceError(f"大纲不存在: {outline_id}", 404)


def reorder_outlines(project: str, order_ids: list[int]) -> list[dict[str, Any]]:
    """批量更新大纲项排序（原子事务）。"""
    project = _require_project(project)
    if not isinstance(order_ids, list):
        raise ServiceError("order_ids 必须为列表", 400)
    cleaned_ids: list[int] = []
    for oid in order_ids:
        # Reject bool and float before int() to avoid silent truncation
        if isinstance(oid, bool):
            raise ServiceError(f"非法大纲 ID: {oid!r}", 400)
        if isinstance(oid, float):
            raise ServiceError(f"非法大纲 ID: {oid!r}", 400)
        try:
            cleaned_ids.append(int(oid))
        except (ValueError, TypeError):
            raise ServiceError(f"非法大纲 ID: {oid!r}", 400) from None
    now = _now_iso()
    with db.tx() as conn:
        for idx, oid in enumerate(cleaned_ids):
            conn.execute(
                "UPDATE writing_outlines SET sort_order = ?, updated_at = ?"
                " WHERE id = ? AND project = ?",
                (idx, now, oid, project),
            )
    return list_outlines(project)


# ---------------------------------------------------------------------------
# 人物卡
# ---------------------------------------------------------------------------

def list_characters(project: str) -> list[dict[str, Any]]:
    project = _require_project(project)
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, project, name, role, description, extra, created_at, updated_at"
        " FROM writing_characters WHERE project = ? ORDER BY id ASC",
        (project,),
    ).fetchall()
    return [db.row_to_dict(r) for r in rows]


def create_character(project: str, name: str, role: str = "",
                     description: str = "",
                     extra: dict[str, Any] | None = None) -> dict[str, Any]:
    project = _require_project(project)
    if not isinstance(name, str):
        raise ServiceError("name 必须为字符串", 400)
    if role is not None and not isinstance(role, str):
        raise ServiceError("role 必须为字符串", 400)
    if description is not None and not isinstance(description, str):
        raise ServiceError("description 必须为字符串", 400)
    if extra is not None and not isinstance(extra, dict):
        raise ServiceError("extra 必须为对象", 400)
    if not name or not name.strip():
        raise ServiceError("人物姓名不能为空", 400)
    now = _now_iso()
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO writing_characters"
            " (project, name, role, description, extra, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (project, name.strip(), role or "", description or "",
             json.dumps(extra or {}, ensure_ascii=False), now, now),
        )
        row = conn.execute(
            "SELECT id, project, name, role, description, extra, created_at, updated_at"
            " FROM writing_characters WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return db.row_to_dict(row)


def update_character(char_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {"name", "role", "description", "extra"}
    sets: list[str] = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k not in allowed or v is None:
            continue
        if k == "name":
            if not isinstance(v, str):
                raise ServiceError("name 必须为字符串", 400)
            if not v.strip():
                raise ServiceError("人物姓名不能为空", 400)
            v = v.strip()
        elif k in ("role", "description"):
            if not isinstance(v, str):
                raise ServiceError(f"{k} 必须为字符串", 400)
        elif k == "extra":
            if not isinstance(v, dict):
                raise ServiceError("extra 必须为对象", 400)
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        raise ServiceError("没有可更新的字段", 400)
    vals.append(_now_iso())
    vals.append(int(char_id))
    with db.tx() as conn:
        cur = conn.execute(
            f"UPDATE writing_characters SET {', '.join(sets)}, updated_at = ? WHERE id = ?",
            vals,
        )
        if cur.rowcount == 0:
            raise ServiceError(f"人物不存在: {char_id}", 404)
        row = conn.execute(
            "SELECT id, project, name, role, description, extra, created_at, updated_at"
            " FROM writing_characters WHERE id = ?",
            (int(char_id),),
        ).fetchone()
    return db.row_to_dict(row)


def delete_character(char_id: int) -> None:
    with db.tx() as conn:
        cur = conn.execute("DELETE FROM writing_characters WHERE id = ?",
                           (int(char_id),))
        if cur.rowcount == 0:
            raise ServiceError(f"人物不存在: {char_id}", 404)


# ---------------------------------------------------------------------------
# 灵感便签
# ---------------------------------------------------------------------------

def list_notes(project: str) -> list[dict[str, Any]]:
    project = _require_project(project)
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, project, title, content, created_at, updated_at"
        " FROM writing_notes WHERE project = ?"
        " ORDER BY updated_at DESC, id DESC",
        (project,),
    ).fetchall()
    return [db.row_to_dict(r) for r in rows]


def create_note(project: str, title: str = "", content: str = "") -> dict[str, Any]:
    project = _require_project(project)
    if title is not None and not isinstance(title, str):
        raise ServiceError("title 必须为字符串", 400)
    if content is not None and not isinstance(content, str):
        raise ServiceError("content 必须为字符串", 400)
    if not (title or "").strip() and not (content or "").strip():
        raise ServiceError("便签标题与内容不能同时为空", 400)
    now = _now_iso()
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO writing_notes (project, title, content, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (project, title or "", content or "", now, now),
        )
        row = conn.execute(
            "SELECT id, project, title, content, created_at, updated_at"
            " FROM writing_notes WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return db.row_to_dict(row)


def update_note(note_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {"title", "content"}
    sets: list[str] = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k not in allowed or v is None:
            continue
        if not isinstance(v, str):
            raise ServiceError(f"{k} 必须为字符串", 400)
        sets.append(f"{k} = ?")
        vals.append(v)
    if not sets:
        raise ServiceError("没有可更新的字段", 400)
    vals.append(_now_iso())
    vals.append(int(note_id))
    with db.tx() as conn:
        cur = conn.execute(
            f"UPDATE writing_notes SET {', '.join(sets)}, updated_at = ? WHERE id = ?",
            vals,
        )
        if cur.rowcount == 0:
            raise ServiceError(f"便签不存在: {note_id}", 404)
        row = conn.execute(
            "SELECT id, project, title, content, created_at, updated_at"
            " FROM writing_notes WHERE id = ?",
            (int(note_id),),
        ).fetchone()
    return db.row_to_dict(row)


def delete_note(note_id: int) -> None:
    with db.tx() as conn:
        cur = conn.execute("DELETE FROM writing_notes WHERE id = ?",
                           (int(note_id),))
        if cur.rowcount == 0:
            raise ServiceError(f"便签不存在: {note_id}", 404)


# ---------------------------------------------------------------------------
# 码字统计
# ---------------------------------------------------------------------------

def record_words(project: str, words: int, chapters: int = 1) -> None:
    """记录一次写作产出（章节入库 / AI 生成完成时调用）。失败只记日志，不阻断主流程。

    words 可为负：重复入库同一章节时只记增量（改短了就扣减），保证统计幂等。
    words 为 0 时直接返回（等价无操作；调用方传 chapters=0 即可表达"非新章节"）。
    """
    try:
        project = _require_project(project)
        words = int(words)
        if words == 0:
            return
        if not db.table_exists("writing_daily_stats"):
            return
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO writing_daily_stats (date, project, words, chapters)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(date, project) DO UPDATE SET"
                " words = writing_daily_stats.words + excluded.words,"
                " chapters = writing_daily_stats.chapters + excluded.chapters",
                (_today_str(), project, words, int(chapters)),
            )
    except Exception as exc:  # noqa: BLE001 — 统计不得阻断写作主流程
        _log.warning("码字统计记录失败（已忽略）: %s", exc)


def _read_chapter(fp: Path) -> str:
    """读章节文件，编码口径与引擎一致（UTF-8 → GBK）。

    原来这里是 ``fp.read_text(encoding="utf-8")``：章节文件正常都由本应用写（UTF-8），
    但用户把稿子按 ``chapter-NNN.txt`` 摆进 novel/ 是常见操作，GBK 文件会让码字统计、
    导出、入库幂等记账直接抛 UnicodeDecodeError → 一路变成 500，而且不带文件名，
    用户根本不知道是哪一章坏了。
    """
    try:
        text = engine_adapter.read_chapter_text(fp)
    except UnicodeError as exc:
        raise ServiceError(
            f"章节文件编码无法识别（支持 UTF-8 / GBK / GB18030 / UTF-16）：{fp.name}", 400) from exc
    # 统一换行（2026-11-03）：Windows 稿子是 CRLF，原样返回会让导出的
    # txt/md 每行末尾留着 \r——用记事本/编辑器打开正常，但任何按行处理的
    # 下游（Word 导入、Git diff、脚本）都会踩到。此处统一成 \n。
    # 同时去掉 UTF-8 BOM 残留（read_chapter_text 用 utf-8-sig 已剥，双保险）。
    return text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")


#: 章节文件名的可识别模式（2026-11-03 扩展）。
#: 此前只认 ``chapter-001.txt`` 一种，实测用户按自己习惯命名的稿子
#: （``001.txt`` / ``第1章.txt`` / ``chapter_001.txt`` / ``.md``）全部被
#: 静默忽略——导出时会凭空少章，用户不知道原因。
#: 模式只负责取「章节号」；取不到数字的文件不按章节处理。
_CHAPTER_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^chapter[-_ ]?(\d+)$", re.IGNORECASE),   # chapter-001 / chapter_001 / Chapter 1
    re.compile(r"^ch[-_ ]?(\d+)$", re.IGNORECASE),        # ch1 / ch-001
    re.compile(r"^第\s*(\d+)\s*[章回节]$"),                # 第1章 / 第 12 回
    re.compile(r"^(\d+)$"),                                # 001 / 12
    re.compile(r"^(\d+)[-_. ].+$"),                        # 001-开端 / 12_标题
)

#: 视为正文的扩展名（与 text_access.TEXT_SUFFIXES 同口径）
_CHAPTER_SUFFIXES = frozenset({".txt", ".md"})


def _chapter_no_from_name(stem: str) -> int | None:
    """从文件名（不含扩展名）解析章节号；不匹配返回 None。"""
    for pat in _CHAPTER_NAME_PATTERNS:
        m = pat.match(stem)
        if m:
            try:
                n = int(m.group(1))
            except (TypeError, ValueError):
                return None
            return n if n > 0 else None
    return None


def _iter_chapter_files(project: str, *, allow_default: bool = False) -> list[tuple[int, Path]]:
    """按章节号排序列出章节文件。

    同一章号出现多个文件时（如 ``001.txt`` 与 ``第1章.txt`` 并存），
    保留优先级更高的那个并告警——静默丢弃比重复更糟。

    ⚠️ 2026-11-05：章号解析改由 ``engine_adapter.discover_chapters`` 统一出口
    （实现在 ``scripts/chapter_loader``）。此前这里自带一套文件名正则，
    只认「第N章」**结尾**的形式，于是最普通的 ``第1章 开端.txt`` 匹配不上——
    实测 5 个章节文件只识别出 1 个，用户导出全书时其余章节被静默丢弃。
    同时换成统一的扫描后，``备份/`` 等排除目录也被正确跳过（原先 rglob 会
    把 ``chapters/备份/chapter-002.txt`` 当成正式章节导出）。
    """
    novel_dir = _novel_dir(project, allow_default=allow_default)
    chapters_dir = novel_dir / "chapters"
    if not chapters_dir.is_dir():
        return []
    diag = engine_adapter.discover_chapters(chapters_dir)
    found: dict[int, Path] = dict(diag.get("files") or {})

    # 重复章号：discover_chapter_files 会把它们从 files 里剔除（加载器宁可报错
    # 也不静默挑一个）。导出场景不能少章，所以这里按确定性优先级补选一份：
    # 显式 chapter 前缀 > 第N章 > 纯数字（纯数字最可能是临时文件/备份）。
    def _priority(fp: Path) -> tuple[int, int, str]:
        s = fp.stem.lower()
        if s.startswith("chapter") or s.startswith("ch"):
            rank = 0
        elif s.startswith("第"):
            rank = 1
        else:
            rank = 2
        return (rank, -len(fp.stem), fp.name)

    dup_msgs: list[str] = []
    for no, paths in (diag.get("duplicates") or {}).items():
        best = min(paths, key=_priority)
        found[no] = best
        dup_msgs.append(f"章号 {no}: 保留 {best.name}（另有 {len(paths) - 1} 个同号文件）")
    if dup_msgs:
        _log.warning("项目 %s 存在重复章号文件：%s", project, "；".join(dup_msgs))
    return sorted(found.items())


def _read_chapters_for_export(files: list[tuple[int, Path]]) -> tuple[list[tuple[int, str]], list[dict[str, str]]]:
    """按章节号读取全部章节，返回 ``(可导出的章节, 被跳过的章节)``（2026-11-05）。

    ⚠️ 为什么要有这个函数：五个导出格式各自写了::

        try:
            content = _read_chapter(fp).strip()
        except OSError:
            continue

    读不出来的章节被**静默丢弃**，而返回体里的 ``"chapters": len(files)`` 报的是
    **文件总数**。实测（文件被占用时）::

        声明 chapters=3 → 实际内容只有 2 章

    用户看到「已导出 3 章」，拿到的稿子少一章，且没有任何提示。

    更矛盾的是：同一类"这一章读不了"，编码问题走 ``ServiceError``（整个导出
    400/500），文件占用走 ``OSError``（静默跳过）。现在两条都收敛到这里，
    统一「跳过 + 如实报告」。

    跳过信息以 ``{"chapter": N, "file": 名, "reason": 说明}`` 形式返回，
    由各导出函数放进响应体的 ``skipped`` 字段。
    """
    kept: list[tuple[int, str]] = []
    skipped: list[dict[str, str]] = []
    for no, fp in files:
        try:
            content = _read_chapter(fp).strip()
        except ServiceError as exc:
            # 编码无法识别：以前是整次导出直接 500，现在与 OSError 同口径
            skipped.append({"chapter": str(no), "file": fp.name, "reason": str(exc)})
            continue
        except OSError as exc:
            skipped.append({"chapter": str(no), "file": fp.name,
                            "reason": f"读取失败：{exc.strerror or exc}"})
            continue
        if not content:
            skipped.append({"chapter": str(no), "file": fp.name, "reason": "章节内容为空"})
            continue
        kept.append((no, content))
    return kept, skipped


def get_chapter_words(project: str, chapter_no: int) -> int | None:
    """返回已落盘章节的字数（count_words 口径）；章节不存在返回 None。

    供入库幂等使用：重复入库同一章节时只记录字数增量，不重复累加。
    """
    for no, fp in _iter_chapter_files(project):
        if no == chapter_no:
            try:
                return count_words(_read_chapter(fp))
            except (OSError, ServiceError):
                return 0
    return None


def _extract_chapter_title(text: str, no: int) -> str:
    """从章节正文首行提取展示标题（剥除 Markdown # 前缀，排除纯叙述长句）。"""
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    clean_first = re.sub(r"^#{1,6}\s*", "", first_line).strip()
    if clean_first and len(clean_first) <= 60 and "。" not in clean_first and "，" not in clean_first:
        return clean_first[:40]
    return f"第{no}章"


def list_project_chapters(project: str) -> list[dict[str, Any]]:
    """列出项目已落盘章节清单（支持 default 只读项目与各新建项目）。"""
    clean_proj = _sanitize_project_base(project, allow_default=True)
    out: list[dict[str, Any]] = []
    for no, fp in _iter_chapter_files(clean_proj, allow_default=True):
        try:
            text = _read_chapter(fp)
            st = fp.stat()
            title = _extract_chapter_title(text, no)
            out.append({
                "chapter_no": no,
                "filename": fp.name,
                "title": title,
                "word_count": count_words(text),
                "char_count": len(text),
                "updated_at": int(st.st_mtime),
            })
        except (OSError, ServiceError):
            continue
    return out


def get_project_chapter(project: str, chapter_no: int) -> dict[str, Any]:
    """读取项目指定章节的正文全文（供沉浸式工作台刷新/切换章节时回显）。"""
    clean_proj = _sanitize_project_base(project, allow_default=True)
    if isinstance(chapter_no, bool) or not isinstance(chapter_no, int) or chapter_no < 1:
        raise ServiceError("chapter_no 必须为正整数", 400)
    for no, fp in _iter_chapter_files(clean_proj, allow_default=True):
        if no == chapter_no:
            content = _read_chapter(fp)
            return {
                "project": clean_proj,
                "chapter_no": no,
                "filename": fp.name,
                "title": _extract_chapter_title(content, no),
                "content": content,
                "word_count": count_words(content),
                "char_count": len(content),
            }
    raise ServiceError(f"第 {chapter_no} 章尚未保存落盘", 404)


def delete_project_chapter(project: str, chapter_no: int) -> dict[str, Any]:
    """删除项目里指定章节（2026-12-01 新增）。

    为什么需要：全仓 12 条 DELETE 路由里此前**没有章节**——用户写错章号、
    重复导入、或建了测试章之后，在界面上没有任何办法删掉，只能自己进
    ``novel/<项目>/chapters/`` 手删文件。这是真实的工作流阻塞。

    统计口径：``get_stats`` 的 total_words/total_chapters 本来就是**扫章节
    文件**得出的（权威），所以删文件后累计值自动正确，不需要改统计表；
    ``today_words`` 保留当天实际产出记录（今天确实写出来了，删不删是后话）。

    安全：``chapter_no`` 只接受正整数；文件定位走 ``_iter_chapter_files``
    （已含路径越界与目录排除处理），不会按用户传入的字符串拼路径。
    """
    clean_proj = _require_project(project)
    if isinstance(chapter_no, bool) or not isinstance(chapter_no, int) or chapter_no < 1:
        raise ServiceError("chapter_no 必须为正整数", 400)

    target: Path | None = None
    for no, fp in _iter_chapter_files(clean_proj, allow_default=False):
        if no == chapter_no:
            target = fp
            break
    if target is None:
        raise ServiceError(f"第 {chapter_no} 章不存在（可能已被删除）", 404)

    try:
        words = count_words(_read_chapter(target))
    except ServiceError:
        words = 0  # 编码坏了也要能删掉，不能因为读不了就永久留着

    try:
        target.unlink()
    except OSError as exc:
        raise ServiceError(f"删除章节文件失败：{exc}", 500) from exc

    _log.info("已删除章节 %s 第 %d 章（%s）", clean_proj, chapter_no, target.name)
    return {
        "deleted": True,
        "project": clean_proj,
        "chapter_no": chapter_no,
        "filename": target.name,
        "words_removed": words,
    }


def get_stats(project: str, days: int = 30) -> dict[str, Any]:
    """码字统计：今日 / 累计 / 历史曲线 / 连更天数。"""
    project = _require_project(project)
    # days: reject bool/float before int() conversion
    if isinstance(days, bool):
        raise ServiceError("days 必须为整数", 400)
    if isinstance(days, float):
        raise ServiceError("days 必须为整数", 400)
    try:
        days = int(days)
    except (TypeError, ValueError) as exc:
        raise ServiceError("days 必须为整数", 400) from exc
    days = max(1, min(days, 365))
    today = date.today()
    start = (today - timedelta(days=days - 1)).isoformat()

    conn = db.get_conn()
    rows = conn.execute(
        "SELECT date, words, chapters FROM writing_daily_stats"
        " WHERE project = ? AND date >= ? ORDER BY date ASC",
        (project, start),
    ).fetchall()
    by_date = {r["date"]: {"words": r["words"], "chapters": r["chapters"]}
               for r in rows}
    history = []
    for i in range(days):
        d = (today - timedelta(days=days - 1 - i)).isoformat()
        history.append({"date": d, "words": by_date.get(d, {}).get("words", 0),
                        "chapters": by_date.get(d, {}).get("chapters", 0)})

    # 连更天数：从今天（或昨天）往前数 words>0 的连续天数
    streak = 0
    cursor = today
    if by_date.get(cursor.isoformat(), {}).get("words", 0) == 0:
        cursor -= timedelta(days=1)
    while by_date.get(cursor.isoformat(), {}).get("words", 0) > 0:
        streak += 1
        cursor -= timedelta(days=1)

    # 累计：直接扫描章节文件（权威），不受统计表影响
    total_words = 0
    total_chapters = 0
    for _no, fp in _iter_chapter_files(project):
        try:
            total_words += count_words(_read_chapter(fp))
            total_chapters += 1
        except OSError:
            continue

    return {
        "project": project,
        "today_words": by_date.get(today.isoformat(), {}).get("words", 0),
        "today_chapters": by_date.get(today.isoformat(), {}).get("chapters", 0),
        "total_words": total_words,
        "total_chapters": total_chapters,
        "streak_days": streak,
        "history": history,
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def export_project_txt(project: str) -> dict[str, Any]:
    """导出全书 TXT：章节按号拼接，返回 {filename, content}（前端转 blob 下载）。"""
    project = _require_project(project)
    files = _iter_chapter_files(project)
    if not files:
        raise ServiceError(f"项目尚无章节可导出: {project}", 404)
    parts: list[str] = []
    kept, skipped = _read_chapters_for_export(files)
    if not kept:
        raise ServiceError(f"项目章节全部读取失败，无可导出内容: {project}", 400)
    for no, content in kept:
        # 章节文件本身是 Markdown（``# 第1章``）时，TXT 导出必须剥掉 # 前缀
        # （2026-11-05）。否则导出的纯文本里带着 ``# 第1章 开端``，而切章器
        # 不认 ``#``——用户把这份 TXT 重新导入时整本塌成 1 章「（无标题开头）」，
        # 导出的稿子等于不能回灌。
        raw_first = content.split("\n", 1)[0]
        first_line = raw_first.strip()
        stripped = re.sub(r"^#{1,6}\s*", "", first_line).strip()
        if stripped != first_line:
            content = stripped + content[len(raw_first):]
            first_line = stripped
        # 首行若像标题则直接沿用正文（避免标题重复输出），否则补一个默认标题
        looks_like_title = bool(first_line) and len(first_line) <= 60 and "。" not in first_line and "，" not in first_line
        if looks_like_title:
            parts.append(content + "\n")
        else:
            parts.append(f"第{no}章\n\n{content}\n")
    body = "\n\n".join(parts)
    filename = f"{project}-全书导出-{date.today().isoformat()}.txt"
    return {"filename": filename, "content": body, "format": "txt",
            "chapters": len(kept), "words": sum(export_word_count(c) for _, c in kept),
            "skipped": skipped}


def export_project_md(project: str) -> dict[str, Any]:
    """导出全书 Markdown：规范章节结构与元数据。"""
    project = _require_project(project)
    files = _iter_chapter_files(project)
    if not files:
        raise ServiceError(f"项目尚无章节可导出: {project}", 404)
    
    today_str = date.today().isoformat()
    kept, skipped = _read_chapters_for_export(files)
    if not kept:
        raise ServiceError(f"项目章节全部读取失败，无可导出内容: {project}", 400)
    lines: list[str] = [
        f"# {project}",
        "",
        f"> 导出日期：{today_str} ｜ 章节总数：{len(kept)}",
        "",
        "---",
        "",
    ]
    total_words = 0
    for no, content in kept:
        total_words += export_word_count(content)
        first_line = content.split("\n", 1)[0].strip()
        # 章节文件若本身是 Markdown（`# 第1章`），首行要剥掉已有的 # 前缀，
        # 否则会输出 `## # 第1章`（2026-11-05）。
        first_line = re.sub(r"^#{1,6}\s*", "", first_line).strip()
        looks_like_title = bool(first_line) and len(first_line) <= 60 and "。" not in first_line and "，" not in first_line
        if looks_like_title:
            body = content.split("\n", 1)[1].strip() if "\n" in content else ""
            lines.append(f"## {first_line}")
            lines.append("")
            lines.append(body)
        else:
            lines.append(f"## 第{no}章")
            lines.append("")
            lines.append(content)
        lines.append("")
        lines.append("---")
        lines.append("")

    full_md = "\n".join(lines)
    filename = f"{project}-全书导出-{today_str}.md"
    return {
        "filename": filename,
        "content": full_md,
        "format": "md",
        "chapters": len(kept),
        "words": total_words,
        "skipped": skipped,
    }


def export_project_docx(project: str) -> dict[str, Any]:
    """导出全书 Word (.docx)：纯 Python 标准库零依赖实现（生成合法 OpenXML ZIP 包）。"""
    project = _require_project(project)
    files = _iter_chapter_files(project)
    if not files:
        raise ServiceError(f"项目尚无章节可导出: {project}", 404)

    _kept, _skipped = _read_chapters_for_export(files)
    if not _kept:
        raise ServiceError(f"项目章节全部读取失败，无可导出内容: {project}", 400)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>'
        ))
        z.writestr("_rels/.rels", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>'
        ))

        doc_body = [
            '<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:after="480"/></w:pPr>'
            '<w:r><w:rPr><w:rFonts w:hint="eastAsia" w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>'
            f'<w:b/><w:sz w:val="52"/><w:szCs w:val="52"/></w:rPr><w:t xml:space="preserve">{_escape_xml(project)}</w:t></w:r></w:p>'
        ]

        total_words = 0
        for no, content in _kept:
            total_words += export_word_count(content)
            first_line = re.sub(r"^#{1,6}\s*", "", content.split("\n", 1)[0].strip()).strip()
            looks_like_title = bool(first_line) and len(first_line) <= 60 and "。" not in first_line and "，" not in first_line
            if looks_like_title:
                ch_title = first_line
                ch_body = content.split("\n", 1)[1].strip() if "\n" in content else ""
            else:
                ch_title = f"第{no}章"
                ch_body = content

            doc_body.append(
                '<w:p><w:pPr><w:spacing w:before="360" w:after="180"/></w:pPr>'
                '<w:r><w:rPr><w:rFonts w:hint="eastAsia" w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>'
                f'<w:b/><w:sz w:val="36"/><w:szCs w:val="36"/></w:rPr><w:t xml:space="preserve">{_escape_xml(ch_title)}</w:t></w:r></w:p>'
            )
            for para in ch_body.split("\n"):
                p = para.strip()
                if p:
                    doc_body.append(
                        '<w:p><w:pPr><w:ind w:firstLineChars="200" w:firstLine="400"/><w:spacing w:line="360" w:lineRule="auto"/></w:pPr>'
                        '<w:r><w:rPr><w:rFonts w:hint="eastAsia" w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>'
                        f'<w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr><w:t xml:space="preserve">{_escape_xml(p)}</w:t></w:r></w:p>'
                    )

        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:body>{"".join(doc_body)}</w:body></w:document>'
        )
        z.writestr("word/document.xml", doc_xml)

    docx_bytes = buf.getvalue()
    b64_content = base64.b64encode(docx_bytes).decode("ascii")
    filename = f"{project}-全书导出-{date.today().isoformat()}.docx"
    return {
        "filename": filename,
        "content_base64": b64_content,
        "format": "docx",
        "chapters": len(_kept),
        "words": total_words,
        "skipped": _skipped,
    }


def export_project_epub(project: str) -> dict[str, Any]:
    """导出全书标准 EPUB 3.0 电子书容器（纯 Python 标准库零依赖，适配 Amazon KDP / Apple Books / 各类电子阅读器）。"""
    project = _require_project(project)
    files = _iter_chapter_files(project)
    if not files:
        raise ServiceError(f"项目尚无章节可导出: {project}", 404)

    _kept, _skipped = _read_chapters_for_export(files)
    if not _kept:
        raise ServiceError(f"项目章节全部读取失败，无可导出内容: {project}", 400)

    proj_meta_row = get_project_meta(project)
    meta_dict = proj_meta_row.get("meta") if isinstance(proj_meta_row.get("meta"), dict) else {}
    creator_raw = re.sub(r"[\r\n]+", " ", str(meta_dict.get("author") or "")).strip()
    creator_name = creator_raw or "暮冬念春 / Exoscribe"
    sample_text = "\n".join(c for _, c in _kept[:3])
    is_en = (
        proj_meta_row.get("platform") in ("royalroad", "amazon_kdp", "webnovel")
        or count_words_i18n(sample_text, mode="auto")["primary_language"] == "en"
    )
    lang_code = "en" if is_en else "zh-CN"
    toc_label = "Table of Contents" if is_en else "目录"

    buf = io.BytesIO()
    book_uuid = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with zipfile.ZipFile(buf, "w") as z:
        # 1. mimetype (必须是第一个文件，且不得压缩)
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)

        # 2. META-INF/container.xml
        container_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
            '  <rootfiles>\n'
            '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
            '  </rootfiles>\n'
            '</container>'
        )
        z.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)

        # 3. OEBPS/style.css
        style_css = (
            "body {\n"
            "  margin: 5% 6%;\n"
            "  font-family: serif, 'Times New Roman', 'Source Han Serif', 'Songti SC', 'SimSun';\n"
            "  line-height: 1.7;\n"
            "  color: #111;\n"
            "}\n"
            "h1, h2 {\n"
            "  text-align: center;\n"
            "  margin-top: 1.8em;\n"
            "  margin-bottom: 1.2em;\n"
            "  font-weight: bold;\n"
            "}\n"
            "p {\n"
            "  text-indent: 2em;\n"
            "  margin: 0.4em 0;\n"
            "}\n"
            ".stat-box {\n"
            "  border: 1px solid #777;\n"
            "  background: #fdfdfd;\n"
            "  padding: 12px 16px;\n"
            "  margin: 16px 0;\n"
            "  font-family: monospace;\n"
            "  font-size: 0.9em;\n"
            "  text-indent: 0;\n"
            "}\n"
        )
        z.writestr("OEBPS/style.css", style_css, compress_type=zipfile.ZIP_DEFLATED)

        manifest_items = [
            '<item id="style" href="style.css" media-type="text/css"/>',
            '<item id="nav" href="toc.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        ]
        spine_items = []
        toc_items = []
        total_words = 0

        for no, content in _kept:
            total_words += export_word_count(content)
            first_line = re.sub(r"^#{1,6}\s*", "", content.split("\n", 1)[0].strip()).strip()
            looks_like_title = bool(first_line) and len(first_line) <= 60 and "。" not in first_line and "，" not in first_line
            if looks_like_title:
                ch_title = first_line
                ch_body = content.split("\n", 1)[1].strip() if "\n" in content else ""
            else:
                ch_title = f"Chapter {no}" if is_en else f"第{no}章"
                ch_body = content

            ch_id = f"chapter_{no:03d}"
            ch_filename = f"{ch_id}.xhtml"

            # 组装段落 HTML
            p_html = []
            for line in ch_body.split("\n"):
                p = line.strip()
                if p:
                    p_html.append(f"  <p>{_escape_xml(p)}</p>")

            body_paragraphs = "\n".join(p_html)
            chapter_xhtml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE html>\n'
                f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang_code}">\n'
                '<head>\n'
                '  <meta charset="utf-8"/>\n'
                f'  <title>{_escape_xml(ch_title)}</title>\n'
                '  <link rel="stylesheet" type="text/css" href="style.css"/>\n'
                '</head>\n'
                '<body>\n'
                f'  <h2>{_escape_xml(ch_title)}</h2>\n'
                f'{body_paragraphs}\n'
                '</body>\n'
                '</html>'
            )
            z.writestr(f"OEBPS/{ch_filename}", chapter_xhtml, compress_type=zipfile.ZIP_DEFLATED)

            manifest_items.append(f'<item id="{ch_id}" href="{ch_filename}" media-type="application/xhtml+xml"/>')
            spine_items.append(f'<itemref idref="{ch_id}"/>')
            toc_items.append(f'      <li><a href="{ch_filename}">{_escape_xml(ch_title)}</a></li>')

        # 4. OEBPS/toc.xhtml (EPUB 3 导航文档)
        toc_list_html = "\n".join(toc_items)
        toc_xhtml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE html>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang_code}">\n'
            '<head>\n'
            '  <meta charset="utf-8"/>\n'
            f'  <title>{toc_label}</title>\n'
            '  <link rel="stylesheet" type="text/css" href="style.css"/>\n'
            '</head>\n'
            '<body>\n'
            '  <nav epub:type="toc" id="toc">\n'
            f'    <h1>{_escape_xml(project)} - {toc_label}</h1>\n'
            '    <ol>\n'
            f'{toc_list_html}\n'
            '    </ol>\n'
            '  </nav>\n'
            '</body>\n'
            '</html>'
        )
        z.writestr("OEBPS/toc.xhtml", toc_xhtml, compress_type=zipfile.ZIP_DEFLATED)

        # 5. OEBPS/content.opf (包元数据与清单)
        manifest_xml = "\n    ".join(manifest_items)
        spine_xml = "\n    ".join(spine_items)
        content_opf = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">\n'
            '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            f'    <dc:identifier id="pub-id">urn:uuid:{book_uuid}</dc:identifier>\n'
            f'    <dc:title>{_escape_xml(project)}</dc:title>\n'
            f'    <dc:language>{lang_code}</dc:language>\n'
            f'    <dc:creator>{_escape_xml(creator_name)}</dc:creator>\n'
            f'    <meta property="dcterms:modified">{now_iso}</meta>\n'
            '  </metadata>\n'
            '  <manifest>\n'
            f'    {manifest_xml}\n'
            '  </manifest>\n'
            '  <spine>\n'
            f'    {spine_xml}\n'
            '  </spine>\n'
            '</package>'
        )
        z.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)

    epub_bytes = buf.getvalue()
    b64_content = base64.b64encode(epub_bytes).decode("ascii")
    filename = f"{project}-全书导出-{date.today().isoformat()}.epub"
    return {
        "filename": filename,
        "content_base64": b64_content,
        "format": "epub",
        "chapters": len(_kept),
        "words": total_words,
        "skipped": _skipped,
    }


def export_project_shunn(
    project: str,
    author_name: str | None = None,
    contact_info: str | None = None,
) -> dict[str, Any]:
    """导出全书为 William Shunn 国际标准文稿投稿格式（Standard Manuscript Format）。

    2026-11-03：author_name / contact_info 此前默认写死
    "Author Name" / "author@example.com"，而 export_project 调用时从不传参——
    用户导出的投稿稿永远带着占位符，直接投出去会被退稿。
    现在默认从项目元数据的 meta.author / meta.contact 读取（可在企划中心填），
    仍为空时才用占位符，并在返回值里给出 author_missing 标记供 UI 提示。
    """
    project = _require_project(project)
    if author_name is not None and not isinstance(author_name, str):
        raise ServiceError("author_name 必须为字符串", 400)
    if contact_info is not None and not isinstance(contact_info, str):
        raise ServiceError("contact_info 必须为字符串", 400)
    if author_name is None or contact_info is None:
        meta = (get_project_meta(project).get("meta") or {})
        if not isinstance(meta, dict):
            meta = {}
        if author_name is None:
            author_name = str(meta.get("author") or "").strip()
        if contact_info is None:
            contact_info = str(meta.get("contact") or "").strip()
    author_name = re.sub(r"[\r\n]+", " ", author_name or "").strip()
    contact_info = re.sub(r"[\r\n]+", " ", contact_info or "").strip()
    author_missing = not author_name
    if not author_name:
        author_name = "Author Name"
    if not contact_info:
        contact_info = "author@example.com"
    files = _iter_chapter_files(project)
    if not files:
        raise ServiceError(f"项目尚无章节可导出: {project}", 404)

    lines: list[str] = []
    total_words = 0
    chapter_contents: list[tuple[str, str]] = []
    _kept, _skipped = _read_chapters_for_export(files)
    if not _kept:
        raise ServiceError(f"项目章节全部读取失败，无可导出内容: {project}", 400)

    for no, content in _kept:
        total_words += export_word_count(content)
        first_line = re.sub(r"^#{1,6}\s*", "", content.split("\n", 1)[0].strip()).strip()
        looks_like_title = bool(first_line) and len(first_line) <= 60 and "。" not in first_line and "，" not in first_line
        if looks_like_title:
            ch_title = first_line
            ch_body = content.split("\n", 1)[1].strip() if "\n" in content else ""
        else:
            ch_title = f"CHAPTER {no}"
            ch_body = content
        chapter_contents.append((ch_title, ch_body))

    # Page 1 Header
    approx_words = max(100, int(round(total_words / 100.0) * 100))
    lines.append(f"{author_name}\n")
    if contact_info:
        lines.append(f"{contact_info}\n")
    lines.append(f"About {approx_words:,} words\n\n\n\n")

    # Title Block
    # 书名：Shunn 体裁要求标题大写，但 .upper() 对中文无意义（原样返回），
    # 只对含拉丁字母的名字生效，避免把「我的书」变成奇怪形式。
    title_line = project.upper() if any(c.isascii() and c.isalpha() for c in project) else project
    lines.append(f"{title_line}\n\nby {author_name}\n\n\n")

    # Chapters
    for i, (ch_title, ch_body) in enumerate(chapter_contents):
        if i > 0:
            lines.append("\n\n#\n\n")  # Standard Shunn scene/chapter break
        lines.append(f"{ch_title.upper()}\n\n")
        for para in ch_body.split("\n"):
            p = para.strip()
            if p:
                lines.append(f"     {p}\n\n")  # 5-space indentation, double spaced

    full_text = "".join(lines)
    filename = f"{project}-Shunn文稿-{date.today().isoformat()}.txt"
    return {
        "filename": filename,
        "content": full_text,
        "format": "shunn",
        "chapters": len(_kept),
        "words": total_words,
        "skipped": _skipped,
        # UI 据此提示「作者信息未填，稿件仍含占位符」
        "author_missing": author_missing,
    }


_SUPPORTED_EXPORT_FORMATS = frozenset({
    "txt", "text", "md", "markdown", "docx", "word", "epub", "ebook", "shunn", "manuscript",
})


def export_project(project: str, fmt: str = "txt") -> dict[str, Any]:
    """统一多格式导出入口：txt / md / docx / epub / shunn。"""
    if fmt is not None and not isinstance(fmt, str):
        raise ServiceError("format 必须为字符串", 400)
    fmt_clean = (fmt or "txt").lower().strip() or "txt"
    if fmt_clean not in _SUPPORTED_EXPORT_FORMATS:
        raise ServiceError(
            f"不支持的导出格式: {fmt!r}（仅支持 txt / md / docx / epub / shunn）",
            400,
        )
    if fmt_clean in ("docx", "word"):
        return export_project_docx(project)
    elif fmt_clean in ("md", "markdown"):
        return export_project_md(project)
    elif fmt_clean in ("epub", "ebook"):
        return export_project_epub(project)
    elif fmt_clean in ("shunn", "manuscript"):
        return export_project_shunn(project)
    return export_project_txt(project)


def get_project_meta(project: str) -> dict[str, Any]:
    """获取项目的平台生态、题材与企划元数据。

    2026-11-03：表不存在时（旧库、未跑迁移、测试沙盒）原先直接抛
    sqlite3.OperationalError，导致依赖它的导出（Shunn 读作者信息）整个失败。
    元数据缺失属于"没有就退回默认预设"，不该阻断导出，故捕获后按无记录处理。
    """
    proj = _require_project(project)
    try:
        conn = db.get_conn()
        row = conn.execute(
            "SELECT * FROM writing_projects_meta WHERE project = ?", (proj,)
        ).fetchone()
    except Exception as exc:  # noqa: BLE001 - 表缺失/库损坏都按"无元数据"处理
        _log.warning("读取项目元数据失败，使用默认预设: %s", exc)
        row = None
    if row:
        d = dict(row)
        try:
            d["meta"] = json.loads(d.get("meta_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            d["meta"] = {}
        return d
    # 若尚无元数据，返回默认预设
    return {
        "project": proj,
        "platform": "fanqie",
        "genre": "general",
        "target_words": 1000000,
        "summary": "",
        "meta": {},
        "created_at": datetime.now().isoformat(),
        "updated_at": datetime.now().isoformat(),
    }


def update_project_meta(
    project: str,
    platform: str | None = None,
    genre: str | None = None,
    target_words: int | None = None,
    summary: str | None = None,
    meta: dict | None = None,
) -> dict[str, Any]:
    """更新或创建项目的平台生态与企划元数据。"""
    proj = _require_project(project)
    current = get_project_meta(proj)
    new_platform = str(platform) if platform is not None else current["platform"]
    new_genre = str(genre) if genre is not None else current["genre"]
    new_target_words = int(target_words) if target_words is not None else current["target_words"]
    new_summary = str(summary) if summary is not None else current["summary"]
    new_meta = meta if meta is not None else current.get("meta", {})
    now = datetime.now().isoformat()

    with db.tx() as conn:
        conn.execute(
            """
            INSERT INTO writing_projects_meta
                (project, platform, genre, target_words, summary, meta_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project) DO UPDATE SET
                platform = excluded.platform,
                genre = excluded.genre,
                target_words = excluded.target_words,
                summary = excluded.summary,
                meta_json = excluded.meta_json,
                updated_at = excluded.updated_at
            """,
            (proj, new_platform, new_genre, new_target_words, new_summary, json.dumps(new_meta, ensure_ascii=False), now, now),
        )
    return get_project_meta(proj)

