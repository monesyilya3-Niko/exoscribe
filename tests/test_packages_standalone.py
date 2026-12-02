"""三包在**没有 gui 桥接层**时的独立可用性（S2/S3 硬要求）。

为什么必须用子进程测：包能不能 import，取决于 sys.path 与环境，
在当前进程里测会受前面测试影响（同一解释器里 gui 早已 import 过）。
只有干净子进程 + 只给 packages/*/src 才能证明「三包真的独立」。
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_PATHS = [
    ROOT / "packages" / "novel-core" / "src",
    ROOT / "packages" / "novel-desktop" / "src",
    ROOT / "packages" / "novel-cli" / "src",
]


def _env_only_packages() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "XUAN_DATA_DIR", "NOVEL_LAB_DATA_DIR", "EXOSCRIBE_DATA_DIR")}
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in PKG_PATHS if p.is_dir())
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run(code: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], cwd=str(cwd or ROOT),
                          env=_env_only_packages(), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=180)


class TestPackagesImportStandalone(unittest.TestCase):
    def test_core_imports_without_gui(self):
        expected_root = str(ROOT.resolve())
        proc = _run(
            "from pathlib import Path;"
            "import sys;"
            "import novel_core;"
            "from novel_core import config, db;"
            "assert 'gui' not in sys.modules, '导入内核时把 gui 也拖进来了';"
            f"assert config.ROOT_DIR.resolve() == Path({expected_root!r}), config.ROOT_DIR;"
            "print('ok')")
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertIn("ok", proc.stdout)

    def test_desktop_imports_and_launches_without_gui(self):
        proc = _run(
            "import sys;"
            "import novel_desktop;"
            "from novel_desktop import router, server, launch;"
            "assert 'gui' not in sys.modules, '桌面壳不该依赖 gui 桥接层';"
            "assert len(router.ROUTES) > 50;"
            "print('ok')")
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        self.assertIn("ok", proc.stdout)

    def test_desktop_check_mode_runs(self):
        """``python -m novel_desktop.launch --check`` 是最小可运行性证据。"""
        proc = subprocess.run(
            [sys.executable, "-m", "novel_desktop.launch", "--check"],
            cwd=str(ROOT), env=_env_only_packages(), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        self.assertIn("[check] import novel_desktop.server", proc.stdout)

    def test_cli_imports_without_desktop(self):
        proc = _run(
            "import sys;"
            "import novel_cli;"
            "assert 'novel_desktop' not in sys.modules, 'Agent 端不该 import 桌面壳';"
            "print('ok')")
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])


class TestCliLauncherPreference(unittest.TestCase):
    """Agent 端起服务时应优先用 novel_desktop，而不是兼容层 gui。"""

    def test_prefers_novel_desktop_entry(self):
        sys.path.insert(0, str(ROOT / "packages" / "novel-cli" / "src"))
        from novel_cli import commands

        args = commands._desktop_launch_args(ROOT)
        self.assertIsNotNone(args)
        self.assertIn("novel_desktop.launch", " ".join(args),
                      f"应优先桌面壳自身入口，实际：{args}")

    def test_falls_back_to_gui_when_packages_missing(self):
        sys.path.insert(0, str(ROOT / "packages" / "novel-cli" / "src"))
        import tempfile

        from novel_cli import commands

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp)
            (fake / "gui").mkdir()
            (fake / "gui" / "launch.py").write_text("# shim\n", encoding="utf-8")
            args = commands._desktop_launch_args(fake)
        self.assertIsNotNone(args)
        self.assertIn("gui.launch", " ".join(args))

    def test_repo_root_detection_accepts_new_layout(self):
        sys.path.insert(0, str(ROOT / "packages" / "novel-cli" / "src"))
        from novel_cli import commands

        self.assertEqual(commands.find_repo_root(ROOT), ROOT)


if __name__ == "__main__":
    unittest.main()
