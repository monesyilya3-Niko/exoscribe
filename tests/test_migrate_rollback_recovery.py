"""恢复链路端到端：界面宣传的 `python -m gui.migrate --rollback` 真能救回库。

为什么必须有这条
----------------
系统页会告诉用户「需要回滚时执行 python -m gui.migrate --rollback」。
如果这条命令本身不可用，那条提示就是误导——比不提示更糟。
单测 `migrate.rollback()` 函数不算数：用户敲的是**命令行**，
整条链路（参数解析 → 备份选取 → 校验 → 原子替换 → 连接重建）都要通。

实测场景（2026-11-29）
----------------------
  初次 migrate → 插入 2 本书 → --backup → 把 index.db 写成垃圾字节
  → --rollback → 书籍数回到 2，返回码 0

纯标准库、子进程隔离（XUAN_DATA_DIR 指向临时目录，不碰真实数据）。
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


def _run(args: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=300)


class TestRollbackRecovery(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="rollback_qa_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))
        self.env = dict(os.environ, NOVEL_LAB_DATA_DIR=str(self._tmp), XUAN_DATA_DIR=str(self._tmp))
        self.db = self._tmp / "index.db"

    def _books(self) -> int:
        """独立进程直读 SQLite；库坏时返回 -1（不抛，便于断言"坏掉"）。"""
        code = (
            "import sqlite3,os;"
            "p=os.path.join(os.environ['XUAN_DATA_DIR'],'index.db');"
            "c=sqlite3.connect(p);"
            "print(c.execute('select count(*) from books').fetchone()[0])"
        )
        out = _run([sys.executable, "-c", code], self.env)
        if out.returncode != 0:
            return -1
        try:
            return int(out.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return -1

    def _insert_books(self, n: int) -> None:
        rows = [(f"bk{i}", f"书{i}", "src", "done", "2026-11-29", "2026-11-29")
                for i in range(n)]
        code = (
            "import sqlite3,os;"
            "p=os.path.join(os.environ['XUAN_DATA_DIR'],'index.db');"
            "c=sqlite3.connect(p);"
            "c.executemany('insert or replace into books(book_id,title,source_path,status,"
            "imported_at,updated_at) values(?,?,?,?,?,?)'," + repr(rows) + ");"
            "c.commit()"
        )
        out = _run([sys.executable, "-c", code], self.env)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])

    def test_rollback_restores_a_corrupted_database(self):
        out = _run([sys.executable, "-m", "gui.migrate"], self.env)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])

        self._insert_books(2)
        self.assertEqual(self._books(), 2, "前置条件：应能读到 2 本书")

        out = _run([sys.executable, "-m", "gui.migrate", "--backup"], self.env)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])
        backups = sorted(self._tmp.glob("index.db.bak-*"))
        self.assertTrue(backups, "没有生成备份，回滚无从谈起")

        # 破坏线上库
        self.db.write_bytes(b"not a sqlite database at all")
        self.assertEqual(self._books(), -1, "破坏后应当读不出来")

        out = _run([sys.executable, "-m", "gui.migrate", "--rollback"], self.env)
        self.assertEqual(out.returncode, 0,
                         f"--rollback 失败（界面却在宣传这条命令）：{out.stderr[-400:]}")
        self.assertIn("已回滚", out.stdout + out.stderr)

        self.assertEqual(self._books(), 2,
                         "回滚后书籍数没恢复——说明备份/替换链路有问题")

    def test_rollback_without_backup_is_not_silent_success(self):
        """没有任何备份时，不能假装回滚成功。"""
        out = _run([sys.executable, "-m", "gui.migrate"], self.env)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])
        for p in self._tmp.glob("index.db.bak-*"):
            p.unlink()

        out = _run([sys.executable, "-m", "gui.migrate", "--rollback"], self.env)
        combined = out.stdout + out.stderr
        # 允许返回 0 或非 0（CLI 风格），但**必须明确说明找不到备份**
        self.assertTrue(
            ("无" in combined and "备份" in combined) or "没有" in combined,
            f"没有备份时没给出明确说明，用户会以为回滚成功：{combined[-300:]}")


if __name__ == "__main__":
    unittest.main()
