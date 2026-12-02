"""版本一致性守卫：所有面向用户的版本号必须与 ``gui.__version__`` 一致。

单一真相源：``gui/__init__.py::__version__``（构建脚本
``build/build_portable.py`` 也从此处解析版本号）。

检查清单：
- ``gui/__init__.py::__version__``（canonical）
- ``gui/web/package.json`` → version
- ``gui/web/src/layout/WorkbenchNav.tsx`` → 侧边栏显示的 vX.Y.Z
- ``build/installer.iss`` → AppVersion
- ``AGENTS.md`` §7「当前实测口径」→ 版本 **X.Y.Z**
  （``tests/test_doc_metrics.py`` 同样断言此处）
- ``packaging/installer_template.sh`` 必须保留 ``__VERSION__`` 占位符
  （禁止把版本号硬编码进模板）
- ``packaging/build_installer.sh`` 必须从命令行参数取版本（禁止硬编码）

有意排除（语义不同的独立版本号，**不得**统一）：
- ``gui/admin.py::VERSION``：管理员子系统的独立版本，随管理员功能演进，
  不是应用版本；
- ``gui/server.py::server_version``：HTTP Server 标识头，不是应用版本。

本测试只读仓库文件，不写任何状态目录，隔离要求天然满足。
纯标准库（铁律三）。
"""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _canonical_version() -> str:
    text = (ROOT / "gui" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    assert m, "gui/__init__.py 未找到 __version__ 定义"
    version = m.group(1).strip()
    assert SEMVER_RE.match(version), f"canonical 版本号格式非法: {version!r}"
    return version


class TestVersionConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.canonical = _canonical_version()

    def _assert_matches(self, where: str, version: str) -> None:
        self.assertTrue(SEMVER_RE.match(version), f"{where} 版本号格式非法: {version!r}")
        self.assertEqual(
            version,
            self.canonical,
            f"{where} 的版本号 {version} 与 canonical 版本 {self.canonical} 不一致",
        )

    def test_canonical_version_is_semver(self):
        self.assertTrue(SEMVER_RE.match(self.canonical))

    def test_web_package_json(self):
        data = json.loads((ROOT / "gui" / "web" / "package.json").read_text(encoding="utf-8"))
        self._assert_matches("gui/web/package.json", data["version"])

    def test_desktop_package_json(self):
        data = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
        self._assert_matches("desktop/package.json", data["version"])

    def test_frontend_display_version(self):
        text = (ROOT / "gui" / "web" / "src" / "layout" / "WorkbenchNav.tsx").read_text(
            encoding="utf-8"
        )
        m = re.search(r"v(\d+\.\d+\.\d+)", text)
        self.assertIsNotNone(m, "WorkbenchNav.tsx 未找到 vX.Y.Z 显示版本号")
        self._assert_matches("WorkbenchNav.tsx 显示版本", m.group(1))

    def test_windows_installer_iss(self):
        text = (ROOT / "build" / "installer.iss").read_text(encoding="utf-8")
        m = re.search(r'#define\s+AppVersion\s+"([^"]+)"', text)
        self.assertIsNotNone(m, "build/installer.iss 未找到 AppVersion 定义")
        self._assert_matches("build/installer.iss AppVersion", m.group(1))

    def test_agents_md_metric_line(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        m = re.search(r"当前实测口径.*$", text, re.M)
        self.assertIsNotNone(m, "AGENTS.md 未找到「当前实测口径」行")
        vm = re.search(r"版本\s*\*\*([0-9]+\.[0-9]+\.[0-9]+)\*\*", m.group(0))
        self.assertIsNotNone(vm, "「当前实测口径」行缺少版本字段")
        self._assert_matches("AGENTS.md 当前实测口径", vm.group(1))

    def test_installer_template_keeps_version_placeholder(self):
        text = (ROOT / "packaging" / "installer_template.sh").read_text(encoding="utf-8")
        self.assertIn(
            "__VERSION__",
            text,
            "installer_template.sh 必须保留 __VERSION__ 占位符，禁止硬编码版本号",
        )
        self.assertIn(
            "__PAYLOAD_SHA256__",
            text,
            "installer_template.sh 必须保留 __PAYLOAD_SHA256__ 占位符",
        )
        # 模板内不得出现 VERSION="<x.y.z>" 形式的硬编码
        hardcoded = re.findall(r'^VERSION="(\d+\.\d+\.\d+)"', text, re.M)
        self.assertEqual(hardcoded, [], f"installer_template.sh 存在硬编码版本号: {hardcoded}")

    def test_build_installer_takes_version_from_arg(self):
        text = (ROOT / "packaging" / "build_installer.sh").read_text(encoding="utf-8")
        self.assertIsNotNone(
            re.search(r'^VERSION="\$2"', text, re.M),
            "build_installer.sh 必须从 $2 参数取版本（禁止硬编码）",
        )

    def test_admin_version_comes_from_single_source(self):
        """管理后台版本号必须引用单一真相源，不得硬编码（2026-11-25 实测缺陷）。

        原设计认为「管理员子系统版本独立」，于是 gui/admin.py 里写死
        ``VERSION = "1.1.2"``。但实测该值直接渲染在管理后台仪表盘上：
        应用已是 1.3.1，仪表盘却显示 1.1.2，用户拿这个版本号排查问题
        会指向错误的方向。现在改为 ``from gui import __version__ as VERSION``。
        """
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from gui import __version__, admin
        self.assertEqual(admin.VERSION, __version__,
                         "管理后台版本号应与 gui/__init__.py::__version__ 一致")
        text = Path(admin.__file__).read_text(encoding='utf-8')
        self.assertNotRegex(
            text, r'^VERSION\s*=\s*"', "不得再硬编码 VERSION 字面量")
        self.assertIn("__version__", text, "应引用 gui.__version__ 单一真相源")

    def test_agent_info_version_comes_from_single_source(self):
        """/api/system/agent-info 的 agent_version 必须与 canonical 版本一致。"""
        import sys
        import tempfile

        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        for _pkg in ("novel-core", "novel-desktop"):
            _src = str(ROOT / "packages" / _pkg / "src")
            if _src not in sys.path:
                sys.path.insert(0, _src)

        import _isolation

        from novel_desktop import router

        tmp = Path(tempfile.mkdtemp(prefix="ver_agent_info_"))
        try:
            with _isolation.isolate_paths(tmp):
                payload = router._h_system_agent_info({}, {})
                self.assertEqual(payload["code"], 0)
                self._assert_matches("agent-info agent_version", payload["data"]["agent_version"])
        finally:
            _isolation.remove_tree(tmp)


if __name__ == "__main__":
    unittest.main()
