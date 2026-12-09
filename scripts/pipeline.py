#!/usr/bin/env python3
"""
拆书流水线编排 — 采样 → 量化 → 四遍扫描 → 资产组装 → 校验 → 合规

一条命令跑完 M1 全部逻辑：
  1. 分层采样（sampler 逻辑，纯 CPU）
  2. 量化指标（metrics 逻辑，纯 CPU）
  3. 四遍扫描（Pass1-4，各自独立调用 LLM，任务路由选模型）
  4. 组装资产（voice-card + 结构观测 + 商业观测）
  5. Schema 校验（validate） + 合规扫描（compliance）

用法:
  python pipeline.py <book.txt> --genre campus-redemption
  python pipeline.py <book.txt> --genre campus-redemption --dry-run   # 不调 LLM，只走采样+量化
  python pipeline.py <book.txt> --genre campus-redemption --model-id ds   # 显式指定模型

输出:
  corpus/sampled/<name>/         采样分片（M1.1）
  corpus/metrics/<name>.json     量化指标（M1.2）
  assets/<name>-voice-card.json       声线卡（M1.3+1.4+1.5）
  assets/<name>-structure-obs.json    结构观测（单本，待≥3本聚合）
  assets/<name>-commercial-obs.json   商业观测（单本，待聚合）
"""
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = ROOT
SCRIPTS_DIR = Path(__file__).resolve().parent
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chapter_loader
import compliance as compliance_mod
import llm_client
import metrics as metrics_mod
import normalize as normalize_mod
import sampler
import validate as validate_mod

PROMPTS_DIR = ROOT / "prompts"
ASSETS_DIR = ROOT / "assets"
# 注：pipeline **不写** reports/（2026-10-13 审计修复 CLI-16）——
# 报告交付由 `novel 分析`（staging + 原子发布 + 铁律二闸门）与 `novel 拆书`
# 命令负责。此前 pipeline 直写 reports/ 会让未经验收的次品报告留在交付目录。

PASS_FILES = {
    "pass1_structure": "pass1_structure.md",
    "pass2_character": "pass2_character.md",
    "pass3_style": "pass3_style.md",
    "pass4_commercial": "pass4_commercial.md",
    "pass5_craft": "pass5_craft.md",
}


# --------------------------------------------------------------------------
# Prompt 文件解析：提取 SYSTEM / USER 模板
# --------------------------------------------------------------------------

def load_prompt(kind: str) -> tuple:
    """从 prompts/passX.md 提取 (system, user_template)。标题行即分隔标记。"""
    text = (PROMPTS_DIR / PASS_FILES[kind]).read_text(encoding="utf-8")
    # 标题形式：## SYSTEM（角色设定，原样粘贴） / ## USER（输入模板，按占位符替换）
    sys_m = re.search(r"^## SYSTEM.*?\n(.*?)(?=^## USER)", text, re.M | re.S)
    usr_m = re.search(r"^## USER.*?\n(.*?)(?=^## 版权|^## \S)", text, re.M | re.S)
    if not sys_m or not usr_m:
        raise RuntimeError(f"prompts/{PASS_FILES[kind]} 缺少 SYSTEM/USER 区块")
    return sys_m.group(1).strip(), usr_m.group(1).strip()


# --------------------------------------------------------------------------
# LLM 输出 → JSON（剥离 ```json 围栏 / 前后废话）
# --------------------------------------------------------------------------

def _balanced_json_span(raw: str, start: int) -> int | None:
    """从 ``raw[start]`` 处的 ``{`` 起，找与之配对的 ``}`` 的下标。

    按字符串状态扫描（识别 ``"`` 转义），因此正文里出现的花括号、
    markdown 反引号、甚至形如 JSON 的片段都不会打乱配对。

    返回配对 ``}`` 的下标；未闭合（输出被截断）时返回 None。
    """
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return None


