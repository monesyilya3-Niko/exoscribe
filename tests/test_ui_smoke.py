"""浏览器级 UI 冒烟脚本的结构守卫（2026-11-27）。

`devtools/ui_smoke.py` 用真 Chromium 点一遍各工作台，是仓库里唯一能发现
「控制台报错但单测全绿」「点进去白屏」这类缺陷的工具。

它最大的失效方式是**悄悄变旧**：新增一个工作台却没加进 WORKBENCHES，
脚本照样全绿，给出虚假的「全过」结论。这里把覆盖集合钉死。

另注：脚本放在 `devtools/` 而非 `scripts/`，因为铁律三要求 scripts/ 零第三方依赖，
而它必须用 Playwright。`tests/test_stdlib_only.py` 的 RUNTIME_DIRS 不含本目录。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_DEVTOOLS = ROOT / "devtools"
if str(_DEVTOOLS) not in sys.path:
    sys.path.insert(0, str(_DEVTOOLS))

_NAV = ROOT / "gui" / "web" / "src" / "layout" / "WorkbenchNav.tsx"


def _declared_keys() -> set[str]:
    """从 WorkbenchNav.tsx 的 WorkbenchKey 联合类型里取所有工作台键。"""
    text = _NAV.read_text(encoding="utf-8")
    m = re.search(r"export\s+type\s+WorkbenchKey\s*=\s*(.+?)\n\n", text, re.S)
    if not m:
        raise AssertionError("未能从 WorkbenchNav.tsx 解析出 WorkbenchKey 联合类型")
    return set(re.findall(r"'([a-z]+)'", m.group(1)))


class TestUiSmokeCoverage(unittest.TestCase):
    def test_every_workbench_has_a_smoke_entry(self):
        """除 admin（需登录）外，每个工作台都必须被冒烟脚本覆盖。"""
        import ui_smoke

        covered = {wb["key"] for wb in ui_smoke.WORKBENCHES}
        declared = _declared_keys()
        # admin 需要管理员登录才能进，冒烟脚本有意不覆盖。
        expected = declared - {"admin"}

        # 非空转自检：解析结果必须真的是一组工作台，否则上面的子集判断等于空转
        self.assertGreaterEqual(len(declared), 9, f"WorkbenchKey 解析结果异常：{sorted(declared)}")
        self.assertIn("analysis", declared, "WorkbenchKey 里没有 analysis，解析大概率失效")

        missing = expected - covered
        self.assertFalse(
            missing,
            f"ui_smoke.WORKBENCHES 漏了工作台 {sorted(missing)}——"
            "新增工作台必须同步加入冒烟，否则脚本会给出虚假的「全过」",
        )

        # 反向自检：真的漏掉一个时必须能被检出（证明判据不是恒真）
        self.assertTrue(
            expected - (covered - {sorted(expected)[0]}),
            "移除一个工作台后判据仍未报错——说明这条守卫是空转的",
        )

    def test_smoke_entries_have_real_shape(self):
        import ui_smoke

        for wb in ui_smoke.WORKBENCHES:
            self.assertIsInstance(wb.get("key"), str)
            self.assertIsInstance(wb.get("label"), str)
            self.assertTrue(wb.get("anchor"), f"{wb.get('key')} 缺少 anchor 锚点")
            self.assertGreaterEqual(len(wb["anchor"]), 2, "锚点太短会误命中整页")

    def test_workbench_anchor_is_not_nav_label(self):
        """顶层锚点防空转：不得是任一导航显示名的子串。

        左导航常驻页面，用「写作」「高级」「资产」这类词当锚点必然命中，
        顶层检查就退化成「导航渲染了吗」。2026-11-27 实测本文件初版 9 条里
        有 7 条是这种空转，已全部换成正文锚点。
        """
        import ui_smoke

        labels = [wb["label"] for wb in ui_smoke.WORKBENCHES]
        offenders: list[str] = []
        for wb in ui_smoke.WORKBENCHES:
            anchor = wb.get("anchor") or ""
            for label in labels:
                if anchor and anchor in label:
                    offenders.append(
                        f"{wb['key']}：锚点「{anchor}」是导航文案「{label}」的子串 → 必然空转"
                    )
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_keys_are_unique(self):
        import ui_smoke

        keys = [wb["key"] for wb in ui_smoke.WORKBENCHES]
        self.assertEqual(len(keys), len(set(keys)), "WORKBENCHES 存在重复 key")

    def test_cli_entry_is_sane(self):
        import contextlib
        import io as _io

        import ui_smoke

        # --help 必须可用（0）。argparse 会把 usage 打到 stdout，
        # 不接住就会污染全量测试输出（pre-commit 日志里能看到）。
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            with self.assertRaises(SystemExit) as ctx:
                ui_smoke.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("--isolated", buf.getvalue(), "帮助里应列出 --isolated")

    def test_lives_outside_runtime_dirs(self):
        """铁律三：带第三方依赖的脚本不得落在 scripts/ 或 gui/。"""
        self.assertTrue((ROOT / "devtools" / "ui_smoke.py").is_file())
        self.assertFalse((ROOT / "scripts" / "ui_smoke.py").exists(),
                         "ui_smoke.py 依赖 Playwright，不得放回 scripts/（铁律三）")
        # 空库首启巡检同样是 Playwright 脚本，规则一致
        self.assertTrue((ROOT / "devtools" / "empty_state_check.py").is_file(),
                        "空库首启巡检脚本不见了")


class TestUiSmokeSubtabs(unittest.TestCase):
    """子页签覆盖的结构守卫。

    顶层工作台能渲染 ≠ 子页签没坏（历史上 QcVisuals 在空数据时直接 return null，
    页签变成一片空白，顶层锚点却照样命中）。SUBTABS 是防这条的，这里钉死它的形状。
    """

    def test_subtab_workbenches_exist(self):
        import ui_smoke

        known = {wb["key"] for wb in ui_smoke.WORKBENCHES}
        for spec in ui_smoke.SUBTABS:
            self.assertIn(spec["workbench"], known,
                          f"SUBTABS 指向不存在的工作台 {spec['workbench']}")

    def test_subtab_entries_are_complete(self):
        import ui_smoke

        for spec in ui_smoke.SUBTABS:
            self.assertTrue(spec.get("tab"), f"缺页签名：{spec}")
            anchor = spec.get("anchor")
            self.assertTrue(anchor, f"{spec['workbench']}/{spec['tab']} 缺锚点——"
                                    "没有锚点就只能靠残余长度判断，容易被框架文字蒙混过去")
            candidates = anchor if isinstance(anchor, list) else [anchor]
            self.assertLessEqual(len(candidates), 3,
                                 f"{spec['workbench']}/{spec['tab']} 备选锚点过多，等于放宽到没判据")
            for c in candidates:
                self.assertGreaterEqual(len(c), 2,
                                        f"{spec['workbench']}/{spec['tab']} 的锚点 {c!r} 太短")

    def test_subtab_coverage_is_not_trivial(self):
        """覆盖量下限：防止有人把 SUBTABS 清空后脚本仍报「全过」。"""
        import ui_smoke

        self.assertGreaterEqual(len(ui_smoke.SUBTABS), 25,
                                "子页签覆盖量骤降，检查是否被误删")
        covered_workbenches = {s["workbench"] for s in ui_smoke.SUBTABS}
        self.assertGreaterEqual(len(covered_workbenches), 5,
                                "至少 5 个工作台应有子页签覆盖")

    def test_mode_switch_targets_are_tabs(self):
        """带 mode 的条目，mode 名会是先点击的页签文案，必须非空且不是目标页签本身。"""
        import ui_smoke

        for spec in ui_smoke.SUBTABS:
            mode = spec.get("mode")
            if not mode:
                continue
            self.assertIsInstance(mode, str)
            self.assertNotEqual(mode, spec["tab"],
                                f"{spec['workbench']}/{spec['tab']} 的 mode 与 tab 相同，切换无意义")

    def test_no_duplicate_subtab(self):
        import ui_smoke

        pairs = [(s["workbench"], s["tab"]) for s in ui_smoke.SUBTABS]
        self.assertEqual(len(pairs), len(set(pairs)), "SUBTABS 存在重复条目")

    def test_anchor_is_not_a_tab_label(self):
        """核心防空转守卫：锚点不得是任一页签文案的子串。

        页签文案本身就渲染在页面上，用它当锚点必然命中，检查恒真——
        这是最容易写出来也最难发现的假测试。2026-11-27 本文件初版就踩过：
        分析页四条锚点「原文/进度/批次/结果」全是页签文案子串，全部空转。
        """
        import ui_smoke

        labels_by_wb: dict[str, set[str]] = {}
        for spec in ui_smoke.SUBTABS:
            labels_by_wb.setdefault(spec["workbench"], set()).add(spec["tab"])

        offenders: list[str] = []
        for spec in ui_smoke.SUBTABS:
            anchor = spec.get("anchor")
            if not anchor:
                continue
            candidates = anchor if isinstance(anchor, list) else [anchor]
            for a in candidates:
                for label in labels_by_wb[spec["workbench"]]:
                    if a in label:
                        offenders.append(
                            f"{spec['workbench']}/{spec['tab']}：锚点「{a}」"
                            f"是页签文案「{label}」的子串 → 检查必然空转"
                        )
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_strip_chrome_really_strips(self):
        """剥壳函数必须真的能把「只有框架文字」的页面剥成空。"""
        import ui_smoke

        chrome_only = (
            "暮冬念春 全功能工作台 进阶 中 搜索… Ctrl+K 创作 首页 分析拆书 辅助写作 "
            "质量检验 更多工具 资产库 高级功能 管理 系统 设置 管理后台 帮助 帮助中心 "
            "v9.9.9 空闲 请先导入书籍 导入 原文阅读 进度 批次明细 结果"
        )
        residual = ui_smoke._strip_chrome(chrome_only, ["导入", "原文阅读", "进度", "批次明细", "结果"])
        self.assertLess(len(residual), 8,
                        f"纯框架文字剥完仍剩 {len(residual)} 字符：{residual!r}——剥壳失效")

    def test_strip_chrome_keeps_real_content(self):
        """反向守卫：真实内容不得被误剥掉。"""
        import ui_smoke

        with_content = "暮冬念春 系统状态 数据统计 资产 143 个 | 报告 29 份"
        residual = ui_smoke._strip_chrome(with_content, ["系统状态", "版权合规"])
        self.assertIn("数据统计", residual)
        self.assertIn("143", residual)


class TestUiSmokeFlows(unittest.TestCase):
    """功能流守卫：渲染对 ≠ 点了有用。

    FLOWS 是唯一能证明「按钮真的干活」的检查。它被删掉或写坏时，
    冒烟会退回成纯渲染检查，然后照样报「全过」——这里钉死。"""

    def test_flows_target_known_workbenches(self):
        """FLOWS.workbench 存的是**左导航显示名**（冒烟要按名字点击），
        必须与 WORKBENCHES 的 label 对得上。

        例外：`管理后台` 需要登录才能进，所以不在 WORKBENCHES 遍历清单里，
        但允许它出现在功能流中（由 requires_admin + 预置密码支撑）。
        """
        import ui_smoke

        labels = {wb["label"] for wb in ui_smoke.WORKBENCHES}
        labels.add("管理后台")  # 仅功能流可用，见上
        for flow in ui_smoke.FLOWS:
            self.assertIn(flow["workbench"], labels,
                          f"FLOWS 指向不存在的导航项「{flow['workbench']}」")

    def test_flows_have_assertions(self):
        """每条流必须至少有一个「等待结果」的断言，否则点完就过，等于没验证。"""
        import ui_smoke

        assertion_kinds = {
            "wait_text", "wait_any", "wait_regex", "wait_min_chars", "wait_placeholder",
            "click_download", "click_and_wait_text", "wait_text_long",
        }
        for flow in ui_smoke.FLOWS:
            kinds = [s[0] for s in flow["steps"]]
            self.assertTrue(
                any(k in assertion_kinds for k in kinds),
                f"{flow['name']} 没有结果断言（{sorted(assertion_kinds)}），点完就算过——假的",
            )
            self.assertTrue(
                any(k.startswith(("click", "fill", "press_keys", "select_mui_option",
                                  "type_into_editor"))
                    for k in kinds),
                f"{flow['name']} 没有任何真实交互步骤（点击/输入/按键）",
            )

    def test_flow_coverage_is_not_trivial(self):
        import ui_smoke

        self.assertGreaterEqual(len(ui_smoke.FLOWS), 15,
                                "功能流数量骤降，检查是否被误删")
        covered = {f["workbench"] for f in ui_smoke.FLOWS}
        self.assertGreaterEqual(len(covered), 4,
                                "至少 4 个工作台应有功能流覆盖")

    def test_step_kinds_are_supported(self):
        """步骤类型必须在 runner 里真的实现过，拼错不能被静默吞掉。"""
        import ui_smoke

        supported = {
            "fill", "fill_placeholder", "click", "click_listitem",
            "click_first_library_book", "click_missing_book",
            "wait_text", "wait_regex", "wait_min_chars", "wait_any",
            "click_regex_button", "click_tab", "click_download",
            "select_mui_option", "type_into_editor", "click_and_wait_text",
            "press_keys", "wait_placeholder",
            "wait_text_long",
        }
        for flow in ui_smoke.FLOWS:
            for step in flow["steps"]:
                self.assertIn(step[0], supported,
                              f"{flow['name']} 用了未实现的步骤类型 {step[0]}")

    def test_conditional_flows_declare_preconditions(self):
        """依赖真实数据的流必须声明前置条件，否则在空库上会误报失败。"""
        import ui_smoke

        for flow in ui_smoke.FLOWS:
            uses_data_steps = any(
                s[0] in ("click_first_library_book", "click_missing_book")
                for s in flow["steps"]
            )
            if uses_data_steps:
                self.assertTrue(
                    flow.get("requires_books") or flow.get("requires_missing_books"),
                    f"{flow['name']} 依赖库里的书但没声明前置条件（requires_*），"
                    "空库上会直接失败而不是跳过",
                )


    def test_isolated_seed_creates_a_missing_source_book(self):
        """隔离播种必须造一本「源文件已丢失」的书。

        否则 `requires_missing_books` 那条流永远 SKIP —— 一条永远跳过的用例
        等于没测。实测：补上播种后该流从 SKIP 变成真正执行并通过。
        """
        import ui_smoke

        src = (_DEVTOOLS / "ui_smoke.py").read_text(encoding="utf-8")
        self.assertIn("_seed_isolated", src)
        # 播种里必须有「导入后删除源文件」的动作
        self.assertIn("unlink", src, "播种里找不到删除源文件的动作")
        self.assertIn("source_missing", src)
        # 反向守卫：确有用例依赖它
        dependent = [f["name"] for f in ui_smoke.FLOWS if f.get("requires_missing_books")]
        self.assertTrue(dependent, "没有用例依赖 missing-source 数据，这段播种可以删了")


if __name__ == "__main__":
    unittest.main()
