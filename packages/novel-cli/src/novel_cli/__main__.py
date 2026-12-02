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
from .mcp_server import run_stdio
from .output import EXIT_USAGE, Reporter, render_table


def _add_common(parser: argparse.ArgumentParser, *, is_root: bool = False,
                allow_text_fmt: bool = True) -> None:
    default_val = None if is_root else argparse.SUPPRESS
    parser.add_argument(
        "--json", dest="fmt", action="store_const", const="json",
        default=argparse.SUPPRESS if not is_root else "json",
        help="输出 JSON 信封（默认）" if is_root else argparse.SUPPRESS,
    )
    parser.add_argument(
        "--human", dest="fmt", action="store_const", const="text",
        default=argparse.SUPPRESS,
        help="输出人类可读文本" if is_root else argparse.SUPPRESS,
    )
    if allow_text_fmt:
        parser.add_argument(
            "--text", dest="fmt", action="store_const", const="text",
            default=argparse.SUPPRESS,
            help="输出人类可读文本" if is_root else argparse.SUPPRESS,
        )
    parser.add_argument("--base-url", default=default_val,
                        help="直接指定服务地址（跳过 service.json 发现）" if is_root else argparse.SUPPRESS)
    parser.add_argument("--data-dir", default=default_val,
                        help="数据目录（默认取平台数据目录）" if is_root else argparse.SUPPRESS)
    parser.add_argument("--token", default=default_val,
                        help="访问令牌（默认取 NOVEL_LAB_TOKEN）" if is_root else argparse.SUPPRESS)
    parser.add_argument("--timeout", type=float, default=60.0 if is_root else argparse.SUPPRESS,
                        help="请求超时秒数" if is_root else argparse.SUPPRESS)
    parser.add_argument("--quiet", action="store_true",
                        default=False if is_root else argparse.SUPPRESS,
                        help="成功时不输出，仅用退出码表达" if is_root else argparse.SUPPRESS)


