#!/usr/bin/env python3
"""从源码自动同步 desktop/backend/（禁止手工复制）。

同步内容：
- gui/ → desktop/backend/gui/（Python 后端，排除 __pycache__）
- scripts/ → desktop/backend/scripts/（引擎脚本）
- gui/web/dist/ → desktop/backend/gui/web/dist/（预构建前端）
- assets/、reports/ → desktop/backend/（内置数据，随首次启动迁移到用户目录；
  注意：严禁同步本机私有版权语料目录 corpus/，仅创建空目录占位）
- synonyms.json → desktop/backend/synonyms.json（跨书蒸馏同义词表）
- assets-manifest.json → desktop/backend/assets-manifest.json（内置资产版本清单）
- build/python-win/ → desktop/backend/python-win/（Windows embeddable Python；
  main.js 打包后 spawn resources/backend/python-win/python.exe，缺失则安装包
  启动即失败，因此缺失时直接报错退出，不静默跳过）
- packages/novel-core/src/、packages/novel-desktop/src/ → desktop/backend/packages/
  （2026-12-01 修：三包拆分后桥接层按 ROOT/packages/<pkg>/src 加 sys.path，
   不同步则安装版启动即 ModuleNotFoundError，用包内 embeddable python 实测确认）
- pyproject.toml → desktop/backend/pyproject.toml（项目根标记：config 与
  novel_desktop 都靠它定位 ROOT_DIR；缺失则 GUI_DIR/SCRIPTS_DIR 全指错）

用法：
  python3 desktop/sync_backend.py           同步 + 布局自检
  python3 desktop/sync_backend.py --check   只自检已有产物布局
（正式构建走 npm run dist，其 predist 会自动先跑 fetch-python-win.py 再跑本脚本）
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "desktop" / "backend"


def _fix_windows_console() -> None:
    """Windows 控制台默认编码（如 runner 的 cp1252）打不出中文会直接崩；
    启动时把 stdout/stderr 切到 UTF-8，保证任何 locale 下打印中文都不
    UnicodeEncodeError。非 Windows 下本就是 UTF-8，调用无影响。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


_fix_windows_console()


# 安装包排除：开发期文件，不随包发布。
# 背景（2026-09-29 安装包开箱审计）：云端构建的 exe 经 7z 解剖发现，
# gui/web/src（前端源码）、gui/web/e2e（Playwright 用例）、vite/eslint 等
# 配置文件、scripts/*_isolated.sh（开发期隔离脚本）都被打进了安装包。
# 安装版运行时只需要 gui/web/dist（预构建前端），这些纯属体积与源码暴露。
EXCLUDE_REL_DIRS = {
    Path("gui/web/src"),
    Path("gui/web/e2e"),
}
# 密钥文件绝不能进安装包：`sync_dir` 会把 config/ 整个复制进 backend/，
# 而 config/.secrets.bin 是本机 API 密钥的 DPAPI 密文。DPAPI 虽与本机用户
# 绑定、换机器解不开，但它仍不该出现在分发物里（一旦别人拿到同用户上下文
# 即可解密），且 scripts/llm_client.resolve_secrets_dir() 会回落到随包
# config/ 目录——等于制造第二真相源。安装版首次运行会迁移内置 config/ 到
# 用户数据目录，models.json 作为模板需要保留，密钥必须排除。
EXCLUDE_REL_FILES = {
    Path("config/.secrets.bin"),
    Path("config/.secrets.json"),
    Path("gui/web/package.json"),
    Path("gui/web/package-lock.json"),
    Path("gui/web/vite.config.ts"),
    Path("gui/web/tsconfig.json"),
    Path("gui/web/eslint.config.js"),
    Path("gui/web/playwright.config.ts"),
    Path("gui/web/postcss.config.js"),
    Path("gui/web/tailwind.config.ts"),
    Path("gui/web/.prettierrc.json"),
    Path("gui/web/.gitignore"),
    Path("gui/web/index.html"),  # vite 开发入口；运行时只 serves dist/index.html
    Path("scripts/e2e_isolated.sh"),
    Path("scripts/perf_isolated.sh"),
}

