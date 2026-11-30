"""输出层：面向 Agent 的统一信封 + 面向人的表格。

Agent 侧的硬要求：
- 成功与失败**同构**，都能 `json.loads` 一次拿到结果
- 结果走 stdout，错误信封也走 stdout（Agent 不总是捕获 stderr）
- 退出码与 ``ok`` 永远一致
"""
from __future__ import annotations

import json
import sys
import time
from typing import Any

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3


class Reporter:
    def __init__(self, fmt: str = "json", *, command: str = "", quiet: bool = False) -> None:
        self.fmt = fmt
        self.command = command
        self.quiet = quiet
        self._started = time.monotonic()

    def _meta(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "elapsed_ms": int((time.monotonic() - self._started) * 1000),
        }

    def ok(self, data: Any = None, *, table: Any = None) -> int:
        if self.quiet:
            return EXIT_OK
        if self.fmt == "json":
            payload = {"ok": True, "data": data, "error": None, "meta": self._meta()}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif table is not None:
            print(table if isinstance(table, str) else render_table(table))
        else:
            print(pretty(data))
        return EXIT_OK

    def fail(self, message: str, *, kind: str = "runtime", code: int = 0,
             http_status: int = 0, exit_code: int = EXIT_ERROR,
             hint: str = "") -> int:
        error: dict[str, Any] = {"kind": kind, "message": message}
        if code:
            error["code"] = code
        if http_status:
            error["http_status"] = http_status
        if hint:
            error["hint"] = hint
        payload = {"ok": False, "data": None, "error": error, "meta": self._meta()}
        if self.fmt == "json":
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"错误: {message}", file=sys.stderr)
            if hint:
                print(f"提示: {hint}", file=sys.stderr)
        return exit_code


def pretty(data: Any) -> str:
    """给人类看的简易渲染（不做花哨表格，避免中文宽度对齐问题）。"""
    if isinstance(data, (dict, list)):
        return json.dumps(data, ensure_ascii=False, indent=2)
    return str(data)


def render_table(rows: list[dict[str, Any]], *, columns: list[str] | None = None) -> str:
    """等宽不安全的中文表格：用 | 分隔，不做宽度对齐。"""
    if not rows:
        return "(空)"
    cols = columns or list(rows[0].keys())
    lines = [" | ".join(cols), "-+-".join("-" * len(c) for c in cols)]
    for row in rows:
        lines.append(" | ".join(str(row.get(c, "")) for c in cols))
    return "\n".join(lines)
