"""引擎适配层：唯一 import novel-lab scripts/ 模块的地方。

职责：
1. 注入 ``scripts/`` 到 ``sys.path``，使 ``sampler``/``pipeline`` 等扁平名可 import。
2. 薄封装章切分（sampler）、批次切分（新增）、量化指标（metrics）。
3. 单批分析：复用 pipeline 的 load_prompt / build_user_input / run_pass / extract_json，
   但把输入切片缩小到「单批文本」，metrics 用整书缓存复用（不修改 pipeline 源码）。
4. 资产组装（整书跑完后统一组装 voice-card / 观测）。

注意：本模块是唯一接触 scripts/ 的地方，其他 gui 模块不得 import novel-lab 脚本。
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import config
from .logging_setup import get_logger

_log = get_logger("engine_adapter")

# ---------------------------------------------------------------------------
# sys.path 注入（启动时执行一次）
# ---------------------------------------------------------------------------
if str(config.SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(config.SCRIPTS_DIR))
# P2-6：`from scripts import genre_registry` 走包路径，需要项目根也在 sys.path；
# 只靠 cwd 不可靠（异常 cwd 拉起的启动器）。与 SCRIPTS_DIR 共存：扁平 import 走
# SCRIPTS_DIR，包 import 走 ROOT_DIR，互不冲突。
if str(config.ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(config.ROOT_DIR))

# 延迟 import，避免模块级副作用在 self-check 前就触发。
_sampler = None
_pipeline = None
_metrics = None
_llm_client = None


def _get_sampler():
    global _sampler
    if _sampler is None:
        import sampler as _sampler  # type: ignore
    return _sampler


def _get_pipeline():
    global _pipeline
    if _pipeline is None:
        import pipeline as _pipeline  # type: ignore
    return _pipeline


def _get_metrics():
    global _metrics
    if _metrics is None:
        import metrics as _metrics  # type: ignore
    return _metrics


def _get_llm_client():
    global _llm_client
    if _llm_client is None:
        import llm_client as _llm_client  # type: ignore
    return _llm_client


# 延迟 import：report / report_craft / consistency 等报告与打分脚本。
_report = None
_report_craft = None
_consistency = None


def _get_report():
    global _report
    if _report is None:
        import report as _report  # type: ignore
    return _report


def _get_report_craft():
    global _report_craft
    if _report_craft is None:
        import report_craft as _report_craft  # type: ignore
    return _report_craft


def _get_consistency():
    global _consistency
    if _consistency is None:
        import consistency as _consistency  # type: ignore
    return _consistency


# 延迟 import：model_config / distill / compliance（gui 服务层经本模块触碰）。
_model_config = None
_distill = None
_compliance = None


def _get_model_config():
    global _model_config
    if _model_config is None:
        import model_config as _model_config  # type: ignore
    return _model_config


def _get_distill():
    global _distill
    if _distill is None:
        import distill as _distill  # type: ignore
    return _distill


def _get_compliance():
    global _compliance
    if _compliance is None:
        import compliance as _compliance  # type: ignore
    return _compliance


# ---------------------------------------------------------------------------
# 章切分（复用 sampler）
# ---------------------------------------------------------------------------

def split_chapters(text: str) -> list[tuple[str, str]]:
    """把整本文本切成 [(标题, 正文), ...]，过滤空章。"""
    return _get_sampler().split_chapters(text)


def count_skipped_empty_chapters(text: str) -> int:
    """统计切章时因正文为空而被跳过的章数（2026-11-04）。

    导入报告用：用户「导入了 50 章却只看到 48 章」时，需要一句解释，
    否则会以为丢内容了。空章过滤本身是正确的——拆书无从分析空正文。

    ⚠️ 「（无标题开头）」前导段不算（2026-11-05 修）：稿子开头有空白行时，
    切章器会产出一个正文为空的前导段，它被 filter 掉后原实现算成"跳过 1 章"。
    实测：`\\n\\n第1章…第2章…` → total=2 但 skipped_empty=1，
    用户看到"跳过了 1 章"却找不到哪一章少了。
    """
    sampler = _get_sampler()
    all_chaps = sampler.split_chapters_all(text)
    kept = len(sampler.split_chapters(text))
    # 只统计**有标题**的空章；无标题前导段不参与
    titled_total = sum(1 for title, _body in all_chaps
                       if title and title != "（无标题开头）")
    return max(0, titled_total - kept)


def detect_volumes(chapters: list[tuple[str, str]]) -> list[tuple[int, int]]:
    """按『第X卷』切分卷边界，返回 [(start, end), ...] 索引对（0 起）。"""
    return _get_sampler().detect_volumes(chapters)


# ---------------------------------------------------------------------------
# 批次切分（新增薄封装）
# ---------------------------------------------------------------------------

def split_batches(text: str, batch_size: int) -> list[dict[str, Any]]:
    """把一段文本按 ``batch_size`` 字符切成批次列表。

    尽量在换行/句号边界断开，避免把一个句子劈成两半；单批硬上限即 batch_size。

    Returns:
        [{"batch_index": 0, "char_start": 0, "char_end": 100, "text": "...", ...}, ...]
    """
    if batch_size <= 0:
        raise ValueError(f"batch_size 必须为正整数，得到 {batch_size}")

    text = text or ""
    if not text.strip():
        return []

    batches: list[dict[str, Any]] = []
    start = 0
    total = len(text)
    bidx = 0
    while start < total:
        end = min(start + batch_size, total)
        # 若未到文末，尽量回退到最近的换行或句末边界。
        if end < total:
            cut = _find_cut_boundary(text, start, end)
            end = cut if cut > start else end
        segment = text[start:end]
        if segment.strip():
            batches.append({
                "batch_index": bidx,
                "char_start": start,
                "char_end": end,
                "text": segment,
            })
            bidx += 1
        start = end
    return batches


def _find_cut_boundary(text: str, start: int, end: int) -> int:
    """在 [start, end) 内回退查找最近的换行/句号边界，返回可用的切点。"""
    window = text[start:end]
    # 优先换行
    nl = window.rfind("\n")
    if nl > len(window) // 2:
        return start + nl + 1
    # 其次中文句末标点
    best = -1
    for ch in ("。", "！", "？", "…", "；", "！", "？"):
        idx = window.rfind(ch)
        if idx > best:
            best = idx
    if best > len(window) // 2:
        return start + best + 1
    return end


# ---------------------------------------------------------------------------
# 量化指标（整书算一次，缓存复用）
# ---------------------------------------------------------------------------

def compute_metrics(text: str) -> dict[str, Any]:
    """对整本书算一次量化指标（metrics.compute），供单批分析复用。"""
    return _get_metrics().compute(text)


def split_sentences(text: str) -> list[str]:
    """按引擎口径切句：``metrics.SENT_RE``（。！？!?…;； 与换行都算句边界）。

    gui 层不要自己写 ``[。！？!?]``：那样会漏掉省略号、分号和换行，同一篇稿子
    在文风卡和引擎报告里得到两个不同的句数/句长（style_service 就因此把
    140 句读成 100 句，平均句长 5.6 读成 8.4）。
    """
    parts = _get_metrics().SENT_RE.split(text)
    return [s.strip() for s in parts if s.strip()]


def dialogue_char_count(text: str) -> int:
    """引号内字符数（近似对白字数），口径唯一来源是 ``scripts/metrics``。

    支持 ASCII ``"..."``、中文弯引号 ``“...”``、直角引号 ``「...」``/``『...』`` 与
    ``‘...’``。gui 层不要自己写引号正则：本仓库绝大多数正文用弯引号，
    自己写的那一版会整段漏计（style_service 就因此把 17% 对白读成 4%）。
    """
    return _get_metrics().dialogue_char_count(text)


# ---------------------------------------------------------------------------
# 单批分析（核心难点 A2 的解法：切片缩小到单批）
# ---------------------------------------------------------------------------

# 每个 pass 的切片结构 key（与 sampler.build_slices 输出对齐）。
_PASS_SLICE_KEY = {
    "pass1_structure": "pass1_structure",
    "pass2_character": "pass2_character",
    "pass3_style": "pass3_style",
    "pass4_commercial": "pass4_commercial",
    "pass5_craft": "pass5_craft",
}


def build_single_batch_slices(
    kind: str,
    chapter_index: int,
    chapter_title: str,
    batch_text: str,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    """把「单批文本」构造成 pipeline.build_user_input 需要的切片结构。

    这是 GUI 单章单批粒度与 pipeline 整书粒度的衔接点：
    - pass1_structure / pass3_style / pass4_commercial 都吃 ``chapters`` 列表，
      这里只放一个「章」条目，text 为该批文本，tail500 取批末 500 字。
    - pass2_character 吃 ``dialogues`` 列表。

    2026-11-04 修复：pass2 此前**硬编码返回空 dialogues**，注释理由是
    「对话抽取依赖跨批上下文」。实测不成立——``sampler.extract_dialogue``
    接受任意 ``(title, body)`` 列表，单批照样能抽出对话。空 dialogues 的后果是
    GUI 下 pass2 每一批都拿不到输入，模型回「请把小说文本发给我」，
    该 pass 必然失败（而失败还被记成 success，见 pipeline._has_payload）。
    """
    reason = f"批次切片（第{chapter_index}章第{_batch_reason(batch_text)}）"
    chapter_entry = {
        "index": chapter_index,
        "title": chapter_title,
        "text": batch_text,
        "tail500": batch_text[-500:],
        "reason": reason,
    }
    if kind == "pass2_character":
        # 单批也能抽对话：把本批当一个"章"传进去，索引 0
        dialogues = _get_sampler().extract_dialogue(
            [(chapter_title, batch_text)], [0])
        return {"pass2_character": {"dialogues": dialogues}}
    if kind == "pass1_structure":
        return {"pass1_structure": {"chapters": [chapter_entry]}}
    if kind == "pass3_style":
        return {"pass3_style": {"chapters": [chapter_entry]}}
    if kind == "pass4_commercial":
        return {"pass4_commercial": {"chapters": [chapter_entry]}}
    if kind == "pass5_craft":
        # build_user_input(pass5) 会同时读 pass1（开篇）与 pass3（中段/高潮）切片；
        # 单批模式下两处都填当前批，保证模型拿到正文而不是空提示。
        return {
            "pass1_structure": {"chapters": [chapter_entry]},
            "pass3_style": {"chapters": [chapter_entry]},
        }
    raise ValueError(f"未知 Pass: {kind}")


def _batch_reason(_text: str) -> str:
    return "批"


def run_batch(
    kind: str,
    chapter_index: int,
    chapter_title: str,
    batch_text: str,
    metrics: dict[str, Any],
    dry_run: bool = False,
    model_id: str | None = None,
) -> dict[str, Any]:
    """对单批文本执行一次 pass 分析，返回结果 dict。

    复用 pipeline.load_prompt / build_user_input / run_pass，不改 pipeline 源码。
    """
    pipeline = _get_pipeline()
    slices = build_single_batch_slices(kind, chapter_index, chapter_title, batch_text, metrics)
    return pipeline.run_pass(kind, slices, metrics, dry_run=dry_run, model_id=model_id)


# ---------------------------------------------------------------------------
# 资产组装（整书跑完后统一组装）
# ---------------------------------------------------------------------------

def assemble_voice_card(
    name: str,
    genre: str,
    manifest: dict[str, Any],
    pass2: dict[str, Any],
    pass3: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    """组装 voice-card（复用 pipeline.assemble_voice_card）。"""
    return _get_pipeline().assemble_voice_card(name, genre, manifest, pass2, pass3, metrics)


def assemble_obs(kind: str, name: str, genre: str, pass_out: dict[str, Any]) -> dict[str, Any]:
    """组装结构/商业观测（复用 pipeline.assemble_obs）。"""
    return _get_pipeline().assemble_obs(kind, name, genre, pass_out)


def extract_json(raw: str) -> dict[str, Any]:
    """LLM 输出 → JSON（复用 pipeline.extract_json）。"""
    return _get_pipeline().extract_json(raw)


def load_prompt(kind: str) -> tuple[str, str]:
    """读取 prompt 模板 (system, user_template)（复用 pipeline.load_prompt）。"""
    return _get_pipeline().load_prompt(kind)


def build_takeover_slice_text(
    pass_name: str,
    slices: dict[str, Any],
    metrics: dict[str, Any],
    chapters: list[Any] | None = None,
    max_chars: int = 40000,
) -> str:
    """组装 Web-AI 离线接管用的采样切片文本（控制上下文体积上限 ≤ max_chars）。"""
    parts: list[str] = []
    if pass_name == "pass2_character":
        dialogues = (slices.get("pass2_character") or {}).get("dialogues") or []
        for d in dialogues:
            if not isinstance(d, dict):
                continue
            parts.append(
                f"[第{d.get('chapter', '?')}章 {d.get('title', '')}] "
                f"前:{d.get('before', '')} | 对话:{d.get('line', '')} | 后:{d.get('after', '')}"
            )
        joined = "\n".join(parts)
    elif pass_name in ("pass1_structure", "pass3_style", "pass4_commercial"):
        ch_list = (slices.get(pass_name) or {}).get("chapters") or []
        for i, c in enumerate(ch_list, start=1):
            if not isinstance(c, dict):
                continue
            idx = c.get("index", i)
            title = c.get("title", "")
            reason = f"（{c['reason']}）" if c.get("reason") and pass_name == "pass1_structure" else ""
            body = str(c.get("text") or "")
            if pass_name == "pass1_structure" and c.get("tail500"):
                parts.append(f"## 第{idx}章 {title}{reason}\n{body}\n【章末500字】\n{c['tail500']}")
            else:
                parts.append(f"## 第{idx}章 {title}\n{body}")
        joined = "\n\n".join(parts)
    elif pass_name == "pass5_craft":
        # 提取最多 6 章代表性切片：前 3 章 + 中段 2 章 + 末 1 章
        src_chs: list[dict[str, Any]] = list(
            (slices.get("pass1_structure") or {}).get("chapters") or []
        )
        if not src_chs:
            src_chs = list((slices.get("pass3_style") or {}).get("chapters") or [])
        if not src_chs and chapters:
            for i, item in enumerate(chapters, start=1):
                if isinstance(item, (tuple, list)) and len(item) >= 2:
                    src_chs.append({"index": i, "title": str(item[0] or f"第{i}章"), "text": str(item[1] or "")})
                elif isinstance(item, dict):
                    src_chs.append({
                        "index": item.get("index", i),
                        "title": str(item.get("title") or f"第{i}章"),
                        "text": str(item.get("text") or ""),
                    })
        n = len(src_chs)
        if n <= 6:
            picked = src_chs
        else:
            mid = n // 2
            raw_idxs = [0, 1, 2, max(3, mid - 1), max(3, mid), n - 1]
            seen_pos: set[int] = set()
            picked = []
            for pos in raw_idxs:
                if 0 <= pos < n and pos not in seen_pos:
                    seen_pos.add(pos)
                    picked.append(src_chs[pos])
        per_ch_budget = max(2000, (max_chars - 512) // max(len(picked), 1))
        for i, c in enumerate(picked, start=1):
            idx = c.get("index", i)
            title = c.get("title", "")
            body = str(c.get("text") or "")
            if len(body) > per_ch_budget:
                half = per_ch_budget // 2
                body = body[:half] + "\n…[章节中段省略]…\n" + body[-half:]
            parts.append(f"## 第{idx}章 {title}\n{body}")
        joined = "\n\n".join(parts)
    else:
        raise ValueError(f"未知 Pass: {pass_name}")

    if len(joined) > max_chars:
        joined = joined[:max_chars] + "\n…[已截断至上下文安全上限]"
    return joined


def any_model_configured() -> bool:
    """是否有外部模型配置（复用 llm_client.any_model_configured）。"""
    return _get_llm_client().any_model_configured()


def any_model_ready() -> bool:
    """是否存在至少一个已具备可用密钥（或本地免密）的模型。"""
    llm = _get_llm_client()
    fn = getattr(llm, "any_model_ready", None)
    return bool(fn()) if callable(fn) else bool(llm.any_model_configured())


def is_auth_or_quota_error(exc: BaseException | str) -> bool:
    """判断异常是否属于不可通过继续跑下一批恢复的鉴权/欠费/无模型错误。"""
    msg = str(exc or "")
    low = msg.lower()
    return any(tok in low for tok in (
        "http 401", "http 402", "http 403", "subscription_required",
        "payment required", "insufficient_quota", "insufficient balance",
        "invalid_api_key", "authentication",
    )) or any(tok in msg for tok in (
        "尚未配置任何模型", "未配置 API Key", "余额不足", "欠费",
    ))


def list_models() -> list[dict[str, Any]]:
    """列出已配置模型（不含密钥），供 /api/config/models 使用。"""
    llm = _get_llm_client()
    cfg = llm.load_models()
    models = cfg.get("models", {})
    is_keyless_local = getattr(llm, "_is_keyless_local_model", None)
    result = []
    for mid, m in models.items():
        env_name = m.get("api_key_env", "")
        has_env = bool(env_name and __import__("os").environ.get(env_name))
        has_secret = bool(llm.load_secrets().get(mid))
        has_key = has_env or has_secret
        is_ready = bool(
            has_key
            or m.get("protocol") == "ollama"
            or (callable(is_keyless_local) and is_keyless_local(m))
        )
        result.append({
            "id": mid,
            "model_name": m.get("model_name", ""),
            "protocol": m.get("protocol", "openai"),
            "base_url": m.get("base_url", ""),
            "has_key": has_key,
            "ready": is_ready,
        })
    return result


# ---------------------------------------------------------------------------
# 报告生成 / 打分（复用 report.py / report_craft.py / consistency.py 原子函数）
# ---------------------------------------------------------------------------

def build_report(
    voice: dict[str, Any],
    structure: dict[str, Any],
    commercial: dict[str, Any],
    title_override: str | None = None,
) -> str:
    """拆书报告：voice-card + structure + commercial → Markdown 文本。

    复用 ``report.build_report``（原子函数），不复用其 ``main`` 端到端编排。
    """
    return _get_report().build_report(voice, structure, commercial, title_override=title_override)


def render_craft_report(craft: dict[str, Any]) -> str:
    """笔法报告：craft-card → Markdown 文本（复用 ``report_craft.render_craft_report``）。"""
    return _get_report_craft().render_craft_report(craft)


def combined_report_ok(
    book_chars: int,
    craft_chars: int,
    *,
    book_text: str | None = None,
    craft_text: str | None = None,
) -> dict[str, Any]:
    """铁律二判定（纯长度，不读盘）——供 GUI **写盘前**校验使用。

    2026-09-23 新增（总工排查）：GUI 原先「先写盘 → 再校验」，校验失败只抑制
    ``report_ready`` 事件，不达标的两份报告仍留在 reports/ 里。现改为先用本函数
    判定，通过才落盘。门槛与口径与 CLI 共用 ``scripts/report.py`` 的同一实现。

    Returns:
        dict: {book_chars, craft_chars, total, ok, min_chars}
    """
    return _get_report().combined_report_ok(
        book_chars, craft_chars, book_text=book_text, craft_text=craft_text
    )


def check_report_min_length(reports_dir, name: str) -> dict[str, Any]:
    """铁律二「真·合计口径」校验：拆书报告 + 笔法分析 合计 ≥ 10000 字符。

    【为何需要】该校验原先只内联在 CLI 的 ``novel.py 分析`` 收尾，GUI 生成报告后
    直接发布 report_ready，把铁律二整条绕过——低于门槛的报告照样当合格品交付。
    本函数把校验暴露给 GUI，与 CLI 共用 ``scripts/report.py`` 的同一实现（单一来源）。

    Returns:
        dict: {book_chars, craft_chars, total, ok, min_chars, book_path, craft_path}
    """
    return _get_report().check_combined_report_length(reports_dir, name)


def score_text(voice_card: dict[str, Any], text: str, label: str = "") -> dict[str, Any]:
    """一致性打分：voice-card + 章节文本 → (score, details, raw) 归一化为 dict。

    复用 ``consistency.score_text``（原子函数），返回结构化结果供章节打分图使用。
    """
    total_score, details, raw = _get_consistency().score_text(voice_card, text, label=label)
    return {"score": float(total_score), "details": details, "raw": raw}


def get_pass5_craft(book_id: str) -> dict[str, Any] | None:
    """预留：读取某书 pass5（笔法）craft-card 资产。阶段一尽力而为，通常返回 None。"""
    _ = book_id
    return None


# ---------------------------------------------------------------------------
# W10 阶段二扩展：写作 / 质检 / 组装原子函数包装
# ---------------------------------------------------------------------------

def _get_inject():
    global _inject
    if _inject is None:
        import inject as _inject  # type: ignore
    return _inject


def _get_write():
    global _write
    if _write is None:
        import write as _write  # type: ignore
    return _write


def _get_chapter_check():
    global _chapter_check
    if _chapter_check is None:
        import chapter_check as _chapter_check  # type: ignore
    return _chapter_check


def _get_book_quality():
    global _book_quality
    if _book_quality is None:
        import book_quality as _book_quality  # type: ignore
    return _book_quality


def _get_qc():
    global _qc
    if _qc is None:
        import qc as _qc  # type: ignore
    return _qc


def _get_normalize():
    global _normalize
    if _normalize is None:
        import normalize as _normalize  # type: ignore
    return _normalize


def _get_assemble():
    global _assemble
    if _assemble is None:
        import assemble as _assemble  # type: ignore
    return _assemble


_validate = None


def _get_validate():
    global _validate
    if _validate is None:
        import validate as _validate  # type: ignore
    return _validate


_inject = None
_write = None
_chapter_check = None
_book_quality = None
_qc = None
_normalize = None
_assemble = None


# --- 注入（inject.py）---

def build_writing_prompt(voice: dict[str, Any], structure: dict | None = None,
                         commercial: dict | None = None, genre_pack: dict | None = None,
                         craft_card: dict | None = None, distilled: dict | None = None,
                         context_intent: str | None = None,
                         tracking_state: dict | None = None,
                         genre_prose_card: dict | None = None) -> str:
    """资产 → 写作 system prompt（inject.build_prompt）。"""
    return _get_inject().build_prompt(
        voice, structure=structure, commercial=commercial, genre_pack=genre_pack,
        craft_card=craft_card, distilled=distilled, context_intent=context_intent,
        tracking_state=tracking_state, genre_prose_card=genre_prose_card)


# --- 写作（write.py 原子 + llm_client）---

def llm_chat(user: str, system: str, task: str = "writing", max_tokens: int = 6000,
             temperature: float = 0.8, json_mode: bool = False) -> dict[str, Any]:
    """LLM 对话调用（llm_client.chat）。无模型时由调用方先判 any_model_configured()。"""
    return _get_llm_client().chat(user=user, system=system, task=task,
                                  max_tokens=max_tokens, temperature=temperature,
                                  json_mode=json_mode)


# ---------------------------------------------------------------------------
# 模型管理 / 蒸馏 / 合规（gui 服务层经此触碰 scripts/）
# 铁律：只有本模块可以直接 import scripts/；其他 gui 模块一律走这里。
# ---------------------------------------------------------------------------

def models_load() -> dict[str, Any]:
    """读取模型配置（复用 llm_client.load_models）。供 model_service。"""
    return _get_llm_client().load_models()


def models_save(cfg: dict[str, Any]) -> None:
    """保存模型配置（复用 llm_client.save_models）。供 model_service。"""
    _get_llm_client().save_models(cfg)


def secrets_load() -> dict[str, Any]:
    """读取模型密钥（复用 llm_client.load_secrets）。供 model_service。"""
    return _get_llm_client().load_secrets()


def secrets_save(secrets: dict[str, Any]) -> None:
    """保存模型密钥（复用 llm_client.save_secrets）。供 model_service。"""
    _get_llm_client().save_secrets(secrets)


def model_test(model_id: str) -> dict[str, Any]:
    """模型连通性测试（复用 llm_client.test_model）。供 model_service。"""
    return _get_llm_client().test_model(model_id)


def model_presets() -> dict[str, Any]:
    """内置服务商预设（复用 model_config.PRESETS）。供 model_service。"""
    return {"presets": _get_model_config().PRESETS}


def distill_run(genre: str, book_names: list[str] | None = None) -> dict[str, Any]:
    """题材蒸馏（复用 distill.run_distill）。供 advanced_service。

    直接把 ``config.ASSETS_ROOT`` 传给 ``run_distill(..., assets_dir=..., require_non_empty=True)``，
    使采集输入与落盘输出统一锚定用户资产目录，并在 0 规则空壳时直接抛 ``ValueError`` 拦截。
    """
    dest_root = config.ASSETS_ROOT
    dest_root.mkdir(parents=True, exist_ok=True)
    result = _get_distill().run_distill(
        genre,
        book_names=book_names,
        assets_dir=dest_root,
        require_non_empty=True,
    )
    result["written"] = [str(Path(p)) for p in result.get("written", [])]
    return result


def preview_aggregate_genre(genre: str) -> dict[str, Any]:
    """离线统计同题材多本书特征共性与阈值分布（不调 LLM，供 GUI 聚合预览）。"""
    import pass5_aggregate as _agg  # type: ignore

    books, mismatches = _agg.collect_books(genre, None, assets_dir=config.ASSETS_ROOT)
    if len(books) < 3:
        return {"books": [b["name"] for b in books], "mismatches": mismatches, "thresholds": {}}
    rates = _agg.extract_features(books)
    thresholds = _agg.summarize_thresholds(rates)
    prompt = _agg.build_prompt(books, thresholds)
    return {
        "books": [b["name"] for b in books],
        "mismatches": mismatches,
        "feature_rates": {k: round(v, 3) for k, v in sorted(rates.items(), key=lambda x: -x[1])},
        "thresholds": thresholds,
        "prompt": prompt,
    }


def run_offline_analysis(
    book_id: str,
    title: str,
    chapters: list[Any],
    genre: str = "unknown",
    reason: str = "离线量化拆解与 AI 接管模式",
) -> dict[str, Any]:
    """无外部模型时的离线拆解闭环：分层采样 + 全书量化 + 生成 AI 接管任务清单。"""
    ch_tuples: list[tuple[str, str]] = []
    for i, c in enumerate(chapters):
        if isinstance(c, (tuple, list)) and len(c) >= 2:
            ch_tuples.append((str(c[0] or f"第{i + 1}章"), str(c[1] or "")))
        elif isinstance(c, dict):
            ch_tuples.append((str(c.get("title") or f"第{i + 1}章"), str(c.get("text") or "")))
    full_text = "\n\n".join(f"{t}\n{b}" for t, b in ch_tuples)
    sampler_mod = _get_sampler()
    sel = sampler_mod.select(ch_tuples) if ch_tuples else []
    slices = sampler_mod.build_slices(ch_tuples, sel) if ch_tuples else {}
    sample_words = sum(
        len(str(c.get("text", "")).replace("\n", "").replace(" ", ""))
        for c in slices.get("pass1_structure", {}).get("chapters", [])
    )
    manifest = {
        "book": book_id,
        "title": title,
        "total_chapters": len(ch_tuples),
        "selected_count": len(sel),
        "selected_indices": [i + 1 for i in sorted(sel)],
        "sample_words": sample_words,
    }
    sampled_dir = config.CORPUS_DIR / "sampled" / book_id
    sampled_dir.mkdir(parents=True, exist_ok=True)
    (sampled_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (sampled_dir / "slices.json").write_text(
        json.dumps(slices, ensure_ascii=False, indent=2), encoding="utf-8")

    metrics = compute_metrics(full_text)
    metrics_dir = config.CORPUS_DIR / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    (metrics_dir / f"{book_id}.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    ai_dir = config.CORPUS_DIR / "raw" / book_id
    guide_path = _get_pipeline().write_ai_takeover_guide(
        book_id, genre or "unknown", len(sel), len(ch_tuples), ai_dir, reason
    )
    guide_md = guide_path.read_text(encoding="utf-8") if guide_path.is_file() else ""
    return {
        "book_id": book_id,
        "title": title,
        "genre": genre or "unknown",
        "total_chapters": len(ch_tuples),
        "selected_count": len(sel),
        "selected_indices": manifest["selected_indices"],
        "sample_words": sample_words,
        "metrics": metrics,
        "sampled_dir": str(sampled_dir),
        "raw_dir": str(ai_dir),
        "guide_path": str(guide_path),
        "guide_markdown": guide_md,
    }


def compliance_scan_asset(asset: dict[str, Any], ngram: set) -> tuple:
    """合规扫描单个资产（复用 compliance.scan_asset）。供 system_service。"""
    return _get_compliance().scan_asset(asset, ngram)


def ensure_novel_structure(novel_dir: str, name: str = "新书") -> Path:
    """建 novel 项目骨架（write.ensure_novel_structure）。"""
    return _get_write().ensure_novel_structure(Path(novel_dir), name)


def save_chapter(novel_dir: str, chapter_no: int, content: str) -> Path:
    """落盘章节（write.save_chapter；覆盖前自动兼容 GBK 或损坏旧稿，防 read_text('utf-8') 崩溃）。"""
    nd = Path(novel_dir)
    arc = (chapter_no - 1) // 30 + 1
    ch_file = nd / "chapters" / f"arc-{arc}" / f"chapter-{chapter_no:03d}.txt"
    if ch_file.is_file():
        try:
            ch_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            try:
                decoded_old = read_chapter_text(ch_file)
                ch_file.write_text(decoded_old, encoding="utf-8")
            except (UnicodeError, OSError):
                bak_corrupt = ch_file.with_name(f"{ch_file.name}.corrupt.bak")
                try:
                    ch_file.replace(bak_corrupt)
                except OSError:
                    pass
    return _get_write().save_chapter(nd, chapter_no, content)


# --- 打分 / 检查（consistency.py / chapter_check.py）---

def _with_user_thresholds(genre_pack: dict | None) -> dict | None:
    """把设置页的质量阈值合并进 genre_pack，作为 scripts 侧的输入。

    2026-11-03 修复（孤岛配置）：设置页的 ``quality_pass_line`` /
    ``quality_warn_line`` 一直被保存，却没有任何质检代码读取——用户在设置里
    改「质量及格线」，检查结果纹丝不动。而 scripts/ 不能 import gui/
    （分层铁律），所以由这一层（唯一能读设置的出口）负责合并。

    优先级：题材包显式配置 > 用户设置 > 默认 75/60。
    题材包若已写 pass/warn，说明是针对该题材的专门标定，不应被全局值盖掉。
    """
    from . import system_service

    try:
        saved = system_service._load_settings_file()
    except Exception:  # 设置读取失败不能影响质检
        saved = {}
    thresholds = saved.get("thresholds") if isinstance(saved, dict) else None
    if not isinstance(thresholds, dict):
        return genre_pack

    user_pass = thresholds.get("quality_pass_line")
    user_warn = thresholds.get("quality_warn_line")
    if not isinstance(user_pass, int) or isinstance(user_pass, bool):
        return genre_pack
    if not isinstance(user_warn, int) or isinstance(user_warn, bool):
        return genre_pack
    if not (0 <= user_warn <= user_pass <= 100):
        return genre_pack

    pack = dict(genre_pack) if isinstance(genre_pack, dict) else {}
    existing = pack.get("quality_thresholds")
    if isinstance(existing, dict) and (existing.get("pass") is not None
                                       or existing.get("warn") is not None):
        return pack
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.setdefault("pass", user_pass)
    merged.setdefault("warn", user_warn)
    pack["quality_thresholds"] = merged
    return pack


def chapter_check(text: str, genre_pack: dict | None = None) -> dict[str, Any]:
    """章节质量 12 维检查（chapter_check.chapter_check）。

    阈值先合并用户设置（见 _with_user_thresholds），再交给 scripts 侧判定。
    """
    pack = _with_user_thresholds(genre_pack)
    return _get_chapter_check().chapter_check(text, pack)


def resolve_thresholds(genre_pack: dict | None = None) -> tuple[int, int]:
    """解析质量阈值 (pass_line, warn_line)（chapter_check.resolve_thresholds）。

    同样先合并用户设置，保证「检查」与「取阈值」两条路径看到同一个值。
    """
    return _get_chapter_check().resolve_thresholds(_with_user_thresholds(genre_pack))


# --- 章节扫描口径（单一来源：scripts/chapter_loader）---

def chapter_scan_rules() -> tuple[Callable[[str], bool], frozenset[str]]:
    """返回 (章节文件判定函数, 排除目录名集合)。

    2026-11-04：由「一个通配符」改为「判定函数」。仅按扩展名筛会把
    ``设定.md`` / ``readme.md`` 这类无章号的笔记一起复制进质检隔离副本，
    而加载器根本不会读它们——复制了也是垃圾，还会误导用户以为它们参与了质检。

    判定规则的单一口径在 ``scripts.chapter_loader.is_chapter_filename``
    （正文扩展名 + 能解析出章号），这里只做出口转发——铁律要求 scripts/
    只能经本模块触碰，所以规则也从这里出口。
    """
    from scripts.chapter_loader import EXCLUDED_DIR_NAMES, is_chapter_filename
    return is_chapter_filename, frozenset(EXCLUDED_DIR_NAMES)


def is_extra_chapter_filename(name: str) -> bool:
    """文件名是否像带编号的独立番外文件（出口转发 scripts.chapter_loader.is_extra_filename）。"""
    from scripts.chapter_loader import is_extra_filename
    return bool(is_extra_filename(name))


def chapter_number_from_path(path: str | Path) -> int | None:
    """从文件名解析真实章号；取不到返回 None（2026-11-05 新增）。

    单一口径在 ``scripts.chapter_loader``——它认 ``第N章`` / ``chapter-N`` /
    纯数字，且**不把 ``番外1`` / ``2026-01-01`` 当成章号**。

    为什么需要它：投稿导出原先用循环序号当章号，而文件按字典序排，
    ``第10章`` 会排到 ``第1章`` 前面、被编成第 1 章——10 章以上的稿件
    投稿后章号全错。gui 层不得直接 import scripts/，故由此出口转发。
    """
    from scripts.chapter_loader import _chapter_number
    return _chapter_number(Path(path))


def discover_chapters(path: str | Path) -> dict:
    """扫描章节目录，返回 ``{章号: Path}`` 与诊断信息（2026-11-05 新增）。

    单一实现在 ``scripts.chapter_loader.discover_chapter_files``。为什么要有
    这个出口：``writing_extra._iter_chapter_files`` 曾自己写了一套文件名匹配，
    只认 ``^第\\d+[章回节]$``（要求「第N章」**结尾**），于是最普通的
    ``第1章 开端.txt`` **匹配不上**——实测 5 个章节文件只识别出 1 个，
    用户导出全书时其余章节被静默丢弃。

    gui 层不得直接 import scripts/，故由本模块转发。
    """
    from scripts.chapter_loader import discover_chapter_files
    return discover_chapter_files(Path(path))


def read_chapter_text(path: str | Path) -> str:
    """读正文文件，编码按 UTF-8 → GBK 两段解（口径在 scripts/chapter_loader）。

    GUI 不该自己 ``Path.read_text(encoding="utf-8")``：用户的 `.txt` 相当一部分是
    GBK/GB2312，只认 UTF-8 会让质检在真稿上报"读取章节失败"，看上去像路径被禁。
    解码规则只有一份，按铁律从本模块出口。
    """
    from scripts.chapter_loader import read_text_file

    return read_text_file(Path(path))


# --- 全书质检（book_quality.py）---

def book_quality_check(chapter_dir: str, voice_card_path: str | None = None,
                       prev_chapters_dir: str | None = None) -> dict[str, Any]:
    """全书质检（book_quality.book_quality_check）。"""
    return _get_book_quality().book_quality_check(
        chapter_dir, voice_card_path=voice_card_path, prev_chapters_dir=prev_chapters_dir)


# --- QC（qc.py）---

def run_qc(chapter_dir: str, *, voice_card_path: str | None = None,
           genre_pack_path: str | None = None, asset_path: str | None = None,
           book_path: str | None = None, novel_dir: str | None = None,
           enable_llm_hook: bool = False) -> dict[str, Any]:
    """四层十二维 QC（qc.run_qc），返回 report dict + markdown。"""
    report = _get_qc().run_qc(
        chapter_dir, voice_card_path=voice_card_path, genre_pack_path=genre_pack_path,
        asset_path=asset_path, book_path=book_path, novel_dir=novel_dir,
        enable_llm_hook=enable_llm_hook)
    # CRITICAL：to_markdown 必须在 asdict 之前调用（它需要 dataclass 属性）
    markdown = _get_qc().to_markdown(report)
    import dataclasses
    if dataclasses.is_dataclass(report) and not isinstance(report, dict):
        report = dataclasses.asdict(report)
    return {"report": report, "markdown": markdown}


# --- 组装（assemble.py / normalize.py）---

def normalize_pass2(pass2: dict[str, Any]) -> list[dict[str, Any]]:
    """Pass2 角色声线归一化（normalize.normalize_pass2）。"""
    return _get_normalize().normalize_pass2(pass2)


def normalize_pass3(pass3: dict[str, Any]) -> tuple[dict, dict, dict, dict, dict]:
    """Pass3 文风归一化（normalize.normalize_pass3）。"""
    return _get_normalize().normalize_pass3(pass3)


def assemble_asset_voice_card(name: str, genre: str, manifest: dict, metrics: dict,
                              voices: list, narration: dict, dialogue: dict, emotion: dict,
                              imagery: dict, banned: dict) -> dict[str, Any]:
    """组装 voice-card（assemble.assemble_voice_card）。"""
    return _get_assemble().assemble_voice_card(
        name, genre, manifest, metrics, voices, narration, dialogue, emotion, imagery, banned)


def assemble_asset_obs(kind: str, name: str, genre: str, pass_out: dict) -> dict:
    """组装 structure-obs / commercial-obs（assemble.assemble_obs）。"""
    return _get_assemble().assemble_obs(kind, name, genre, pass_out)


def assemble_asset_craft_card(name: str, genre: str, manifest: dict, metrics: dict,
                              pass5: dict) -> dict[str, Any]:
    """组装 craft-card（assemble.assemble_craft_card）。"""
    return _get_assemble().assemble_craft_card(name, genre, manifest, metrics, pass5)


def validate_asset_card(card: dict[str, Any], filename: str | None = None) -> tuple[list[str], list[str]]:
    """校验资产卡，返回 (硬错误, 警告)（validate.validate_asset_data）。

    kind 由内容/文件名自动推断（validate.auto_kind），调用方不必自己判断。
    2026-11-04：给「分析后组装」用——先校验再落盘，校验不过就不覆盖旧卡。
    """
    v = _get_validate()
    kind = v.auto_kind(card, filename)
    return v.validate_asset_data(kind, card)


def clean_verbatim(asset: dict[str, Any], book_text: str) -> tuple[dict, int]:
    """清除资产中夹带的原文台词（assemble._clean_verbatim）。"""
    return _get_assemble()._clean_verbatim(asset, book_text)


# ---------------------------------------------------------------------------
# 题材注册表（P0-4：后端校验唯一来源，磁盘资产派生）
# ---------------------------------------------------------------------------

def _get_genre_registry():
    """延迟加载 scripts/genre_registry（P0-1：gui 层不得直连 scripts/）。"""
    from scripts import genre_registry
    return genre_registry


def known_genres() -> list[str]:
    """返回已知题材 slug 列表（合并内置仓库与用户 ASSETS_ROOT，排序稳定）。"""
    try:
        reg = _get_genre_registry()
        fn = getattr(reg, "known_genres_in", None)
        if callable(fn):
            return sorted(fn(config.ASSETS_ROOT))
        return sorted(reg.known_genres())
    except Exception:
        # 精简打包/资产缺失时用兜底集，保证 API 可用
        from scripts.genre_registry import FALLBACK_CORE_GENRES
        return sorted(FALLBACK_CORE_GENRES)


def is_known_genre(genre: str) -> bool:
    """题材是否在注册表中（P0-4 后端校验入口）。"""
    if not isinstance(genre, str) or not genre.strip():
        return False
    try:
        reg = _get_genre_registry()
        fn = getattr(reg, "is_known_genre_in", None)
        if callable(fn):
            return bool(fn(genre.strip(), config.ASSETS_ROOT))
        return bool(reg.is_known_genre(genre.strip()))
    except Exception:
        from scripts.genre_registry import FALLBACK_CORE_GENRES
        return genre.strip() in FALLBACK_CORE_GENRES


def invalidate_genre_cache() -> None:
    """写删资产后清空 genre_registry 元数据缓存。

    best-effort：缓存清不掉不该阻断写盘，但**必须留痕**——
    否则题材元数据会一直用旧值，而日志里一条线索都没有。
    """
    try:
        _get_genre_registry().invalidate_meta_cache()
    except Exception as exc:  # noqa: BLE001 - 有意不阻断，但不再静默
        _log.warning("清空题材元数据缓存失败（题材元数据可能滞后）: %s", exc)


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------

def adapter_self_check() -> bool:
    """验证 scripts/ 原子函数可被正常调用（不调 LLM）。"""
    try:
        # 章切分
        chs = split_chapters("第1章\n这是正文内容。\n\n第2章\n这是第二章正文。\n")
        assert len(chs) == 2, f"split_chapters 结果异常: {chs}"
        # 批次切分
        text = "a" * 1000 + "\n" + "b" * 1000
        batches = split_batches(text, 600)
        assert len(batches) >= 2, f"split_batches 结果异常: {len(batches)}"
        # 量化
        m = compute_metrics("这是测试文本。有对话吗？")
        assert "total_chars" in m, "compute_metrics 缺 total_chars"
        # 单批切片
        slices = build_single_batch_slices("pass1_structure", 1, "第1章", "正文", m)
        assert "pass1_structure" in slices
        # W10：阈值解析（纯算法，不调 LLM；兼容用户自定义 settings.json 阈值）
        pass_line, warn_line = resolve_thresholds(None)
        assert 0 < warn_line < pass_line <= 100, f"resolve_thresholds 异常: {pass_line}/{warn_line}"
        # W10：章节检查（纯算法）
        qc_result = chapter_check("这是一段测试正文，用来验证章节检查函数可调用。" * 20)
        assert "score" in qc_result and "verdict" in qc_result, "chapter_check 返回结构异常"
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[adapter_self_check] 失败: {exc}")
        return False
