"""novel-cli 业务命令：覆盖拆书、质检、去 AI 味、精华库、多平台、写作项目、双模式编排与自发现。"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .client import ServiceError, ServiceUnavailable
from .io_utils import (
    CommandError,
    client_from_args,
    load_json_value,
    load_text_arg,
    quote_seg,
)
from .service_ctl import find_repo_root

# 终态集合（与 services.py / writing_service.py / quality_service.py 一致）
_ANALYSIS_TERMINAL = frozenset({"done", "partial", "failed", "error", "paused", "idle"})
_WRITING_TERMINAL = frozenset({"done", "error", "cancelled", "degraded"})
_QC_TERMINAL = frozenset({"done", "error"})

_AUTH_OR_QUOTA_MARKERS = (
    "http 401",
    "http 402",
    "http 403",
    "insufficient",
    "subscription_required",
    "payment required",
    "invalid_api_key",
    "authentication",
    "缺少 api key",
    "未配置 api key",
    "尚未配置任何模型",
    "余额不足",
    "欠费",
)

PILLAR_CATALOG: list[dict[str, str]] = [
    {
        "id": "narratology",
        "title_en": "Computational Narratology & Primitives",
        "title_zh": "叙事解构与原语",
        "summary": "语料导入、五遍分层解构、Agent 接管拆书闭环、万字报告、叙事原语与传世神作精华库",
    },
    {
        "id": "qa",
        "title_en": "Deterministic Stylometric QA",
        "title_zh": "确定性文体学审计",
        "summary": "12 维/四层质检、中英双语去 AI 味、十大毒点避雷、设定宪法审查、张力曲线与精确计数",
    },
    {
        "id": "agent_runtime",
        "title_en": "Agent Runtime & MCP",
        "title_zh": "Agent 协议与运行时",
        "summary": "零依赖 MCP stdio 服务器、客户端配置生成、交互式 Shell、能力自发现、模型管理、服务控制与 REST 逃生口",
    },
    {
        "id": "authoring",
        "title_en": "Authoring & Publishing",
        "title_zh": "创作协同与出版导出",
        "summary": "共享写作项目与章节管理、资产 Prompt 注入、双模式生成、多格式出版导出与多平台过稿诊断",
    },
]

CLI_COMMAND_CATALOG: list[dict[str, str]] = [
    # Pillar 1: Computational Narratology & Primitives
    {"name": "import", "pillar": "narratology", "summary": "导入小说文本进入拆书流水线"},
    {"name": "books", "pillar": "narratology", "summary": "已导入书籍列表"},
    {"name": "book", "pillar": "narratology", "summary": "查询已导入书籍元信息与章节索引"},
    {"name": "analyze", "pillar": "narratology", "summary": "智能拆书（默认 auto：有 API Key 用外部模型，无 Key 自动切换 Agent 直接接管）"},
    {"name": "takeover", "pillar": "narratology", "summary": "无 API Key 时的 Agent 直接拆书闭环（拉取 Prompt 包/提交 Pass/离线组装报告）"},
    {"name": "results", "pillar": "narratology", "summary": "读取书籍拆书组装资产与评分结果"},
    {"name": "reports", "pillar": "narratology", "summary": "列出/读取/生成万字拆书与笔法报告"},
    {"name": "assets", "pillar": "narratology", "summary": "资产卡列表"},
    {"name": "asset", "pillar": "narratology", "summary": "读取单张资产卡详情"},
    {"name": "essence", "pillar": "narratology", "summary": "20 部传世神作精华库检索与一键反哺"},
    # Pillar 2: Deterministic Stylometric QA
    {"name": "check", "pillar": "qa", "summary": "单章/全书/QC 四层十二维质检（支持 --wait）"},
    {"name": "deslop", "pillar": "qa", "summary": "中英双语去 AI 味诊断"},
    {"name": "poison", "pillar": "qa", "summary": "十大核心毒点避雷扫描"},
    {"name": "constitution", "pillar": "qa", "summary": "小说宪法与角色声线禁语审查"},
    {"name": "tension", "pillar": "qa", "summary": "章节情绪张力波形分析与标杆对比"},
    {"name": "words", "pillar": "qa", "summary": "中英双语精确字词统计"},
    # Pillar 3: Agent Runtime & MCP
    {"name": "mcp", "pillar": "agent_runtime", "summary": "启动纯标准库 MCP stdio 服务器供外部 Agent 原生接入"},
    {"name": "mcp-config", "pillar": "agent_runtime", "summary": "生成并可选写入 Claude/Cursor/Codex/Antigravity 等客户端 MCP 接入配置"},
    {"name": "shell", "pillar": "agent_runtime", "summary": "启动交互式终端工作台（自动发现或拉起服务，支持人类可读交互）"},
    {"name": "capabilities", "pillar": "agent_runtime", "summary": "返回机器可读 CLI 与 MCP 能力清单"},
    {"name": "models", "pillar": "agent_runtime", "summary": "查看预设/状态、增删模型、设置 API Key 与连通性测试"},
    {"name": "serve", "pillar": "agent_runtime", "summary": "启动常驻 HTTP 服务"},
    {"name": "stop", "pillar": "agent_runtime", "summary": "停止由 CLI 启动的服务（--force 可停桌面版）"},
    {"name": "health", "pillar": "agent_runtime", "summary": "探活：服务是否可达"},
    {"name": "status", "pillar": "agent_runtime", "summary": "系统状态（磁盘/数据库/模型）"},
    {"name": "overview", "pillar": "agent_runtime", "summary": "首页总览数据"},
    {"name": "doctor", "pillar": "agent_runtime", "summary": "环境与服务自检"},
    {"name": "api", "pillar": "agent_runtime", "summary": "通用 HTTP 逃生口（支持 --body @file / -）"},
    # Pillar 4: Authoring & Publishing
    {"name": "project", "pillar": "authoring", "summary": "写作项目/章节管理、Prompt 注入、双模式生成与多格式导出"},
    {"name": "platform", "pillar": "authoring", "summary": "多平台（起点/番茄/晋江/RoyalRoad/KDP/Webnovel）合规与排版"},
]

MCP_TOOL_NAMES: list[str] = [
    "novel_health",
    "novel_books_list",
    "novel_import_book",
    "novel_analyze_offline",
    "novel_book_results",
    "novel_assets_list",
    "novel_essence_search",
    "novel_quality_check",
    "novel_deslop",
    "novel_poison_check",
    "novel_constitution_check",
    "novel_platform_diagnose",
    "novel_tension_analysis",
    "novel_writing_projects",
    "novel_writing_save_chapter",
    "novel_api_request",
    "novel_models_status",
    "novel_analyze",
    "novel_takeover_get",
    "novel_takeover_submit",
    "novel_reports_generate",
    "novel_writing_inject",
    "novel_writing_generate",
    "novel_takeover_status",
    "novel_writing_chapters",
    "novel_writing_read_chapter",
    "novel_writing_export",
    "novel_words_count",
    "novel_book_info",
    "novel_asset_get",
    "novel_writing_create_project",
]

MCP_RESOURCE_URIS: list[str] = [
    "novel://status",
    "novel://models",
    "novel://books",
    "novel://projects",
    "novel://capabilities",
]

MCP_RESOURCE_TEMPLATES: list[str] = [
    "novel://book/{book_id}",
    "novel://project/{project}/chapters",
    "novel://asset/{kind}/{asset_id}",
]

MCP_PROMPT_NAMES: list[str] = [
    "dissect_book",
    "write_chapter",
    "polish_chapter",
]


def _is_auth_or_quota_error_text(msg: str) -> bool:
    low = str(msg or "").lower()
    return any(tok in low for tok in _AUTH_OR_QUOTA_MARKERS)


def _enrich_takeover_overview(overview: dict[str, Any]) -> dict[str, Any]:
    out = dict(overview or {})
    passes = out.get("passes") or []
    pending = [
        p["pass_name"]
        for p in passes
        if isinstance(p, dict) and not p.get("saved") and p.get("pass_name")
    ]
    out["pending_passes"] = pending
    out["next_pass"] = pending[0] if pending else None
    out["ready_to_finish"] = len(pending) == 0
    return out


def _build_takeover_next_steps(book_id: str, genre: str, next_pass: str | None) -> list[str]:
    g = genre or "unknown"
    if not next_pass:
        return [
            f"5 遍 Pass 已全部提交，执行 `novel takeover finish {book_id} --genre {g}` "
            "（或调用 MCP `novel_reports_generate`）完成整书资产卡组装与万字报告生成。"
        ]
    return [
        f"1. 执行 `novel takeover get {book_id} {next_pass}`（或 MCP `novel_takeover_get`）拉取完整分析规范、统计指标与采样切片；",
        "2. 由当前 Agent 直接依据 prompt_bundle 推理生成完整 JSON 分析结果（注意：严禁连续摘抄原文超过 11 字）；",
        f"3. 执行 `novel takeover submit {book_id} {next_pass} --stdin`（或 MCP `novel_takeover_submit`）保存结果并获取下一个待处理 Pass；",
        f"4. 五遍 Pass 全部提交后，执行 `novel takeover finish {book_id} --genre {g}`（或 MCP `novel_reports_generate`）生成整书资产卡与双报告。",
    ]


def _agent_writing_next_steps(project: str, chapter_no: int) -> list[str]:
    return [
        "1. 依据返回的 prompt（及 guide_markdown）上下文规范，由当前 Agent 直接撰写本章正文；",
        f"2. 执行 `novel project write {project} {int(chapter_no)} --stdin`（或 MCP `novel_writing_save_chapter`）原子落盘并自动打分；",
        "3. 建议随后执行 `novel check` 或 `novel deslop` 复核文风一致性与去 AI 味。",
    ]


def check_llm_availability(client, model_id: str | None = None) -> dict[str, Any]:
    """查询后端外部模型与 API Key 就绪度，返回统一双模式执行判定。"""
    data = client.get("/api/config/models") or {}
    models = list(data.get("models") or [])
    any_configured = bool(data.get("any_configured"))
    external_disabled = bool(data.get("external_models_disabled"))
    any_ready = False if external_disabled else bool(data.get("any_ready"))

    if model_id:
        matched = next((m for m in models if isinstance(m, dict) and m.get("id") == model_id), None)
        if matched is None:
            raise CommandError(f"模型 '{model_id}' 不存在", kind="usage", exit_code=2)
        ready = False if external_disabled else bool(any_ready and matched.get("ready", matched.get("has_key")))
    else:
        ready = any_ready

    return {
        "ready": ready,
        "execution_mode": "api_key" if ready else "agent_direct",
        "external_models_disabled": external_disabled,
        "configured_execution_mode": str(data.get("configured_execution_mode") or "auto"),
        "any_configured": any_configured,
        "any_ready": any_ready,
        "selected_model": model_id,
        "models": models,
    }


def run_takeover_status(client, book_id: str) -> dict[str, Any]:
    """读取书籍接管 5 遍扫描总览并补充 pending_passes/next_pass/ready_to_finish。"""
    overview = client.get(f"/api/analyze/takeover/{quote_seg(book_id)}") or {}
    return _enrich_takeover_overview(overview)


def run_takeover_get(client, book_id: str, pass_name: str | None = None) -> dict[str, Any]:
    """拉取指定 Pass（或自动定位下一个未完成 Pass）的完整 Prompt 任务包。"""
    target_pass = str(pass_name).strip() if pass_name else ""
    if not target_pass:
        status = run_takeover_status(client, book_id)
        target_pass = str(status.get("next_pass") or "")
        if not target_pass:
            return {
                "book_id": book_id,
                "all_passes_saved": True,
                "takeover": status,
                "next_steps": _build_takeover_next_steps(book_id, "unknown", None),
            }
    bundle = dict(
        client.get(
            f"/api/analyze/takeover/{quote_seg(book_id)}",
            params={"pass_name": target_pass},
        ) or {}
    )
    bundle["execution_mode"] = "agent_direct"
    bundle["submit_hint"] = (
        f"完成后请执行 `novel takeover submit {book_id} {target_pass} --stdin`"
        "（或调用 MCP 工具 `novel_takeover_submit`）回传 JSON 结果。"
    )
    return bundle


def run_takeover_submit(client, book_id: str, pass_name: str, content: Any) -> dict[str, Any]:
    """保存 Agent 推理产出的单 Pass JSON 结果并附带剩余待处理 Pass 进度。"""
    saved = dict(
        client.post(
            f"/api/analyze/takeover/{quote_seg(book_id)}",
            {"pass_name": pass_name, "content": content},
        ) or {}
    )
    status = run_takeover_status(client, book_id)
    saved["pending_passes"] = status["pending_passes"]
    saved["next_pass"] = status["next_pass"]
    saved["ready_to_finish"] = status["ready_to_finish"]
    return saved


def _poll_until(
    fn,
    *,
    terminal_statuses: frozenset[str],
    timeout_sec: float,
    poll_interval: float,
    label: str,
) -> dict[str, Any]:
    interval = max(0.1, float(poll_interval))
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    while True:
        data = fn()
        status = str((data or {}).get("status") or "").lower()
        if status in terminal_statuses:
            return data
        if time.monotonic() >= deadline:
            raise CommandError(
                f"等待{label}完成超时（最后状态：{status or 'unknown'}）",
                kind="timeout", exit_code=1,
            )
        time.sleep(interval)


def run_smart_analyze(
    client,
    book_id: str,
    *,
    mode: str = "auto",
    genre: str = "unknown",
    model_id: str | None = None,
    batch_size: int | None = None,
    wait: bool = False,
    timeout: float = 60.0,
    poll_interval: float = 1.0,
    include_prompt: bool = False,
) -> dict[str, Any]:
    """双模式智能拆书：auto 模式优先用 API Key，未就绪或鉴权/欠费熔断时自动切为 Agent 直接接管。"""
    resolved_mode = mode or "auto"
    resolved_genre = genre or "unknown"

    if resolved_mode == "offline":
        res = dict(client.post("/api/analyze/offline", {"book_id": book_id, "genre": resolved_genre}) or {})
        res["execution_mode"] = "agent_direct"
        res["used_api_key"] = False
        return res

    if resolved_mode in ("agent", "agent_direct"):
        offline = client.post("/api/analyze/offline", {"book_id": book_id, "genre": resolved_genre})
        takeover = run_takeover_status(client, book_id)
        out_agent: dict[str, Any] = {
            "book_id": book_id,
            "genre": resolved_genre,
            "execution_mode": "agent_direct",
            "used_api_key": False,
            "reason": "已指定纯 Agent 端拆书模式（不调用外部模型，由当前 Agent 使用自身模型推理）",
            "offline": offline,
            "takeover": takeover,
            "next_steps": _build_takeover_next_steps(book_id, resolved_genre, takeover.get("next_pass")),
        }
        if include_prompt and takeover.get("next_pass"):
            out_agent["first_prompt"] = run_takeover_get(client, book_id, takeover["next_pass"])
        return out_agent

    if resolved_mode == "auto":
        avail = check_llm_availability(client, model_id=model_id)
        if not avail["ready"]:
            offline = client.post("/api/analyze/offline", {"book_id": book_id, "genre": resolved_genre})
            takeover = run_takeover_status(client, book_id)
            reason = (
                "已启用全局纯 Agent 端模式（禁用外部模型），直接由当前 Agent 接管拆书"
                if avail.get("external_models_disabled")
                else "未检测到可用外部模型 API Key，已自动切换为 Agent 直接接管拆书模式"
            )
            out: dict[str, Any] = {
                "book_id": book_id,
                "genre": resolved_genre,
                "execution_mode": "agent_direct",
                "used_api_key": False,
                "external_models_disabled": bool(avail.get("external_models_disabled")),
                "reason": reason,
                "offline": offline,
                "takeover": takeover,
                "next_steps": _build_takeover_next_steps(book_id, resolved_genre, takeover.get("next_pass")),
            }
            if include_prompt and takeover.get("next_pass"):
                out["first_prompt"] = run_takeover_get(client, book_id, takeover["next_pass"])
            return out

    body: dict[str, Any] = {"book_id": book_id, "genre": resolved_genre}
    if model_id:
        body["model_id"] = model_id
    if batch_size is not None and resolved_mode in ("start", "auto"):
        body["batch_size"] = int(batch_size)

    endpoint = "/api/analyze/start" if (resolved_mode == "start" or (resolved_mode == "auto" and batch_size is not None)) else "/api/analyze/full"
    started = dict(client.post(endpoint, body) or {})
    if not wait:
        started["execution_mode"] = "api_key"
        started["used_api_key"] = True
        return started

    final_state = dict(
        _poll_until(
            lambda: client.get("/api/status", params={"book_id": book_id}),
            terminal_statuses=_ANALYSIS_TERMINAL,
            timeout_sec=timeout,
            poll_interval=poll_interval,
            label="拆书分析",
        ) or {}
    )
    if final_state.get("status") in ("failed", "error"):
        err_msg = str(final_state.get("last_error") or "拆书分析失败")
        if resolved_mode == "auto" and (
            final_state.get("takeover_guide_path") or _is_auth_or_quota_error_text(err_msg)
        ):
            takeover = run_takeover_status(client, book_id)
            offline = None
            if not takeover.get("sampled_ready"):
                offline = client.post("/api/analyze/offline", {"book_id": book_id, "genre": resolved_genre})
                takeover = run_takeover_status(client, book_id)
            fb: dict[str, Any] = {
                "book_id": book_id,
                "genre": resolved_genre,
                "execution_mode": "agent_direct",
                "used_api_key": False,
                "fallback_from": "api_key",
                "api_error": err_msg,
                "takeover": takeover,
                "next_steps": _build_takeover_next_steps(book_id, resolved_genre, takeover.get("next_pass")),
            }
            if offline is not None:
                fb["offline"] = offline
            if include_prompt and takeover.get("next_pass"):
                fb["first_prompt"] = run_takeover_get(client, book_id, takeover["next_pass"])
            return fb
        raise CommandError(err_msg, kind="runtime", exit_code=1)

    final_state["execution_mode"] = "api_key"
    final_state["used_api_key"] = True
    return final_state


def run_smart_generate(
    client,
    *,
    project: str,
    chapter_no: int,
    voice: str,
    task: str,
    mode: str = "auto",
    genre_pack: str | None = None,
    novel_name: str | None = None,
    prompt: str | None = None,
    words: int | None = None,
    target_score: int | None = None,
    quality_target: int | None = None,
    wait: bool = False,
    timeout: float = 180.0,
    poll_interval: float = 1.0,
) -> dict[str, Any]:
    """双模式智能写作：有可用 API Key 走后端自动改写，无 Key 或鉴权/欠费时返回组装上下文交由 Agent 直接撰写。"""
    resolved_mode = mode or "auto"
    cno = int(chapter_no)

    def _inject_for_agent() -> dict[str, Any]:
        inj_body: dict[str, Any] = {
            "voice": voice,
            "project": project,
            "chapter_no": cno,
            "task_outline": task,
        }
        if genre_pack:
            inj_body["genre_pack"] = genre_pack
        return dict(client.post("/api/writing/inject", inj_body) or {})

    if resolved_mode in ("agent", "agent_direct"):
        inj = _inject_for_agent()
        return {
            **inj,
            "project": project,
            "chapter_no": cno,
            "task": task,
            "execution_mode": "agent_direct",
            "used_api_key": False,
            "next_steps": _agent_writing_next_steps(project, cno),
        }

    gen_body: dict[str, Any] = {
        "project": project,
        "chapter_no": cno,
        "voice": voice,
        "task": task,
    }
    if genre_pack:
        gen_body["genre_pack"] = genre_pack
    if novel_name:
        gen_body["novel_name"] = novel_name
    if prompt:
        gen_body["prompt"] = prompt
    if words is not None:
        gen_body["words"] = int(words)
    if target_score is not None:
        gen_body["target_score"] = int(target_score)
    if quality_target is not None:
        gen_body["quality_target"] = int(quality_target)

    res = dict(client.post("/api/writing/generate", gen_body) or {})
    if res.get("mode") == "no_model" or res.get("status") == "degraded":
        if resolved_mode == "api":
            msg = (
                "当前已启用全局纯 Agent 端模式（禁用外部模型）；若需由当前 Agent 直接写作，请改用 --mode auto 或 --mode agent"
                if res.get("external_models_disabled")
                else "未检测到可用外部模型 API Key；若需由当前 Agent 直接写作，请改用 --mode auto 或 --mode agent"
            )
            raise CommandError(msg, kind="runtime", exit_code=1)
        reason = (
            "已启用全局纯 Agent 端模式（禁用外部模型），直接由当前 Agent 使用自身模型写作"
            if res.get("external_models_disabled")
            else "未检测到可用外部模型 API Key，已自动切换为 Agent 直接写作模式"
        )
        return {
            **res,
            "execution_mode": "agent_direct",
            "used_api_key": False,
            "reason": reason,
            "next_steps": _agent_writing_next_steps(project, cno),
        }

    if not wait:
        res["execution_mode"] = "api_key"
        res["used_api_key"] = True
        return res

    task_id = str(res.get("task_id") or "")
    if not task_id:
        res["execution_mode"] = "api_key"
        res["used_api_key"] = True
        return res

    final = dict(
        _poll_until(
            lambda: client.get(f"/api/writing/tasks/{quote_seg(task_id)}"),
            terminal_statuses=_WRITING_TERMINAL,
            timeout_sec=timeout,
            poll_interval=poll_interval,
            label="章节生成",
        ) or {}
    )
    if final.get("status") == "error":
        err_msg = str(final.get("error") or "")
        if resolved_mode == "auto" and _is_auth_or_quota_error_text(err_msg):
            inj = _inject_for_agent()
            return {
                **inj,
                "project": project,
                "chapter_no": cno,
                "task": task,
                "execution_mode": "agent_direct",
                "used_api_key": False,
                "fallback_from": "api_key",
                "api_error": err_msg,
                "next_steps": _agent_writing_next_steps(project, cno),
            }
        raise CommandError(err_msg or "章节生成失败", kind="runtime", exit_code=1)

    if final.get("status") == "degraded" or final.get("mode") == "no_model":
        if resolved_mode == "api":
            raise CommandError("外部模型未就绪，已降级为接管指引", kind="runtime", exit_code=1)
        return {
            **final,
            "execution_mode": "agent_direct",
            "used_api_key": False,
            "next_steps": _agent_writing_next_steps(project, cno),
        }

    final["execution_mode"] = "api_key"
    final["used_api_key"] = True
    return final


def cmd_capabilities(args, root: Path) -> tuple[Any, dict[str, Any]]:
    server_reachable = False
    agent_info: dict[str, Any] | None = None
    model_ready: bool | None = None
    llm_mode = "unknown"
    try:
        client = client_from_args(args, root)
        client.health(timeout=2.0)
        server_reachable = True
        try:
            info = client.get("/api/system/agent-info", timeout=2.0)
            if isinstance(info, dict):
                if "model_ready" in info:
                    model_ready = bool(info["model_ready"])
                if info.get("llm_mode"):
                    llm_mode = str(info["llm_mode"])
                agent_info = {
                    "base_url": info.get("base_url"),
                    "auth_mode": info.get("auth_mode"),
                    "agent_version": info.get("agent_version"),
                    "service_written": info.get("service_written"),
                    "model_ready": model_ready,
                    "llm_mode": info.get("llm_mode"),
                }
        except (ServiceError, ServiceUnavailable):
            pass
        if model_ready is None or llm_mode == "unknown":
            try:
                avail = check_llm_availability(client)
                model_ready = avail["ready"]
                llm_mode = avail["execution_mode"]
            except (CommandError, ServiceError, ServiceUnavailable):
                pass
    except (CommandError, ServiceError, ServiceUnavailable):
        pass

    pillars = [
        {
            **p,
            "commands": [c["name"] for c in CLI_COMMAND_CATALOG if c.get("pillar") == p["id"]],
        }
        for p in PILLAR_CATALOG
    ]
    return {
        "cli_version": __version__,
        "cli_aliases": ["novel", "exoscribe"],
        "data_dir": str(root),
        "server_reachable": server_reachable,
        "execution_policy": "prefer_api_key_else_agent_direct",
        "model_ready": model_ready,
        "llm_mode": llm_mode,
        "agent_info": agent_info,
        "exit_codes": {
            "0": "ok",
            "1": "runtime_error",
            "2": "usage_error",
            "3": "service_unavailable",
        },
        "pillars": pillars,
        "commands": CLI_COMMAND_CATALOG,
        "mcp_tools": MCP_TOOL_NAMES,
        "mcp_resources": MCP_RESOURCE_URIS,
        "mcp_resource_templates": MCP_RESOURCE_TEMPLATES,
        "mcp_prompts": MCP_PROMPT_NAMES,
    }, {}


def cmd_models(args, root: Path) -> tuple[Any, dict[str, Any]]:
    action = getattr(args, "models_action", None) or "list"
    client = client_from_args(args, root)
    if action == "list":
        return check_llm_availability(client), {}
    if action == "presets":
        raw = client.get("/api/models/presets") or {}
        presets_map = raw.get("presets") if isinstance(raw, dict) else {}
        if not isinstance(presets_map, dict):
            presets_map = {}
        items = [
            {"id": pid, **(pdata if isinstance(pdata, dict) else {})}
            for pid, pdata in presets_map.items()
        ]
        return {"count": len(items), "presets": items, "raw": raw}, {}
    if action == "add":
        body: dict[str, Any] = {"id": args.model_id}
        preset = getattr(args, "preset", None)
        if preset:
            raw = client.get("/api/models/presets") or {}
            preset_data = (raw.get("presets") or {}).get(preset) if isinstance(raw, dict) else None
            if not isinstance(preset_data, dict):
                raise CommandError(
                    f"未知模型预设：{preset}",
                    kind="usage", exit_code=2,
                    hint="运行 `novel models presets` 查看全部内置预设 ID。",
                )
            for key in (
                "label", "protocol", "base_url", "model_name", "api_key_env",
                "context_window", "note", "roles", "json_mode",
                "anthropic_version", "timeout", "extra_headers",
            ):
                if preset_data.get(key) not in (None, ""):
                    body[key] = preset_data[key]
        if getattr(args, "protocol", None):
            body["protocol"] = args.protocol
        if getattr(args, "endpoint", None):
            body["base_url"] = args.endpoint
        if getattr(args, "model_name", None):
            body["model_name"] = args.model_name
        if getattr(args, "label", None):
            body["label"] = args.label
        if getattr(args, "api_key_env", None) is not None:
            body["api_key_env"] = args.api_key_env
        if getattr(args, "context_window", None) is not None:
            body["context_window"] = int(args.context_window)
        if getattr(args, "roles", None) is not None:
            body["roles"] = [r.strip() for r in str(args.roles).split(",") if r.strip()]
        if bool(getattr(args, "json_mode", False)):
            body["json_mode"] = True

        if not body.get("base_url") or not body.get("model_name"):
            raise CommandError(
                "必须指定 --preset，或同时提供 --endpoint 与 --model-name",
                kind="usage", exit_code=2,
            )

        raw_key = getattr(args, "api_key", None)
        use_stdin = bool(getattr(args, "stdin", False))
        if raw_key is not None and use_stdin:
            raise CommandError("--key 与 --stdin 只能选其一", kind="usage", exit_code=2)
        if use_stdin:
            raw_key = sys.stdin.read()
        if raw_key is not None:
            cleaned_key = str(raw_key).strip()
            if not cleaned_key:
                raise CommandError("--key 不能为空字符串", kind="usage", exit_code=2)
            body["api_key"] = cleaned_key
        return client.post("/api/models", body), {}
    if action == "delete":
        return client.request("DELETE", f"/api/models/{quote_seg(args.model_id)}"), {}
    if action == "set-key":
        raw_key = getattr(args, "api_key", None)
        use_stdin = bool(getattr(args, "stdin", False))
        if raw_key is not None and use_stdin:
            raise CommandError("--key 与 --stdin 只能选其一", kind="usage", exit_code=2)
        if use_stdin:
            raw_key = sys.stdin.read()
        if raw_key is None or not str(raw_key).strip():
            raise CommandError("必须提供非空 --key 或通过 --stdin 传入 API Key", kind="usage", exit_code=2)
        res = client.post(
            f"/api/models/{quote_seg(args.model_id)}/key",
            {"api_key": str(raw_key).strip()},
        )
        return res, {}
    if action == "test":
        return client.post(f"/api/models/{quote_seg(args.model_id)}/test", {}), {}
    raise CommandError(f"未知 models 子命令：{action}", kind="usage", exit_code=2)


def _detect_novel_executable() -> tuple[str | None, bool]:
    """探测可用的 exoscribe / novel 命令入口：返回 (executable, on_path)。"""
    for alias in ("exoscribe", "novel"):
        if shutil.which(alias):
            return alias, True
    bin_dir = Path(sys.executable).resolve().parent
    for alias in ("exoscribe", "novel"):
        exe_name = f"{alias}.exe" if sys.platform == "win32" else alias
        venv_exe = bin_dir / exe_name
        if venv_exe.is_file():
            return str(venv_exe), False
    return None, False


_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(key: str) -> str:
    return key if _TOML_BARE_KEY_RE.fullmatch(key) else json.dumps(key, ensure_ascii=False)


def _shell_quote(value: str) -> str:
    if sys.platform == "win32":
        if not value or any(ch.isspace() or ch in ('"', "'", "&", "|", "<", ">", "^", "%") for ch in value):
            return '"' + value.replace('"', '\\"') + '"'
        return value
    return shlex.quote(value)


def build_mcp_client_config(
    *,
    client_kind: str = "generic",
    server_name: str = "exoscribe",
    data_dir: str | None = None,
    no_auto_serve: bool = False,
    keep_alive: bool = False,
    prefer_python: bool = False,
) -> dict[str, Any]:
    """构建可直接放入各类 Agent MCP 客户端的接入配置片段。"""
    repo = find_repo_root()
    novel_exe, on_path = _detect_novel_executable()
    entry_name = str(server_name or "").strip() or "exoscribe"

    mcp_args: list[str] = []
    env_map: dict[str, str] = {}

    if not prefer_python and novel_exe is not None:
        cmd = novel_exe
        if repo is not None:
            env_map["NOVEL_LAB_HOME"] = str(repo)
    else:
        cmd = sys.executable
        mcp_args.extend(["-m", "novel_cli"])
        if repo is not None:
            cli_src = repo / "packages" / "novel-cli" / "src"
            if cli_src.is_dir():
                env_map["PYTHONPATH"] = str(cli_src)
            env_map["NOVEL_LAB_HOME"] = str(repo)
        env_map["PYTHONIOENCODING"] = "utf-8"

    if data_dir:
        mcp_args.extend(["--data-dir", str(Path(str(data_dir)).expanduser().resolve())])
    mcp_args.append("mcp")
    if no_auto_serve:
        mcp_args.append("--no-auto-serve")
    if keep_alive:
        mcp_args.append("--keep-alive")

    server_entry: dict[str, Any] = {"command": cmd, "args": mcp_args}
    if env_map:
        server_entry["env"] = env_map
    config_json = {"mcpServers": {entry_name: server_entry}}

    toml_key = _toml_key(entry_name)
    toml_lines = [
        f"[mcp_servers.{toml_key}]",
        f"command = {json.dumps(cmd, ensure_ascii=False)}",
        f"args = {json.dumps(mcp_args, ensure_ascii=False)}",
    ]
    if env_map:
        toml_lines.append("")
        toml_lines.append(f"[mcp_servers.{toml_key}.env]")
        for k, v in env_map.items():
            toml_lines.append(f"{_toml_key(k)} = {json.dumps(v, ensure_ascii=False)}")
    toml_snippet = "\n".join(toml_lines) + "\n"

    env_flags = "".join(
        f" -e {k}={_shell_quote(v)}"
        for k, v in env_map.items()
    )
    arg_str = " ".join(_shell_quote(a) for a in [cmd, *mcp_args])
    claude_cli_command = f"claude mcp add {_shell_quote(entry_name)}{env_flags} -- {arg_str}"

    if client_kind == "codex":
        rendered = toml_snippet.rstrip()
    elif client_kind == "claude-cli":
        rendered = claude_cli_command
    else:
        rendered = json.dumps(config_json, ensure_ascii=False, indent=2)

    return {
        "client": client_kind,
        "transport": "stdio",
        "auto_serve": not no_auto_serve,
        "keep_alive": keep_alive,
        "on_path": on_path,
        "server_name": entry_name,
        "command": cmd,
        "args": mcp_args,
        "env": env_map,
        "config_json": config_json,
        "toml_snippet": toml_snippet,
        "claude_cli_command": claude_cli_command,
        "rendered": rendered,
    }


def cmd_mcp_config(args, root: Path) -> tuple[Any, dict[str, Any]]:
    client_kind = getattr(args, "client", "generic") or "generic"
    server_name = getattr(args, "name", "exoscribe") or "exoscribe"
    data = build_mcp_client_config(
        client_kind=client_kind,
        server_name=server_name,
        data_dir=getattr(args, "data_dir", None),
        no_auto_serve=bool(getattr(args, "no_auto_serve", False)),
        keep_alive=bool(getattr(args, "keep_alive", False)),
        prefer_python=bool(getattr(args, "prefer_python", False)),
    )
    write_raw = getattr(args, "write", None)
    if write_raw:
        if client_kind in ("codex", "claude-cli"):
            raise CommandError(
                f"--client {client_kind} 不支持 --write 写入 JSON 文件（请直接复制 rendered 输出）",
                kind="usage", exit_code=2,
            )
        target = Path(str(write_raw)).expanduser().resolve()
        doc: dict[str, Any] = {}
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise CommandError(f"无法读取现有配置文件 {target}：{exc}",
                                   kind="runtime", exit_code=1) from exc
            if not isinstance(loaded, dict):
                raise CommandError(f"配置文件 {target} 顶层必须是 JSON 对象",
                                   kind="runtime", exit_code=1)
            doc = loaded
        existing_servers = doc.get("mcpServers")
        if existing_servers is None:
            servers: dict[str, Any] = {}
        elif not isinstance(existing_servers, dict):
            raise CommandError(f"配置文件 {target} 的 mcpServers 必须是对象",
                               kind="runtime", exit_code=1)
        else:
            servers = dict(existing_servers)
        entry_name = data["server_name"]
        servers[entry_name] = data["config_json"]["mcpServers"][entry_name]
        doc["mcpServers"] = servers
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
        data["written_to"] = str(target)
    return data, {}


def cmd_import(args, root: Path) -> tuple[Any, dict[str, Any]]:
    resolved = Path(str(args.path)).expanduser().resolve()
    body: dict[str, Any] = {"path": str(resolved)}
    if getattr(args, "batch_size", None) is not None:
        body["batch_size"] = int(args.batch_size)
    return client_from_args(args, root).post("/api/import", body), {}


def cmd_book(args, root: Path) -> tuple[Any, dict[str, Any]]:
    return client_from_args(args, root).get(f"/api/book/{quote_seg(args.book_id)}"), {}


def cmd_analyze(args, root: Path) -> tuple[Any, dict[str, Any]]:
    client = client_from_args(args, root)
    return run_smart_analyze(
        client,
        args.book_id,
        mode=getattr(args, "mode", "auto") or "auto",
        genre=getattr(args, "genre", None) or "unknown",
        model_id=getattr(args, "model", None),
        batch_size=getattr(args, "batch_size", None),
        wait=bool(getattr(args, "wait", False)),
        timeout=float(getattr(args, "timeout", 60.0) or 60.0),
        poll_interval=float(getattr(args, "poll_interval", 1.0) or 1.0),
        include_prompt=bool(getattr(args, "include_prompt", False)),
    ), {}


def cmd_takeover(args, root: Path) -> tuple[Any, dict[str, Any]]:
    action = getattr(args, "takeover_action", None)
    if not action:
        raise CommandError(
            "takeover 需要子命令：status / get / submit / finish",
            kind="usage", exit_code=2,
        )
    client = client_from_args(args, root)
    if action == "status":
        return run_takeover_status(client, args.book_id), {}
    if action == "get":
        return run_takeover_get(client, args.book_id, pass_name=getattr(args, "pass_name", None)), {}
    if action == "submit":
        text = load_text_arg(args, required=True)
        return run_takeover_submit(client, args.book_id, args.pass_name, text), {}
    if action == "finish":
        body: dict[str, Any] = {"assemble": True}
        if getattr(args, "genre", None):
            body["genre"] = args.genre
        return client.post(f"/api/book/{quote_seg(args.book_id)}/reports", body), {}
    raise CommandError(f"未知 takeover 子命令：{action}", kind="usage", exit_code=2)


def cmd_results(args, root: Path) -> tuple[Any, dict[str, Any]]:
    return client_from_args(args, root).get(f"/api/book/{quote_seg(args.book_id)}/results"), {}


def cmd_reports(args, root: Path) -> tuple[Any, dict[str, Any]]:
    client = client_from_args(args, root)
    gen_book = getattr(args, "generate", None)
    if gen_book:
        body: dict[str, Any] = {}
        if getattr(args, "genre", None):
            body["genre"] = args.genre
        return client.post(f"/api/book/{quote_seg(gen_book)}/reports", body), {}
    report_id = getattr(args, "report_id", None)
    if report_id:
        return client.get(f"/api/reports/{quote_seg(report_id)}"), {}
    return client.get("/api/reports"), {}


def cmd_asset(args, root: Path) -> tuple[Any, dict[str, Any]]:
    path = f"/api/assets/{quote_seg(args.kind)}/{quote_seg(args.asset_id)}"
    return client_from_args(args, root).get(path), {}


def cmd_check(args, root: Path) -> tuple[Any, dict[str, Any]]:
    client = client_from_args(args, root)
    book_dir = getattr(args, "book_dir", None)
    use_qc = bool(getattr(args, "qc", False))
    text = load_text_arg(args, required=not bool(book_dir))
    if book_dir and text is not None:
        raise CommandError("--book-dir 不能与 --text/--file/--stdin 同时使用", kind="usage", exit_code=2)

    body: dict[str, Any] = {}
    if book_dir:
        body["target"] = str(Path(str(book_dir)).expanduser().resolve())
    else:
        body["text"] = text
    if getattr(args, "voice", None):
        body["voice"] = args.voice
    if getattr(args, "genre_pack", None):
        body["genre_pack"] = args.genre_pack

    if use_qc:
        started = client.post("/api/quality/qc", body)
        if not getattr(args, "wait", False):
            return started, {}
        task_id = str((started or {}).get("task_id") or "")
        if not task_id:
            return started, {}
        timeout = float(getattr(args, "timeout", 60.0) or 60.0)
        poll_interval = float(getattr(args, "poll_interval", 0.5) or 0.5)
        final = _poll_until(
            lambda: client.get(f"/api/quality/tasks/{quote_seg(task_id)}"),
            terminal_statuses=_QC_TERMINAL,
            timeout_sec=timeout,
            poll_interval=poll_interval,
            label="QC 质检",
        )
        if final.get("status") == "error":
            raise CommandError(str(final.get("error") or "QC 质检失败"), kind="runtime", exit_code=1)
        return final, {}

    if book_dir:
        return client.post("/api/quality/book", body), {}
    return client.post("/api/quality/check", body), {}


def cmd_deslop(args, root: Path) -> tuple[Any, dict[str, Any]]:
    text = load_text_arg(args, required=True)
    body = {"text": text, "lang": getattr(args, "lang", "auto") or "auto"}
    return client_from_args(args, root).post("/api/writing/deslop", body), {}


def cmd_poison(args, root: Path) -> tuple[Any, dict[str, Any]]:
    text = load_text_arg(args, required=True)
    return client_from_args(args, root).post("/api/tools/poison-check", {"text": text}), {}


def cmd_constitution(args, root: Path) -> tuple[Any, dict[str, Any]]:
    text = load_text_arg(args, required=True)
    body: dict[str, Any] = {"text": text}
    raw_rules = getattr(args, "rules", None)
    if raw_rules is not None:
        body["rules"] = load_json_value(raw_rules, flag="--rules", expected_types=(list,))
    raw_cf = getattr(args, "characters_forbidden", None)
    if raw_cf is not None:
        body["characters_forbidden"] = load_json_value(
            raw_cf, flag="--characters-forbidden", expected_types=(dict,),
        )
    return client_from_args(args, root).post("/api/essence/constitution/check", body), {}


def cmd_tension(args, root: Path) -> tuple[Any, dict[str, Any]]:
    text = load_text_arg(args, required=True)
    body: dict[str, Any] = {
        "text": text,
        "benchmark": getattr(args, "benchmark", "classic") or "classic",
        "segments_count": int(getattr(args, "segments", 10) or 10),
    }
    return client_from_args(args, root).post("/api/writing/tension-analysis", body), {}


def cmd_words(args, root: Path) -> tuple[Any, dict[str, Any]]:
    text = load_text_arg(args, required=True)
    body = {"text": text, "mode": getattr(args, "mode", "auto") or "auto"}
    return client_from_args(args, root).post("/api/writing/count-words", body), {}


def cmd_platform(args, root: Path) -> tuple[Any, dict[str, Any]]:
    action = getattr(args, "platform_action", None)
    if not action:
        raise CommandError("platform 需要子命令：list / check / diagnose / format",
                           kind="usage", exit_code=2)
    client = client_from_args(args, root)
    if action == "list":
        return client.get("/api/platform/list"), {}

    text = load_text_arg(args, required=True)
    title = getattr(args, "title", "") or ""
    pid = args.platform_id
    if action == "check":
        return client.post("/api/platform/check", {
            "platform_id": pid, "chapter_text": text, "chapter_title": title,
        }), {}
    if action == "diagnose":
        return client.post("/api/platform/diagnose", {
            "platform_id": pid,
            "chapter_text": text,
            "chapter_title": title,
            "chapter_num": int(getattr(args, "chapter_no", 1) or 1),
        }), {}
    if action == "format":
        return client.post("/api/platform/format", {
            "platform_id": pid,
            "chapter_num": int(getattr(args, "chapter_no", 1) or 1),
            "chapter_title": title,
            "chapter_text": text,
        }), {}
    raise CommandError(f"未知 platform 子命令：{action}", kind="usage", exit_code=2)


def cmd_essence(args, root: Path) -> tuple[Any, dict[str, Any]]:
    action = getattr(args, "essence_action", None)
    if not action:
        raise CommandError("essence 需要子命令：stats / books / book / assets / adopt / adopt-book",
                           kind="usage", exit_code=2)
    client = client_from_args(args, root)
    if action == "stats":
        return client.get("/api/essence/stats"), {}
    if action == "books":
        params = {}
        if getattr(args, "genre", None):
            params["genre"] = args.genre
        if getattr(args, "platform", None):
            params["platform"] = args.platform
        return client.get("/api/essence/books", params=params), {}
    if action == "book":
        return client.get(f"/api/essence/books/{quote_seg(args.book_id)}"), {}
    if action == "assets":
        params = {
            k: getattr(args, k, None)
            for k in ("book_id", "category", "genre", "platform", "query")
            if getattr(args, k, None)
        }
        return client.get("/api/essence/assets", params=params), {}
    if action == "adopt":
        return client.post("/api/essence/adopt", {
            "asset_id": int(args.asset_id),
            "project": args.project,
            "target_kind": getattr(args, "target_kind", "outline") or "outline",
        }), {}
    if action == "adopt-book":
        return client.post(
            f"/api/essence/books/{quote_seg(args.book_id)}/adopt-all",
            {"project": args.project},
        ), {}
    raise CommandError(f"未知 essence 子命令：{action}", kind="usage", exit_code=2)


def cmd_project(args, root: Path) -> tuple[Any, dict[str, Any]]:
    action = getattr(args, "project_action", None)
    if not action:
        raise CommandError(
            "project 需要子命令：list / create / rename / delete / chapters / read / write / delete-chapter / inject / generate / export",
            kind="usage", exit_code=2,
        )
    client = client_from_args(args, root)
    if action == "list":
        return client.get("/api/writing/projects"), {}
    if action == "create":
        return client.post("/api/writing/projects", {"name": args.name}), {}
    if action == "rename":
        return client.post(
            f"/api/writing/projects/{quote_seg(args.project)}/rename",
            {"name": args.new_name},
        ), {}
    if action == "delete":
        return client.request("DELETE", f"/api/writing/projects/{quote_seg(args.project)}"), {}
    if action == "chapters":
        return client.get(f"/api/writing/projects/{quote_seg(args.project)}/chapters"), {}
    if action == "read":
        return client.get(
            f"/api/writing/projects/{quote_seg(args.project)}/chapters/{int(args.chapter_no)}",
        ), {}
    if action == "write":
        text = load_text_arg(args, required=True)
        body: dict[str, Any] = {
            "project": args.project,
            "chapter_no": int(args.chapter_no),
            "content": text,
        }
        if getattr(args, "title", None) is not None:
            body["title"] = args.title
        return client.post("/api/writing/chapters", body), {}
    if action == "delete-chapter":
        return client.request(
            "DELETE",
            f"/api/writing/projects/{quote_seg(args.project)}/chapters/{int(args.chapter_no)}",
        ), {}
    if action == "inject":
        inj_body: dict[str, Any] = {}
        for key in (
            "voice", "structure", "commercial", "genre_pack",
            "craft", "distilled", "prose_card", "project", "task_outline",
        ):
            val = getattr(args, key, None)
            if val is not None:
                inj_body[key] = val
        if getattr(args, "chapter_no", None) is not None:
            inj_body["chapter_no"] = int(args.chapter_no)
        if getattr(args, "save", False):
            inj_body["save"] = True
        return client.post("/api/writing/inject", inj_body), {}
    if action == "generate":
        return run_smart_generate(
            client,
            project=args.project,
            chapter_no=int(args.chapter_no),
            voice=args.voice,
            task=args.task,
            mode=getattr(args, "mode", "auto") or "auto",
            genre_pack=getattr(args, "genre_pack", None),
            novel_name=getattr(args, "novel_name", None),
            prompt=getattr(args, "prompt", None),
            words=getattr(args, "words", None),
            target_score=getattr(args, "target_score", None),
            quality_target=getattr(args, "quality_target", None),
            wait=bool(getattr(args, "wait", False)),
            timeout=float(getattr(args, "timeout", 180.0) or 180.0),
            poll_interval=float(getattr(args, "poll_interval", 1.0) or 1.0),
        ), {}
    if action == "export":
        fmt = getattr(args, "format", "txt") or "txt"
        data = client.get(
            "/api/writing/export",
            params={"project": args.project, "format": fmt},
        )
        out_raw = getattr(args, "out", None)
        if out_raw and isinstance(data, dict):
            out_path = Path(str(out_raw)).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if "content_base64" in data:
                raw_bytes = base64.b64decode(data["content_base64"])
                out_path.write_bytes(raw_bytes)
                written = len(raw_bytes)
            elif "content" in data:
                raw_bytes = str(data["content"]).encode("utf-8")
                out_path.write_bytes(raw_bytes)
                written = len(raw_bytes)
            else:
                raise CommandError("导出响应缺少 content 或 content_base64 字段",
                                   kind="runtime", exit_code=1)
            result = dict(data)
            result["saved_to"] = str(out_path)
            result["bytes_written"] = written
            return result, {}
        return data, {}
    raise CommandError(f"未知 project 子命令：{action}", kind="usage", exit_code=2)


DOMAIN_COMMANDS = {
    "capabilities": cmd_capabilities,
    "models": cmd_models,
    "mcp-config": cmd_mcp_config,
    "import": cmd_import,
    "book": cmd_book,
    "analyze": cmd_analyze,
    "takeover": cmd_takeover,
    "results": cmd_results,
    "reports": cmd_reports,
    "asset": cmd_asset,
    "check": cmd_check,
    "deslop": cmd_deslop,
    "poison": cmd_poison,
    "constitution": cmd_constitution,
    "tension": cmd_tension,
    "words": cmd_words,
    "platform": cmd_platform,
    "essence": cmd_essence,
    "project": cmd_project,
}
