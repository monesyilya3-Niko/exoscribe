"""零依赖 MCP stdio 服务器（JSON-RPC 2.0，纯标准库）。

同时兼容现代 MCP 的换行分隔 JSON（JSONL）与 LSP 风格 ``Content-Length`` 帧，
按客户端来帧的相同格式回写，所有诊断日志只写 stderr，绝不污染 stdout 协议流。
"""
from __future__ import annotations

import base64
import json
import math
import os
import sys
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .client import Client, ServiceError, ServiceUnavailable
from .domain_commands import (
    check_llm_availability,
    cmd_capabilities,
    run_smart_analyze,
    run_smart_generate,
    run_takeover_get,
    run_takeover_status,
    run_takeover_submit,
)
from .io_utils import CommandError, quote_seg, resolve_service_info
from .service_ctl import ensure_service_running, stop_service_by_root

PROTOCOL_VERSION = "2024-11-05"
_MAX_MCP_MESSAGE_BYTES = 16 * 1024 * 1024
_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE"})
_VALID_LOG_LEVELS = frozenset({
    "debug", "info", "notice", "warning", "error", "critical", "alert", "emergency",
})


@dataclass
class McpSession:
    auto_serve: bool = True
    keep_alive: bool = False
    started_by_us: bool = False
    started_pid: int | None = None
    log_level: str = "info"


def _req_nonempty(a: dict[str, Any], key: str, *, strip: bool = True) -> str:
    val = a.get(key)
    if not isinstance(val, str) or not val.strip():
        raise CommandError(f"缺少必填参数 {key}", kind="usage", exit_code=2)
    return val.strip() if strip else val


def _req_pos_int(a: dict[str, Any], key: str) -> int:
    val = a.get(key)
    if val is None or isinstance(val, (bool, float)):
        raise CommandError(f"参数 {key} 必须为正整数", kind="usage", exit_code=2)
    try:
        parsed = int(val)
    except (TypeError, ValueError) as exc:
        raise CommandError(f"参数 {key} 必须为正整数", kind="usage", exit_code=2) from exc
    if parsed <= 0:
        raise CommandError(f"参数 {key} 必须为正整数", kind="usage", exit_code=2)
    return parsed


def _opt_pos_int(
    a: dict[str, Any],
    key: str,
    *,
    default: int | None = None,
) -> int | None:
    if a.get(key) is None:
        return default
    return _req_pos_int(a, key)


def _opt_pos_float(a: dict[str, Any], key: str, *, default: float) -> float:
    val = a.get(key)
    if val is None:
        return default
    if isinstance(val, bool):
        raise CommandError(f"参数 {key} 必须为正数", kind="usage", exit_code=2)
    try:
        parsed = float(val)
    except (TypeError, ValueError) as exc:
        raise CommandError(f"参数 {key} 必须为正数", kind="usage", exit_code=2) from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise CommandError(f"参数 {key} 必须为有限正数", kind="usage", exit_code=2)
    return parsed


def _get_client(args: Any, root: Path, session: McpSession | None = None) -> Client:
    auto_serve = session.auto_serve if session is not None else not bool(
        getattr(args, "no_auto_serve", False)
    )
    if getattr(args, "base_url", None) or not auto_serve:
        info = resolve_service_info(args, root)
    else:
        info, started = ensure_service_running(args, root, managed_by="novel-mcp")
        if started and session is not None:
            session.started_by_us = True
            session.started_pid = info.pid or None
    raw_timeout = getattr(args, "timeout", 60.0)
    timeout_val = float(raw_timeout) if raw_timeout is not None else 60.0
    if not math.isfinite(timeout_val) or timeout_val <= 0:
        timeout_val = 60.0
    return Client(
        info,
        token=getattr(args, "token", None),
        timeout=timeout_val,
    )


def _tool_def(name: str, description: str, properties: dict[str, Any],
              required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
    }


