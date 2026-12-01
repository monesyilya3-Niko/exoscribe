"""安装版打包布局的可验证守卫（2026-12-01）。

背景（实锤发版阻塞）
------------------
三包拆分（S1/S2/S3a）把代码迁到 ``packages/*/src`` 后，``gui/launch.py`` 等
桥接层改为按 ``ROOT/packages/<pkg>/src`` 加 sys.path 再 import novel_core /
novel_desktop。但 ``desktop/sync_backend.py`` **仍只同步 gui/ 与 scripts/**，
于是用包里自带的 embeddable python 从 ``desktop/backend`` 启动时：

    File "backend/gui/launch.py", line 17, in <module>
    from novel_desktop import launch as _impl
    ModuleNotFoundError: No module named 'novel_desktop'

安装版会当场起不来（Electron 只会显示"后端服务未能启动"）。同一类问题还有
``pyproject.toml``：``config._find_project_root`` 与 ``novel_desktop._find_repo_root``
都要求它与 gui|scripts 同目录，缺了就找不到项目根，GUI_DIR/SCRIPTS_DIR 全部指错。

本组守卫直接**验证产物**而不是读源码：
1. 把运行时依赖同步到临时目录（跳过几十 MB 的嵌入式解释器）
2. 断言 ``_required_bundle_files`` 里除 python-win 外全部存在
3. 用**子进程**在临时目录里 ``import gui.launch`` —— 这正是安装版的导入路径，
   当年那条 ModuleNotFoundError 会被立刻复现
4. 断言 config.ROOT_DIR 解析到临时 backend（项目根标记有效）
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DESKTOP = ROOT / "desktop"
if str(DESKTOP) not in sys.path:
    sys.path.insert(0, str(DESKTOP))

import sync_backend  # noqa: E402


class TestPackagingLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="pkg_layout_")
        cls.backend = Path(cls._tmp.name) / "backend"
        rc = sync_backend.sync_all(cls.backend, with_python_win=False)
        if rc != 0:
            raise AssertionError("sync_all 失败，无法继续验证布局")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_runtime_packages_declared(self):
        """两个运行时包必须都在同步清单里（防止以后拆包时漏掉）。"""
        self.assertIn("novel-core", sync_backend.RUNTIME_PACKAGES)
        self.assertIn("novel-desktop", sync_backend.RUNTIME_PACKAGES)

    def test_required_files_exist(self):
        missing = [
            p for p in sync_backend._required_bundle_files(self.backend)
            # 临时同步跳过了嵌入式解释器；正式打包由 check_layout 一并校验
            if "python-win" not in p.parts and not p.exists()
        ]
        self.assertEqual(missing, [], f"打包产物缺少关键文件：{missing}")

    def test_project_root_marker_works(self):
        """config.ROOT_DIR 必须解析到 backend —— 否则静态资源/脚本路径全错。"""
        code = (
            "import sys; sys.path.insert(0, 'packages/novel-core/src');"
            "from novel_core import config;"
            "print(config.ROOT_DIR.resolve());"
            "print(config.GUI_DIR.is_dir());"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=self.backend,
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(proc.returncode, 0, f"子进程失败：{proc.stderr[-800:]}")
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(Path(lines[0]).resolve(), self.backend.resolve(),
                         "ROOT_DIR 未解析到安装版 backend")
        self.assertEqual(lines[1].strip(), "True", "GUI_DIR 不存在")

    def test_import_gui_launch_in_packaged_layout(self):
        """安装版导入路径：子进程里 import gui.launch 必须成功。

        这是当年 ModuleNotFoundError 的直接复现路径。
        """
        code = (
            "import sys;"
            "sys.path.insert(0, '.');"
            "import gui.launch;"
            "print('import-ok');"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=self.backend,
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(
            proc.returncode, 0,
            "安装版无法 import gui.launch（打包缺 packages/ 或项目根标记？）："
            f"{proc.stderr[-1200:]}")
        self.assertIn("import-ok", proc.stdout)

    def test_no_private_corpus_in_bundle(self):
        """版权红线：corpus/ 只允许空目录壳，绝不能带正文。"""
        corpus = self.backend / "corpus"
        self.assertTrue(corpus.is_dir(), "corpus 占位目录缺失")
        files = [p for p in corpus.rglob("*") if p.is_file()]
        self.assertEqual(files, [], f"安装包混入了 corpus 正文：{files[:5]}")


if __name__ == "__main__":
    unittest.main()
