"""兼容层：启动器的实现在 ``novel_desktop.launch``。

``python gui/launch.py``、``python -m gui.launch``、``Start.bat`` 与
``novel serve``（Agent CLI）都依赖这个入口，重构不能改路径。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _extra in (_ROOT, _ROOT / "packages" / "novel-core" / "src",
               _ROOT / "packages" / "novel-desktop" / "src"):
    if _extra.is_dir() and str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from novel_desktop import launch as _impl  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(_impl.main())
else:
    sys.modules[__name__] = _impl
