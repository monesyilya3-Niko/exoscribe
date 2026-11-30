"""novel-core：暮冬念春的内核（数据层 / 服务层 / 引擎适配）。

设计见 ``docs/ARCHITECTURE_dual_product.md``。硬约束：

* 本包**不得** import ``gui``（桌面端）或 ``novel_cli``（终端端）
* 本包**零第三方依赖**，只允许标准库

迁移进度
--------
2026-11-30 S2 起步：``config`` / ``logging_setup`` / ``db`` 已迁入，
``gui`` 侧通过模块别名继续以 ``gui.xxx`` 访问（同一份模块对象，
不会出现两份状态）。其余模块按批次迁入。
"""

from __future__ import annotations

__version__ = "1.3.1"

__all__ = ["config", "db", "logging_setup"]
