"""备份剪枝只应清理自己产出的备份，绝不碰用户手工放的文件（2026-11-29）。

缺陷
----
``prune_backups`` 原用 ``glob("*.bak-*")`` 全量枚举。备份名是固定宽度时间戳、
字符串序即时间序，但用户手工放的文件名（``index.db.bak-clean``、
``index.db.bak-manual-20261014-105914``）里 'c'/'m' 都大于 '2'，
在升序里排到**最后**，于是：

  · 手工文件挤占 ``keep`` 名额，把真正的时间戳备份挤出保留窗口
  · 极端情况（手工文件数 ≥ keep）会把**全部可回滚备份删光**，
    而 ``--rollback`` 又不认手工文件 → 用户此后没有任何能恢复的备份

实测构造：3 个时间戳 + 2 个手工，keep=3 —— 旧代码删掉 2 个真实备份。

修法：剪枝只处理 ``BACKUP_NAME_RE`` 命中的（即本函数自己能产出的），
手工文件属于用户资产，本函数无权处置。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolation  # noqa: E402

from gui import db, migrate  # noqa: E402


class TestPruneLeavesManualBackupsAlone(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="prune_qa_"))
        # 用既有隔离器：它会把 STATE_ROOT 连同 DB_PATH / LOCK_PATH 等派生常量
        # 一起重定向。手写 patch 会踩 test_config_isolation 的守卫。
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))
        db.init_schema()
        # 备份目录 = 主库所在目录（与生产一致）
        self._dir = db.db_path().parent
        self._dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        db.close()
        self._iso.__exit__(None, None, None)

    def _touch(self, name: str) -> None:
        (self._dir / name).write_bytes(b"x" * 32)

    def _names(self) -> list[str]:
        return sorted(p.name for p in self._dir.glob("index.db.bak-*"))

    def test_manual_backups_do_not_displace_real_backups(self):
        for stamp in ("20261126-080000", "20261127-080000", "20261128-080000"):
            self._touch(f"index.db.bak-{stamp}")
        self._touch("index.db.bak-clean")
        self._touch("index.db.bak-manual-20261014-105914")

        removed = migrate.prune_backups(keep=3)

        self.assertEqual(removed, [],
                         "只有 3 个可剪枝的备份（keep=3），不该删任何东西；"
                         f"实际删了 {[p.name for p in removed]}")
        remaining = self._names()
        self.assertIn("index.db.bak-clean", remaining, "手工备份被误删了")
        self.assertIn("index.db.bak-manual-20261014-105914", remaining,
                      "手工备份被误删了")
        for stamp in ("20261126-080000", "20261127-080000", "20261128-080000"):
            self.assertIn(f"index.db.bak-{stamp}", remaining,
                          "可回滚的真实备份被手工文件挤掉了")

    def test_prunes_old_real_backups_only(self):
        for stamp in ("20261126-080000", "20261127-080000", "20261128-080000",
                      "20261129-080000"):
            self._touch(f"index.db.bak-{stamp}")
        self._touch("index.db.bak-clean")

        removed = [p.name for p in migrate.prune_backups(keep=3)]

        self.assertEqual(removed, ["index.db.bak-20261126-080000"],
                         f"应只删最旧的那个真实备份，实际删了 {removed}")
        self.assertIn("index.db.bak-clean", self._names(), "手工备份不该被删")

    def test_keep_floor_still_protects(self):
        """D21 的最小保留保护不能被这次改动破坏：keep=0 也要留 1 个。"""
        self._touch("index.db.bak-20261128-080000")
        self._touch("index.db.bak-20261129-080000")
        removed = migrate.prune_backups(keep=0)
        self.assertEqual([p.name for p in removed],
                         ["index.db.bak-20261128-080000"],
                         "keep=0 时应按 keep=1 处理，只删较旧的那个")
        self.assertEqual(self._names(), ["index.db.bak-20261129-080000"],
                         "keep=0 把备份删光了——数据安全网会消失")


if __name__ == "__main__":
    unittest.main()
