"""novel-cli 业务命令：覆盖拆书、质检、去 AI 味、精华库、多平台、写作项目与自发现。"""
from __future__ import annotations

import base64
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

# 终态集合（与 services.py / quality_service.py 一致）
_ANALYSIS_TERMINAL = frozenset({"done", "partial", "failed", "error", "paused", "idle"})
_QC_TERMINAL = frozenset({"done", "error"})

CLI_COMMAND_CATALOG: list[dict[str, str]] = [
    {"name": "health", "summary": "探活：服务是否可达"},
    {"name": "status", "summary": "系统状态（磁盘/数据库/模型）"},
    {"name": "overview", "summary": "首页总览数据"},
    {"name": "books", "summary": "已导入书籍列表"},
    {"name": "assets", "summary": "资产卡列表"},
    {"name": "doctor", "summary": "环境与服务自检"},
    {"name": "serve", "summary": "启动常驻 HTTP 服务"},
    {"name": "stop", "summary": "停止由 CLI 启动的服务（--force 可停桌面版）"},
    {"name": "api", "summary": "通用 HTTP 逃生口（支持 --body @file / -）"},
    {"name": "capabilities", "summary": "返回机器可读 CLI 与 MCP 能力清单"},
    {"name": "import", "summary": "导入小说文本进入拆书流水线"},
    {"name": "book", "summary": "查询已导入书籍元信息与章节索引"},
    {"name": "analyze", "summary": "发起离线量化拆解或 LLM 五遍拆书（支持 --wait）"},
    {"name": "results", "summary": "读取书籍拆书组装资产与评分结果"},
    {"name": "reports", "summary": "列出/读取/生成万字拆书与笔法报告"},
    {"name": "asset", "summary": "读取单张资产卡详情"},
    {"name": "check", "summary": "单章/全书/QC 四层十二维质检（支持 --wait）"},
    {"name": "deslop", "summary": "中英双语去 AI 味诊断"},
    {"name": "poison", "summary": "十大核心毒点避雷扫描"},
    {"name": "constitution", "summary": "小说宪法与角色声线禁语审查"},
    {"name": "tension", "summary": "章节情绪张力波形分析与标杆对比"},
    {"name": "words", "summary": "中英双语精确字词统计"},
    {"name": "platform", "summary": "多平台（起点/番茄/晋江/RoyalRoad/KDP/Webnovel）合规与排版"},
    {"name": "essence", "summary": "20 部传世神作精华库检索与一键反哺"},
    {"name": "project", "summary": "写作项目/章节增删改查与多格式导出（txt/md/docx/epub/shunn）"},
    {"name": "mcp", "summary": "启动纯标准库 MCP stdio 服务器供外部 Agent 原生接入"},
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
]


def cmd_capabilities(args, root: Path) -> tuple[Any, dict[str, Any]]:
    server_reachable = False
    agent_info: dict[str, Any] | None = None
    try:
        client = client_from_args(args, root)
        client.health(timeout=2.0)
        server_reachable = True
        try:
            info = client.get("/api/system/agent-info", timeout=2.0)
            if isinstance(info, dict):
                agent_info = {
                    "base_url": info.get("base_url"),
                    "auth_mode": info.get("auth_mode"),
                    "agent_version": info.get("agent_version"),
                    "service_written": info.get("service_written"),
                }
        except (ServiceError, ServiceUnavailable):
            pass
    except (CommandError, ServiceError, ServiceUnavailable):
        pass

    return {
        "cli_version": __version__,
        "data_dir": str(root),
        "server_reachable": server_reachable,
        "agent_info": agent_info,
        "exit_codes": {
            "0": "ok",
            "1": "runtime_error",
            "2": "usage_error",
            "3": "service_unavailable",
        },
        "commands": CLI_COMMAND_CATALOG,
        "mcp_tools": MCP_TOOL_NAMES,
    }, {}


def cmd_import(args, root: Path) -> tuple[Any, dict[str, Any]]:
    resolved = Path(str(args.path)).expanduser().resolve()
    body: dict[str, Any] = {"path": str(resolved)}
    if getattr(args, "batch_size", None) is not None:
        body["batch_size"] = int(args.batch_size)
    return client_from_args(args, root).post("/api/import", body), {}


def cmd_book(args, root: Path) -> tuple[Any, dict[str, Any]]:
    return client_from_args(args, root).get(f"/api/book/{quote_seg(args.book_id)}"), {}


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


def cmd_analyze(args, root: Path) -> tuple[Any, dict[str, Any]]:
    client = client_from_args(args, root)
    mode = getattr(args, "mode", "offline") or "offline"
    genre = getattr(args, "genre", None) or "unknown"
    body: dict[str, Any] = {"book_id": args.book_id, "genre": genre}
    if mode == "offline":
        return client.post("/api/analyze/offline", body), {}

    if getattr(args, "model", None):
        body["model_id"] = args.model
    if getattr(args, "batch_size", None) is not None and mode == "start":
        body["batch_size"] = int(args.batch_size)
    endpoint = "/api/analyze/full" if mode == "full" else "/api/analyze/start"
    started = client.post(endpoint, body)
    if not getattr(args, "wait", False):
        return started, {}

    timeout = float(getattr(args, "timeout", 60.0) or 60.0)
    poll_interval = float(getattr(args, "poll_interval", 1.0) or 1.0)
    final_state = _poll_until(
        lambda: client.get("/api/status", params={"book_id": args.book_id}),
        terminal_statuses=_ANALYSIS_TERMINAL,
        timeout_sec=timeout,
        poll_interval=poll_interval,
        label="拆书分析",
    )
    if final_state.get("status") in ("failed", "error"):
        raise CommandError(
            str(final_state.get("last_error") or "拆书分析失败"),
            kind="runtime", exit_code=1,
        )
    return final_state, {}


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
            "project 需要子命令：list / create / rename / delete / chapters / read / write / delete-chapter / export",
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
    "import": cmd_import,
    "book": cmd_book,
    "analyze": cmd_analyze,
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
