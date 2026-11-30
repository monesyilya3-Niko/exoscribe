"""novel-lab GUI 桥接层包标记。

本包是 CLI 的可视化外壳：同进程 import scripts/ 模块，用标准库 http.server
起本地服务，前端（Vite+React）静态托管。后端严格遵守「纯标准库零第三方依赖」铁律。

2026-11-30 双产品线拆分（S2）
-----------------------------
内核模块已分批迁往 ``packages/novel-core/src/novel_core/``。为了让现有
**177 处 ``gui.xxx`` 引用**（gui 内部、tests、scripts）零改动继续工作，这里
把已迁移的模块注册成 ``gui`` 的别名：

    sys.modules["gui.config"] = novel_core.config

这样 ``from gui import config`` 与 ``from novel_core import config`` 拿到的是
**同一个模块对象**——不会出现「两份模块、两套全局状态」的隐蔽 bug。
新增迁移模块时，只需往 ``_CORE_MODULES`` 里加名字。
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

__version__ = "1.3.1"

#: 已迁入 novel-core 的模块名（相对于包根）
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


def _ensure_core_on_path() -> None:
    """开发态（未安装）时把 packages/novel-core/src 加进 sys.path。"""
    src = Path(__file__).resolve().parent.parent / "packages" / "novel-core" / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))


_ensure_core_on_path()


def _register_core_aliases() -> None:
    for name in _CORE_MODULES:
        module = importlib.import_module(f"novel_core.{name}")
        sys.modules[f"{__name__}.{name}"] = module
        globals()[name] = module


_register_core_aliases()
