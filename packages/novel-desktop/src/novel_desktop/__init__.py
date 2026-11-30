"""novel-desktop：暮冬念春的桌面端外壳（HTTP 服务 + 路由 + 启动器）。

设计见 ``docs/ARCHITECTURE_dual_product.md``。依赖方向：

    novel_desktop ──► novel_core        （允许）
    novel_desktop ──► novel_cli         （禁止）
    novel_core    ──► novel_desktop     （禁止）

本包只负责「把内核暴露成本地 HTTP + 托管前端静态资源」，不含业务逻辑。

路径引导
--------
本包位于 ``packages/novel-desktop/src/novel_desktop/``，深度与旧的 ``gui/``
不同，因此**不能**再用 ``Path(__file__).parent.parent`` 推项目根（S2 在
config 上踩过同样的坑）。这里统一在包导入时定位仓库根并补 sys.path，
其余模块直接 ``import novel_desktop`` 即可。
"""
from __future__ import annotations

import sys
from pathlib import Path

__version__ = "1.3.1"


def _find_repo_root(start: Path) -> Path | None:
    for parent in [start, *start.parents]:
        if (parent / "pyproject.toml").is_file() and (parent / "scripts").is_dir():
            return parent
    return None


_HERE = Path(__file__).resolve().parent
REPO_ROOT = _find_repo_root(_HERE)

if REPO_ROOT is not None:
    for extra in (REPO_ROOT, REPO_ROOT / "packages" / "novel-core" / "src"):
        if extra.is_dir() and str(extra) not in sys.path:
            sys.path.insert(0, str(extra))

__all__ = ["REPO_ROOT", "__version__"]
