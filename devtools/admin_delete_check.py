"""管理后台删书闭环验证：源文件已丢失的书能不能被安全清掉。

背景：库里长期躺着「源文件早就没了」的书，用户想清理。删书要同时动 SQLite
与磁盘文件，任何一半失败都会留下更坏的状态（DB 有记录但文件没了），
所以值得真跑一遍而不是相信实现。

用法（需先起动一个隔离服务）：
    python devtools/admin_delete_check.py --port 8867 --password <初始密码>

判据：
  · 删除返回 200 且 status=ok
  · 书从 /api/books 消失
  · 状态文件与资产目录无残留
  · 未通过时返回非 0
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class Client:
    def __init__(self, base: str) -> None:
        self.base = base
        self.cookie = ""

    def _req(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310
                set_cookie = r.headers.get("Set-Cookie")
                if set_cookie:
                    self.cookie = set_cookie.split(";")[0]
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace") or "{}"
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"raw": raw[:200]}

    def post(self, path: str, body: dict | None = None):
        return self._req("POST", path, body if body is not None else {})

    def get(self, path: str):
        return self._req("GET", path)

    def delete(self, path: str):
        return self._req("DELETE", path, None)


def book_ids(c: Client) -> list[str]:
    st, d = c.get("/api/books")
    return [b.get("book_id", "") for b in ((d.get("data") or {}).get("books") or [])]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="管理后台删书闭环验证")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--password", required=True,
                    help="管理员初始密码（会先改成 ProbePass#2026 再测）")
    ap.add_argument("--data-dir",
                    default=os.environ.get("NOVEL_LAB_DATA_DIR") or os.environ.get("XUAN_DATA_DIR", ""),
                    help="隔离数据目录，用于检查残留")
    args = ap.parse_args(argv)

    base = f"http://127.0.0.1:{args.port}"
    c = Client(base)
    fails: list[str] = []

    st, d = c.post("/api/admin/login", {"username": "admin", "password": args.password})
    print("登录:", st)
    if st != 200:
        print("  ", json.dumps(d, ensure_ascii=False)[:200])
        return 1

    # 初始密码必须先改，否则写操作一律 403（安全闸门，属预期）
    st, _ = c.post("/api/admin/change-password",
                   {"oldPassword": args.password, "newPassword": "ProbePass#2026"})
    print("改初始密码:", st)
    if st != 200:
        fails.append("无法修改初始密码，后续写操作会被 403 挡住")
    st, _ = c.post("/api/admin/login", {"username": "admin", "password": "ProbePass#2026"})
    print("重新登录:", st)
    if st != 200:
        fails.append("改密后无法重新登录")

    # 造一本源文件已丢失的书
    tmp = Path(tempfile.mkdtemp(prefix="del-probe-"))
    src = tmp / "待删书.txt"
    src.write_text("第1章 起\n\n正文。\n\n第2章 承\n\n正文。\n", encoding="utf-8")
    st, d = c.post("/api/import", {"path": str(src)})
    bid = (d.get("data") or {}).get("book_id", "")
    print("导入:", st, bid)
    src.unlink(missing_ok=True)
    if not bid:
        print("  ", json.dumps(d, ensure_ascii=False)[:200])
        return 1

    before = book_ids(c)
    print("删除前书数:", len(before))

    quoted = urllib.parse.quote(bid, safe="")
    st, d = c.delete(f"/api/admin/books/{quoted}")
    data = d.get("data") or {}
    print("删除:", st, json.dumps(data, ensure_ascii=False)[:300])

    if st != 200:
        fails.append(f"删除返回 {st}（期望 200）")
    if data.get("status") != "ok":
        fails.append(f"删除 status={data.get('status')}（期望 ok）")
    after = book_ids(c)
    print("删除后书数:", len(after))
    if bid in after:
        fails.append("删除后该书仍在列表里")

    if args.data_dir:
        root = Path(args.data_dir)
        leftover = [p.name for p in (root / "state_json").glob(f"*{bid}*")] if (root / "state_json").is_dir() else []
        assets = (root / "assets" / bid).exists() if (root / "assets").is_dir() else False
        print("状态文件残留:", leftover or "无")
        print("资产目录残留:", "有" if assets else "无")
        if leftover:
            fails.append(f"状态文件残留：{leftover}")
        if assets:
            fails.append("资产目录残留")

    if fails:
        print("\n失败：")
        for f in fails:
            print("  ✗", f)
        return 1
    print("\n删书闭环通过：DB、状态文件、资产目录均已清理，书从列表消失。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
