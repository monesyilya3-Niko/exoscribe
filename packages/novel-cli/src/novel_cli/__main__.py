"""``novel`` 命令入口：面向 Agent 的终端接口。

约定（见 docs/ARCHITECTURE_dual_product.md）：
- 默认输出 JSON 信封 ``{"ok":..,"data":..,"error":..,"meta":..}``
- 退出码 0 成功 / 1 运行时失败 / 2 用法错误 / 3 服务不可达
"""
from __future__ import annotations

import argparse
import sys
from typing import Any

from . import __version__
from .commands import CommandError, dispatch, resolve_root
from .output import EXIT_USAGE, Reporter, render_table


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", dest="fmt", action="store_const", const="json",
                        help="输出 JSON 信封（默认）")
    parser.add_argument("--text", dest="fmt", action="store_const", const="text",
                        help="输出人类可读文本")
    parser.add_argument("--base-url", default=None,
                        help="直接指定服务地址（跳过 service.json 发现）")
    parser.add_argument("--data-dir", default=None, help="数据目录（默认取平台数据目录）")
    parser.add_argument("--token", default=None, help="访问令牌（默认取 NOVEL_LAB_TOKEN）")
    parser.add_argument("--timeout", type=float, default=60.0, help="请求超时秒数")
    parser.add_argument("--quiet", action="store_true", help="成功时不输出，仅用退出码表达")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="novel",
        description="暮冬念春 · Agent 终端接口（JSON 优先）",
        epilog="退出码：0 成功 / 1 运行时失败 / 2 用法错误 / 3 服务不可达",
    )
    parser.add_argument("--version", action="version", version=f"novel-cli {__version__}")
    parser.set_defaults(fmt="json")
    _add_common(parser)

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        child = sub.add_parser(name, help=help_text)
        child.set_defaults(fmt=argparse.SUPPRESS)
        child.add_argument("--json", dest="fmt", action="store_const", const="json",
                           help=argparse.SUPPRESS)
        child.add_argument("--text", dest="fmt", action="store_const", const="text",
                           help=argparse.SUPPRESS)
        child.add_argument("--base-url", default=argparse.SUPPRESS)
        child.add_argument("--data-dir", default=argparse.SUPPRESS)
        child.add_argument("--token", default=argparse.SUPPRESS)
        child.add_argument("--timeout", type=float, default=argparse.SUPPRESS)
        child.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS)
        return child

    add("health", "探活：服务是否可达")
    add("status", "系统状态（磁盘/数据库/模型）")
    add("overview", "首页总览数据")

    add("books", "书籍列表")

    p_assets = add("assets", "资产列表")
    p_assets.add_argument("--kind", default=None, help="按类型过滤（voice/structure/...）")
    p_assets.add_argument("--limit", type=int, default=50, help="返回条数（默认 50，上限 500）")

    p_api = add("api", "通用逃生口：直接请求任意 HTTP 接口")
    p_api.add_argument("method", choices=["GET", "get", "POST", "post", "PUT", "put",
                                          "DELETE", "delete"], help="HTTP 方法")
    p_api.add_argument("path", help="接口路径，如 /api/overview")
    p_api.add_argument("--body", default=None, help="请求体 JSON 字符串")
    p_api.add_argument("--query", action="append", default=None, metavar="k=v",
                       help="查询参数，可重复")

    add("doctor", "环境自检")
    p_serve = add("serve", "启动常驻服务")
    p_serve.add_argument("--port", type=int, default=0, help="端口（默认自动挑选空闲端口）")
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址")
    p_serve.add_argument("--detach", action="store_true", help="就绪后立即返回，不阻塞")
    add("stop", "停止由本 CLI 启动的服务")
    return parser


def _collect(args: argparse.Namespace, name: str, default: Any) -> Any:
    """子命令用 SUPPRESS 声明公共参数，缺省时回落到顶层值。"""
    value = getattr(args, name, None)
    return default if value is None or value is argparse.SUPPRESS else value


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE

    for name, default in (("fmt", "json"), ("base_url", None), ("data_dir", None),
                          ("token", None), ("timeout", 60.0), ("quiet", False)):
        setattr(args, name, _collect(args, name, default))

    reporter = Reporter(args.fmt, command=args.command, quiet=bool(args.quiet))
    try:
        root = resolve_root(args)
        data, _extra = dispatch(args.command, args, root)
    except CommandError as exc:
        return reporter.fail(exc.message, kind=exc.kind, exit_code=exc.exit_code,
                             hint=exc.hint)
    except KeyboardInterrupt:
        return reporter.fail("已中断", kind="interrupted", exit_code=1)

    table = None
    if args.command == "books" and isinstance(data, dict):
        table = render_table(data.get("books") or [],
                             columns=["book_id", "title", "status"])
    return reporter.ok(data, table=table)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