TOOLS: list[dict[str, Any]] = [
    _tool_def("novel_health", "检查 novel-lab 本地常驻服务健康状态与数据库连接。", {}),
    _tool_def("novel_books_list", "列出已导入书库的所有书籍。", {}),
    _tool_def(
        "novel_import_book",
        "导入本地小说 TXT/MD 文件进入拆书分析流水线。",
        {
            "path": {"type": "string", "description": "书籍文件绝对路径"},
            "batch_size": {"type": "integer", "description": "可选批次字符上限"},
        },
        ["path"],
    ),
    _tool_def(
        "novel_analyze_offline",
        "对已导入书籍运行纯离线量化拆解与接管任务包生成（不消耗外部 LLM token）。",
        {
            "book_id": {"type": "string", "description": "书籍 ID"},
            "genre": {"type": "string", "description": "题材 slug，默认 unknown"},
        },
        ["book_id"],
    ),
    _tool_def(
        "novel_book_results",
        "获取书籍拆书结果、结构化资产卡与评分。",
        {"book_id": {"type": "string", "description": "书籍 ID"}},
        ["book_id"],
    ),
    _tool_def(
        "novel_assets_list",
        "检索拆书沉淀的资产卡列表（voice/structure/commercial/craft 等）。",
        {
            "kind": {"type": "string", "description": "资产类型过滤"},
            "limit": {"type": "integer", "description": "返回条数上限"},
        },
    ),
    _tool_def(
        "novel_essence_search",
        "检索 20 部传世神作精华库资产（大纲/钩子/人设/桥段/文风）。",
        {
            "query": {"type": "string", "description": "关键字检索"},
            "category": {"type": "string", "description": "资产分类"},
            "genre": {"type": "string", "description": "题材过滤"},
            "platform": {"type": "string", "description": "平台过滤"},
            "book_id": {"type": "string", "description": "神作书目 ID"},
        },
    ),
    _tool_def(
        "novel_quality_check",
        "对单章正文执行质量与文风一致性检查。",
        {
            "text": {"type": "string", "description": "章节正文"},
            "voice": {"type": "string", "description": "可选 voice 资产引用"},
            "genre_pack": {"type": "string", "description": "可选题材包引用"},
        },
        ["text"],
    ),
    _tool_def(
        "novel_deslop",
        "执行中英双语去 AI 味诊断（空泛修辞、直陈情绪、副词堆砌等）。",
        {
            "text": {"type": "string", "description": "待检测正文"},
            "lang": {"type": "string", "description": "auto / zh / en"},
        },
        ["text"],
    ),
    _tool_def(
        "novel_poison_check",
        "扫描小说正文十大核心毒点避雷。",
        {"text": {"type": "string", "description": "待检测正文"}},
        ["text"],
    ),
    _tool_def(
        "novel_constitution_check",
        "执行小说设定宪法与角色声线禁语审查。",
        {
            "text": {"type": "string", "description": "待检测正文"},
            "rules": {"type": "array", "description": "可选规则数组"},
            "characters_forbidden": {
                "type": "object",
                "description": "可选角色禁语映射 {角色名: [禁语, ...]}",
            },
        },
        ["text"],
    ),
    _tool_def(
        "novel_platform_diagnose",
        "按起点/番茄/晋江/RoyalRoad/KDP/Webnovel 标准做签约过稿诊断。",
        {
            "platform_id": {"type": "string", "description": "平台 ID"},
            "chapter_text": {"type": "string", "description": "章节正文"},
            "chapter_title": {"type": "string", "description": "章节标题"},
            "chapter_num": {"type": "integer", "description": "章节序号"},
        },
        ["platform_id", "chapter_text"],
    ),
    _tool_def(
        "novel_tension_analysis",
        "分析章节情绪张力起伏波形并与标杆曲线对比。",
        {
            "text": {"type": "string", "description": "章节正文"},
            "benchmark": {"type": "string", "description": "标杆曲线类型"},
            "segments_count": {"type": "integer", "description": "分段数"},
        },
        ["text"],
    ),
    _tool_def(
        "novel_writing_projects",
        "列出所有写作项目（与桌面端实时共享同一数据库）。",
        {},
    ),
    _tool_def(
        "novel_writing_save_chapter",
        "保存章节正文到写作项目（原子落盘、幂等字数记账、自动质检打分）。",
        {
            "project": {"type": "string", "description": "项目名"},
            "chapter_no": {"type": "integer", "description": "章节序号"},
            "content": {"type": "string", "description": "章节正文"},
            "title": {"type": "string", "description": "可选章节标题"},
        },
        ["project", "chapter_no", "content"],
    ),
    _tool_def(
        "novel_api_request",
        "通用 HTTP 逃生口：直接调用 novel-lab 任意 REST API 端点。",
        {
            "method": {"type": "string", "description": "GET / POST / PUT / DELETE"},
            "path": {"type": "string", "description": "以 /api/ 开头的路径"},
            "body": {"type": "object", "description": "可选 JSON 请求体"},
            "params": {"type": "object", "description": "可选查询参数"},
        },
        ["method", "path"],
    ),
    _tool_def(
        "novel_models_status",
        "查询外部 LLM 与 API Key 就绪状态，并返回执行模式建议（api_key 或 agent_direct）。",
        {"model_id": {"type": "string", "description": "可选指定检查的模型 ID"}},
    ),
    _tool_def(
        "novel_analyze",
        "双模式智能拆书：mode=auto（默认）时自动路由；mode=agent 强制纯 Agent 端接管（不调外部模型，使用 Agent 自身模型）。",
        {
            "book_id": {"type": "string", "description": "书籍 ID"},
            "mode": {"type": "string", "description": "auto（默认）/ agent / offline / start / full"},
            "genre": {"type": "string", "description": "题材 slug，默认 unknown"},
            "model_id": {"type": "string", "description": "可选外部模型 ID"},
            "batch_size": {"type": "integer", "description": "可选批次字符上限"},
            "wait": {"type": "boolean", "description": "走外部模型时是否等待任务结束（支持 401/402/403 自动降级接管）"},
            "include_first_prompt": {"type": "boolean", "description": "切换 Agent 直接接管时是否一并附带首个待处理 Pass Prompt 包"},
        },
        ["book_id"],
    ),
    _tool_def(
        "novel_takeover_get",
        "无 API Key 时获取指定 Pass（或自动定位下一个未完成 Pass）的完整分析 Prompt 包。",
        {
            "book_id": {"type": "string", "description": "书籍 ID"},
            "pass_name": {"type": "string", "description": "可选 pass1_structure..pass5_craft；省略时自动取下一待处理 Pass"},
        },
        ["book_id"],
    ),
    _tool_def(
        "novel_takeover_submit",
        "提交 Agent 直接推理产出的单 Pass JSON 结果并获取剩余 Pass 进度。",
        {
            "book_id": {"type": "string", "description": "书籍 ID"},
            "pass_name": {"type": "string", "description": "pass1_structure..pass5_craft"},
            "content": {"description": "Agent 产出的 JSON 字符串（可带 ```json 代码块）或 JSON 对象"},
        },
        ["book_id", "pass_name", "content"],
    ),
    _tool_def(
        "novel_reports_generate",
        "基于已提交的拆书 Pass/资产卡，纯离线组装整书资产卡并生成万字拆书/笔法双报告。",
        {
            "book_id": {"type": "string", "description": "书籍 ID"},
            "genre": {"type": "string", "description": "可选题材 slug"},
            "assemble": {"type": "boolean", "description": "是否先组装整书资产卡（默认 true）"},
        },
        ["book_id"],
    ),
    _tool_def(
        "novel_writing_inject",
        "基于资产卡（声线/结构/商业/笔法/题材包/蒸馏/文风卡）与项目上下文组装完整写作 System Prompt。",
        {
            "voice": {"type": "string", "description": "声线卡引用（如 voice:书名）"},
            "genre_pack": {"type": "string", "description": "可选题材包引用"},
            "structure": {"type": "string", "description": "可选结构卡引用"},
            "commercial": {"type": "string", "description": "可选商业卡引用"},
            "craft": {"type": "string", "description": "可选笔法卡引用"},
            "distilled": {"type": "string", "description": "可选蒸馏卡引用"},
            "prose_card": {"type": "string", "description": "可选文风卡引用"},
            "project": {"type": "string", "description": "可选关联写作项目名"},
            "chapter_no": {"type": "integer", "description": "可选章节号"},
            "task_outline": {"type": "string", "description": "可选本章写作细纲"},
            "save": {"type": "boolean", "description": "是否将 Prompt 落盘至 prompts/"},
        },
    ),
    _tool_def(
        "novel_writing_generate",
        "双模式智能写章：有 API Key 用外部模型自动改写循环，无 Key 或鉴权/欠费熔断时返回组装上下文交由 Agent 直接撰写。",
        {
            "project": {"type": "string", "description": "项目名"},
            "chapter_no": {"type": "integer", "description": "章节序号"},
            "voice": {"type": "string", "description": "声线卡引用"},
            "task": {"type": "string", "description": "本章剧情任务说明"},
            "mode": {"type": "string", "description": "auto（默认）/ api / agent"},
            "genre_pack": {"type": "string", "description": "可选题材包引用"},
            "novel_name": {"type": "string", "description": "可选小说展示名"},
            "words": {"type": "integer", "description": "可选目标字数"},
            "target_score": {"type": "integer", "description": "可选目标一致性分"},
            "wait": {"type": "boolean", "description": "走外部模型时是否等待写章任务完成"},
        },
        ["project", "chapter_no", "voice", "task"],
    ),
    _tool_def(
        "novel_takeover_status",
        "查询书籍 Agent 直接接管拆书 5 遍扫描的完成进度（已提交/待处理 Pass）。",
        {"book_id": {"type": "string", "description": "书籍 ID"}},
        ["book_id"],
    ),
    _tool_def(
        "novel_writing_chapters",
        "列出共享写作项目的所有章节元信息与字数。",
        {"project": {"type": "string", "description": "项目名"}},
        ["project"],
    ),
    _tool_def(
        "novel_writing_read_chapter",
        "读取共享写作项目指定章节的正文与元信息。",
        {
            "project": {"type": "string", "description": "项目名"},
            "chapter_no": {"type": "integer", "description": "章节序号（正整数）"},
        },
        ["project", "chapter_no"],
    ),
    _tool_def(
        "novel_writing_export",
        "将写作项目导出为 TXT / Markdown / Word (.docx) / EPUB / Shunn 格式，可选直接写入本地磁盘文件。",
        {
            "project": {"type": "string", "description": "项目名"},
            "format": {"type": "string", "description": "txt（默认）/ md / docx / epub / shunn"},
            "out_path": {"type": "string", "description": "可选导出落盘路径"},
        },
        ["project"],
    ),
    _tool_def(
        "novel_words_count",
        "按中英双语规则精确统计文本字数、词数与段落指标。",
        {
            "text": {"type": "string", "description": "待统计文本"},
            "mode": {"type": "string", "description": "auto（默认）/ zh / en"},
        },
        ["text"],
    ),
    _tool_def(
        "novel_book_info",
        "查询单本已导入书籍的元信息、分章索引与状态进度。",
        {"book_id": {"type": "string", "description": "书籍 ID"}},
        ["book_id"],
    ),
    _tool_def(
        "novel_asset_get",
        "读取单张结构化原语资产卡的完整 JSON 详情。",
        {
            "kind": {"type": "string", "description": "资产类别（voice / structure / commercial / craft 等）"},
            "asset_id": {"type": "string", "description": "资产 ID"},
        },
        ["kind", "asset_id"],
    ),
    _tool_def(
        "novel_writing_create_project",
        "在共享数据库中创建新的写作项目。",
        {"name": {"type": "string", "description": "新项目名称"}},
        ["name"],
    ),
]


