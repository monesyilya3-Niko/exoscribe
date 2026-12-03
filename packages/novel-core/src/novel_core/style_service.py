"""文风深度集成服务层：风格分析 / 风格资产 / 风格应用。

打通 cw-style-creator 与 novel-lab 蒸馏层，实现文风的提取、存储、应用。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import config, engine_adapter, text_access
from .logging_setup import get_logger
from .services import ServiceError

_log = get_logger("style_service")

# 风格资产目录：**每次调用实时求值**。
# 2026-09-23（总工排查）修复：此前是模块级常量 ``STYLES_DIR = config.ASSETS_ROOT / "styles"``，
# 在导入期固化路径，测试重定向 ``config.ASSETS_ROOT`` 时不会跟随（与 system_service
# 的 ``_SETTINGS_FILE`` 同类隐患，后者已实际造成测试污染真实运行态）。
def _styles_dir() -> Path:
    return config.ASSETS_ROOT / "styles"


def _ensure_styles_dir() -> Path:
    d = _styles_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sanitize_name(name: str) -> str:
    """校验风格名：必须是字符串、非空、无路径分隔符。"""
    if not isinstance(name, str):
        raise ServiceError("风格名必须为字符串", 400)
    if not name or not name.strip():
        raise ServiceError("风格名不能为空", 400)
    n = name.strip()
    if any(ch in n for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
        raise ServiceError(f"非法风格名: {name!r}", 400)
    if not re.fullmatch(r"[A-Za-z0-9_\-一-鿿]+", n):
        raise ServiceError(f"风格名只允许中英文/数字/下划线/连字符: {name!r}", 400)
    # 长度上限（2026-10-12 补）：名直接拼进文件路径，超长会撞 Windows MAX_PATH
    # 以 FileNotFoundError 变 500（实测 10000 字符名触发）。
    # 60 与 writing_service 的项目名上限保持同一量级。
    if len(n) > 60:
        raise ServiceError("风格名过长（最多 60 个字符）", 400)
    if n.split(".")[0].upper() in text_access.WIN_RESERVED_NAMES:
        raise ServiceError(f"风格名不能使用 Windows 保留名: {name!r}", 400)
    return n


def _number(value: Any, default: float) -> float:
    """取指标数值：风格卡是磁盘上的 JSON，用户手改过一个字段就可能变成字符串，
    直接拿去和阈值比较会在 `str < int` 上抛 TypeError（表现为 500）。
    非数值一律退回默认值，让建议仍然可用。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value)


