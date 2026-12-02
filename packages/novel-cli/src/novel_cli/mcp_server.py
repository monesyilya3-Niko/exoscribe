"""零依赖 MCP stdio 服务器（JSON-RPC 2.0，纯标准库）。

同时兼容现代 MCP 的换行分隔 JSON（JSONL）与 LSP 风格 ``Content-Length`` 帧，
按客户端来帧的相同格式回写，所有诊断日志只写 stderr，绝不污染 stdout 协议流。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .client import ServiceError, ServiceUnavailable
from .io_utils import CommandError, client_from_args, quote_seg

PROTOCOL_VERSION = "2024-11-05"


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
]


def call_tool(name: str, arguments: dict[str, Any], args: Any, root: Path) -> Any:
    """分发单个 MCP 工具调用并返回结果数据；参数/服务异常向上抛出供外层打包。"""
    client = client_from_args(args, root)
    a = arguments if isinstance(arguments, dict) else {}

    if name == "novel_health":
        return client.health(timeout=8.0)
    if name == "novel_books_list":
        return client.get("/api/books")
    if name == "novel_import_book":
        raw_path = str(a.get("path") or "")
        if not raw_path.strip():
            raise CommandError("缺少 path 参数", kind="usage", exit_code=2)
        body: dict[str, Any] = {"path": str(Path(raw_path).expanduser().resolve())}
        if a.get("batch_size") is not None:
            body["batch_size"] = int(a["batch_size"])
        return client.post("/api/import", body)
    if name == "novel_analyze_offline":
        return client.post("/api/analyze/offline", {
            "book_id": str(a.get("book_id") or ""),
            "genre": str(a.get("genre") or "unknown"),
        })
    if name == "novel_book_results":
        return client.get(f"/api/book/{quote_seg(str(a.get('book_id') or ''))}/results")
    if name == "novel_assets_list":
        params = {}
        if a.get("kind"):
            params["kind"] = str(a["kind"])
        if a.get("limit") is not None:
            params["limit"] = int(a["limit"])
        return client.get("/api/assets", params=params)
    if name == "novel_essence_search":
        params = {k: str(a[k]) for k in ("query", "category", "genre", "platform", "book_id") if a.get(k)}
        return client.get("/api/essence/assets", params=params)
    if name == "novel_quality_check":
        body = {"text": str(a.get("text") or "")}
        if a.get("voice"):
            body["voice"] = str(a["voice"])
        if a.get("genre_pack"):
            body["genre_pack"] = str(a["genre_pack"])
        return client.post("/api/quality/check", body)
    if name == "novel_deslop":
        return client.post("/api/writing/deslop", {
            "text": str(a.get("text") or ""),
            "lang": str(a.get("lang") or "auto"),
        })
    if name == "novel_poison_check":
        return client.post("/api/tools/poison-check", {"text": str(a.get("text") or "")})
    if name == "novel_constitution_check":
        body = {"text": str(a.get("text") or "")}
        if "rules" in a and a["rules"] is not None:
            body["rules"] = a["rules"]
        if "characters_forbidden" in a and a["characters_forbidden"] is not None:
            body["characters_forbidden"] = a["characters_forbidden"]
        return client.post("/api/essence/constitution/check", body)
    if name == "novel_platform_diagnose":
        return client.post("/api/platform/diagnose", {
            "platform_id": str(a.get("platform_id") or ""),
            "chapter_text": str(a.get("chapter_text") or ""),
            "chapter_title": str(a.get("chapter_title") or ""),
            "chapter_num": int(a.get("chapter_num") or 1),
        })
    if name == "novel_tension_analysis":
        return client.post("/api/writing/tension-analysis", {
            "text": str(a.get("text") or ""),
            "benchmark": str(a.get("benchmark") or "classic"),
            "segments_count": int(a.get("segments_count") or 10),
        })
    if name == "novel_writing_projects":
        return client.get("/api/writing/projects")
    if name == "novel_writing_save_chapter":
        body = {
            "project": str(a.get("project") or ""),
            "chapter_no": int(a.get("chapter_no") or 1),
            "content": str(a.get("content") or ""),
        }
        if a.get("title") is not None:
            body["title"] = str(a["title"])
        return client.post("/api/writing/chapters", body)
    if name == "novel_api_request":
        method = str(a.get("method") or "GET").upper()
        path = str(a.get("path") or "")
        return client.request(
            method, path,
            params=a.get("params") if isinstance(a.get("params"), dict) else None,
            body=a.get("body") if isinstance(a.get("body"), dict) else None,
        )
    raise CommandError(f"未知工具：{name}", kind="usage", exit_code=2)


def handle_message(msg: dict[str, Any], args: Any, root: Path) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 消息；通知（无 id）返回 None。"""
    msg_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if msg_id is None and method.startswith("notifications/"):
        return None
    if msg_id is None and method == "initialized":
        return None

    def ok_resp(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err_resp(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        req_ver = params.get("protocolVersion") or PROTOCOL_VERSION
        return ok_resp({
            "protocolVersion": str(req_ver),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "novel-lab", "version": __version__},
        })
    if method == "ping":
        return ok_resp({})
    if method == "tools/list":
        return ok_resp({"tools": TOOLS})
    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") or {}
        if not tname:
            return err_resp(-32602, "tools/call 缺少 name 参数")
        try:
            res = call_tool(tname, targs, args, root)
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
        if stripped.lower().startswith(b"content-length:"):
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError as exc:
                raise ValueError(f"非法 Content-Length 头: {stripped!r}") from exc
            while True:
                hdr = buf_in.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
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
    """运行 MCP stdio 主循环直到 EOF。"""
    buf_in = getattr(sys.stdin, "buffer", None)
    buf_out = getattr(sys.stdout, "buffer", None)
    if buf_in is None or buf_out is None:
        raise CommandError("MCP 模式需要标准二进制流 stdin/stdout", kind="runtime", exit_code=1)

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
        resp = handle_message(msg, args, root)
        if resp is not None:
            _write_message(buf_out, resp, framing)
    return 0