RESOURCES: list[dict[str, str]] = [
    {
        "uri": "novel://status",
        "name": "Exoscribe 系统与引擎状态",
        "description": "当前工作空间磁盘占用、书库/资产统计、模型就绪度与路径配置。",
        "mimeType": "application/json",
    },
    {
        "uri": "novel://models",
        "name": "模型与执行模式状态",
        "description": "外部 LLM API Key 就绪清单与当前建议执行模式（api_key / agent_direct）。",
        "mimeType": "application/json",
    },
    {
        "uri": "novel://books",
        "name": "已导入书库列表",
        "description": "当前书库中的所有已导入/已拆解书籍索引。",
        "mimeType": "application/json",
    },
    {
        "uri": "novel://projects",
        "name": "共享写作项目列表",
        "description": "与桌面工作台实时共享的全部写作项目元数据。",
        "mimeType": "application/json",
    },
    {
        "uri": "novel://capabilities",
        "name": "Exoscribe 全量能力清单",
        "description": "四大板块 CLI 命令、MCP 工具/资源/提示词与退出码契约（支持离线读取）。",
        "mimeType": "application/json",
    },
]

RESOURCE_TEMPLATES: list[dict[str, str]] = [
    {
        "uriTemplate": "novel://book/{book_id}",
        "name": "单书元信息与章节索引",
        "description": "按 book_id 读取已导入书籍元数据与章节目录。",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "novel://project/{project}/chapters",
        "name": "写作项目章节列表",
        "description": "按项目名列出共享写作项目的全部章节。",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "novel://asset/{kind}/{asset_id}",
        "name": "单张原语资产详情",
        "description": "按资产类型与 ID 读取完整结构化资产卡 JSON。",
        "mimeType": "application/json",
    },
]