def analyze_style(text: str, name: str = "") -> dict[str, Any]:
    """分析文本风格特征，返回结构化风格卡。

    提取维度：句长分布 / 对话密度 / 情绪词密度 / 标点习惯 / 段落节奏 / 常用词
    """
    # 服务层不信任调用方：/api/style/analyze 的 text 来自请求体，
    # 传成数字或对象时下面第一句就会 TypeError 变成 500（用户只看到"内部错误"）。
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    if not text or len(text.strip()) < 100:
        raise ServiceError("文本太短，至少需要 100 字", 400)

    # 句长分析：切句口径走引擎的 metrics.SENT_RE（见 engine_adapter.split_sentences）
    sentences = engine_adapter.split_sentences(text)
    sent_lengths = [len(s) for s in sentences]
    avg_sent_len = sum(sent_lengths) / len(sent_lengths) if sent_lengths else 0

    # 对话密度：口径走引擎的 metrics.dialogue_char_count。
    # 这里原来是自己写的 `[“「]...[”」]` 正则，只认 ASCII 引号和直角引号，
    # 中文弯引号 “…” 整段漏计——本仓库正文绝大多数用弯引号，实测一段
    # 对白占 17% 的稿子被读成 4%，apply_style_prompt 于是给出"对话密度较低、
    # 以叙述为主"的反向建议。
    dialogue_chars = engine_adapter.dialogue_char_count(text)
    dialogue_ratio = dialogue_chars / len(text) if text else 0

    # 情绪词密度（常见情绪词）
    emotion_words = ['心', '泪', '笑', '怒', '怕', '爱', '恨', '痛', '暖', '冷',
                     '紧张', '害怕', '开心', '难过', '愤怒', '惊讶', '感动']
    emotion_count = sum(text.count(w) for w in emotion_words)
    emotion_density = emotion_count / len(text) * 1000  # 每千字

    # 标点习惯
    punct_counts = {
        '句号': text.count('。'),
        '感叹号': text.count('！'),
        '问号': text.count('？'),
        '省略号': text.count('……'),
        '破折号': text.count('——'),
        '逗号': text.count('，'),
    }

    # 段落节奏
    paragraphs = [p.strip() for p in text.split('\n') if p.strip()]
    para_lengths = [len(p) for p in paragraphs]
    avg_para_len = sum(para_lengths) / len(para_lengths) if para_lengths else 0
    short_para_ratio = sum(1 for p in para_lengths if p < 50) / len(para_lengths) if para_lengths else 0

    # 常用词（简单分词）
    words = re.findall(r'[一-鿿]{2,4}', text)
    word_freq = {}
    for w in words:
        word_freq[w] = word_freq.get(w, 0) + 1
    top_words = sorted(word_freq.items(), key=lambda x: -x[1])[:20]

    style_card = {
        "name": name or "未命名风格",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "metrics": {
            "avg_sentence_length": round(avg_sent_len, 1),
            "sentence_count": len(sentences),
            "dialogue_ratio": round(dialogue_ratio, 3),
            "emotion_density": round(emotion_density, 2),
            "avg_paragraph_length": round(avg_para_len, 1),
            "short_paragraph_ratio": round(short_para_ratio, 3),
            "total_chars": len(text),
        },
        "punctuation": punct_counts,
        "top_words": [{"word": w, "count": c} for w, c in top_words],
        "sample_length": min(len(text), 500),
    }

    return style_card


def _rel_or_name(fp: Path) -> str:
    """返回相对 ROOT_DIR 的路径；不在项目根内时退回 ``<目录名>/<文件名>``。

    2026-09-23（总工排查）：``save_style`` 原先直接 ``fp.relative_to(config.ROOT_DIR)``，
    当 ASSETS_ROOT 不在项目根内（测试隔离到临时目录、或未来改成外部资产目录）时抛
    ``ValueError`` —— 这既让本模块**无法被隔离测试**（此前零测试覆盖的原因之一），
    也与 ``gui/migrate.py::_rel_path`` 的既有口径不一致。统一为同样的回退语义。
    """
    try:
        return str(fp.relative_to(config.ROOT_DIR))
    except ValueError:
        return f"{fp.parent.name}/{fp.name}"


def _to_snake_keys(node):
    """递归把 camelCase 键改回 snake_case（2026-11-05）。

    前端拿到的 analyze 结果是**已转 camelCase** 的（client.ts 的 deepToCamel），
    用户点「保存」时原样回传，后端原先也原样落盘——于是磁盘上变成
    ``avgSentenceLength`` / ``createdAt``，而读取侧（list_styles、
    apply_style_prompt）按 snake 读，指标全部落空：
    「句长 - 字 | 对话 0%」，应用风格时还会给出反方向建议。

    以 snake_case 为磁盘上的唯一格式：保存入口统一归一化。
    """
    if isinstance(node, list):
        return [_to_snake_keys(x) for x in node]
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if isinstance(k, str):
                k = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", k).lower()
            out[k] = _to_snake_keys(v)
        return out
    return node


def save_style(name: str, style_card: dict[str, Any]) -> dict[str, Any]:
    """保存风格卡到资产目录。"""
    n = _sanitize_name(name)
    if not isinstance(style_card, dict):
        raise ServiceError("style_card 必须为 JSON 对象", 400)
    d = _ensure_styles_dir()
    fp = d / f"{n}.json"
    if fp.exists():
        raise ServiceError(f"风格已存在: {n}", 409)
    # 归一化键名：前端回传的是 camelCase（见 _to_snake_keys 文档）
    style_card = _to_snake_keys(style_card)
    style_card["name"] = n
    # 原子写（tmp + os.replace）：直接 write_text 时进程被杀会留下半份 JSON，
    # 之后 list_styles 只会 warn 并跳过它，用户看到的是"风格卡凭空消失"。
    tmp = d / f".{n}.json.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(json.dumps(style_card, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, fp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return {"name": n, "path": _rel_or_name(fp), "saved": True}