def _add_text_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--text", dest="input_text", default=None, help="直接传入正文字符串")
    parser.add_argument("--file", default=None, help="从文件读取正文（自动兼容 UTF-8/GBK/UTF-16）")
    parser.add_argument("--stdin", action="store_true", help="从标准输入读取正文")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="novel",
        description="暮冬念春 · Agent 终端与 MCP 接口（JSON 优先）",
        epilog="退出码：0 成功 / 1 运行时失败 / 2 用法错误 / 3 服务不可达",
    )
    parser.add_argument("--version", action="version", version=f"novel-cli {__version__}")
    parser.set_defaults(fmt="json")
    _add_common(parser, is_root=True, allow_text_fmt=True)

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name: str, help_text: str, *, allow_text_fmt: bool = True) -> argparse.ArgumentParser:
        child = sub.add_parser(name, help=help_text)
        _add_common(child, is_root=False, allow_text_fmt=allow_text_fmt)
        return child

    def add_leaf(subparsers, name: str, help_text: str, *,
                 allow_text_fmt: bool = True) -> argparse.ArgumentParser:
        leaf = subparsers.add_parser(name, help=help_text)
        _add_common(leaf, is_root=False, allow_text_fmt=allow_text_fmt)
        return leaf

    # 基础与服务控制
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
    p_api.add_argument("--body", default=None, help="请求体 JSON / @file.json / -（stdin）")
    p_api.add_argument("--query", action="append", default=None, metavar="k=v",
                       help="查询参数，可重复")

    add("doctor", "环境自检")
    p_serve = add("serve", "启动常驻服务")
    p_serve.add_argument("--port", type=int, default=0, help="端口（默认自动挑选空闲端口）")
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址")
    p_serve.add_argument("--detach", action="store_true", help="就绪后立即返回，不阻塞")
    p_stop = add("stop", "停止由本 CLI 启动的服务")
    p_stop.add_argument("--force", action="store_true", help="允许停止桌面版启动的服务")

    # 能力自发现与 MCP
    add("capabilities", "输出全部 CLI 命令与 MCP 工具清单")
    add("mcp", "启动零依赖 MCP stdio 服务器（供 Agent 原生连接）")

    # 拆书主链路
    p_import = add("import", "导入小说文本进入拆书流水线")
    p_import.add_argument("path", help="小说文本路径（.txt / .md）")
    p_import.add_argument("--batch-size", type=int, default=None, help="批次字符上限")

    p_book = add("book", "查询已导入书籍详情与章节索引")
    p_book.add_argument("book_id", help="书籍 ID")

    p_analyze = add("analyze", "发起离线量化拆解或 LLM 拆书")
    p_analyze.add_argument("book_id", help="书籍 ID")
    p_analyze.add_argument("--mode", choices=["offline", "start", "full"], default="offline",
                           help="分析模式：offline（默认，不耗 token）/ start / full")
    p_analyze.add_argument("--genre", default="unknown", help="题材 slug")
    p_analyze.add_argument("--model", default=None, help="模型 ID")
    p_analyze.add_argument("--batch-size", type=int, default=None, help="批次字符上限")
    p_analyze.add_argument("--wait", action="store_true", help="等待异步分析任务完成")
    p_analyze.add_argument("--poll-interval", type=float, default=1.0, help="轮询间隔秒数")

    p_results = add("results", "获取书籍拆书组装结果与评分")
    p_results.add_argument("book_id", help="书籍 ID")

    p_reports = add("reports", "列出/读取/生成万字拆书与笔法报告")
    p_reports.add_argument("report_id", nargs="?", default=None, help="可选报告 ID")
    p_reports.add_argument("--generate", default=None, metavar="BOOK_ID",
                           help="为指定书籍生成拆书与笔法双报告")
    p_reports.add_argument("--genre", default=None, help="生成报告时可选题材 slug")

    p_asset = add("asset", "读取单张资产卡详情")
    p_asset.add_argument("kind", help="资产类型（voice/structure/commercial/craft/...）")
    p_asset.add_argument("asset_id", help="资产 ID")

    # 质检与创作诊断（支持 --text / --file / --stdin）
    p_check = add("check", "单章/全书/QC 四层十二维质检", allow_text_fmt=False)
    _add_text_inputs(p_check)
    p_check.add_argument("--book-dir", default=None, help="整本书章节目录路径")
    p_check.add_argument("--voice", default=None, help="可选 voice 资产引用")
    p_check.add_argument("--genre-pack", default=None, help="可选题材包引用")
    p_check.add_argument("--qc", action="store_true", help="运行四层十二维异步 QC")
    p_check.add_argument("--wait", action="store_true", help="等待 --qc 异步任务完成")
    p_check.add_argument("--poll-interval", type=float, default=0.5, help="轮询间隔秒数")

    p_deslop = add("deslop", "中英双语去 AI 味诊断", allow_text_fmt=False)
    _add_text_inputs(p_deslop)
    p_deslop.add_argument("--lang", choices=["auto", "zh", "en"], default="auto", help="语言模式")

    p_poison = add("poison", "十大核心毒点避雷扫描", allow_text_fmt=False)
    _add_text_inputs(p_poison)

    p_const = add("constitution", "小说设定宪法与角色禁语审查", allow_text_fmt=False)
    _add_text_inputs(p_const)
    p_const.add_argument("--rules", default=None, help="规则数组 JSON / @file.json / -")
    p_const.add_argument("--characters-forbidden", default=None,
                         help="角色禁语映射 JSON / @file.json / -")

    p_tension = add("tension", "章节情绪张力起伏分析", allow_text_fmt=False)
    _add_text_inputs(p_tension)
    p_tension.add_argument("--benchmark", default="classic", help="标杆曲线（classic/fast/slow）")
    p_tension.add_argument("--segments", type=int, default=10, help="分段数")

    p_words = add("words", "中英双语精确字词统计", allow_text_fmt=False)
    _add_text_inputs(p_words)
    p_words.add_argument("--mode", choices=["auto", "zh", "en"], default="auto", help="统计模式")

    # 多平台合规与排版
    p_plat = add("platform", "多平台合规体检与排版")
    plat_sub = p_plat.add_subparsers(dest="platform_action", metavar="<action>")
    add_leaf(plat_sub, "list", "列出全部支持平台")
    for act, help_s in (
        ("check", "检查章节是否符合平台规范"),
        ("diagnose", "签约过稿深度诊断"),
        ("format", "按平台规范格式化章节"),
    ):
        leaf = add_leaf(plat_sub, act, help_s, allow_text_fmt=False)
        leaf.add_argument("platform_id", help="平台 ID（qidian/fanqie/jjwxc/royalroad/amazon_kdp/webnovel）")
        _add_text_inputs(leaf)
        leaf.add_argument("--title", default="", help="章节标题")
        if act in ("diagnose", "format"):
            leaf.add_argument("--chapter-no", type=int, default=1, help="章节序号")

    # 传世神作精华库
    p_ess = add("essence", "传世神作精华库检索与反哺")
    ess_sub = p_ess.add_subparsers(dest="essence_action", metavar="<action>")
    add_leaf(ess_sub, "stats", "精华库宏观统计")
    p_eb = add_leaf(ess_sub, "books", "列出已收录传世神作")
    p_eb.add_argument("--genre", default=None, help="按题材过滤")
    p_eb.add_argument("--platform", default=None, help="按平台过滤")
    p_ebook = add_leaf(ess_sub, "book", "查看单部神作详情与暗线")
    p_ebook.add_argument("book_id", help="神作 ID")
    p_ea = add_leaf(ess_sub, "assets", "检索五维精华资产")
    p_ea.add_argument("--book-id", default=None, help="按书籍过滤")
    p_ea.add_argument("--category", default=None, help="按维度过滤（outline/hook/persona/trope/style）")
    p_ea.add_argument("--genre", default=None, help="按题材过滤")
    p_ea.add_argument("--platform", default=None, help="按平台过滤")
    p_ea.add_argument("--query", default=None, help="关键字检索")
    p_eadopt = add_leaf(ess_sub, "adopt", "采纳单条精华资产到写作项目")
    p_eadopt.add_argument("asset_id", type=int, help="精华资产 ID")
    p_eadopt.add_argument("--project", required=True, help="目标写作项目")
    p_eadopt.add_argument("--target-kind", default="outline", help="落库类型（outline/character/note）")
    p_eadopt_b = add_leaf(ess_sub, "adopt-book", "整本神作资产一键反哺到写作项目")
    p_eadopt_b.add_argument("book_id", help="神作 ID")
    p_eadopt_b.add_argument("--project", required=True, help="目标写作项目")

    # 写作项目与章节管理
    p_proj = add("project", "写作项目与章节管理（与桌面端实时共享）")
    proj_sub = p_proj.add_subparsers(dest="project_action", metavar="<action>")
    add_leaf(proj_sub, "list", "列出写作项目")
    p_pc = add_leaf(proj_sub, "create", "创建写作项目")
    p_pc.add_argument("name", help="项目名称")
    p_pr = add_leaf(proj_sub, "rename", "重命名写作项目")
    p_pr.add_argument("project", help="原项目名")
    p_pr.add_argument("new_name", help="新项目名")
    p_pd = add_leaf(proj_sub, "delete", "删除写作项目")
    p_pd.add_argument("project", help="项目名")
    p_pch = add_leaf(proj_sub, "chapters", "列出项目已保存章节")
    p_pch.add_argument("project", help="项目名")
    p_pread = add_leaf(proj_sub, "read", "读取单章正文")
    p_pread.add_argument("project", help="项目名")
    p_pread.add_argument("chapter_no", type=int, help="章节序号")
    p_pw = add_leaf(proj_sub, "write", "保存章节正文（自动计字与打分）", allow_text_fmt=False)
    p_pw.add_argument("project", help="项目名")
    p_pw.add_argument("chapter_no", type=int, help="章节序号")
    _add_text_inputs(p_pw)
    p_pw.add_argument("--title", default=None, help="可选章节标题")
    p_pdc = add_leaf(proj_sub, "delete-chapter", "删除单章")
    p_pdc.add_argument("project", help="项目名")
    p_pdc.add_argument("chapter_no", type=int, help="章节序号")
    p_pexp = add_leaf(proj_sub, "export", "多格式导出全书（txt/md/docx/epub/shunn）")
    p_pexp.add_argument("project", help="项目名")
    p_pexp.add_argument("--format", default="txt",
                        choices=["txt", "md", "docx", "epub", "shunn"],
                        help="导出格式")
    p_pexp.add_argument("--out", default=None, help="直接将导出内容写入指定文件路径")

    return parser


