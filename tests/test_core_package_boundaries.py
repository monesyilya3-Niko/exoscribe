"""双产品线拆分 S2：内核包 ``novel_core`` 的边界与别名一致性守卫。

为什么必须有这一组
------------------
S2 把 ``config`` / ``logging_setup`` / ``db`` 搬进了
``packages/novel-core/src/novel_core/``，同时让 ``gui.config`` 等名字通过
``sys.modules`` 别名指回同一份模块对象。

这里最危险的失败模式是**同一模块被加载成两份**：
``gui.config`` 与 ``novel_core.config`` 各是一个模块对象 → 两套全局状态。
表现为：测试 patch 了 ``gui.config.STATE_ROOT``，而内核代码读的是
``novel_core.config.STATE_ROOT`` —— 隔离失效、数据写进用户真实目录，
而且**测试多半还是绿的**。所以必须显式钉死「是同一个对象」。

另两条边界：
- 内核不得反向 import 桌面端（``gui``）或终端端（``novel_cli``）
- 内核仍必须零第三方依赖
"""
from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CORE_SRC = ROOT / "packages" / "novel-core" / "src" / "novel_core"
# 两个包都必须能独立 import：不能依赖「先 import gui 才把 core 加进 sys.path」，
# 否则 ruff 把方法内 import 按字母序重排（novel_core 在 gui 前）就会直接炸。
CORE_PKG_ROOT = CORE_SRC.parent
if str(CORE_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_PKG_ROOT))

#: 已迁入内核的模块
MIGRATED = ("config", "logging_setup", "db", "poison_checker", "sse", "state_store")


class TestCoreAliasIdentity(unittest.TestCase):
    def test_gui_and_core_are_the_same_module_object(self):
        import novel_core

        import gui

        for name in MIGRATED:
            gui_mod = getattr(gui, name)
            core_mod = getattr(novel_core, name)
            self.assertIs(
                gui_mod, core_mod,
                f"gui.{name} 与 novel_core.{name} 不是同一个模块对象——"
                "会出现两份全局状态（patch 一个、另一个不受影响）")
            self.assertIs(
                sys.modules[f"gui.{name}"], sys.modules[f"novel_core.{name}"],
                f"sys.modules 里 gui.{name} 与 novel_core.{name} 指向不同对象")

    def test_patching_via_gui_is_visible_via_core(self):
        """反向验证：通过 gui 改属性，内核必须看得到（同一对象才有此性质）。"""
        import novel_core

        import gui

        original = novel_core.config.STATE_ROOT
        try:
            gui.config.STATE_ROOT = Path("/tmp/alias-probe")  # noqa: S108 - 仅内存值
            self.assertEqual(novel_core.config.STATE_ROOT, Path("/tmp/alias-probe"))
        finally:
            gui.config.STATE_ROOT = original
        self.assertEqual(novel_core.config.STATE_ROOT, original)

    def test_importing_core_first_then_gui_still_single_object(self):
        """导入顺序不该影响同一性（否则测试顺序一变就翻车）。"""
        code = (
            "import novel_core.config as a\n"
            "import gui.config as b\n"
            "import sys\n"
            "print(a is b)\n"
        )
        import subprocess

        env = dict(
            __import__("os").environ,
            PYTHONPATH=str(CORE_SRC.parent) + __import__("os").pathsep
            + __import__("os").environ.get("PYTHONPATH", ""),
        )
        out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])
        self.assertEqual(out.stdout.strip().splitlines()[-1], "True",
                         "先 import 内核再 import gui 时变成了两份模块")


