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
from .shell import run_shell

_PILLAR_EPILOG = """四大专业板块（支持 `exoscribe` 与 `novel` 双命令，完全等价）：
  1. Computational Narratology & Primitives（叙事解构与原语）:
       import, books, book, analyze, takeover, results, reports, assets, asset, essence
  2. Deterministic Stylometric QA（确定性文体学审计）:
       check, deslop, poison, constitution, tension, words
  3. Agent Runtime & MCP（Agent 协议与运行时）:
       mcp, mcp-config, shell, capabilities, models, serve, stop, health, status, overview, doctor, api
  4. Authoring & Publishing（创作协同与出版导出）:
       project, platform

退出码：0 成功 / 1 运行时失败 / 2 用法错误 / 3 服务不可达"""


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
                        help="数据目录（默认依次取 EXOSCRIBE_DATA_DIR / NOVEL_LAB_DATA_DIR / 平台目录）" if is_root else argparse.SUPPRESS)
    parser.add_argument("--token", default=default_val,
                        help="访问令牌（默认依次取 EXOSCRIBE_TOKEN / NOVEL_LAB_TOKEN / service.json）" if is_root else argparse.SUPPRESS)
    parser.add_argument("--timeout", type=float, default=60.0 if is_root else argparse.SUPPRESS,
                        help="请求超时秒数" if is_root else argparse.SUPPRESS)
    parser.add_argument("--quiet", action="store_true",
                        default=False if is_root else argparse.SUPPRESS,
                        help="成功时不输出，仅用退出码表达" if is_root else argparse.SUPPRESS)
    parser.add_argument("--auto-serve", dest="auto_serve", action="store_true",
                        default=False if is_root else argparse.SUPPRESS,
                        help="服务未启动时自动在后台拉起后端（亦可设 EXOSCRIBE_AUTO_SERVE=1）" if is_root else argparse.SUPPRESS)


