"""前端目录解析必须「布局无关」（为 S3b / 打包环境铺路）。

背景
----
``gui/web`` 目前既是源码目录也是打包源：``desktop/sync_backend.py`` 把它
拷进安装包的 ``backend/gui/web/dist``，Electron 侧按这个相对布局取文件。

三包目标布局是 ``packages/novel-desktop/src/novel_desktop/web``。两种布局
必须都能解析，否则「搬目录」与「打包产物」二者只能活一个。

本组测试直接构造两种目录布局，验证解析优先级与回落，而不是依赖当前仓库
恰好处于哪种状态。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# 两个包都要能独立 import：不依赖「先 import gui 才补 sys.path」
for _pkg in ("novel-core", "novel-desktop", "novel-cli"):
    _src = ROOT / "packages" / _pkg / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from novel_core import config  # noqa: E402


class TestWebDirResolution(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="webdir_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))
        self._saved_root = config.ROOT_DIR
        self.addCleanup(lambda: setattr(config, "ROOT_DIR", self._saved_root))
        config.ROOT_DIR = self._tmp

    def _pkg_web(self) -> Path:
        return self._tmp / "packages" / "novel-desktop" / "src" / "novel_desktop" / "web"

    def _legacy_web(self) -> Path:
        return self._tmp / "gui" / "web"

    def test_prefers_package_layout(self):
        self._pkg_web().mkdir(parents=True)
        self._legacy_web().mkdir(parents=True)
        self.assertEqual(config._resolve_web_dir(), self._pkg_web(),
                         "三包布局存在时应优先用它")

    def test_falls_back_to_legacy_layout(self):
        self._legacy_web().mkdir(parents=True)
        self.assertEqual(config._resolve_web_dir(), self._legacy_web(),
                         "只有历史/打包布局时必须能回落，否则安装版找不到前端")

    def test_neither_exists_returns_package_layout_for_diagnostics(self):
        picked = config._resolve_web_dir()
        self.assertEqual(picked, self._pkg_web(),
                         "两者都不存在时应返回目标布局路径，便于日志提示去建它")

    def test_dist_is_under_web(self):
        self.assertEqual(config.DIST_DIR, config.WEB_DIR / "dist")

    def test_real_repo_has_servable_dist(self):
        """当前仓库必须真的能托管前端（否则桌面端白屏）。"""
        self.assertTrue(config.DIST_DIR.is_dir(), f"缺少构建产物：{config.DIST_DIR}")
        self.assertTrue((config.DIST_DIR / "index.html").is_file(),
                        "dist 缺少 index.html")


if __name__ == "__main__":
    unittest.main()