def _collect(args: argparse.Namespace, name: str, default: Any) -> Any:
    """子命令用 SUPPRESS 声明公共参数，缺省时回落到顶层值。"""
    value = getattr(args, name, None)
    return default if value is None or value is argparse.SUPPRESS else value


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE

    for name, default in (("fmt", "json"), ("base_url", None), ("data_dir", None),
                          ("token", None), ("timeout", 60.0), ("quiet", False)):
        setattr(args, name, _collect(args, name, default))

    if args.command == "mcp":
        try:
            root = resolve_root(args)
            return run_stdio(args, root)
        except CommandError as exc:
            print(f"MCP 启动失败：{exc.message}", file=sys.stderr)
            return exc.exit_code
        except KeyboardInterrupt:
            return 0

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
    elif args.command == "capabilities" and isinstance(data, dict):
        table = render_table(data.get("commands") or [],
                             columns=["name", "summary"])
    elif (args.command == "project"
          and getattr(args, "project_action", None) == "list"
          and isinstance(data, list)):
        table = render_table(data, columns=["id", "name", "genre", "platform"])
    elif (args.command == "essence"
          and getattr(args, "essence_action", None) == "books"
          and isinstance(data, dict)):
        table = render_table(data.get("books") or [],
                             columns=["book_id", "title", "genre", "platform"])
    return reporter.ok(data, table=table)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
