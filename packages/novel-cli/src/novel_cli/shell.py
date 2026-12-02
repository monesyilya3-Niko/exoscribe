"""novel-cli 交互式终端工作台（纯标准库 REPL）。"""
from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .client import Client, ServiceError, ServiceUnavailable
from .domain_commands import CLI_COMMAND_CATALOG
from .io_utils import CommandError, resolve_service_info
from .service_ctl import ensure_service_running, stop_service_by_root

_SHELL_HELP = """常用终端工作台指令：
  health                         探活与执行模式检查（api_key / agent_direct）
  capabilities                   查看全量 CLI 命令与 MCP 工具
  models list / presets          查看模型 API Key 状态或内置预设
  models add <id> --preset deepseek --key <sk-...>
  books / book <id>              查看书库列表 / 单书章节索引
  import <path>                  导入小说文本进入拆书流水线
  analyze <book_id>              智能拆书（有 Key 用 API，无 Key 转 Agent 接管）
  takeover status|get|submit|finish <book_id>
  project list / create / write / generate / export
  mcp-config                     生成 Claude/Cursor/Codex 等 MCP 接入配置
  help [命令]                    查看帮助（如 help analyze）
  exit / quit                    退出工作台（自动清理本终端自启服务）
"""


def _split_shell_args(line: str) -> list[str]:
    """Windows 安全的命令行分词：保留反斜杠路径并剥除成对引号。"""
    posix = sys.platform != "win32"
    tokens = shlex.split(line, posix=posix)
    if posix:
        return tokens
    cleaned: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and (
            (tok[0] == '"' and tok[-1] == '"')
            or (tok[0] == "'" and tok[-1] == "'")
        ):
            cleaned.append(tok[1:-1])
        else:
            cleaned.append(tok)
    return cleaned


def _global_prefix_args(args: Any) -> list[str]:
    prefix: list[str] = []
    if getattr(args, "data_dir", None):
        prefix.extend(["--data-dir", str(args.data_dir)])
    if getattr(args, "base_url", None):
        prefix.extend(["--base-url", str(args.base_url)])
    if getattr(args, "token", None):
        prefix.extend(["--token", str(args.token)])
    timeout = getattr(args, "timeout", None)
    if timeout is not None and float(timeout) != 60.0:
        prefix.extend(["--timeout", str(timeout)])
    return prefix


def _probe_mode(info: Any, args: Any) -> str:
    if info is None:
        return "offline"
    try:
        health = Client(info, token=getattr(args, "token", None), timeout=2.0).health(timeout=2.0)
        mode = ((health or {}).get("model") or {}).get("execution_mode")
        return str(mode or "ready")
    except (ServiceUnavailable, ServiceError):
        return "offline"


def _setup_readline() -> None:
    """尽力启用标准库 readline 历史与命令补全；不可用时静默跳过。"""
    try:
        import readline
    except (ImportError, OSError):
        return
    commands = sorted({*(c["name"] for c in CLI_COMMAND_CATALOG), "help", "clear", "exit", "quit"})

    def _completer(text: str, state: int) -> str | None:
        buf = readline.get_line_buffer().lstrip()
        if " " in buf:
            return None
        matches = [cmd for cmd in commands if cmd.startswith(text)]
        return matches[state] if state < len(matches) else None

    try:
        readline.set_completer(_completer)
        readline.parse_and_bind("tab: complete")
    except (OSError, RuntimeError, ValueError, AttributeError):
        pass


def run_shell(
    args: Any,
    root: Path,
    *,
    dispatch_argv: Callable[[list[str]], int] | None = None,
) -> int:
    """启动交互式终端 REPL；默认自动拉起服务并在退出时回收自启进程。"""
    if dispatch_argv is None:
        from .__main__ import main as dispatch_argv

    no_auto_serve = bool(getattr(args, "no_auto_serve", False))
    keep_alive = bool(getattr(args, "keep_alive", False))
    started_by_us = False
    started_pid: int | None = None
    info = None

    try:
        if not no_auto_serve and not getattr(args, "base_url", None):
            info, started_by_us = ensure_service_running(args, root, managed_by="novel-shell")
            if started_by_us and info is not None and info.pid:
                started_pid = int(info.pid)
        else:
            try:
                info = resolve_service_info(args, root)
            except CommandError:
                info = None
    except CommandError as exc:
        print(f"启动工作台失败：{exc.message}", file=sys.stderr)
        if exc.hint:
            print(f"提示：{exc.hint}", file=sys.stderr)
        return exc.exit_code

    mode_label = _probe_mode(info, args)
    base_url = info.base_url if info is not None else "(未连接)"
    print(f"Exoscribe（暮冬念春）· 终端工作台 v{__version__}")
    print(f"数据目录: {root} | 服务地址: {base_url} | 执行模式: {mode_label}")
    print("提示: 直接输入子命令即可执行；`help` 看常用指令，`exit` 退出。")

    is_tty = False
    try:
        is_tty = bool(sys.stdin.isatty())
    except Exception:  # noqa: BLE001
        is_tty = False
    if is_tty:
        _setup_readline()

    prefix = _global_prefix_args(args)
    try:
        while True:
            try:
                if is_tty:
                    line = input(f"exoscribe [{mode_label}]> ")
                else:
                    raw = sys.stdin.readline()
                    if not raw:
                        break
                    line = raw.rstrip("\r\n")
            except EOFError:
                break
            except KeyboardInterrupt:
                print()
                continue

            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue

            try:
                tokens = _split_shell_args(stripped)
            except ValueError as exc:
                print(f"语法错误：{exc}", file=sys.stderr)
                continue
            if not tokens:
                continue

            head = tokens[0].lower()
            if head in ("exit", "quit", "q"):
                break
            if head == "clear":
                if is_tty:
                    print("\033[2J\033[H", end="")
                continue
            if head in ("help", "?"):
                if len(tokens) > 1:
                    tokens = [*tokens[1:], "--help"]
                else:
                    print(_SHELL_HELP)
                    continue

            head_raw = tokens[0].lower()
            if head_raw in ("novel", "exoscribe"):
                tokens = tokens[1:]
                if not tokens:
                    continue
                head_raw = tokens[0].lower()

            if head_raw in ("shell", "mcp"):
                print(f"已在交互终端内，不支持嵌套执行 `{tokens[0]}`。", file=sys.stderr)
                continue

            has_fmt = any(t in ("--json", "--human", "--text") for t in tokens)
            argv = [*prefix, *([] if has_fmt else ["--human"]), *tokens]
            try:
                dispatch_argv(argv)
            except SystemExit:
                pass
            if head_raw in ("models", "serve", "stop"):
                try:
                    cur_info = (
                        resolve_service_info(args, root)
                        if info is None or head_raw in ("serve", "stop")
                        else info
                    )
                    info = cur_info
                    mode_label = _probe_mode(cur_info, args)
                except CommandError:
                    info = None
                    mode_label = "offline"
                    if head_raw == "stop":
                        started_by_us = False
                        started_pid = None
    finally:
        if started_by_us and not keep_alive:
            try:
                stop_service_by_root(root, expected_pid=started_pid)
            except CommandError:
                pass
    return 0
