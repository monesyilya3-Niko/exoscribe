"""兼容层：路由表的实现在 ``novel_desktop.router``。

被 import 时把自身换成桌面端模块对象，保证 ``gui.router is novel_desktop.router``
（否则会出现两份 ROUTES 表、两套 logger，patch 一个另一个不生效）。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _extra in (_ROOT, _ROOT / "packages" / "novel-core" / "src",
               _ROOT / "packages" / "novel-desktop" / "src"):
    if _extra.is_dir() and str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from novel_desktop import router as _impl  # noqa: E402

sys.modules[__name__] = _impl