PROMPTS: list[dict[str, Any]] = [
    {
        "name": "dissect_book",
        "description": "按五遍分层解构规范对指定书籍执行双模式拆书、接管或产出万字报告。",
        "arguments": [
            {"name": "book_id", "description": "目标书籍 ID", "required": True},
            {"name": "genre", "description": "题材 slug（如 campus-redemption）", "required": False},
        ],
    },
    {
        "name": "write_chapter",
        "description": "注入叙事原语与项目上下文，按声线约束与双模式工作流撰写/改写章节。",
        "arguments": [
            {"name": "project", "description": "写作项目名", "required": True},
            {"name": "chapter_no", "description": "目标章节序号", "required": True},
            {"name": "voice", "description": "声线卡引用（如 voice:书名）", "required": False},
            {"name": "task", "description": "本章剧情与细纲任务", "required": False},
        ],
    },
    {
        "name": "polish_chapter",
        "description": "组合去 AI 味诊断、毒点扫描、情绪张力曲线与平台过稿审计润色章节。",
        "arguments": [
            {"name": "text", "description": "待润色章节正文", "required": True},
            {"name": "platform_id", "description": "目标平台 ID（qidian/fanqie/jjwxc/royalroad/amazon_kdp/webnovel）", "required": False},
        ],
    },
]
_PROMPTS_BY_NAME = {p["name"]: p for p in PROMPTS}


def _parse_resource_template(uri: str) -> tuple[str, tuple[str, ...]] | None:
    if not uri.startswith("novel://"):
        return None
    rest = uri[len("novel://"):]
    if rest.startswith("book/"):
        tail = rest[len("book/"):]
        if "/" in tail or not tail:
            return None
        book_id = urllib.parse.unquote(tail).strip()
        return ("book", (book_id,)) if book_id and "/" not in book_id else None
    if rest.startswith("project/") and rest.endswith("/chapters"):
        mid = rest[len("project/"):-len("/chapters")]
        if "/" in mid or not mid:
            return None
        project = urllib.parse.unquote(mid).strip()
        return ("project_chapters", (project,)) if project and "/" not in project else None
    if rest.startswith("asset/"):
        tail = rest[len("asset/"):]
        if tail.count("/") != 1:
            return None
        k_raw, a_raw = tail.split("/", 1)
        kind = urllib.parse.unquote(k_raw).strip()
        asset_id = urllib.parse.unquote(a_raw).strip()
        if not kind or not asset_id or "/" in kind or "/" in asset_id:
            return None
        return ("asset", (kind, asset_id))
    return None


def read_resource(uri: str, args: Any, root: Path, session: McpSession | None = None) -> Any:
    """读取单个 MCP Resource 或参数化 Resource Template 数据。"""
    if uri == "novel://capabilities":
        data, _ = cmd_capabilities(args, root)
        return data
    static_match = uri in {"novel://status", "novel://models", "novel://books", "novel://projects"}
    tmpl_match = None if static_match else _parse_resource_template(uri)
    if not static_match and tmpl_match is None:
        raise CommandError(f"未知资源 URI：{uri}", kind="usage", exit_code=2)

    client = _get_client(args, root, session)
    if uri == "novel://status":
        return client.get("/api/system/status")
    if uri == "novel://models":
        return check_llm_availability(client)
    if uri == "novel://books":
        return client.get("/api/books")
    if uri == "novel://projects":
        return client.get("/api/writing/projects")
    assert tmpl_match is not None
    kind, segs = tmpl_match
    if kind == "book":
        return client.get(f"/api/book/{quote_seg(segs[0])}")
    if kind == "project_chapters":
        return client.get(f"/api/writing/projects/{quote_seg(segs[0])}/chapters")
    if kind == "asset":
        return client.get(f"/api/assets/{quote_seg(segs[0])}/{quote_seg(segs[1])}")
    raise CommandError(f"未知资源 URI：{uri}", kind="usage", exit_code=2)