# prompts/generated/ 是**输出目录**（inject.py 与 writing_service 把生成的
# 写作 prompt 写到这里），属用户运行时数据，不该随包发布。
# 但 prompts/*.md（pass1_structure.md ~ pass5_craft.md、analysis-pipeline.md）
# 是**内置提示词模板**——pipeline.load_prompt 按 PROMPTS_DIR 读取它们来拼
# LLM 请求，缺了整条拆书链就跑不起来（见 ELE-01）。
EXCLUDE_REL_DIRS_FROM_PROMPTS = {Path("generated")}


def _excluded(rel_from_root: Path) -> bool:
    """rel_from_root 为相对仓库根的路径；命中排除表则不进安装包。"""
    if rel_from_root in EXCLUDE_REL_FILES:
        return True
    # 兜底：任何位置的密钥文件都不随包（含未来新增的 config/*.secrets*、
    # 旧版明文 .secrets.json）。显式表易漏，这里按文件名前缀再拦一次。
    if rel_from_root.name.startswith(".secrets"):
        return True
    return any(d in rel_from_root.parents for d in EXCLUDE_REL_DIRS)


#: 三包拆分后必须随包发布的运行时源码树（2026-12-01 修复）。
#:
#: 背景：S1/S2/S3a 把代码迁到 ``packages/*/src`` 后，``gui/launch.py`` 等桥接层
#: 按 ``ROOT/packages/<pkg>/src`` 往 sys.path 里加路径再 import novel_core /
#: novel_desktop。**本脚本当时没同步 packages/**，于是安装版一启动就
#: ``ModuleNotFoundError: No module named 'novel_desktop'``（用包内 embeddable
#: python 实跑复现，属实锤级发版阻塞）。
#:
#: 只同步 desktop 运行时真正需要的两个包：novel-cli 是给 Agent 用的纯 HTTP
#: 客户端，桌面端不依赖它，没必要占体积。
RUNTIME_PACKAGES: tuple[str, ...] = ("novel-core", "novel-desktop")


def _rel(p: Path) -> str:
    """尽量给出相对 ROOT 的展示路径；backend 在 ROOT 之外（测试临时目录）时回退绝对路径。"""
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def _required_bundle_files(backend: Path) -> list[Path]:
    """安装版启动**必须**存在的文件清单（用于 --check 与回归测试）。

    清单来自真实启动路径：electron ``main.js`` spawn
    ``backend/python-win/python.exe -u gui/launch.py``，而 launch 依次需要
    gui 桥接层、packages 三包源码、pyproject.toml 作为项目根标记、scripts、
    内置数据与预构建前端。
    """
    return [
        backend / "gui" / "launch.py",
        backend / "gui" / "web" / "dist" / "index.html",
        # 项目根标记（config._find_project_root / novel_desktop._find_repo_root
        # 都要求 pyproject.toml 与 gui|scripts 同在）
        backend / "pyproject.toml",
        backend / "scripts" / "write.py",
        backend / "packages" / "novel-core" / "src" / "novel_core" / "__init__.py",
        backend / "packages" / "novel-desktop" / "src" / "novel_desktop" / "__init__.py",
        backend / "config" / "models.json",
        backend / "assets-manifest.json",
        backend / "synonyms.json",
        backend / "prompts",
        backend / "samples",
        backend / "python-win" / "python.exe",
    ]


def check_layout(backend: Path, *, require_python_win: bool = True) -> int:
    """校验同步产物布局；缺任何关键文件都返回 1（打安装包前必须为零）。

    ``require_python_win=False`` 用于测试：临时同步会跳过几十 MB 的嵌入式
    解释器，此时不应把 python-win 缺失算作布局错误。
    """
    required = _required_bundle_files(backend)
    if not require_python_win:
        required = [p for p in required if "python-win" not in p.parts]
    missing = [p for p in required if not p.exists()]
    if missing:
        print("错误：打包产物缺少以下关键文件/目录：", file=sys.stderr)
        for p in missing:
            print(f"  - {_rel(p)}", file=sys.stderr)
        return 1
    print(f"布局自检通过：{_rel(backend)}（{len(required)} 项关键文件齐备）")
    return 0


