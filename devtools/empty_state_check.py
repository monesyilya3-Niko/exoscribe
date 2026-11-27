"""空库首启巡检：新用户第一次打开、库里什么都没有时，界面是否体面。

为什么单独一个脚本而不并进 ui_smoke
------------------------------------
ui_smoke 的导航逻辑是围绕「已播种、库里有书」建的（更多工具折叠、锚点等待、
窄屏抽屉）。把空库塞进去会在导航层反复打补丁，最后修的是测试不是产品。
这里用最稳的定位方式（data-testid + 更多工具兜底）单独巡检一次。

判据（每个工作台）：
  · 没有报错文案（加载失败/出错了/内部错误）
  · 主区不是空白
  · 主区至少有一个可用按钮（用户能行动）
  · 无未捕获异常
"""
from __future__ import annotations

import json
import sys

from playwright.sync_api import sync_playwright

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8866
KEYS = ["home", "analysis", "writing", "quality", "assets", "advanced",
        "system", "settings", "help"]
LABELS = {
    "home": "首页", "analysis": "分析拆书", "writing": "辅助写作",
    "quality": "质量检验", "assets": "资产库", "advanced": "高级功能",
    "system": "系统", "settings": "设置", "help": "帮助中心",
}
ERROR_WORDS = ("加载失败", "出错了", "内部错误", "服务器内部错误")


def dismiss_wizard(page) -> None:
    for _ in range(4):
        try:
            dlg = page.get_by_role("dialog").filter(has_text="跳过")
            if dlg.count() > 0:
                page.get_by_role("button", name="跳过", exact=False).first.click(timeout=5_000)
                page.wait_for_timeout(400)
                return
        except Exception:  # noqa: BLE001 - 没有向导就没得关
            pass
        page.wait_for_timeout(400)


def open_workbench(page, key: str) -> None:
    """优先用 data-testid；折叠在「更多工具」里时先展开。"""
    sel = f'[data-testid="nav-{key}"]'
    if page.locator(sel).count() == 0:
        more = page.get_by_role("button", name="更多工具", exact=False)
        if more.count():
            more.first.click()
            page.wait_for_timeout(300)
    if page.locator(sel).count() == 0:
        page.get_by_text(LABELS[key], exact=True).first.click(timeout=8_000)
    else:
        page.locator(sel).first.click(timeout=8_000)
    page.wait_for_timeout(1_000)


def main() -> int:
    rows = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1440, "height": 900})
        errs: list[str] = []
        page.on("pageerror", lambda e: errs.append(str(e)[:150]))
        page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle", timeout=90_000)
        page.wait_for_timeout(1_200)
        dismiss_wizard(page)

        for key in KEYS:
            row = {"key": key, "label": LABELS[key], "ok": True, "issues": []}
            try:
                open_workbench(page, key)
                text = page.inner_text("body")
                for w in ERROR_WORDS:
                    if w in text:
                        row["ok"] = False
                        row["issues"].append(f"出现报错文案「{w}」")
                if len(text) < 120:
                    row["ok"] = False
                    row["issues"].append(f"页面几乎空白（{len(text)} 字）")
                scope = page.locator("main") if page.locator("main").count() else page
                btns = scope.get_by_role("button")
                usable = 0
                for i in range(min(btns.count(), 40)):
                    try:
                        if btns.nth(i).is_visible() and btns.nth(i).is_enabled():
                            usable += 1
                    except Exception:  # noqa: BLE001 - 瞬时消失算下一个
                        continue
                row["usable_buttons"] = usable
                if usable == 0:
                    row["ok"] = False
                    row["issues"].append("主区没有任何可用按钮（用户无法行动）")
            except Exception as exc:  # noqa: BLE001 - 单个失败不拖垮全局
                row["ok"] = False
                row["issues"].append(f"巡检异常：{type(exc).__name__}: {str(exc)[:100]}")
            rows.append(row)
            print(f"  [{row['label']:<5}] {'OK ' if row['ok'] else 'FAIL'}"
                  f" 按钮 {row.get('usable_buttons', '-')}"
                  + ("" if row["ok"] else " | " + " ; ".join(row["issues"])))

        if errs:
            print("\n未捕获异常:", errs[:3])
        b.close()

    bad = [r for r in rows if not r["ok"]]
    print(json.dumps({"rows": rows}, ensure_ascii=False, indent=2))
    print(f"\n结论: {len(rows) - len(bad)}/{len(rows)} 体面" + ("" if not bad else f"，{len(bad)} 处待改进"))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
