"""前后端路由契约：前端调用的每个 API 路径，后端必须真的存在。

为什么值得单独守一条
--------------------
「按钮点了没反应 / 报 404」是假功能最典型的一种：UI 写得像模像样，
请求也发出去了，后端根本没这个端点。这类缺陷单测和渲染检查都发现不了——
组件测试里 api 层是 mock 的，永远不会 404。

做法：把 `gui/web/src/**/*.ts` 里 get/post/put/delete/request 的第一个路径
参数抽出来，逐个去后端「路由表 + server 层直处理」里找出处。

注意两个非默认来源（踩过才知道）：
- `/api/admin/login`、`/api/admin/logout`、`/api/events`、`/api/import-upload`
  在 **server 层**于路由表之前直接处理，只看 router.ROUTES 会误判成缺失
- 模板字面量 `/books/${id}` 与 `/events${q}` 要先归一化，两种形态都试
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SRC = ROOT / "gui" / "web" / "src"

_CALL_RE = re.compile(
    r"""(?:get|post|put|del|delete|request)\s*"""
    r"""(?:<[^<>]*(?:<[^<>]*>[^<>]*)*>)?"""
    r"""\s*\(\s*(?:["'](?:GET|POST|PUT|DELETE)["']\s*,\s*)?["'](/[^"'\n]*)["']""",
)
_TPL_RE = re.compile(r"""\$\{BASE\}(/[^`\n]*)`""")


def _source_files():
    for fp in SRC.rglob("*.ts"):
        if fp.name.endswith(".test.ts"):
            continue
        yield fp


def frontend_paths() -> set[str]:
    out: set[str] = set()
    for fp in _source_files():
        text = fp.read_text(encoding="utf-8")
        out.update(m.group(1) for m in _CALL_RE.finditer(text))
        out.update(m.group(1) for m in _TPL_RE.finditer(text))
    return out


def route_candidates(path: str) -> list[str]:
    """模板占位归一成若干候选路径：`/books/${id}` 与 `/events${q}` 是两种形态。"""
    base = re.sub(r"\?.*$", "", path)
    with_x = re.sub(r"\$\{[^}]*\}", "X", base)
    without = re.sub(r"\$\{[^}]*\}", "", base).rstrip("/")
    return [c for c in dict.fromkeys([with_x, with_x.rstrip("/"), without]) if c]


def server_level_paths() -> set[str]:
    from gui import server as _srv

    text = Path(_srv.__file__).read_text(encoding='utf-8')
    return set(re.findall(r"""path\s*==\s*["'](/api/[^"']+)["']""", text))


class TestFrontendBackendRoutesAgree(unittest.TestCase):
    def test_frontend_api_calls_have_backend_handlers(self):
        from gui import router

        routes = list(router.ROUTES)
        direct = server_level_paths()
        self.assertGreater(len(routes), 100, "路由表规模异常，检查 ROUTES 是否被破坏")

        missing: list[str] = []
        for path in sorted(frontend_paths()):
            ok = False
            for cand in route_candidates(path):
                full = cand if cand.startswith("/api") else "/api" + cand
                if full in direct or any(rx.match(full) for _m, rx, _fn in routes):
                    ok = True
                    break
            if not ok:
                missing.append(path)

        self.assertEqual(
            missing, [],
            f"前端调用了后端不存在的端点（用户点下去必然 404）：{missing}")

    def test_extractor_actually_finds_calls(self):
        """抽取器不能永远返回空集——那会让上一条用例变成空转。"""
        paths = frontend_paths()
        self.assertGreater(len(paths), 50, f"只抽到 {len(paths)} 个调用点，抽取规则失效了")
        self.assertIn("/books", paths, "连 /books 都没抽到，正则没对上真实写法")

    def test_server_level_paths_are_recognised(self):
        """server 层直处理的路径必须被识别，否则会误报缺失。"""
        direct = server_level_paths()
        for expected in ("/api/admin/login", "/api/admin/logout", "/api/events"):
            self.assertIn(expected, direct,
                          f"{expected} 应在 server 层直处理清单里（否则比对会误报）")


if __name__ == "__main__":
    unittest.main()