def sync_dir(src: Path, dst: Path, label: str,
             exclude_rel_dirs: set[Path] | None = None) -> int:
    """同步目录，返回复制的文件数。

    Args:
        exclude_rel_dirs: 相对 **src** 的子目录（如 ``Path("generated")``），
            命中则跳过其下全部内容。用于排除输出目录等非随包内容。
    """
    if not src.exists():
        print(f"跳过 {label}：源不存在 {src}", file=sys.stderr)
        return 0
    if dst.exists():
        shutil.rmtree(dst)
    count = 0
    for item in src.rglob("*"):
        if "__pycache__" in item.parts:
            continue
        if "node_modules" in item.parts:
            continue
        if item.is_file():
            rel = item.relative_to(src)
            if _excluded(item.relative_to(ROOT)):
                continue
            if exclude_rel_dirs:
                try:
                    rel_to_src = item.relative_to(src)
                except ValueError:
                    rel_to_src = rel
                if any(d in rel_to_src.parents or d == rel_to_src
                       for d in exclude_rel_dirs):
                    continue
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            count += 1
    print(f"{label}：{count} 个文件 → {_rel(dst)}")
    return count


def sync_all(backend: Path | None = None, *, with_python_win: bool = True) -> int:
    """把运行时依赖同步到 ``desktop/backend``（默认目标），返回文件总数。

    ``backend`` 可指定到临时目录，供测试在隔离环境验证「安装版布局」，
    不必污染工作区。``with_python_win=False`` 跳过几十 MB 的嵌入式解释器，
    让测试只验证 Python/静态资源布局。
    """
    target = backend or BACKEND

    if not (ROOT / "gui" / "web" / "dist" / "index.html").exists():
        print("错误：gui/web/dist/ 未构建，请先跑 npm run build", file=sys.stderr)
        return 1

    total = 0
    total += sync_dir(ROOT / "gui", target / "gui", "gui/")
    # 三包源码（见 RUNTIME_PACKAGES 注释）——缺了安装版启动即崩
    for pkg in RUNTIME_PACKAGES:
        src = ROOT / "packages" / pkg / "src"
        if not src.is_dir():
            print(f"错误：{_rel(src)} 不存在（三包布局被破坏？）", file=sys.stderr)
            return 1
        total += sync_dir(src, target / "packages" / pkg / "src", f"packages/{pkg}/src/")
    # 项目根标记：config._find_project_root 要求 pyproject.toml 与 gui/ 同在；
    # novel_desktop._find_repo_root 要求 pyproject.toml 与 scripts/ 同在。
    # 打包布局里没有它就找不到项目根 → GUI_DIR / SCRIPTS_DIR 全指错。
    pyproject = ROOT / "pyproject.toml"
    if pyproject.is_file():
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pyproject, target / "pyproject.toml")
        print(f"pyproject.toml → {_rel(target / 'pyproject.toml')}")
        total += 1
    else:
        print(f"错误：{_rel(pyproject)} 不存在", file=sys.stderr)
        return 1
    total += sync_dir(ROOT / "scripts", target / "scripts", "scripts/")
    # 模型配置：repo 根 config/ -> backend/config/（config.py 注释"随包发布"，
    # asset_index._model_configured 按 CONFIG_DIR 实时读取；漏同步则安装版
    # 永远显示"未配置模型"。2026-09-29 安装包开箱审计发现缺失，补上）
    total += sync_dir(ROOT / "config", target / "config", "config/")
    # 内置数据资产：repo 根 assets/ -> backend/assets/（首次启动迁移到用户目录）
    total += sync_dir(ROOT / "assets", target / "assets", "assets/")
    # 安全红线（版权隔离）：corpus/ 在开发机本地可能包含受版权保护的小说原文，
    # 严禁随安装包打包分发（仅保留空目录壳，示例语料统一走下方原创 samples/）。
    backend_corpus = target / "corpus"
    if backend_corpus.exists():
        shutil.rmtree(backend_corpus)
    backend_corpus.mkdir(parents=True, exist_ok=True)
    total += sync_dir(ROOT / "reports", target / "reports", "reports/")
    # 跨书蒸馏同义词表：distill_core.SYNONYMS_PATH 按项目根读取 synonyms.json
    synonyms = ROOT / "synonyms.json"
    if synonyms.is_file():
        shutil.copy2(synonyms, target / "synonyms.json")
        print(f"synonyms.json → {_rel(target / 'synonyms.json')}")
        total += 1
    # 内置提示词模板：repo 根 prompts/*.md -> backend/prompts/
    # （pipeline.load_prompt 按 PROMPTS_DIR 读取 pass1~pass5 模板拼 LLM 请求。
    #  2026-10-13 审计 ELE-01 发现此前**完全没同步**：装机版的「拆书」/「分析」
    #  一调用 load_prompt 就 FileNotFoundError，核心功能 100% 失败。
    #  注意排除 prompts/generated/——那是运行时输出目录，非随包内容。）
    total += sync_dir(ROOT / "prompts", target / "prompts", "prompts/",
                      exclude_rel_dirs=EXCLUDE_REL_DIRS_FROM_PROMPTS)
    # 内置示例语料：repo 根 samples/ -> backend/samples/
    # （gui/router._samples_dir() 按 GUI_DIR 的父目录找 samples/，供新手
    #  一键导入试手。2026-10-13 审计 ELE-02 发现此前未同步——「一键导入示例」
    #  静默变成空列表，用户以为功能坏了。原创内容，可安全随包发布。）
    total += sync_dir(ROOT / "samples", target / "samples", "samples/")
    # 内置资产版本清单：repo 根 assets-manifest.json -> backend/assets-manifest.json
    # （builtin_sync.load_manifest 按 ROOT_DIR 实时读取；缺失则降级为旧行为，
    #  但会丢失"官方旧版可升级"分类，因此打包必须携带）
    manifest = ROOT / "assets-manifest.json"
    if manifest.is_file():
        shutil.copy2(manifest, target / "assets-manifest.json")
        print(f"assets-manifest.json → {_rel(target / 'assets-manifest.json')}")
        total += 1
    else:
        print("警告：assets-manifest.json 不存在（请先跑 python -m gui.builtin_sync --write-manifest）",
              file=sys.stderr)
    # dist 已在 gui/ 同步中包含，单独确认
    dist = target / "gui" / "web" / "dist" / "index.html"
    if not dist.exists():
        print(f"错误：dist 未同步到 {dist}", file=sys.stderr)
        return 1
    # Windows embeddable Python：build/python-win/ -> backend/python-win/
    # （main.js 打包后 spawn resources/backend/python-win/python.exe；缺失则
    #  安装包启动即报"后端服务未能启动"，必须 fail fast，不能静默跳过）
    if with_python_win:
        pywin = ROOT / "desktop" / "build" / "python-win"
        if not (pywin / "python.exe").is_file():
            print(f"错误：{(pywin / 'python.exe')} 不存在；"
                  "请先跑 python desktop/fetch-python-win.py", file=sys.stderr)
            return 1
        total += sync_dir(pywin, target / "python-win", "python-win/")

    print(f"同步完成，共 {total} 个文件")
    # 同步完立刻自检布局：缺关键文件在这里就失败，而不是等用户装完才发现白屏
    return check_layout(target, require_python_win=with_python_win)


def main(argv: list[str] | None = None) -> int:
    """CLI：默认执行同步；``--check`` 只校验现有产物布局（不发版也能验证）。"""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--check" in args:
        return check_layout(BACKEND)
    if "--no-python-win" in args:
        return sync_all(with_python_win=False)
    return sync_all()


if __name__ == "__main__":
    sys.exit(main())
