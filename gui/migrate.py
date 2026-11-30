"""兼容层：迁移 CLI 的实际实现在 ``novel_core.migrate``。

为什么需要这个文件
------------------
双产品线拆分（S2）把 migrate 迁入了内核，但 ``python -m gui.migrate --rollback``
是**已经写进软件界面**的命令（系统页「需要回滚时执行」），也出现在
AGENTS/README 与历史操作记录里。重构不能让它失效。

两个分支各司其职：
- 作为脚本执行（``python -m gui.migrate``）→ 直接调用内核 main()
- 被 import → 把 sys.modules 里的自己换成内核模块，

       import gui.migrate is novel_core.migrate   # True，只有一份状态

（早期写法在两个分支里都做自我替换，导致 runpy 拿到的是替换后的对象，
主逻辑不执行、退出码却是 0——静默空跑，比报错更糟。）
"""
from __future__ import annotations

import sys

from novel_core import migrate as _core

if __name__ == "__main__":
    raise SystemExit(_core.main())
else:
    sys.modules[__name__] = _core
