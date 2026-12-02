"""novel-cli：暮冬念春的 Agent 终端入口。

设计见 ``docs/ARCHITECTURE_dual_product.md``：
- 与桌面版共用同一份数据（``%LOCALAPPDATA%\\暮冬念春``）
- 通过常驻 HTTP 服务调用内核，不直接碰 SQLite
- 面向 Agent：统一 JSON 信封 + 明确退出码
"""

__version__ = "1.4.0"