def extract_json(raw: str) -> dict:
    """从模型输出中提取第一个**完整**的 JSON 对象。

    2026-11-02 重写。旧实现是
        start, end = raw.find("{"), raw.rfind("}")
        json.loads(raw[start:end+1])
    有三个实测会挂的形态（本轮 pass3 在 3 次调用里挂了 2 次）：

    1. 输出里出现**两个** JSON 块（先给一版再给一版）→
       ``find("{")`` 取第一个、``rfind("}")`` 取最后一个，
       中间夹着两块的正文 → ``Extra data``。
    2. JSON 的字符串值里含代码块反引号 → 先用 `````json`` 正则剥壳时被贪婪
       匹配破坏 → 内容损坏。
    3. 结尾有额外花括号（模板串、示例片段）→ ``rfind("}")`` 落在错误的
       括号上 → ``Extra data``。

    新实现：从左到右找每个 ``{``，用括号配平（跳过字符串内部）确定它的
    结束位置，逐个尝试解析，返回第一个能解析成 dict 的。这样上面三种
    情况都只取到真正的第一个对象。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("输出为空，无 JSON 可提取")

    # 逐个候选起点尝试。括号配平保证不会跨块拼接。
    pos = raw.find("{")
    while pos != -1:
        end = _balanced_json_span(raw, pos)
        if end is not None:
            candidate = raw[pos:end + 1]
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        pos = raw.find("{", pos + 1)

    raise ValueError(f"输出中找不到 JSON: {raw[:200]}")


# --------------------------------------------------------------------------
# 四遍扫描
# --------------------------------------------------------------------------

def build_user_input(kind: str, slices: dict, metrics: dict) -> str:
    """按 Pass 从切片和指标组装 user 消息。"""
    if kind == "pass1_structure":
        parts = []
        for c in slices["pass1_structure"]["chapters"]:
            parts.append(f"## 第{c['index']}章 {c['title']}（{c['reason']}）\n{c['text']}\n【章末500字】\n{c['tail500']}")
        return "\n\n".join(parts)
    if kind == "pass2_character":
        parts = [f"[第{d['chapter']}章 {d['title']}] 前:{d['before']} | 对话:{d['line']} | 后:{d['after']}"
                 for d in slices["pass2_character"]["dialogues"]]
        return "\n".join(parts)
    if kind == "pass3_style":
        q = metrics
        quant = json.dumps({
            "avg_sentence_len": q["avg_sentence_len"],
            "dialogue_ratio": q["dialogue_ratio"],
            "char_ttr": q["char_ttr"],
            "top_bigrams": q["top_bigrams"][:10],
            "sensory": q["sensory"],
            "exclaim_ratio": q["exclaim_ratio"],
        }, ensure_ascii=False, indent=2)
        parts = [f"## 第{c['index']}章 {c['title']}\n{c['text']}" for c in slices["pass3_style"]["chapters"]]
        return f"【量化指标】\n{quant}\n\n【全文切片】\n" + "\n\n".join(parts)
    if kind == "pass4_commercial":
        parts = [f"## 第{c['index']}章 {c['title']}\n{c['text']}" for c in slices["pass4_commercial"]["chapters"]]
        return "\n\n".join(parts)
    if kind == "pass5_craft":
        # Pass5 需要：全文切片（开篇3+中段2+高潮1）+ 前四遍资产摘要
        # 复用 pass3_style 的切片（连续中段3章+高潮1章），额外加开篇章
        parts = []
        # 加开篇前3章（从 pass1 或 pass4 的切片中取）
        p1_chs = slices.get("pass1_structure", {}).get("chapters", [])
        for c in p1_chs[:3]:
            parts.append(f"## 第{c['index']}章 {c['title']}（开篇）\n{c['text']}")
        # 加中段+高潮（复用 pass3 切片）
        for c in slices.get("pass3_style", {}).get("chapters", []):
            parts.append(f"## 第{c['index']}章 {c['title']}\n{c['text']}")
        return "\n\n".join(parts)
    raise ValueError(f"未知 Pass: {kind}")


class PassRefused(RuntimeError):
    """模型用合法 JSON 明确拒绝本次 pass（拿不到必要素材）。

    与「JSON 解析失败」区分开：后者值得存原始输出并改写提示重试，
    前者是素材缺失，重试只是礼貌性再问一次，最终要抛出可读原因，
    而不是混进"输出不是合法 JSON"的日志里误导排查。
    """


#: 模型「拒绝」时的语义标记。真实 pass 输出里从不出现这些键（生产数据
#: 实测顶层键是 characters / chapter_analyses / imagery / banned 等具体字段）。
_REFUSAL_MARKERS = ("error", "status")
#: status 的值为这些才算拒绝（正常输出不会有 status，保险起见只认否定语义）
_REFUSAL_STATUS_VALUES = frozenset({
    "no_input", "no_data", "refused", "rejected", "error", "failed",
    "insufficient_input", "cannot", "unable",
})


def _looks_like_refusal(out: dict) -> bool:
    """输出是否是「模型拒绝/缺素材」的形态（2026-11-05 新增）。

    实测三种拒绝形态（均来自生产数据）：

        {"status": "no_input", "message": "未收到任何对话切片文本…", "characters": []}
        {"error": "未收到任何对话切片内容…", "characters": [], "note": "…"}
        {"status": "no_input", "message": "…", "characters": []}

    ``characters: []`` 会被 ``_has_payload`` 跳过，但 ``status`` / ``message`` /
    ``note`` 是非空字符串 → 旧判据认为「有载荷」，于是批次被标 success，
    voice-card 的 character_voices 永远为空，全程零报错。
    """
    if not isinstance(out, dict):
        return False
    if out.get("error"):
        return True
    st = out.get("status")
    if isinstance(st, str) and st.strip().lower() in _REFUSAL_STATUS_VALUES:
        return True
    return False


def _has_payload(out: dict) -> bool:
    """该 pass 输出里是否含**实质内容**（而非只有 error/status 说明）。

    有些模型会在同一份 JSON 里既报 error 又给出部分结果，这种不该判失败。
    判据：排除 error/status/detail/next_step/message/note/_meta 后，
    还有任何**非空且非空容器**的顶层键。

    2026-11-05：加入 status / message / note——模型的拒绝形态普遍是
    ``{"status":"no_input","message":"…","characters":[]}``，此前 message 与
    status 被当成"载荷"，整个拒绝被判成功（生产数据里已有 4 份）。
    """
    if not isinstance(out, dict):
        return False
    meta = {"error", "status", "detail", "next_step", "message", "note", "_meta"}
    for k, v in out.items():
        if k in meta:
            continue
        if v is None:
            continue
        if isinstance(v, (list, dict, str)) and len(v) == 0:
            continue
        return True
    return False


def _pass_output_incomplete(kind: str, out: dict) -> str | None:
    """检查 pass 输出是否缺少该 pass 的**必需顶层字段**（2026-11-23）。

    背景：实测 glm-5.3-flash 在 pass1 把 8192 completion tokens 全烧在思考上，
    只返回了一个 ``{"type","strength","skeleton"}`` 的钩子对象。旧实现只要
    ``extract_json`` 成功就写盘并标 success——于是 structure-obs 缺
    ``chapter_analyses``，报告与资产看起来"有卡"实际是空壳。这里按 prompt
    的【输出 JSON 结构】做最小完整性门禁，缺失即重试；重试用尽判失败，
    让批次在进度页显示为 failed，而不是静默产出空壳。
    """
    if not isinstance(out, dict):
        return "输出不是 JSON 对象"

    def _empty(v: Any) -> bool:
        return v is None or (isinstance(v, (list, dict, str)) and len(v) == 0)

    if kind == "pass1_structure":
        ca = out.get("chapter_analyses")
        if not isinstance(ca, list) or not ca:
            return "缺少非空的 chapter_analyses 数组（章节骨架）"
        if not isinstance(out.get("aggregate"), dict) or not out.get("aggregate"):
            return "缺少 aggregate 聚合对象（钩子频次/爆发周期/伏笔跨度）"
    elif kind == "pass2_character":
        # 兼容历史/不同模型的字段名：character_voices（prompt 契约）/ voices / characters。
        # 三者任一为非空列表即视为有载荷；下游 normalize_pass2 也按同一口径归一。
        cv = out.get("character_voices") or out.get("voices") or out.get("characters")
        if not isinstance(cv, list) or not cv:
            return "缺少非空的 character_voices 数组（角色声线）"
    elif kind == "pass3_style":
        if not isinstance(out.get("narration"), dict) or _empty(out.get("narration")):
            return "缺少 narration 叙述视角对象"
        if not isinstance(out.get("dialogue"), dict) or _empty(out.get("dialogue")):
            return "缺少 dialogue 对白系统对象"
    elif kind == "pass4_commercial":
        if not isinstance(out.get("payoff_density"), dict) or _empty(out.get("payoff_density")):
            return "缺少 payoff_density 爽点密度对象"
        if not isinstance(out.get("opening_analysis"), dict) or _empty(out.get("opening_analysis")):
            return "缺少 opening_analysis 开篇分析对象"
    elif kind == "pass5_craft":
        if not isinstance(out.get("craft_analysis"), dict) or _empty(out.get("craft_analysis")):
            return "缺少 craft_analysis 十维笔法拆解对象"
        if not isinstance(out.get("craft_summary"), dict) or _empty(out.get("craft_summary")):
            return "缺少 craft_summary 技法总览对象"
        # 2026-11-25：deep_analysis 7 段是万字笔法报告的主要篇幅来源。
        # 提示词未要求该字段时，模型从不产出，报告深度段全空（实测缺段 28/28）。
        # 这里做一次覆盖率门禁：全部技法都没有 deep_analysis 才算「不完整」，
        # 个别技法缺字段交给 deep_analyze 报警告，不因此整轮重试。
        ca = out["craft_analysis"]
        tech_total = 0
        tech_with_deep = 0
        for dim in ca.values():
            if not isinstance(dim, dict):
                continue
            for t in (dim.get("techniques") or []):
                if not isinstance(t, dict):
                    continue
                tech_total += 1
                da = t.get("deep_analysis")
                if isinstance(da, dict) and any(
                        str(da.get(k) or "").strip() for k in (
                            "reader_psychology", "execution_steps", "applicable_scene",
                            "usage_boundary", "intensity_control", "combo_patterns",
                            "migration_checklist")):
                    tech_with_deep += 1
        if tech_total and tech_with_deep == 0:
            return ("每条技法都缺 deep_analysis 七段（reader_psychology / execution_steps / "
                    "applicable_scene / usage_boundary / intensity_control / combo_patterns / "
                    "migration_checklist）")
    return None


def _resolve_debug_dir() -> Path:
    """解析 LLM JSON 解析失败时的诊断输出目录。

    - 若测试显式 patch 了 ``pipeline.ROOT``，尊重被重定向的 ``ROOT / "corpus" / "debug"``；
    - 否则写入用户数据目录（``<user_data>/corpus/debug``，跟随 ``EXOSCRIBE_DATA_DIR`` /
      ``NOVEL_LAB_DATA_DIR`` / ``XUAN_DATA_DIR``），既避免污染代码仓库 ``corpus/debug``，
      也防止桌面安装版位于只读 ``Program Files`` 时写诊断文件抛 ``PermissionError`` 中断重试。
    """
    if ROOT != _REPO_ROOT:
        return ROOT / "corpus" / "debug"
    return llm_client.user_config_dir().parent / "corpus" / "debug"


def _extract_output_schema_spec(template: str) -> str:
    """从 USER 模板中提取【输出 JSON 结构】及后续字段说明，确保模型拿到精确 JSON 契约。"""
    if not template:
        return ""
    for marker in ("【输出 JSON 结构】", "【输出要求】", "【输出格式】"):
        idx = template.find(marker)
        if idx >= 0:
            return template[idx:].strip()
    return ""


def run_pass(kind: str, slices: dict, metrics: dict, dry_run: bool,
             model_id: str | None, user_override: str | None = None) -> dict:
    system, template = load_prompt(kind)
    schema_spec = _extract_output_schema_spec(template)
    if schema_spec and "【输出" not in system:
        system = f"{system}\n\n{schema_spec}"
    user = user_override if user_override is not None else build_user_input(kind, slices, metrics)
    mid, model = llm_client.resolve_model(task=kind, model_id=model_id)
    print(f"  [Pass] {kind} → 模型 {mid} ({model['model_name']})  | user 约 {len(user)//1000}K 字")
    if dry_run:
        return {"_dry_run": True, "model": mid}

    # 首次调用 + 解析失败后的纠错重试（最多 3 轮）
    # Pass2/3/5 需要更多 token 输出（角色声线详细要求 + imagery + 8维笔法分析）。
    # 2026-11-23：推理型模型会把 8192 全烧在 thinking 上、正文只剩一个钩子对象；
    # pass1/pass4 的完整 JSON 结构较大，统一抬到 32768，避免"输出被思考吃掉"。
    max_tok = 32768 if kind in ("pass1_structure", "pass4_commercial") else 16384
    for attempt in range(3):
        r = llm_client.chat(user=user, system=system, task=kind, model_id=model_id,
                            max_tokens=max_tok, temperature=0.3)
        print(f"      → tokens {r['prompt_tokens']}+{r['completion_tokens']}, 花费 ¥{r['cost']}, {r['elapsed']}s")
        try:
            out = extract_json(r["text"])
            # 2026-11-02：LLM 有时会**用合法 JSON 表达拒绝**，例如
            #   {"error": "未收到对话切片文本，无法提取声线特征", "detail": ...}
            # 这是合法 JSON，旧实现原样返回，上层 services 便把它当成功写盘并
            # 标记批次 success —— 用户看到"分析完成"，但 voice-card 里没有角色声线，
            # 且没有任何错误提示。实测一本无对白的稿子，pass2 每批都在拒绝，
            # 全程静默。
            #
            # 处理：识别顶层 error 键 → 视为该 pass 失败。
            #   - 有 characters/dialogue 等有效载荷时不算失败（部分模型会同时给）
            #   - 纯拒绝则重试（换个说法再问一次）
            #   - 重试用尽仍拒绝 → 抛错，让批次标记 failed，用户能看到原因
            if isinstance(out, dict) and _looks_like_refusal(out) and not _has_payload(out):
                refusal = str(out.get("error") or out.get("message") or out.get("status") or "")[:200]
                print(f"      ⚠ 模型拒绝本 pass：{refusal}")
                if attempt < 2:
                    system = system + (
                        "\n\n【重要】上一次你返回了拒绝说明而不是结果。"
                        "若输入确实缺少必要素材，请仍然输出 JSON 对象，"
                        "并在需要素材的字段填 null，不要返回 error/status 说明。"
                    )
                    continue
                raise PassRefused(f"{kind} 连续被模型拒绝：{refusal}")
            # Pass2 质量门禁：角色数不足（<2）时重试——Pass2 是最不稳定的输出
            if kind == "pass2_character":
                n = len(normalize_mod.normalize_pass2(out))
                if n < 2 and attempt < 2:
                    print(f"      ⚠ 仅提取到 {n} 个角色，重试（要求全部出场角色）...")
                    system = system + "\n\n【重要】请输出对话切片中所有出场≥5次的角色（主角、女主、重要配角都要），不要只输出一个。"
                    continue
            # 2026-11-23：顶层字段完整性门禁（防止模型只返回一个钩子/片段就落盘）
            incomplete = _pass_output_incomplete(kind, out)
            if incomplete:
                print(f"      ⚠ {kind} 输出不完整：{incomplete}，重试...")
                if attempt < 2:
                    extra_hint = ""
                    if kind == "pass5_craft" and "deep_analysis" in incomplete:
                        extra_hint = (
                            "\n本次每条技法的 techniques 里都必须加 deep_analysis 对象，"
                            "七个字段（reader_psychology / execution_steps / applicable_scene / "
                            "usage_boundary / intensity_control / combo_patterns / migration_checklist）"
                            "全部填写中文内容，每字段至少 100 字。")
                    system = system + (
                        f"\n\n【重要】上一次输出缺少必需字段：{incomplete}。"
                        "必须严格按【输出 JSON 结构】输出完整对象，"
                        "只输出一个合法 JSON，不要省略数组/对象，不要只给单个片段。"
                        + extra_hint
                    )
                    continue
                raise PassRefused(f"{kind} 连续输出不完整：{incomplete}")
            out["_meta"] = {
                "model": r["model_id"],
                "tokens_in": r["prompt_tokens"],
                "tokens_out": r["completion_tokens"],
                "cost": r["cost"],
                "elapsed": r["elapsed"],
            }
            return out
        except (ValueError, json.JSONDecodeError) as e:  # noqa: PERF203
            # 存原始输出便于诊断（写盘容错：只读安装目录或磁盘满时不得阻断自纠错重试）
            debug_dir = _resolve_debug_dir()
            try:
                debug_dir.mkdir(parents=True, exist_ok=True)
                debug_fp = debug_dir / f"{kind}_attempt{attempt}.txt"
                debug_fp.write_text(r["text"], encoding="utf-8")
                print(f"      ⚠ JSON 解析失败（{str(e)[:60]}），原始输出已存 {debug_fp}")
            except OSError as io_err:
                print(f"      ⚠ JSON 解析失败（{str(e)[:60]}），诊断文件写入跳过（{io_err}）")
            if attempt == 0:
                system = system + "\n\n【重要】你上一次的输出不是合法 JSON。请只输出一个合法的 JSON 对象，不要任何解释文字、不要 markdown 围栏、不要中文键名。"
    raise RuntimeError(f"{kind} 多次调用未产出合格输出")


def _pass_field_contract(raw_dir: Path) -> str:
    """从旧 pass JSON 提取顶层键，作为接管时的字段契约提示。

    2026-09-21 新增：接管最易翻车处是「键名与旧版不一致」（下游 assemble.py 依赖
    字段契约）。旧产出就在 raw_dir 里，直接把键名摆出来，省得接管方自己摸索。
    """
    lines = []
    for f in sorted(raw_dir.glob("pass*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if isinstance(d, dict) and d:
            keys = ", ".join(str(k) for k in d.keys())
            lines.append(f"  - {f.name}: {keys}")
    return "\n".join(lines) if lines else "  （本目录暂无旧产出，按 prompt 定义输出）"


def write_ai_takeover_guide(name: str, genre: str, sel_n: int, total_n: int,
                            ai_dir: Path, reason: str) -> Path:
    """生成「会话内 AI 接管」任务清单。

    2026-09-21 新增，两条触发路径共用：
      1) 未配置任何外部模型（原有行为）；
      2) 外部模型存在但调用失败（额度不足 / 网络不可达）——
         此前只打印降级提示就 return 1，用户拿不到可执行的下一步。
    清单落在 corpus/raw/<name>/AI接管任务.md。
    """
    ai_dir.mkdir(parents=True, exist_ok=True)
    guide = ai_dir / "AI接管任务.md"
    guide.write_text(
        "# 会话内智能接管任务（无可用外部模型）\n\n"
        f"书名: {name} | 题材: {genre}\n"
        f"触发原因: {reason}\n"
        f"采样: {sel_n}/{total_n} 章 | 量化指标: corpus/metrics/{name}.json\n\n"
        "## 接管步骤\n"
        "1. 依次读 prompts/pass1_structure.md ~ pass5_craft.md 的要求\n"
        f"2. 读 corpus/sampled/{name}/slices.json 的对应切片（数据量大，分批读）\n"
        f"3. 按 prompt 要求在会话内产出分析 JSON，存为 corpus/raw/{name}/passN_*.json\n"
        "   ⚠ 顶层键与嵌套键名必须与旧版完全一致 —— 下游 assemble.py 依赖字段契约\n"
        f"4. 产出齐 pass1-5 后：python novel.py 组装 {name} --genre {genre}\n"
        "5. 校验与合规：python novel.py 校验 assets/<资产>.json\n"
        "               python novel.py 合规 assets/<资产>.json corpus/<语料>.txt\n"
        "6. 重新生成报告：python novel.py 报告 … / python novel.py 笔法报告 …\n\n"
        "## 字段契约（必须逐字沿用，下游 assemble.py 依赖）\n"
        f"{_pass_field_contract(ai_dir)}\n\n"
        "## 采样切片在哪\n"
        f"  - corpus/sampled/{name}/slices.json\n"
        "    pass1_structure.chapters / pass2_character.dialogues /\n"
        "    pass3_style.chapters / pass4_commercial.chapters\n"
        "  - pass5_craft 不在 slices 里：按 prompt 从语料全文取\n"
        "    「开篇 3 章 + 中段 2 章 + 高潮 1 章」\n\n"
        "## 硬要求\n"
        "  - 禁止摘抄原文连续 12 字以上（compliance.py 会拒）\n"
        "  - generated_at 用当前时间；指标数字用 corpus/metrics/<name>.json 的新值\n"
        "  - 大切片分批读取，避免单上下文超限\n\n"
        "建议用 subagent 并行执行 5 个 pass（各自独立上下文）。\n\n"
        "本文件由 pipeline.py 自动生成。\n",
        encoding="utf-8")
    return guide


# --------------------------------------------------------------------------
# 资产组装
# --------------------------------------------------------------------------

def _sample_words(manifest: dict, metrics: dict) -> int:
    """采样字数：优先取 manifest.sample_words（pipeline 生成 manifest 时已算好）。

    2026-09-21 新增。老 manifest 无该字段时退回 `metrics.total_chars` —— 那是**全书**
    字数，语义上不对，但保持向后兼容，不因缺字段而报错。
    """
    v = manifest.get("sample_words")
    if isinstance(v, int) and v > 0:
        return v
    return metrics.get("total_chars", 0)


def assemble_voice_card(name: str, genre: str, manifest: dict, pass2: dict,
                        pass3: dict, metrics: dict) -> dict:
    voices = pass2.get("character_voices", [])
    n_chapters = manifest["selected_count"]
    return {
        "meta": {
            "source_title": name,
            "genre": genre,
            "extracted_at": __import__("datetime").date.today().isoformat(),
            "sample_chapters": manifest["selected_indices"],
            "total_sample_words": _sample_words(manifest, metrics),
            # 样本 ≥10 章才允许高置信；<10 章强制 ≤0.6
            "confidence": 0.6 if n_chapters < 10 else min(0.9, 0.65 + n_chapters / 80),
            "human_reviewed": False,
        },
        "narration": pass3.get("narration", {}),
        "dialogue": {
            "dialogue_ratio": metrics.get("dialogue_ratio", 0),
            "tag_style": pass3.get("dialogue", {}).get("tag_style", ""),
            "subtext_level": pass3.get("dialogue", {}).get("subtext_level", "直白"),
            "character_voices": voices,
        },
        "emotion_handling": pass3.get("emotion_handling", {}),
        "imagery": pass3.get("imagery", {}),
        "banned": pass3.get("banned", {}),
        "provenance": {
            "contains_verbatim": False,
            "abstraction_note": "四遍扫描产物，经 compliance.py 扫描，连续12字匹配原文已拒收",
        },
    }


def assemble_obs(kind: str, name: str, genre: str, pass_out: dict) -> dict:
    """结构/商业观测：单本数据，标注待聚合（≥3本才生成题材包）。"""
    body = {k: v for k, v in pass_out.items() if not k.startswith("_")}
    return {
        "meta": {
            "source_title": name,
            "genre": genre,
            "scope": "single-book-observation",
            "awaiting_aggregation": True,
            "min_books_required": 3,
        },
        **body,
    }


def assemble_voice_card_v2(name: str, genre: str, manifest: dict,
                           voices: list, narration: dict, dialogue: dict,
                           emotion: dict, imagery: dict, banned: dict,
                           metrics: dict) -> dict:
    """组装 voice-card（v2：接收归一化后的结构，不依赖 pass 原始输出键名）。"""
    import assemble as _assemble_mod
    narration = _assemble_mod._backfill_rhythm(dict(narration or {}), metrics or {})
    n_chapters = manifest["selected_count"]
    # 确保 voices 注入到 dialogue 的 character_voices 中
    if voices and not dialogue.get("character_voices"):
        dialogue["character_voices"] = voices
    return {
        "meta": {
            "source_title": name,
            "genre": genre,
            "extracted_at": __import__("datetime").date.today().isoformat(),
            "sample_chapters": manifest["selected_indices"],
            "total_sample_words": _sample_words(manifest, metrics),
            "confidence": 0.6 if n_chapters < 10 else min(0.9, 0.65 + n_chapters / 80),
            "human_reviewed": False,
        },
        "narration": narration,
        "dialogue": dialogue,
        "emotion_handling": emotion,
        "imagery": imagery,
        "banned": banned,
        "provenance": {
            "contains_verbatim": False,
            "abstraction_note": "四遍扫描产物，经 compliance.py 扫描，连续12字匹配原文已拒收",
        },
    }


def assemble_craft_card(name: str, genre: str, manifest: dict, metrics: dict,
                        pass5: dict) -> dict:
    """组装 craft-card（委托 assemble.assemble_craft_card 单一来源，保留 deep_analysis）。"""
    import assemble as _assemble_mod
    return _assemble_mod.assemble_craft_card(name, genre, manifest, metrics, pass5)


# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="拆书流水线（采样→量化→四遍扫描→资产→校验→合规）")
    ap.add_argument("book", help="整本小说 TXT")
    ap.add_argument("--genre", default="unknown", help="题材 id，如 campus-redemption")
    ap.add_argument("--model-id", help="显式指定模型，缺省按任务路由")
    ap.add_argument("--dry-run", action="store_true", help="只走采样+量化+Pass 准备，不调 LLM")
    args = ap.parse_args(argv)

    src = Path(args.book)
    if not src.exists():
        sys.exit(f"文件不存在: {src}")
    name = src.stem
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    # 1. 采样
    text = chapter_loader.read_text_file(src)
    chapters = sampler.split_chapters(text)
    if len(chapters) < 5:
        sys.exit(f"章节过少（{len(chapters)}），无法有效拆解")

    # 2026-09-21 新增：章号连续性校验。
    # split_chapters 只按标题行切分，语料缺章它看不出来——
    # 《暮冬念春》的语料曾静默缺掉第 154 章（156/157），直到人工逐章比对才发现。
    nums = []
    for title, _body in chapters:
        m = re.match(r"第\s*0*(\d+)\s*章", str(title))
        if m:
            nums.append(int(m.group(1)))
    if nums:
        missing = sorted(set(range(min(nums), max(nums) + 1)) - set(nums))
        if missing:
            print(f"[0/7] ⚠ 章号不连续：共 {len(chapters)} 章，缺 {missing}"
                  f"（{len(missing)} 章）")
            print(f"      语料不完整会让拆书结论失真，建议先用完整合并稿替换：{src}")
        else:
            print(f"[0/7] 章号校验: {len(nums)} 章连续（{min(nums)}-{max(nums)}）")
    sel = sampler.select(chapters)
    slices = sampler.build_slices(chapters, sel)
    # 2026-09-21 修复：total_sample_words 此前一律填 metrics.total_chars（**全书**字数），
    # 但字段名与两个消费方（report.py 写「采样范围…共 N 字」、report_craft.py 取 words）
    # 都要求它是**采样**字数。此处把采样实际字数算好存进 manifest，供组装端取用。
    sample_words = sum(
        len(str(c.get("text", "")).replace("\n", "").replace(" ", ""))
        for c in slices.get("pass1_structure", {}).get("chapters", [])
    )
    manifest = {
        "book": name,
        "total_chapters": len(chapters),
        "selected_count": len(sel),
        "selected_indices": [i + 1 for i in sorted(sel)],
        "sample_words": sample_words,
    }
    sampled_dir = ROOT / "corpus" / "sampled" / name
    sampled_dir.mkdir(parents=True, exist_ok=True)
    (sampled_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (sampled_dir / "slices.json").write_text(json.dumps(slices, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[1/7] 采样: {len(chapters)} 章 → {len(sel)} 章（manifest.json / slices.json）")

    # 2. 量化（对整本跑，指标更稳）
    m = metrics_mod.compute(text)
    metrics_dir = ROOT / "corpus" / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    (metrics_dir / f"{name}.json").write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[2/7] 量化: {m['total_chars']} 字, 均句长 {m['avg_sentence_len']}, "
          f"对话占比 {m['dialogue_ratio']}, TTR {m['char_ttr']}")

    # 3. 五遍扫描（Pass1-4 + Pass5 笔法分析）
    # 2026-09-01 起：无外部模型模式——采样+量化完成后优雅停止，
    # 切片与 prompt 留给 WorkBuddy 内置智能在会话内手动完成 pass1-5。
    if not llm_client.any_model_configured():
        ai_dir = ROOT / "corpus" / "raw" / name
        guide = write_ai_takeover_guide(
            name, args.genre, len(sel), len(chapters), ai_dir,
            "未配置任何外部模型")
        print("[3/7] 五遍扫描: 未配置外部模型 —— 已生成 AI 接管任务清单")
        print(f"      → {guide}")
        print("      采样切片与量化指标已就绪，pass1-5 由会话内智能完成")
        print("      （恢复外部模型可运行: python scripts/model_config.py add）")
        return 0

    print("[3/7] 五遍扫描:")
    results = {}
    raw_dir = ROOT / "corpus" / "raw" / name  # 按书名隔离，避免多本书互相覆盖
    raw_dir.mkdir(parents=True, exist_ok=True)
    for kind in ("pass1_structure", "pass2_character", "pass3_style", "pass4_commercial"):
        try:
            results[kind] = run_pass(kind, slices, m, args.dry_run, args.model_id)
        except (llm_client.LLMError, PassRefused, RuntimeError) as exc:
            # 评估报告 item 10：额度/网络失败时显式降级提示，不静默半截交付
            print(llm_client.describe_llm_degradation(exc), file=sys.stderr)
            print(f"[X] 五遍扫描在 {kind} 中断；已完成的 pass 若已落盘可续跑", file=sys.stderr)
            core = re.sub(r"模型 '[^']*' 调用失败（重试 \d+ 次）: ", "",
                          str(exc)).strip()
            guide = write_ai_takeover_guide(
                name, args.genre, len(sel), len(chapters), raw_dir,
                f"外部模型调用失败（{kind}）：{core[:140]}")
            print(f"[→] 已生成会话内接管清单：{guide}", file=sys.stderr)
            print("    采样/量化已就绪，可按清单在会话内完成 pass1-5", file=sys.stderr)
            return 1
        if not args.dry_run:
            (raw_dir / f"{kind}.json").write_text(
                json.dumps(results[kind], ensure_ascii=False, indent=2), encoding="utf-8")

    # 输出完整性检查：关键字段缺失时警告（模型输出结构不稳定，需重跑对应 Pass）
    if not args.dry_run:
        checks = {
            "pass4_commercial": [
                ("opening_analysis", "商业层缺开篇分析（Pass4 重跑或人工补）"),
                ("dry_spell_tolerance", "商业层缺干旱期容忍度（Pass4 重跑或人工补）"),
                ("paywall", "商业层缺付费卡点（Pass4 重跑或人工补）"),
            ],
        }

        def deep_has(obj, key):
            """递归检查嵌套 dict 里是否存在某键。"""
            if isinstance(obj, dict):
                if key in obj:
                    return True
                return any(deep_has(v, key) for v in obj.values())
            if isinstance(obj, list):
                return any(deep_has(v, key) for v in obj)
            return False
        for kind, fields in checks.items():
            for field, msg in fields:
                if not deep_has(results[kind], field):
                    print(f"      ⚠ [{kind}] 缺 '{field}' → {msg}")

    # 4. 组装资产
    print("[4/7] 组装资产:")
    if not args.dry_run:
        # Pass2/3 输出是中文自由键，经归一化转成 schema 结构
        import normalize as norm
        p2 = results["pass2_character"]
        p3 = results["pass3_style"]
        voices = norm.normalize_pass2(p2)
        narration, dialogue, emotion, imagery, banned = norm.normalize_pass3(p3)
        dialogue["dialogue_ratio"] = m.get("dialogue_ratio", 0)
        voice = assemble_voice_card_v2(name, args.genre, manifest, voices,
                                       narration, dialogue, emotion, imagery, banned, m)
        struct_obs = assemble_obs("structure", name, args.genre, results["pass1_structure"])
        comm_obs = assemble_obs("commercial", name, args.genre, results["pass4_commercial"])
        vc_path = ASSETS_DIR / f"{name}-voice-card.json"
        so_path = ASSETS_DIR / f"{name}-structure-obs.json"
        co_path = ASSETS_DIR / f"{name}-commercial-obs.json"
        cc_path = ASSETS_DIR / f"{name}-craft-card.json"

        # 2026-11-25 实测缺陷：assemble.py CLI 组装后会用 _clean_verbatim 清洗
        # 模型照抄的原文台词，但 pipeline 这条路从没调用它——模型把原文对白当
        # 「声线证据」抄进 refusal_pattern/anger_pattern，compliance 一律判
        # 「连续 12 字匹配原文」REJECT，于是关键资产永远无法入库（实测一本示例书
        # 5 处硬错误直接阻塞入库）。这里补齐与 assemble.py 同一步骤。
        import assemble as _assemble_mod
        _book_text = text
        voice, _cv = _assemble_mod._clean_verbatim(voice, _book_text)
        if _cv:
            print(f"  ⚠ 已清洗 {_cv} 处原文引用（voice-card）")
        comm_obs, _cv = _assemble_mod._clean_verbatim(comm_obs, _book_text)
        if _cv:
            print(f"  ⚠ 已清洗 {_cv} 处原文引用（commercial-obs）")
        struct_obs, _cv = _assemble_mod._clean_verbatim(struct_obs, _book_text)
        if _cv:
            print(f"  ⚠ 已清洗 {_cv} 处原文引用（structure-obs）")

        # 5. Pass5 笔法分析 + craft-card 组装（校验先于写盘：全部组装并校验通过后再统一写入 ASSETS_DIR）
        print("[5/7] Pass5 笔法分析:")
        # 构建资产摘要供 Pass5 参考
        asset_summary = json.dumps({
            "structure": {k: v for k, v in results["pass1_structure"].items() if not k.startswith("_")},
            "voices": [{"name": v.get("name"), "role": v.get("role")} for v in voices],
            "emotion_mode": emotion.get("mode", "未知"),
            "imagery_domains": imagery.get("high_freq_metaphor_domains", []),
            "commercial_payoff": results["pass4_commercial"].get("payoff_density", {}).get("payoff_types", []),
        }, ensure_ascii=False, indent=2)
        # 将资产摘要注入 pass5 的 user input
        pass5_user = build_user_input("pass5_craft", slices, m)
        pass5_user = f"【前四遍扫描摘要】\n{asset_summary}\n\n【采样章节全文】\n{pass5_user}"
        try:
            pass5_result = run_pass("pass5_craft", slices, m, args.dry_run, args.model_id,
                                    user_override=pass5_user)
        except (llm_client.LLMError, PassRefused, RuntimeError) as exc:
            print(llm_client.describe_llm_degradation(exc), file=sys.stderr)
            print("[X] 五遍扫描在 pass5_craft 中断；已完成的 pass1-4 已在 raw 目录保留", file=sys.stderr)
            core = re.sub(r"模型 '[^']*' 调用失败（重试 \d+ 次）: ", "", str(exc)).strip()
            guide = write_ai_takeover_guide(
                name, args.genre, len(sel), len(chapters), raw_dir,
                f"外部模型调用失败（pass5_craft）：{core[:140]}")
            print(f"[→] 已生成会话内接管清单：{guide}", file=sys.stderr)
            return 1
        if not args.dry_run:
            (raw_dir / "pass5_craft.json").write_text(
                json.dumps(pass5_result, ensure_ascii=False, indent=2), encoding="utf-8")
            craft_card = assemble_craft_card(name, args.genre, manifest, m, pass5_result)
            # 与 assemble.py CLI 同步：craft-card 同样要清洗原文引用后再送合规扫描。
            craft_card, _cv = _assemble_mod._clean_verbatim(craft_card, _book_text)
            if _cv:
                print(f"  ⚠ 已清洗 {_cv} 处原文引用（craft-card）")
            # 深度分析校验 + 补齐（deep_analyze 不生成内容，只校验结构）
            try:
                import deep_analyze
                depth_stats = deep_analyze.analyze_craft_card(craft_card)
                if depth_stats["incomplete"] > 0:
                    print(f"  ⚠ 深度分析缺段 {depth_stats['incomplete']}/{depth_stats['total']} 条技法，"
                          f"报告可能达不到 1 万字")
            except ImportError:
                print("  ⚠ deep_analyze 模块缺失，跳过深度分析校验")

            # 6. 校验先于副作用（内存 Schema 校验 + 合规扫描，全部通过后才写入 ASSETS_DIR）
            print("[6/7] Schema 校验:")
            vc_errs = 0
            staged_assets = [
                (vc_path, "voice-card", voice),
                (so_path, None, struct_obs),
                (co_path, None, comm_obs),
                (cc_path, "craft-card", craft_card),
            ]
            for p, kind, obj in staged_assets:
                if kind and kind in validate_mod.DISPATCH:
                    validate_mod.DISPATCH[kind](obj)
                    # 注意：DISPATCH 各函数首行调用 reset() 会重绑新列表，必须直接读取 ERRORS 而非按旧长度切片
                    cur_errs = list(validate_mod.ERRORS)
                    if cur_errs:
                        vc_errs += len(cur_errs)
                        print(f"      ✗ {p.name}: {len(cur_errs)} 条硬错误")
                        for e in cur_errs[:5]:
                            print(f"        {e}")
                    else:
                        print(f"      ✓ {p.name}: schema 校验通过")
                else:
                    print(f"      ✓ {p.name}: 观测文件（单本中间产物），schema 校验延后至聚合")
            if vc_errs:
                sys.exit("资产校验失败，请检查上面错误（未写入 assets/）。")

            # 7. 合规（在 staging 临时目录调 run_compliance，不通过绝不污染 ASSETS_DIR）
            print("[7/7] 合规扫描:")
            import tempfile as _tempfile
            compliance_failed = False
            with _tempfile.TemporaryDirectory(prefix="nl_stage_") as _stage_dir:
                _st = Path(_stage_dir)
                for p, _kind, obj in staged_assets:
                    (_st / p.name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
                for p in (vc_path, cc_path):
                    code = run_compliance(_st / p.name, src)
                    if code == 1:
                        compliance_failed = True
                        print(f"      ✗ {p.name}: 合规 REJECT（关键资产，阻塞入库）")
                for p in (so_path, co_path):
                    code = run_compliance(_st / p.name, src)
                    if code == 1:
                        print(f"      ⚠ {p.name}: 合规 REJECT（观测文件，不阻塞入库，建议人工修复）")
            if compliance_failed:
                sys.exit("关键资产合规扫描未通过，入库被阻塞（未写入 assets/）。")

            # 门禁全部通过，正式落盘 ASSETS_DIR
            for p, _kind, obj in staged_assets:
                p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"      ✓ 已入库 {p.name}")

            try:
                import report_craft as rc_mod
                report = rc_mod.render_craft_report(craft_card)
                report_len = len(report)
                print(f"      笔法报告已就绪（{report_len} 字符，未落盘——"
                      f"由 `novel 分析` 统一交付）")
                if report_len < 10000:
                    print(f"  ⚠ 笔法分析单份 {report_len} 字符 < 10000，"
                          f"合计校验以 novel.py「分析」命令为准")
            except Exception as e:
                print(f"      ⚠ 笔法报告生成失败: {e}")
    else:
        print("      [dry-run] 跳过组装/校验/合规（未调用 LLM）")
        print("      → 真实运行需先配置模型 key：")
        print("        python scripts/model_config.py add --preset deepseek --id ds --key <你的key>")
        print("        python scripts/model_config.py test ds")
        print("\n完成。下一步: 人工校验资产（M1.6），或提供更多同题材书跑聚合。")
        return 0

    # 蒸馏 Hook：拆书资产入库后，若同题材已 ≥3 本则幂等重跑蒸馏层。
    _run_distill_hook(args.genre)

    print("\n完成。下一步: 人工校验资产（M1.6），或提供更多同题材书跑聚合。")
    return 0


def _run_distill_hook(genre: str) -> None:
    """拆书完成后的蒸馏 Hook（幂等，<3 本静默跳过）。"""
    if not genre or genre == "unknown":
        return
    # 统计该题材下已拆书（voice-card 代表已完整入库的书籍数，平铺在 assets/）。
    voice_cards = []
    for vc in sorted(ASSETS_DIR.glob("*-voice-card.json")):
        try:
            loaded_vc = json.loads(vc.read_text(encoding="utf-8-sig"))
            meta = (loaded_vc.get("meta") if isinstance(loaded_vc, dict) else None) or {}
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(meta, dict) and meta.get("genre") == genre:
            voice_cards.append(vc)
    if len(voice_cards) < 3:
        print(f"\n[蒸馏 Hook] 同题材《{genre}》仅 {len(voice_cards)} 本（<3），暂不蒸馏。")
        return
    try:
        import distill
    except ImportError:
        print("\n[蒸馏 Hook] 蒸馏模块缺失，跳过。")
        return
    print(f"\n[蒸馏 Hook] 同题材《{genre}》已达 {len(voice_cards)} 本，幂等重跑蒸馏…")
    try:
        distill.run_distill(genre)
        print("  ✓ 蒸馏完成，4 类 distilled JSON 已更新。")
    except Exception as exc:  # noqa: BLE001 — Hook 不阻塞主流程。
        print(f"  ✗ 蒸馏失败（不阻塞拆书主流程）: {exc}")


def run_compliance(asset_path: Path, book_path: Path) -> int:
    """合规扫描封装：返回退出码（0 通过 / 1 拒绝 / 2 警告）。"""
    asset = json.loads(asset_path.read_text(encoding="utf-8-sig"))
    book_text = chapter_loader.read_text_file(book_path)
    ngram = compliance_mod.build_ngram_index(book_text)
    errs, warns = compliance_mod.scan_asset(asset, ngram)
    print(f"      {asset_path.name}: 硬错误 {len(errs)} / 警告 {len(warns)}")
    for e in errs:
        print(f"        ✗ {e}")
    for w in warns:
        print(f"        ⚠ {w}")
    return 1 if errs else (2 if warns else 0)


if __name__ == "__main__":
    sys.exit(main())
