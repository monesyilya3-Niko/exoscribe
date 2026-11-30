"""兼容层：HTTP 服务的实现在 ``novel_desktop.server``。

``python gui/server.py``（直接执行）与 ``python -m gui.server`` 是既有用法，
重构不能让它失效——同 ``gui/migrate.py`` 的双分支策略：

- 作为脚本执行 → 引导 sys.path 后调用桌面端 main()
- 被 import → 把 sys.modules 里的自己换成桌面端模块（同一对象）
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _extra in (_ROOT, _ROOT / "packages" / "novel-core" / "src",
               _ROOT / "packages" / "novel-desktop" / "src"):
    if _extra.is_dir() and str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from novel_desktop import server as _impl  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(_impl.main())
else:
    sys.modules[__name__] = _impl