def list_styles() -> list[dict[str, Any]]:
    """列出已保存的风格卡。"""
    _ensure_styles_dir()
    styles = []
    for fp in sorted(_styles_dir().glob("*.json")):
        try:
            data = json.loads(fp.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                _log.warning(f"跳过非对象结构的文风档案 {fp.name}")
                continue
            metrics = data.get("metrics")
            created_at = data.get("created_at", "")
            styles.append({
                "name": fp.stem,
                "created_at": created_at if isinstance(created_at, str) else "",
                "metrics": metrics if isinstance(metrics, dict) else {},
            })
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning(f"跳过无法解析的文风档案 {fp.name}: {exc}")
            continue
    return styles


def get_style(name: str) -> dict[str, Any]:
    """获取风格卡详情。"""
    n = _sanitize_name(name)
    fp = _styles_dir() / f"{n}.json"
    if not fp.is_file():
        raise ServiceError(f"风格不存在: {n}", 404)
    try:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ServiceError(f"风格文件损坏: {exc}", 500) from exc
    if not isinstance(data, dict):
        raise ServiceError("风格文件损坏：顶层须为 JSON 对象", 500)
    return data


def delete_style(name: str) -> dict[str, Any]:
    """删除风格卡。"""
    n = _sanitize_name(name)
    fp = _styles_dir() / f"{n}.json"
    if not fp.is_file():
        raise ServiceError(f"风格不存在: {n}", 404)
    fp.unlink()
    return {"deleted": n}


def apply_style_prompt(style_name: str, base_prompt: str) -> dict[str, Any]:
    """将风格卡应用到写作 prompt，生成风格增强版 prompt。

    基于风格卡的指标，生成风格指导段落并追加到 base_prompt。
    """
    if not isinstance(base_prompt, str):
        raise ServiceError("base_prompt 必须为字符串", 400)
    style = get_style(style_name)
    raw_metrics = style.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else {}

    # 根据指标生成风格指导
    guidance = []

    avg_sent = _number(metrics.get("avg_sentence_length"), 20)
    if avg_sent < 15:
        guidance.append("- 句子偏短，保持简洁有力的节奏")
    elif avg_sent > 40:
        guidance.append("- 句子偏长，注意适当断句避免冗长")
    else:
        guidance.append(f"- 句长适中（平均 {avg_sent} 字），保持自然节奏")

    dialogue_ratio = _number(metrics.get("dialogue_ratio"), 0.2)
    if dialogue_ratio > 0.3:
        guidance.append("- 对话密度较高，多用对话推进剧情")
    elif dialogue_ratio < 0.1:
        guidance.append("- 对话密度较低，以叙述和描写为主")
    else:
        guidance.append(f"- 对话占比约 {dialogue_ratio*100:.0f}%，对话与叙述平衡")

    emotion_density = _number(metrics.get("emotion_density"), 5)
    if emotion_density > 10:
        guidance.append("- 情绪词密度高，注重情感表达")
    elif emotion_density < 3:
        guidance.append("- 情绪词密度低，以克制内敛为主")
    else:
        guidance.append(f"- 情绪表达适中（每千字约 {emotion_density:.0f} 个情绪词）")

    short_para = _number(metrics.get("short_paragraph_ratio"), 0.3)
    if short_para > 0.4:
        guidance.append("- 短段落较多，节奏明快")
    else:
        guidance.append("- 段落较长，注重叙述连贯")

    style_section = "\n".join(guidance)
    enhanced_prompt = f"{base_prompt}\n\n【风格指导】\n{style_section}"

    return {
        "style_name": style_name,
        "base_prompt_length": len(base_prompt),
        "enhanced_prompt": enhanced_prompt,
        "enhanced_prompt_length": len(enhanced_prompt),
        "guidance": guidance,
    }