def get_prompt(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """构建单个 MCP Prompt 消息载荷。"""
    pdef = _PROMPTS_BY_NAME.get(name)
    if pdef is None:
        raise CommandError(f"未知 Prompt：{name}", kind="usage", exit_code=2)
    a = arguments if isinstance(arguments, dict) else {}

    if name == "dissect_book":
        book_id = str(a.get("book_id") or "").strip()
        if not book_id:
            raise CommandError("Prompt dissect_book 缺少必填参数 book_id", kind="usage", exit_code=2)
        genre = str(a.get("genre") or "unknown").strip() or "unknown"
        text = (
            f"请使用 Exoscribe 对书籍 `{book_id}`（题材 `{genre}`）执行分层叙事解构：\n"
            "1. 先调用 `novel_models_status` 确认当前模式（`api_key` 或 `agent_direct`）；\n"
            "2. 调用 `novel_analyze`（mode=`auto`，genre=`" + genre + "`，include_first_prompt=true）；\n"
            "3. 若处于 `agent_direct` 模式，依次调用 `novel_takeover_get` 与 `novel_takeover_submit` 完成 5 个 Pass；\n"
            "4. 全部 Pass 提交后调用 `novel_reports_generate` 纯离线组装整书资产卡与万字双报告，并通过 `novel_book_results` 校验四条铁律。"
        )
    elif name == "write_chapter":
        project = str(a.get("project") or "").strip()
        chapter_raw = a.get("chapter_no")
        if not project or chapter_raw in (None, ""):
            raise CommandError("Prompt write_chapter 缺少必填参数 project 或 chapter_no",
                               kind="usage", exit_code=2)
        voice = str(a.get("voice") or "").strip() or "（请先通过 novel_assets_list 选择 voice 资产）"
        task = str(a.get("task") or "").strip() or "（请结合前文伏笔推进主线冲突）"
        text = (
            f"请为共享写作项目 `{project}` 撰写第 `{chapter_raw}` 章：\n"
            f"- 声线锚点：{voice}\n"
            f"- 本章任务：{task}\n"
            "执行步骤：\n"
            "1. 调用 `novel_writing_inject` 组装含原语资产与前文上下文的完整 System Prompt；\n"
            "2. 调用 `novel_writing_generate`（mode=`auto`）：若返回 `agent_direct` 与上下文 Prompt，由你直接高质量成稿并调用 `novel_writing_save_chapter` 落盘；\n"
            "3. 成稿后依次执行 `novel_quality_check`、`novel_deslop`、`novel_poison_check` 与 `novel_tension_analysis` 确定性审计。"
        )
    elif name == "polish_chapter":
        chapter_text = str(a.get("text") or "")
        if not chapter_text.strip():
            raise CommandError("Prompt polish_chapter 缺少必填参数 text", kind="usage", exit_code=2)
        platform_id = str(a.get("platform_id") or "").strip()
        plat_step = (
            f"4. 调用 `novel_platform_diagnose`（platform_id=`{platform_id}`）做平台签约过稿诊断。\n"
            if platform_id
            else ""
        )
        text = (
            "请对以下章节正文执行确定性文体学审计并给出最小破坏性的重写建议：\n"
            "1. 调用 `novel_deslop` 检查空泛修辞与 AI 腔；\n"
            "2. 调用 `novel_poison_check` 与 `novel_constitution_check` 排查毒点与设定矛盾；\n"
            "3. 调用 `novel_tension_analysis` 检查章节情绪张力波形；\n"
            f"{plat_step}\n待审正文：\n{chapter_text}"
        )
    else:  # pragma: no cover
        raise CommandError(f"未知 Prompt：{name}", kind="usage", exit_code=2)

    return {
        "description": pdef["description"],
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }


def call_tool(
    name: str,
    arguments: dict[str, Any],
    args: Any,
    root: Path,
    session: McpSession | None = None,
) -> Any:
    """分发单个 MCP 工具调用并返回结果数据；参数/服务异常向上抛出供外层打包。"""
    client = _get_client(args, root, session)
    a = arguments if isinstance(arguments, dict) else {}

    if name == "novel_health":
        return client.health(timeout=8.0)
    if name == "novel_books_list":
        return client.get("/api/books")
    if name == "novel_import_book":
        raw_path = _req_nonempty(a, "path")
        body: dict[str, Any] = {"path": str(Path(raw_path).expanduser().resolve())}
        batch_size = _opt_pos_int(a, "batch_size")
        if batch_size is not None:
            body["batch_size"] = batch_size
        return client.post("/api/import", body)
    if name == "novel_analyze_offline":
        return client.post("/api/analyze/offline", {
            "book_id": _req_nonempty(a, "book_id"),
            "genre": str(a.get("genre") or "unknown"),
        })
    if name == "novel_book_results":
        return client.get(f"/api/book/{quote_seg(_req_nonempty(a, 'book_id'))}/results")
    if name == "novel_assets_list":
        params = {}
        if a.get("kind"):
            params["kind"] = str(a["kind"])
        limit = _opt_pos_int(a, "limit")
        if limit is not None:
            params["limit"] = limit
        return client.get("/api/assets", params=params)
    if name == "novel_essence_search":
        params = {k: str(a[k]) for k in ("query", "category", "genre", "platform", "book_id") if a.get(k)}
        return client.get("/api/essence/assets", params=params)
    if name == "novel_quality_check":
        body = {"text": _req_nonempty(a, "text", strip=False)}
        if a.get("voice"):
            body["voice"] = str(a["voice"])
        if a.get("genre_pack"):
            body["genre_pack"] = str(a["genre_pack"])
        return client.post("/api/quality/check", body)
    if name == "novel_deslop":
        return client.post("/api/writing/deslop", {
            "text": _req_nonempty(a, "text", strip=False),
            "lang": str(a.get("lang") or "auto"),
        })
    if name == "novel_poison_check":
        return client.post("/api/tools/poison-check", {"text": _req_nonempty(a, "text", strip=False)})
    if name == "novel_constitution_check":
        body = {"text": _req_nonempty(a, "text", strip=False)}
        if "rules" in a and a["rules"] is not None:
            body["rules"] = a["rules"]
        if "characters_forbidden" in a and a["characters_forbidden"] is not None:
            body["characters_forbidden"] = a["characters_forbidden"]
        return client.post("/api/essence/constitution/check", body)
    if name == "novel_platform_diagnose":
        return client.post("/api/platform/diagnose", {
            "platform_id": _req_nonempty(a, "platform_id"),
            "chapter_text": _req_nonempty(a, "chapter_text", strip=False),
            "chapter_title": str(a.get("chapter_title") or ""),
            "chapter_num": _opt_pos_int(a, "chapter_num", default=1),
        })
    if name == "novel_tension_analysis":
        return client.post("/api/writing/tension-analysis", {
            "text": _req_nonempty(a, "text", strip=False),
            "benchmark": str(a.get("benchmark") or "classic"),
            "segments_count": _opt_pos_int(a, "segments_count", default=10),
        })
    if name == "novel_writing_projects":
        return client.get("/api/writing/projects")
    if name == "novel_writing_save_chapter":
        body = {
            "project": _req_nonempty(a, "project"),
            "chapter_no": _req_pos_int(a, "chapter_no"),
            "content": _req_nonempty(a, "content", strip=False),
        }
        if a.get("title") is not None:
            body["title"] = str(a["title"])
        return client.post("/api/writing/chapters", body)
    if name == "novel_api_request":
        method = _req_nonempty(a, "method").upper()
        if method not in _ALLOWED_HTTP_METHODS:
            raise CommandError(
                f"novel_api_request 仅支持 GET/POST/PUT/DELETE，收到：{method}",
                kind="usage", exit_code=2,
            )
        path = _req_nonempty(a, "path")
        if not path.startswith("/api/") or any(
            bad in path for bad in ("://", "..", "\\", "\n", "\r", "\x00")
        ):
            raise CommandError(
                f"novel_api_request path 必须为合法的 /api/... 相对路径：{path!r}",
                kind="usage", exit_code=2,
            )
        raw_params = a.get("params")
        if raw_params is not None and not isinstance(raw_params, dict):
            raise CommandError("params 必须为 JSON 对象", kind="usage", exit_code=2)
        raw_body = a.get("body")
        if raw_body is not None and not isinstance(raw_body, dict):
            raise CommandError("body 必须为 JSON 对象", kind="usage", exit_code=2)
        return client.request(method, path, params=raw_params, body=raw_body)
    if name == "novel_models_status":
        return check_llm_availability(
            client,
            model_id=str(a["model_id"]) if a.get("model_id") else None,
        )
    if name == "novel_analyze":
        return run_smart_analyze(
            client,
            _req_nonempty(a, "book_id"),
            mode=str(a.get("mode") or "auto"),
            genre=str(a.get("genre") or "unknown"),
            model_id=str(a["model_id"]) if a.get("model_id") else None,
            batch_size=_opt_pos_int(a, "batch_size"),
            wait=bool(a.get("wait", False)),
            timeout=_opt_pos_float(a, "timeout", default=60.0),
            poll_interval=_opt_pos_float(a, "poll_interval", default=1.0),
            include_prompt=bool(a.get("include_first_prompt", False)),
        )
    if name == "novel_takeover_get":
        return run_takeover_get(
            client,
            _req_nonempty(a, "book_id"),
            pass_name=str(a["pass_name"]) if a.get("pass_name") else None,
        )
    if name == "novel_takeover_submit":
        content = a.get("content")
        if (
            content is None
            or (isinstance(content, str) and not content.strip())
            or (isinstance(content, dict) and not content)
        ):
            raise CommandError("缺少必填参数 content", kind="usage", exit_code=2)
        return run_takeover_submit(
            client,
            _req_nonempty(a, "book_id"),
            _req_nonempty(a, "pass_name"),
            content,
        )
    if name == "novel_reports_generate":
        book_id = _req_nonempty(a, "book_id")
        body = {"assemble": bool(a.get("assemble", True))}
        if a.get("genre"):
            body["genre"] = str(a["genre"])
        return client.post(f"/api/book/{quote_seg(book_id)}/reports", body)
    if name == "novel_writing_inject":
        inj_body: dict[str, Any] = {}
        for k in (
            "voice", "structure", "commercial", "genre_pack",
            "craft", "distilled", "prose_card", "project", "task_outline",
        ):
            if a.get(k) is not None:
                inj_body[k] = str(a[k])
        chapter_no = _opt_pos_int(a, "chapter_no")
        if chapter_no is not None:
            inj_body["chapter_no"] = chapter_no
        if a.get("save") is not None:
            inj_body["save"] = bool(a["save"])
        return client.post("/api/writing/inject", inj_body)
    if name == "novel_writing_generate":
        return run_smart_generate(
            client,
            project=_req_nonempty(a, "project"),
            chapter_no=_req_pos_int(a, "chapter_no"),
            voice=_req_nonempty(a, "voice"),
            task=_req_nonempty(a, "task", strip=False),
            mode=str(a.get("mode") or "auto"),
            genre_pack=str(a["genre_pack"]) if a.get("genre_pack") else None,
            novel_name=str(a["novel_name"]) if a.get("novel_name") else None,
            prompt=str(a["prompt"]) if a.get("prompt") else None,
            words=_opt_pos_int(a, "words"),
            target_score=_opt_pos_int(a, "target_score"),
            quality_target=_opt_pos_int(a, "quality_target"),
            wait=bool(a.get("wait", False)),
            timeout=_opt_pos_float(a, "timeout", default=180.0),
            poll_interval=_opt_pos_float(a, "poll_interval", default=1.0),
        )
    if name == "novel_takeover_status":
        return run_takeover_status(client, _req_nonempty(a, "book_id"))
    if name == "novel_writing_chapters":
        project = _req_nonempty(a, "project")
        return client.get(f"/api/writing/projects/{quote_seg(project)}/chapters")
    if name == "novel_writing_read_chapter":
        project = _req_nonempty(a, "project")
        chapter_no = _req_pos_int(a, "chapter_no")
        return client.get(f"/api/writing/projects/{quote_seg(project)}/chapters/{chapter_no}")
    if name == "novel_writing_export":
        project = _req_nonempty(a, "project")
        fmt = str(a.get("format") or "txt").strip().lower() or "txt"
        if fmt not in ("txt", "md", "docx", "epub", "shunn"):
            raise CommandError(
                f"不支持的导出格式：{fmt}（可选 txt / md / docx / epub / shunn）",
                kind="usage", exit_code=2,
            )
        data = client.get("/api/writing/export", params={"project": project, "format": fmt})
        out_raw = a.get("out_path")
        if out_raw is not None and str(out_raw).strip() and isinstance(data, dict):
            out_path = Path(str(out_raw)).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if "content_base64" in data:
                raw_bytes = base64.b64decode(data["content_base64"])
            elif "content" in data:
                raw_bytes = str(data["content"]).encode("utf-8")
            else:
                raise CommandError("导出响应缺少 content 或 content_base64 字段",
                                   kind="runtime", exit_code=1)
            tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp_path.write_bytes(raw_bytes)
                os.replace(tmp_path, out_path)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
            result = dict(data)
            result["saved_to"] = str(out_path)
            result["bytes_written"] = len(raw_bytes)
            return result
        return data
    if name == "novel_words_count":
        text = _req_nonempty(a, "text", strip=False)
        mode = str(a.get("mode") or "auto").strip() or "auto"
        return client.post("/api/writing/count-words", {"text": text, "mode": mode})
    if name == "novel_book_info":
        book_id = _req_nonempty(a, "book_id")
        return client.get(f"/api/book/{quote_seg(book_id)}")
    if name == "novel_asset_get":
        kind = _req_nonempty(a, "kind")
        asset_id = _req_nonempty(a, "asset_id")
        return client.get(f"/api/assets/{quote_seg(kind)}/{quote_seg(asset_id)}")
    if name == "novel_writing_create_project":
        proj_name = _req_nonempty(a, "name")
        return client.post("/api/writing/projects", {"name": proj_name})
    raise CommandError(f"未知工具：{name}", kind="usage", exit_code=2)


def handle_message(
    msg: dict[str, Any],
    args: Any,
    root: Path,
    session: McpSession | None = None,
) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 消息；通知（无 id）返回 None。"""
    msg_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if msg_id is None and (method.startswith("notifications/") or method == "initialized"):
        return None

    active_session = session or McpSession(
        auto_serve=not bool(getattr(args, "no_auto_serve", False)),
        keep_alive=bool(getattr(args, "keep_alive", False)),
    )

    def ok_resp(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err_resp(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        req_ver = params.get("protocolVersion") or PROTOCOL_VERSION
        return ok_resp({
            "protocolVersion": str(req_ver),
            "capabilities": {
                "tools": {},
                "resources": {},
                "prompts": {},
                "logging": {},
            },
            "serverInfo": {"name": "exoscribe", "version": __version__},
        })
    if method == "ping":
        return ok_resp({})
    if method == "logging/setLevel":
        level = str(params.get("level") or "").strip().lower()
        if level not in _VALID_LOG_LEVELS:
            return err_resp(-32602, f"logging/setLevel 非法级别：{level!r}")
        active_session.log_level = level
        return ok_resp({})
    if method == "tools/list":
        return ok_resp({"tools": TOOLS})
    if method == "tools/call":
        tname = str(params.get("name") or "")
        raw_targs = params.get("arguments")
        if not tname:
            return err_resp(-32602, "tools/call 缺少 name 参数")
        if raw_targs is not None and not isinstance(raw_targs, dict):
            return err_resp(-32602, "tools/call arguments 必须为 JSON 对象")
        targs = raw_targs or {}
        try:
            res = call_tool(tname, targs, args, root, session=active_session)
            return ok_resp({
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                "isError": False,
            })
        except (CommandError, ServiceUnavailable, ServiceError, ValueError, TypeError) as exc:
            detail = exc.message if hasattr(exc, "message") else str(exc)
            hint = getattr(exc, "hint", "") or ""
            text = f"{detail}\n提示: {hint}" if hint else detail
            return ok_resp({
                "content": [{"type": "text", "text": text}],
                "isError": True,
            })
    if method == "resources/list":
        return ok_resp({"resources": RESOURCES})
    if method == "resources/templates/list":
        return ok_resp({"resourceTemplates": RESOURCE_TEMPLATES})
    if method == "resources/read":
        uri = str(params.get("uri") or "").strip()
        if not uri:
            return err_resp(-32602, "resources/read 缺少 uri 参数")
        try:
            data = read_resource(uri, args, root, session=active_session)
            return ok_resp({
                "contents": [{
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(data, ensure_ascii=False, indent=2),
                }],
            })
        except CommandError as exc:
            code = -32602 if exc.kind == "usage" else -32000
            return err_resp(code, exc.message)
        except (ServiceUnavailable, ServiceError, ValueError, TypeError) as exc:
            detail = exc.message if hasattr(exc, "message") else str(exc)
            return err_resp(-32000, detail)
    if method == "prompts/list":
        return ok_resp({"prompts": PROMPTS})
    if method == "prompts/get":
        pname = str(params.get("name") or "").strip()
        raw_pargs = params.get("arguments")
        if not pname:
            return err_resp(-32602, "prompts/get 缺少 name 参数")
        if raw_pargs is not None and not isinstance(raw_pargs, dict):
            return err_resp(-32602, "prompts/get arguments 必须为 JSON 对象")
        pargs = raw_pargs or {}
        try:
            return ok_resp(get_prompt(pname, pargs))
        except (CommandError, ValueError, TypeError) as exc:
            detail = exc.message if hasattr(exc, "message") else str(exc)
            return err_resp(-32602, detail)

    if msg_id is None:
        return None
    return err_resp(-32601, f"未知方法: {method}")


def _read_message(buf_in) -> tuple[dict[str, Any] | None, str]:
    """从二进制流读取一条 JSON-RPC 消息，返回 (dict|None, framing='jsonl'|'lsp')。"""
    while True:
        line = buf_in.readline()
        if not line:
            return None, "jsonl"
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith((b"content-length:", b"content-type:")):
            headers: list[bytes] = [stripped]
            while True:
                hdr = buf_in.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
                h_strip = hdr.strip()
                if h_strip:
                    headers.append(h_strip)
            length: int | None = None
            for h in headers:
                if h.lower().startswith(b"content-length:"):
                    if length is not None:
                        raise ValueError("重复的 Content-Length 头")
                    try:
                        length = int(h.split(b":", 1)[1].strip())
                    except ValueError as exc:
                        raise ValueError(f"非法 Content-Length 头: {h!r}") from exc
            if length is None:
                raise ValueError("LSP 帧缺少 Content-Length 头")
            if length <= 0 or length > _MAX_MCP_MESSAGE_BYTES:
                raise ValueError(f"Content-Length 超出合法范围：{length}")
            payload = buf_in.read(length)
            if len(payload) < length:
                return None, "lsp"
            return json.loads(payload.decode("utf-8")), "lsp"
        return json.loads(stripped.decode("utf-8")), "jsonl"


def _write_message(buf_out, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "lsp":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        buf_out.write(header + encoded)
    else:
        buf_out.write(encoded + b"\n")
    buf_out.flush()


def run_stdio(args: Any, root: Path) -> int:
    """运行 MCP stdio 主循环直到 EOF；必要时自动拉起服务并在退出时回收。"""
    buf_in = getattr(sys.stdin, "buffer", None)
    buf_out = getattr(sys.stdout, "buffer", None)
    if buf_in is None or buf_out is None:
        raise CommandError("MCP 模式需要标准二进制流 stdin/stdout", kind="runtime", exit_code=1)

    session = McpSession(
        auto_serve=not bool(getattr(args, "no_auto_serve", False)),
        keep_alive=bool(getattr(args, "keep_alive", False)),
    )
    try:
        while True:
            try:
                msg, framing = _read_message(buf_in)
            except (ValueError, json.JSONDecodeError) as exc:
                _write_message(
                    buf_out,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}},
                    "jsonl",
                )
                continue
            if msg is None:
                break
            if not isinstance(msg, dict):
                _write_message(
                    buf_out,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
                    framing,
                )
                continue
            resp = handle_message(msg, args, root, session=session)
            if resp is not None:
                _write_message(buf_out, resp, framing)
    finally:
        if session.started_by_us and not session.keep_alive:
            try:
                stop_service_by_root(root, expected_pid=session.started_pid)
            except CommandError:
                pass
    return 0