class TestCorePathDiscovery(unittest.TestCase):
    def test_root_dir_points_at_project_root(self):
        """config 搬走后 ROOT_DIR 不能错位（否则所有数据路径全错）。"""
        from gui import config

        self.assertTrue((config.ROOT_DIR / "pyproject.toml").is_file(),
                        f"ROOT_DIR={config.ROOT_DIR} 不是项目根")
        self.assertTrue(config.ROOT_DIR.name == ROOT.name)
        # GUI_DIR 必须由 ROOT_DIR 推导，且指向真实的 gui/
        self.assertEqual(config.GUI_DIR, config.ROOT_DIR / "gui")
        self.assertTrue((config.GUI_DIR / "web").is_dir())
        self.assertEqual(config.WEB_DIR, config.GUI_DIR / "web")

    def test_migrations_live_with_the_core(self):
        """db.py 用同目录的 migrations/ 建库，搬迁必须带上它。"""
        from gui import db

        migrations = Path(db.__file__).parent / "migrations"
        self.assertTrue(migrations.is_dir(), f"内核包缺少 migrations/：{migrations}")
        sqls = sorted(p.name for p in migrations.glob("*.sql"))
        self.assertGreaterEqual(len(sqls), 5, f"迁移文件不齐：{sqls}")

    def test_apply_migrations_works_from_core(self):
        import tempfile

        sys.path.insert(0, str(ROOT / "tests"))
        import _isolation

        from gui import db

        tmp = Path(tempfile.mkdtemp(prefix="core_mig_"))
        ctx = _isolation.isolate_paths(tmp)
        ctx.__enter__()
        try:
            db.init_schema()
            applied = db.apply_migrations()
            self.assertTrue(applied, "从内核包执行的迁移没有落库")
            names = {r[0] for r in db.get_conn().execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("essence_books", names, "0003 迁移未生效")
        finally:
            db.close()
            ctx.__exit__(None, None, None)
            __import__("shutil").rmtree(tmp, ignore_errors=True)


class TestCoreBoundaries(unittest.TestCase):
    def _iter_core_files(self):
        return sorted(p for p in CORE_SRC.rglob("*.py") if "__pycache__" not in p.parts)

    def test_core_does_not_import_desktop_or_cli(self):
        """依赖方向硬约束：core 不得反向依赖 gui / novel_cli。"""
        offenders: list[str] = []
        for path in self._iter_core_files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for name in names:
                    if name == "gui" or name.startswith("gui.") or \
                            name == "novel_cli" or name.startswith("novel_cli."):
                        offenders.append(f"{path.name}: {name}")
        self.assertEqual(offenders, [], f"内核反向依赖了外壳：{offenders}")

    def test_core_is_stdlib_only(self):
        """内核零第三方依赖（延续项目铁律）。

        例外仅限**本仓自有模块**：``scripts/`` 下的项目代码（engine_adapter 通过
        sys.path 以扁平名 import 它们，这是既有设计），以及包内相对导入。
        """
        scripts_dir = ROOT / "scripts"
        local_scripts = ({p.stem for p in scripts_dir.glob("*.py")}
                         if scripts_dir.is_dir() else set())
        allowed = set(sys.stdlib_module_names) | {"novel_core", "scripts"} | local_scripts
        offenders: list[str] = []
        for path in self._iter_core_files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:  # 相对导入：包内
                        continue
                    if node.module:
                        names = [node.module.split(".")[0]]
                for name in names:
                    if name and name not in allowed:
                        offenders.append(f"{path.name}: {name}")
        self.assertEqual(sorted(set(offenders)), [],
                         f"内核引入了第三方依赖：{sorted(set(offenders))}")

    def test_gui_init_declares_all_migrated_modules(self):
        """别名表必须覆盖所有已搬迁模块（漏一个就两份状态）。

        例外：gui/ 下存在**物理兼容层**的模块（如 ``gui/migrate.py``——
        它是 ``python -m gui.migrate`` 的入口，自带「导入即替换为内核模块」
        逻辑）。这类模块自己保证同一性，不必进别名表。
        """
        init_src = (ROOT / "gui" / "__init__.py").read_text(encoding="utf-8")
        match = re.search(r"_CORE_MODULES[^=]*=\s*\((.*?)\)", init_src, re.S)
        self.assertIsNotNone(match, "gui/__init__.py 不再声明 _CORE_MODULES")
        declared = set(re.findall(r"\"([a-z_]+)\"", match.group(1)))
        on_disk = {p.stem for p in CORE_SRC.glob("*.py") if p.stem != "__init__"}
        shims = {name for name in on_disk if (ROOT / "gui" / f"{name}.py").is_file()}
        self.assertEqual(
            declared, on_disk - shims,
            f"别名表与磁盘上的内核模块不一致：缺 {on_disk - shims - declared}，"
            f"多 {declared - (on_disk - shims)}")


if __name__ == "__main__":
    unittest.main()
