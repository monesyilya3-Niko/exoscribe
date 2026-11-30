"""三包打包元数据守卫（双产品线拆分 S2/S3 后）。

为什么需要
----------
单仓三包的价值在于「边界可验证」：谁依赖谁、谁是零第三方依赖，
必须由机器检查，否则半年后又会互相缠绕。这里只读 pyproject.toml，不安装。

依赖方向（硬约束，与 docs/ARCHITECTURE_dual_product.md 一致）：

    novel-cli  ──HTTP──►  （运行期通过服务调用，不 import 内核）
    novel-desktop ──────►  novel-core
    novel-core  ─────────►  无本仓依赖
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"

EXPECTED = {
    "novel-core": {"deps": [], "scripts": []},
    "novel-desktop": {"deps": ["novel-core"], "scripts": ["novel-lab"]},
    "novel-cli": {"deps": [], "scripts": ["novel"]},
}


def _pyproject(name: str) -> dict:
    path = PACKAGES / name / "pyproject.toml"
    if not path.is_file():
        raise unittest.SkipTest(f"缺少 {path}")
    return tomllib.loads(path.read_text(encoding="utf-8"))["project"]


class TestPackageMetadata(unittest.TestCase):
    def test_three_packages_have_metadata(self):
        for name in EXPECTED:
            self.assertTrue((PACKAGES / name / "pyproject.toml").is_file(),
                            f"{name} 缺少 pyproject.toml，无法独立安装")
            self.assertTrue((PACKAGES / name / "src").is_dir(),
                            f"{name} 缺少 src/ 布局")

    def test_dependency_direction(self):
        core = _pyproject("novel-core")
        self.assertEqual(core.get("dependencies") or [], [],
                         "内核必须零本仓依赖（也不许第三方）")

        desktop = _pyproject("novel-desktop")
        self.assertIn("novel-core", desktop.get("dependencies") or [],
                      "桌面端应依赖内核")

        cli = _pyproject("novel-cli")
        deps = cli.get("dependencies") or []
        self.assertNotIn("novel-desktop", deps,
                         "Agent 终端端不得依赖桌面端")
        self.assertEqual(deps, [], "Agent 终端端是纯 HTTP 客户端，不应有依赖")

    def test_console_scripts(self):
        cli_scripts = _pyproject("novel-cli").get("scripts") or {}
        self.assertIn("novel", cli_scripts, "Agent 端必须提供 novel 命令")
        self.assertEqual(cli_scripts["novel"], "novel_cli.__main__:main")

        desktop_scripts = _pyproject("novel-desktop").get("scripts") or {}
        self.assertIn("novel-lab", desktop_scripts, "桌面端应提供启动命令")

    def test_versions_agree_with_bridge(self):
        """三包版本与 gui/__init__、前端 package.json 必须一致。"""
        import json

        sys.path.insert(0, str(ROOT))
        import gui

        versions = {name: _pyproject(name)["version"] for name in EXPECTED}
        versions["gui"] = gui.__version__
        pkg_json = ROOT / "gui" / "web" / "package.json"
        if pkg_json.is_file():
            versions["frontend"] = json.loads(pkg_json.read_text(encoding="utf-8"))["version"]
        distinct = set(versions.values())
        self.assertEqual(len(distinct), 1,
                         f"版本号不一致（发版必须同步 6 处）：{versions}")

    def test_core_ships_migrations(self):
        """内核迁移 SQL 必须随包发布，否则装好后建库失败。"""
        data = tomllib.loads(
            (PACKAGES / "novel-core" / "pyproject.toml").read_text(encoding="utf-8"))
        package_data = data.get("tool", {}).get("setuptools", {}).get("package-data", {})
        patterns = package_data.get("novel_core") or []
        self.assertTrue(any("migrations" in p for p in patterns),
                        f"内核未声明 migrations 打包：{patterns}")


if __name__ == "__main__":
    unittest.main()
