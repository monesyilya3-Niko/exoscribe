"""真机 UI 冒烟验收：起服务 → 真浏览器点一遍主工作台 → 收集 JS 报错与失败请求。

**为什么放在 devtools/ 而不是 scripts/**：
铁律三要求 `scripts/` 与 `gui/` 只准依赖 Python 标准库，而本脚本必须用
Playwright（第三方）驱动真 Chromium。它是**开发期验收工具**，不是运行时源码，
故放在与 `scripts/`、`gui/` 并列的 `devtools/`，不参与打包也不进运行时依赖图。
`tests/test_stdlib_only.py` 的扫描范围（RUNTIME_DIRS）不包含本目录，这是有意为之。

为什么需要它：
仓库已有 443 条前端单测（jsdom）+ 2810 条后端单测，但两者都**不渲染真实浏览器**。
jsdom 不跑真 CSS、不跑 ECharts canvas、不跑 Tiptap 的真实编辑行为，也看不见
「点进去白屏」「控制台一堆报错但测试全绿」这类缺陷——而这正是用户说的
「很多功能都是假的、根本用不了」的主要来源。

本脚本产出三类硬证据：
1. 每个工作台的 console error / pageerror 数量（0 才算过）
2. 失败的网络请求（4xx/5xx）
3. 关键 DOM 锚点是否真实渲染（不是空壳）

用法：
    python devtools/ui_smoke.py --port 8791              # 冒烟
    python devtools/ui_smoke.py --port 8791 --shots out  # 附带截图
退出码：0 全过，1 有失败。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 工作台 → (导航按钮 data-testid 或可访问名, 期望出现的锚点文案)
# 锚点用「页面上必须能看见的一行字」，避免只验空壳容器。
WORKBENCHES: list[dict[str, Any]] = [
    {"key": "home", "label": "首页", "anchor": "暮冬念春"},
    {"key": "analysis", "label": "分析拆书", "anchor": "分析"},
    {"key": "writing", "label": "辅助写作", "anchor": "写作"},
    {"key": "quality", "label": "质量检验", "anchor": "质检"},
    {"key": "assets", "label": "资产库", "anchor": "资产"},
    {"key": "advanced", "label": "高级功能", "anchor": "高级"},
    {"key": "system", "label": "系统", "anchor": "系统"},
    {"key": "settings", "label": "设置", "anchor": "设置"},
    {"key": "help", "label": "帮助中心", "anchor": "帮助"},
]

# 子页签：顶层能渲染 ≠ 子页签没坏。每条 (工作台, 页签文案, 切换后必须出现的一行字)。
# 只列「点了就会渲染正文」的页签；纯表单页签（如原文阅读无书时）用宽松锚点。
SUBTABS: list[dict[str, str]] = [
    # 分析拆书：5 个子页签
    {"workbench": "analysis", "tab": "导入", "anchor": "已导入书目"},
    {"workbench": "analysis", "tab": "原文阅读", "anchor": "原文"},
    {"workbench": "analysis", "tab": "进度", "anchor": "进度"},
    {"workbench": "analysis", "tab": "批次明细", "anchor": "批次"},
    {"workbench": "analysis", "tab": "结果", "anchor": "结果"},
    # 质量检验：4 个子页签
    {"workbench": "quality", "tab": "单章检查", "anchor": "单章检查"},
    {"workbench": "quality", "tab": "全书质检", "anchor": "全书"},
    {"workbench": "quality", "tab": "QC 综合", "anchor": "QC"},
    {"workbench": "quality", "tab": "毒点避雷", "anchor": "毒点"},
    # 高级功能：5 个子页签
    {"workbench": "advanced", "tab": "蒸馏", "anchor": "题材蒸馏"},
    {"workbench": "advanced", "tab": "题材聚合", "anchor": "题材聚合"},
    {"workbench": "advanced", "tab": "批量状态", "anchor": "批量"},
    {"workbench": "advanced", "tab": "资产编辑", "anchor": "资产编辑"},
    {"workbench": "advanced", "tab": "平台适配", "anchor": "平台"},
    # 系统：4 个子页签
    {"workbench": "system", "tab": "系统状态", "anchor": "系统状态"},
    {"workbench": "system", "tab": "版权合规", "anchor": "合规"},
    {"workbench": "system", "tab": "模型配置", "anchor": "模型"},
    {"workbench": "system", "tab": "设置", "anchor": "设置"},
]


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _wait_ready(port: int, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/api/overview"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - 固定本机地址
                if r.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.5)
    return False


def run(port: int, shots_dir: str | None) -> int:
    from playwright.sync_api import sync_playwright

    if not _port_free(port):
        print(f"[ui-smoke] 端口 {port} 被占用，请换一个 --port", file=sys.stderr)
        return 1

    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.Popen(  # noqa: S603 - 固定解释器与本仓库模块
        [sys.executable, "-m", "gui.launch", "--port", str(port), "--server"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    failures: list[str] = []
    report: list[dict[str, Any]] = []
    try:
        if not _wait_ready(port):
            print("[ui-smoke] 服务未能就绪", file=sys.stderr)
            return 1

        outdir = Path(shots_dir) if shots_dir else None
        if outdir:
            outdir.mkdir(parents=True, exist_ok=True)

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            console_errors: list[str] = []
            page_errors: list[str] = []
            failed_requests: list[str] = []

            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            def _on_response(resp: Any) -> None:
                if resp.status >= 400 and "/api/" in resp.url:
                    failed_requests.append(f"{resp.status} {resp.url}")

            page.on("response", _on_response)

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle", timeout=60_000)

            for wb in WORKBENCHES:
                console_errors.clear()
                page_errors.clear()
                failed_requests.clear()

                row: dict[str, Any] = {"workbench": wb["key"], "ok": True, "issues": []}
                try:
                    # 左导航按可访问名点击；找不到则回退到 Alt+数字快捷键之外再判定失败
                    nav = page.get_by_role("button", name=wb["label"], exact=False).first
                    if nav.count() == 0:
                        nav = page.get_by_text(wb["label"], exact=True).first
                    nav.click(timeout=8_000)
                    page.wait_for_timeout(1_200)

                    body_text = page.inner_text("body")
                    if wb["anchor"] not in body_text:
                        row["ok"] = False
                        row["issues"].append(f"锚点未渲染：期望页面上出现「{wb['anchor']}」")
                    if len(body_text.strip()) < 40:
                        row["ok"] = False
                        row["issues"].append(f"页面近乎空白（正文 {len(body_text)} 字符）")
                except Exception as exc:  # noqa: BLE001 - 冒烟脚本要把任何异常记成一条失败
                    row["ok"] = False
                    row["issues"].append(f"进入工作台失败：{type(exc).__name__}: {exc}")

                if console_errors:
                    row["ok"] = False
                    row["issues"].append(f"console.error ×{len(console_errors)}：{console_errors[:3]}")
                if page_errors:
                    row["ok"] = False
                    row["issues"].append(f"未捕获异常 ×{len(page_errors)}：{page_errors[:3]}")
                if failed_requests:
                    row["ok"] = False
                    row["issues"].append(f"失败请求 ×{len(failed_requests)}：{failed_requests[:5]}")

                if outdir:
                    page.screenshot(path=str(outdir / f"{wb['key']}.png"), full_page=False)

                report.append(row)
                if not row["ok"]:
                    failures.append(wb["key"])
                print(f"[ui-smoke] {wb['label']:<8} {'OK' if row['ok'] else 'FAIL'} "
                      + ("" if row["ok"] else " | " + " ; ".join(row["issues"])))

                # —— 深入该工作台的子页签 ——
                for spec in (s for s in SUBTABS if s["workbench"] == wb["key"]):
                    console_errors.clear()
                    page_errors.clear()
                    failed_requests.clear()
                    sub: dict[str, Any] = {
                        "workbench": wb["key"], "tab": spec["tab"], "ok": True, "issues": [],
                    }
                    try:
                        tab = page.get_by_role("tab", name=spec["tab"], exact=False).first
                        if tab.count() == 0:
                            sub["ok"] = False
                            sub["issues"].append(f"找不到页签「{spec['tab']}」")
                        else:
                            tab.click(timeout=8_000)
                            page.wait_for_timeout(1_000)
                            text = page.inner_text("body")
                            if spec["anchor"] not in text:
                                sub["ok"] = False
                                sub["issues"].append(f"锚点未渲染：期望「{spec['anchor']}」")
                            if len(text.strip()) < 40:
                                sub["ok"] = False
                                sub["issues"].append(f"页签近乎空白（{len(text)} 字符）")
                    except Exception as exc:  # noqa: BLE001
                        sub["ok"] = False
                        sub["issues"].append(f"切换失败：{type(exc).__name__}: {exc}")

                    if console_errors:
                        sub["ok"] = False
                        sub["issues"].append(f"console.error ×{len(console_errors)}：{console_errors[:3]}")
                    if page_errors:
                        sub["ok"] = False
                        sub["issues"].append(f"未捕获异常 ×{len(page_errors)}：{page_errors[:3]}")
                    if failed_requests:
                        sub["ok"] = False
                        sub["issues"].append(f"失败请求 ×{len(failed_requests)}：{failed_requests[:5]}")

                    if outdir and sub["ok"]:
                        page.screenshot(
                            path=str(outdir / f"{wb['key']}__{spec['tab']}.png"), full_page=False,
                        )

                    report.append(sub)
                    if not sub["ok"]:
                        failures.append(f"{wb['key']}/{spec['tab']}")
                    print(f"[ui-smoke]   └ {spec['tab']:<8} {'OK' if sub['ok'] else 'FAIL'} "
                          + ("" if sub["ok"] else " | " + " ; ".join(sub["issues"])))

            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(json.dumps({"report": report, "failures": failures}, ensure_ascii=False, indent=2))
    if failures:
        print(f"[ui-smoke] 失败工作台：{failures}", file=sys.stderr)
        return 1
    print("[ui-smoke] 全部工作台通过")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="真机 UI 冒烟验收")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--shots", default=None, help="截图输出目录（可选）")
    args = ap.parse_args(argv)
    return run(args.port, args.shots)


if __name__ == "__main__":
    raise SystemExit(main())
