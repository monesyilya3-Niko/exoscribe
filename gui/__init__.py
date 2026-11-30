"""novel-lab GUI 桥接层包标记（双产品线拆分后的兼容桥）。

本包原先是「后端 + HTTP 服务 + 前端」的整体，2026-11-30 按
``docs/ARCHITECTURE_dual_product.md`` 拆成三层：

    packages/novel-core/     内核：数据/服务/引擎（27 个模块）
    packages/novel-desktop/  桌面壳：server / router / launch
    gui/                     本桥接层 + 前端静态资源（gui/web）

为了让全仓 **200+ 处 ``gui.xxx`` 引用**（gui 内部、tests、scripts、启动脚本）
零改动继续工作，这里把已迁出的模块注册成别名：

    sys.modules["gui.config"] = novel_core.config
    sys.modules["gui.server"] = novel_desktop.server

于是 ``from gui import config`` 与 ``from novel_core import config`` 拿到的是
**同一个模块对象**——不会出现「两份模块、两套全局状态」的隐蔽 bug
（那会导致 patch 一个、另一个不生效，隔离失效且测试仍是绿的）。

新增迁出模块时，往 ``_CORE_MODULES`` / ``_DESKTOP_MODULES`` 里加名字即可。
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

__version__ = "1.3.1"

#: 已迁入 novel-core 的模块名
_CORE_MODULES: tuple[str, ...] = (
    "config",
    "logging_setup",
    "db",
    "proc",
    "sse",
    "state_store",
    "poison_checker",
    "text_access",
    "engine_adapter",
    "name_generator",
    "system_service",
    "platform_service",
    "style_service",
    "quality_service",
    "deslop_service",
    "model_service",
    "writing_extra",
    "writing_service",
    "essence_service",
    "auto_backup",
    "builtin_sync",
    "asset_index",
    "advanced_service",
    "services",
    "admin",
)

#: 已迁入 novel-desktop 的模块名
_DESKTOP_MODULES: tuple[str, ...] = ("server", "router", "launch")


def _ensure_packages_on_path() -> None:
    """开发态（未安装）时把 packages/*/src 加进 sys.path。"""
    base = Path(__file__).resolve().parent.parent / "packages"
    for pkg in ("novel-core", "novel-desktop"):
        src = base / pkg / "src"
        if src.is_dir() and str(src) not in sys.path:
            sys.path.insert(0, str(src))


_ensure_packages_on_path()


def _register_aliases(module_names: tuple[str, ...], package: str) -> None:
    for name in module_names:
        module = importlib.import_module(f"{package}.{name}")
        sys.modules[f"{__name__}.{name}"] = module
        globals()[name] = module


_register_aliases(_CORE_MODULES, "novel_core")

# 桌面壳**不预注册**：server / router / launch 在 gui/ 下各有一个物理兼容层，
# 它们在被 import 时把 sys.modules 里的自己换成 novel_desktop 模块。
# 若在这里预注册，``python -m gui.launch`` 会让 runpy 拿不到匹配的 loader
# （实测报 "loader for novel_desktop.launch cannot handle gui.launch"），
# 而这两个入口是 Start.bat / novel serve / 文档里的既有命令。