def _add_text_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--text", dest="input_text", default=None, help="直接传入正文字符串")
    parser.add_argument("--file", default=None, help="从文件读取正文（自动兼容 UTF-8/GBK/UTF-16）")
    parser.add_argument("--stdin", action="store_true", help="从标准输入读取正文")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="exoscribe",
        description="Exoscribe（暮冬念春）· 计算叙事学、Agent 终端与 MCP 运行时（`novel` 与 `exoscribe` 完全等价）",
        epilog=_PILLAR_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"exoscribe / novel-cli {__version__}")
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

    # 能力自发现、模型就绪状态、MCP 与终端工作台
    add("capabilities", "输出按四大板块分组的全部 CLI 命令与 MCP 能力清单")
    p_mcp = add("mcp", "启动零依赖 MCP stdio 服务器（支持 tools / resources / prompts）")
    p_mcp.add_argument("--no-auto-serve", dest="no_auto_serve", action="store_true",
                       help="禁止 MCP 自动拉起后端服务（服务未运行则工具报错）")
    p_mcp.add_argument("--keep-alive", dest="keep_alive", action="store_true",
                       help="MCP 会话结束时不关闭本进程自动拉起的后端服务")

    p_mcfg = add("mcp-config", "生成并可选写入 Claude/Cursor/Codex/Antigravity 等客户端 MCP 接入配置")
    p_mcfg.add_argument("--client",
                        choices=["generic", "claude", "cursor", "antigravity",
                                 "windsurf", "codex", "claude-cli"],
                        default="generic", help="目标客户端配置格式（默认 generic）")
    p_mcfg.add_argument("--name", default="exoscribe", help="MCP server 名称（默认 exoscribe）")
    p_mcfg.add_argument("--no-auto-serve", dest="no_auto_serve", action="store_true",
                        help="在生成的配置中附加 --no-auto-serve")
    p_mcfg.add_argument("--keep-alive", dest="keep_alive", action="store_true",
                        help="在生成的配置中附加 --keep-alive")
    p_mcfg.add_argument("--prefer-python", dest="prefer_python", action="store_true",
                        help="强制使用 python -m novel_cli 启动（免安装路径）")
    p_mcfg.add_argument("--write", default=None, metavar="PATH",
                        help="原子合并写入指定客户端 JSON 配置文件（如 ~/.cursor/mcp.json）")

    p_sh = add("shell", "启动交互式终端工作台（自动拉起/发现服务，支持人类可读交互）")
    p_sh.add_argument("--no-auto-serve", dest="no_auto_serve", action="store_true",
                      help="不在启动终端工作台时自动拉起后端服务")
    p_sh.add_argument("--keep-alive", dest="keep_alive", action="store_true",
                      help="退出终端工作台时保留自启后端服务继续在后台运行")

    p_models = add("models", "查看预设/状态、增删模型、设置 API Key 与连通性测试")
    models_sub = p_models.add_subparsers(dest="models_action", metavar="<action>")
    add_leaf(models_sub, "list", "列出已配置模型与 API Key 就绪状态")
    add_leaf(models_sub, "presets", "列出所有内置模型预设模板")
    p_madd = add_leaf(models_sub, "add", "新增或套用预设配置外部 LLM 模型")
    p_madd.add_argument("model_id", help="模型 ID（自定义标识）")
    p_madd.add_argument("--preset", default=None, help="内置预设 ID（见 models presets）")
    p_madd.add_argument("--protocol", default=None, help="协议类型（openai / anthropic 等）")
    p_madd.add_argument("--endpoint", "--api-base", dest="endpoint", default=None,
                        help="上游 LLM API Base URL（区分于连接本地服务的 --base-url）")
    p_madd.add_argument("--model-name", dest="model_name", default=None, help="上游模型名")
    p_madd.add_argument("--label", default=None, help="显示名称")
    p_madd.add_argument("--api-key-env", dest="api_key_env", default=None, help="读取密钥的环境变量名")
    p_madd.add_argument("--context-window", dest="context_window", type=int, default=None, help="上下文窗口大小")
    p_madd.add_argument("--roles", default=None, help="逗号分隔适用角色")
    p_madd.add_argument("--json-mode", dest="json_mode", action="store_true", help="启用 JSON 模式")
    p_madd.add_argument("--key", dest="api_key", default=None, help="可选直接传入 API Key")
    p_madd.add_argument("--stdin", action="store_true", help="从标准输入读取 API Key")
    p_mdel = add_leaf(models_sub, "delete", "删除指定模型配置")
    p_mdel.add_argument("model_id", help="模型 ID")
    p_mkey = add_leaf(models_sub, "set-key", "为指定模型设置 API Key")
    p_mkey.add_argument("model_id", help="模型 ID")
    p_mkey.add_argument("--key", dest="api_key", default=None, help="直接传入 API Key")
    p_mkey.add_argument("--stdin", action="store_true", help="从标准输入读取 API Key")
    p_mtest = add_leaf(models_sub, "test", "测试指定模型连通性")
    p_mtest.add_argument("model_id", help="模型 ID")

    # 拆书主链路
    p_import = add("import", "导入小说文本进入拆书流水线")
    p_import.add_argument("path", help="小说文本路径（.txt / .md）")
    p_import.add_argument("--batch-size", type=int, default=None, help="批次字符上限")

    p_book = add("book", "查询已导入书籍详情与章节索引")
    p_book.add_argument("book_id", help="书籍 ID")

    p_analyze = add("analyze", "智能拆书（默认 auto；--mode agent 强制纯 Agent 端拆书，不调用外部模型）")
    p_analyze.add_argument("book_id", help="书籍 ID")
    p_analyze.add_argument("--mode", choices=["auto", "agent", "offline", "start", "full"], default="auto",
                           help="分析模式：auto（默认）/ agent（纯 Agent 端直接接管）/ offline / start / full")
    p_analyze.add_argument("--genre", default="unknown", help="题材 slug")
    p_analyze.add_argument("--model", default=None, help="模型 ID")
    p_analyze.add_argument("--batch-size", type=int, default=None, help="批次字符上限")
    p_analyze.add_argument("--wait", action="store_true", help="等待异步分析任务完成")
    p_analyze.add_argument("--poll-interval", type=float, default=1.0, help="轮询间隔秒数")
    p_analyze.add_argument("--include-prompt", action="store_true",
                           help="转为 Agent 直接接管时一并附带首个待处理 Pass 的完整 Prompt 包")

    p_takeover = add("takeover", "无 API Key 时的 Agent 直接拆书接管闭环")
    takeover_sub = p_takeover.add_subparsers(dest="takeover_action", metavar="<action>")
    p_ts = add_leaf(takeover_sub, "status", "查看五遍扫描进度与待处理 Pass")
    p_ts.add_argument("book_id", help="书籍 ID")
    p_tg = add_leaf(takeover_sub, "get", "拉取指定 Pass（或自动定位下一待处理 Pass）的完整 Prompt 包")
    p_tg.add_argument("book_id", help="书籍 ID")
    p_tg.add_argument("pass_name", nargs="?", default=None,
                      help="Pass 名（pass1_structure..pass5_craft；省略时自动取下一待处理 Pass）")
    p_tsub = add_leaf(takeover_sub, "submit", "提交 Agent 直接推理产出的 Pass JSON 结果",
                      allow_text_fmt=False)
    p_tsub.add_argument("book_id", help="书籍 ID")
    p_tsub.add_argument("pass_name", help="Pass 名（pass1_structure..pass5_craft）")
    _add_text_inputs(p_tsub)
    p_tfin = add_leaf(takeover_sub, "finish", "基于已提交的五遍分析纯离线组装整书资产卡与万字双报告")
    p_tfin.add_argument("book_id", help="书籍 ID")
    p_tfin.add_argument("--genre", default=None, help="题材 slug")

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
    p_pinj = add_leaf(proj_sub, "inject", "基于资产卡与项目上下文组装完整写作 System Prompt")
    p_pinj.add_argument("--voice", default=None, help="声线卡引用（如 voice:书名）")
    p_pinj.add_argument("--structure", default=None, help="结构卡引用")
    p_pinj.add_argument("--commercial", default=None, help="商业卡引用")
    p_pinj.add_argument("--genre-pack", dest="genre_pack", default=None, help="题材包引用")
    p_pinj.add_argument("--craft", default=None, help="笔法卡引用")
    p_pinj.add_argument("--distilled", default=None, help="蒸馏卡引用")
    p_pinj.add_argument("--prose-card", dest="prose_card", default=None, help="文风卡引用")
    p_pinj.add_argument("--project", default=None, help="关联写作项目名（自动注入上下文）")
    p_pinj.add_argument("--chapter-no", dest="chapter_no", type=int, default=None, help="目标章节号")
    p_pinj.add_argument("--task-outline", dest="task_outline", default=None, help="本章写作细纲/任务说明")
    p_pinj.add_argument("--save", action="store_true", help="将组装的 Prompt 保存到 prompts/ 目录")

    p_pgen = add_leaf(proj_sub, "generate", "双模式智能写章（有 API Key 走自动改写，无 Key 转交 Agent 直接撰稿）")
    p_pgen.add_argument("project", help="项目名")
    p_pgen.add_argument("chapter_no", type=int, help="章节序号")
    p_pgen.add_argument("--voice", required=True, help="声线卡引用（用于风格约束与打分）")
    p_pgen.add_argument("--task", required=True, help="本章剧情与写作任务说明")
    p_pgen.add_argument("--genre-pack", dest="genre_pack", default=None, help="可选题材包引用")
    p_pgen.add_argument("--novel-name", dest="novel_name", default=None, help="可选小说展示名")
    p_pgen.add_argument("--prompt", default=None, help="可选自定义 system prompt")
    p_pgen.add_argument("--words", type=int, default=None, help="目标字数")
    p_pgen.add_argument("--target-score", dest="target_score", type=int, default=None, help="目标一致性分")
    p_pgen.add_argument("--quality-target", dest="quality_target", type=int, default=None, help="目标质量分")
    p_pgen.add_argument("--mode", choices=["auto", "api", "agent"], default="auto",
                        help="执行模式：auto（默认，有 Key 用 API 否则转 Agent）/ api / agent")
    p_pgen.add_argument("--wait", action="store_true", help="走外部 API 时等待任务完成")
    p_pgen.add_argument("--poll-interval", type=float, default=1.0, help="轮询间隔秒数")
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
                          ("token", None), ("timeout", 60.0), ("quiet", False),
                          ("auto_serve", False)):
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

    if args.command == "shell":
        try:
            root = resolve_root(args)
            return run_shell(args, root)
        except CommandError as exc:
            print(f"终端工作台启动失败：{exc.message}", file=sys.stderr)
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
                             columns=["pillar", "name", "summary"])
    elif args.command == "mcp-config" and isinstance(data, dict):
        rendered = str(data.get("rendered") or "")
        if data.get("written_to"):
            rendered = f"{rendered}\n\n# 已写入: {data['written_to']}"
        table = rendered
    elif (args.command == "models"
          and (getattr(args, "models_action", None) or "list") == "list"
          and isinstance(data, dict)):
        table = render_table(data.get("models") or [],
                             columns=["id", "model_name", "protocol", "has_key", "ready"])
    elif (args.command == "models"
          and getattr(args, "models_action", None) == "presets"
          and isinstance(data, dict)):
        table = render_table(data.get("presets") or [],
                             columns=["id", "label", "protocol", "model_name", "api_key_env"])
    elif (args.command == "takeover"
          and getattr(args, "takeover_action", None) == "status"
          and isinstance(data, dict)):
        table = render_table(data.get("passes") or [],
                             columns=["pass_name", "label", "saved", "size_bytes"])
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
