"""novel-core：暮冬念春的内核（数据层 / 服务层 / 引擎适配）。

设计见 ``docs/ARCHITECTURE_dual_product.md``。硬约束：

* 本包**不得** import ``gui``（桌面桥接层）、``novel_desktop``（桌面壳）
  或 ``novel_cli``（终端端）
* 本包**零第三方依赖**，只允许标准库与本仓 ``scripts/`` 模块

便利导出
--------
``ROOT_DIR`` / ``config`` / ``db`` 在此直接暴露，便于消费方写
``from novel_core import ROOT_DIR`` 而不必关心子模块层级。
"""
from __future__ import annotations

__version__ = "1.3.1"

from . import (
    config,  # noqa: E402
    db,  # noqa: E402
)
from .config import ROOT_DIR  # noqa: E402

__all__ = ["ROOT_DIR", "__version__", "config", "db"]
