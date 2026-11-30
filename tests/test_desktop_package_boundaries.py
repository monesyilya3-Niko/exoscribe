"""双产品线拆分 S3：桌面壳 ``novel_desktop`` 的边界守卫。

S3 把 ``server`` / ``router`` / ``launch`` 迁入
``packages/novel-desktop/src/novel_desktop/``，``gui/`` 变成薄桥接层，
用三个物理兼容层（gui/server.py 等）保证既有命令仍可用：

    python gui/launch.py / python -m gui.launch / python gui/server.py

守卫三件事：
1. 兼容层之后 ``gui.X is novel_desktop.X``（不是两份模块）
2. 依赖方向：桌面壳可以依赖内核，内核**不得**依赖桌面壳
3. 桌面壳同样零第三方依赖
"""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DESKTOP_SRC = ROOT / "packages" / "novel-desktop" / "src" / "novel_desktop"
CORE_SRC = ROOT / "packages" / "novel-core" / "src" / "novel_core"
for extra in (DESKTOP_SRC.parent, CORE_SRC.parent):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

DESKTOP_MODULES = ("server", "router", "launch")


class TestDesktopAliasIdentity(unittest.TestCase):
    def test_gui_and_desktop_are_the_same_module_object(self):
        import importlib

        import novel_desktop

        import gui

        for name in DESKTOP_MODULES:
            # 桌面壳不做预注册（否则 python -m gui.launch 会拿不到匹配 loader），
            # 因此先显式 import 兼容层，让它完成自我替换。
            importlib.import_module(f"gui.{name}")
            self.assertIs(
                getattr(gui, name), getattr(novel_desktop, name),
                f"gui.{name} 与 novel_desktop.{name} 不是同一对象——"
                "会出现两份状态（如两套 ROUTES 表、两个 logger）")
            self.assertIs(sys.modules[f"gui.{name}"], sys.modules[f"novel_desktop.{name}"])

    def test_legacy_entrypoints_still_delegate(self):
        """兼容层必须能直接执行（Start.bat / 文档命令依赖）。"""
        for path in ("gui/launch.py", "gui/server.py"):
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertIn("novel_desktop", text,
                          f"{path} 不再是兼容层——旧命令会失效")
            self.assertIn("__main__", text, f"{path} 缺少脚本执行分支")

    def test_routes_table_is_not_duplicated(self):
        """两份 ROUTES 会让 API 行为分叉，必须只有一份。"""
        import novel_desktop.router

        import gui.router

        self.assertIs(gui.router.ROUTES, novel_desktop.router.ROUTES)
        self.assertGreater(len(novel_desktop.router.ROUTES), 50)


class TestDependencyDirection(unittest.TestCase):
    def _imports(self, path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
        return names

    def test_core_does_not_import_desktop(self):
        offenders = [
            f"{p.name}: {n}"
            for p in sorted(CORE_SRC.glob("*.py"))
            for n in self._imports(p)
            if n in ("novel_desktop", "novel_cli")
        ]
        self.assertEqual(offenders, [], f"内核反向依赖了外壳：{offenders}")

    def test_desktop_does_not_import_cli(self):
        offenders = [
            f"{p.name}: {n}"
            for p in sorted(DESKTOP_SRC.glob("*.py"))
            for n in self._imports(p)
            if n == "novel_cli"
        ]
        self.assertEqual(offenders, [], f"桌面端依赖了终端端：{offenders}")

    def test_desktop_is_stdlib_only(self):
        scripts = ROOT / "scripts"
        local_scripts = {p.stem for p in scripts.glob("*.py")} if scripts.is_dir() else set()
        allowed = (set(sys.stdlib_module_names)
                   | {"novel_core", "novel_desktop", "scripts"} | local_scripts)
        offenders = [
            f"{p.name}: {n}"
            for p in sorted(DESKTOP_SRC.glob("*.py"))
            for n in self._imports(p)
            if n and n not in allowed
        ]
        self.assertEqual(offenders, [], f"桌面壳引入了非本仓依赖：{offenders}")


if __name__ == "__main__":
    unittest.main()
