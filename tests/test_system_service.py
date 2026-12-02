"""system_service 单元测试（M5 spec 要求）。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import config, system_service  # noqa: E402
from gui.services import ServiceError  # noqa: E402

_TMP = None
_SAVED = {}


def setUpModule():
    global _TMP, _SAVED
    _TMP = tempfile.mkdtemp(prefix="system_qa_")
    _SAVED["ROOT_DIR"] = config.ROOT_DIR
    config.ROOT_DIR = Path(_TMP)
    for name in ("STATE_ROOT", "STATE_JSON_DIR", "ASSETS_ROOT", "NOVEL_DIR",
                 "CORPUS_DIR", "REPORTS_DIR",
                 # system_service 真的读 config.DB_PATH（健康页报库大小与路径），而
                 # DB_PATH 是 STATE_ROOT 的导入期快照：不一起重定向，这里量到的就是
                 # 用户真实数据目录里的 index.db。
                 "DB_PATH", "LOCK_PATH"):
        _SAVED[name] = getattr(config, name)
        setattr(config, name, config.ROOT_DIR / name.lower())
    config.ASSETS_ROOT.mkdir(parents=True, exist_ok=True)
    config.NOVEL_DIR.mkdir(parents=True, exist_ok=True)
    config.CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    config.STATE_ROOT.mkdir(parents=True, exist_ok=True)
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    # 测试 voice-card
    vc = {
        "meta": {"title": "测试书", "genre": "campus-redemption", "confidence": 0.9},
        "narration": {"pov": "third_limited"},
        "dialogue": {"character_voices": []},
        "emotion_handling": {"mode": "体感"},
        "banned": {"never_used_words": []},
    }
    (config.ASSETS_ROOT / "testbook-voice-card.json").write_text(
        json.dumps(vc, ensure_ascii=False), encoding="utf-8")


def tearDownModule():
    for name, value in _SAVED.items():
        setattr(config, name, value)
    if _TMP:
        shutil.rmtree(_TMP, ignore_errors=True)


class TestSystemStatus(unittest.TestCase):
    def test_returns_expected_keys(self):
        r = system_service.system_status()
        for key in ("disk", "counts", "model", "paths", "python"):
            self.assertIn(key, r)

    def test_counts_assets(self):
        r = system_service.system_status()
        self.assertGreaterEqual(r["counts"]["assets"], 1)

    def test_dir_size_cache_reflects_disk(self):
        """目录体积缓存（2026-10-12）必须反映真实磁盘，且能感知新增文件。

        缓存键是路径字符串 + TTL。风险点：测试隔离会切换 config.*_ROOT，
        若缓存不随路径隔离而失效，测试就会量到上一次运行留下的旧值。
        这里通过 invalidate + 新增文件来验证缓存确实重新统计。
        """
        import os
        os.environ["NOVEL_LAB_SYS_TTL"] = "0"   # 关闭 TTL 快路径，每次重算
        try:
            system_service.invalidate_dir_size_cache()
            before = system_service.system_status()["disk"]["assets_bytes"]

            # 加一个 2KB 文件
            blob = config.ASSETS_ROOT / "cache-probe.json"
            blob.write_text("x" * 2048, encoding="utf-8")
            system_service.invalidate_dir_size_cache()
            after = system_service.system_status()["disk"]["assets_bytes"]

            self.assertGreater(after, before,
                               f"新增文件后体积未变：{before} -> {after}")
            self.assertGreaterEqual(after - before, 2048,
                                    "体积增量小于新增文件大小")
        finally:
            blob = config.ASSETS_ROOT / "cache-probe.json"
            blob.unlink(missing_ok=True)
            os.environ.pop("NOVEL_LAB_SYS_TTL", None)
            system_service.invalidate_dir_size_cache()

    def test_dir_size_cache_actually_hits(self):
        """性能与确定性守卫：TTL 内重复调用必须跳过目录遍历（不再因系统抖动误红）。"""
        import os
        import time
        from unittest import mock

        os.environ.pop("NOVEL_LAB_SYS_TTL", None)   # 用默认 TTL
        probe_dir = config.ASSETS_ROOT / "_perf_probe"
        created = []
        try:
            probe_dir.mkdir(parents=True, exist_ok=True)
            for i in range(300):
                p = probe_dir / f"f{i}.json"
                p.write_text("x" * 64, encoding="utf-8")
                created.append(p)

            system_service.invalidate_dir_size_cache()
            with mock.patch.object(
                system_service, "_scan_dir_size", wraps=system_service._scan_dir_size,
            ) as scan_spy:
                cold_status = system_service.system_status()
                self.assertEqual(scan_spy.call_count, 4)

                for _ in range(10):
                    warm_status = system_service.system_status()
                    self.assertEqual(
                        warm_status["disk"]["assets_bytes"],
                        cold_status["disk"]["assets_bytes"],
                    )
                self.assertEqual(scan_spy.call_count, 4, "TTL 内重复调用不应再次扫描目录")

                os.environ["NOVEL_LAB_SYS_TTL"] = "0"
                system_service.system_status()
                self.assertEqual(scan_spy.call_count, 8, "TTL=0 时应重新扫描 4 个目录")

            os.environ.pop("NOVEL_LAB_SYS_TTL", None)
            system_service.invalidate_dir_size_cache()
            t0 = time.perf_counter()
            cold = system_service._dir_size_cached(probe_dir)
            cold_sec = time.perf_counter() - t0
            t0 = time.perf_counter()
            for _ in range(100):
                warm = system_service._dir_size_cached(probe_dir)
                self.assertEqual(warm, cold)
            warm_sec = (time.perf_counter() - t0) / 100
            self.assertGreater(
                cold_sec, warm_sec * 5,
                f"目录体积缓存未生效：冷 {cold_sec*1000:.2f}ms 热 {warm_sec*1000:.4f}ms，"
                f"倍数仅 {cold_sec/max(warm_sec,1e-9):.1f}x（应 >5x）",
            )
        finally:
            os.environ.pop("NOVEL_LAB_SYS_TTL", None)
            for p in created:
                p.unlink(missing_ok=True)
            try:
                probe_dir.rmdir()
            except OSError:
                pass
            system_service.invalidate_dir_size_cache()

    def test_scan_dir_size_counts_nested_files(self):
        nested = config.ASSETS_ROOT / "_nested_probe" / "sub"
        nested.mkdir(parents=True, exist_ok=True)
        fp = nested / "sample.bin"
        try:
            fp.write_bytes(b"a" * 512)
            size = system_service._scan_dir_size(config.ASSETS_ROOT / "_nested_probe")
            self.assertEqual(size, 512)
        finally:
            fp.unlink(missing_ok=True)
            try:
                nested.rmdir()
                nested.parent.rmdir()
            except OSError:
                pass


class TestComplianceScan(unittest.TestCase):
    def test_scan_all(self):
        r = system_service.compliance_scan()
        self.assertIn("results", r)
        self.assertIn("summary", r)
        self.assertGreaterEqual(r["summary"]["total"], 1)

    def test_scan_single_asset(self):
        r = system_service.compliance_scan(voice="voice:testbook-voice-card")
        self.assertEqual(len(r["results"]), 1)
        self.assertEqual(r["results"][0]["name"], "testbook-voice-card")

    def test_scan_nonexistent_404(self):
        with self.assertRaises(ServiceError) as ctx:
            system_service.compliance_scan(voice="voice:nonexistent")
        self.assertEqual(ctx.exception.code, 404)

    def test_scan_path_traversal_rejected(self):
        with self.assertRaises(ServiceError):
            system_service.compliance_scan(voice="voice:../../etc/passwd")


class TestModelInfo(unittest.TestCase):
    def test_returns_configured_flag(self):
        r = system_service.model_info()
        self.assertIn("configured", r)
        self.assertIn("ready", r)
        self.assertIn("execution_mode", r)
        self.assertIn(r["execution_mode"], ("api_key", "agent_direct"))
        self.assertIn("models", r)
        self.assertIn("note", r)

    def test_execution_mode_switches_with_any_model_ready(self):
        from unittest import mock

        from novel_core import engine_adapter

        with mock.patch.object(engine_adapter, "any_model_ready", return_value=True):
            st = system_service.system_status()
            mi = system_service.model_info()
            self.assertTrue(st["model"]["ready"])
            self.assertEqual(st["model"]["execution_mode"], "api_key")
            self.assertTrue(mi["ready"])
            self.assertEqual(mi["execution_mode"], "api_key")

        with mock.patch.object(engine_adapter, "any_model_ready", return_value=False):
            st = system_service.system_status()
            mi = system_service.model_info()
            self.assertFalse(st["model"]["ready"])
            self.assertEqual(st["model"]["execution_mode"], "agent_direct")
            self.assertFalse(mi["ready"])
            self.assertEqual(mi["execution_mode"], "agent_direct")

    def test_model_id_uses_adapter_id_key(self):
        """engine_adapter.list_models 返回 id/model_name，不得误读 model_id 致 id 为空。"""
        r = system_service.model_info()
        if not r.get("models"):
            self.skipTest("本机未配置模型，跳过 id 键契约")
        for m in r["models"]:
            self.assertIn("id", m)
            self.assertIn("name", m)
            if m.get("name"):
                self.assertTrue(str(m.get("id", "")).strip(),
                                f"模型 {m.get('name')} 的 id 不得为空（键名错配）")


class TestSettings(unittest.TestCase):
    def test_get_settings(self):
        r = system_service.get_settings()
        for key in ("port", "batch_size", "thresholds", "writing", "paths", "env_overrides"):
            self.assertIn(key, r)

    def test_update_thresholds(self):
        r = system_service.update_settings({"thresholds": {"consistency_target": 85}})
        self.assertEqual(r["thresholds"]["consistency_target"], 85)

    def test_update_writing(self):
        r = system_service.update_settings({"writing": {"default_words": 3000}})
        self.assertEqual(r["writing"]["default_words"], 3000)

    def test_invalid_threshold_rejected(self):
        with self.assertRaises(ServiceError):
            system_service.update_settings({"thresholds": {"consistency_target": 150}})

    def test_invalid_words_rejected(self):
        with self.assertRaises(ServiceError):
            system_service.update_settings({"writing": {"default_words": 50}})

    def test_reset_settings(self):
        system_service.update_settings({"thresholds": {"consistency_target": 80}})
        r = system_service.reset_settings()
        self.assertEqual(r["thresholds"]["consistency_target"], 90)  # default


class TestDiskSpaceGuards(unittest.TestCase):
    """磁盘剩余空间必须可见且分析前要拦（2026-11-25 实测缺口）。

    旧实现只报「占用了多少」，不报「还剩多少」：用户磁盘快满时没有任何预警，
    分析跑到一半写失败，已花的模型 token 也白费。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="diskguard_")
        self.addCleanup(self._tmp.cleanup)
        from tests import _isolation
        self._iso = _isolation.isolate_paths(Path(self._tmp.name))
        self._iso.__enter__()
        self.addCleanup(lambda: self._iso.__exit__(None, None, None))
        from gui import db
        db.init_schema()
        self.addCleanup(db.close)

    def test_system_status_reports_free_space(self):
        from gui import system_service
        disk = system_service.system_status()["disk"]
        self.assertIn("free_bytes", disk)
        self.assertIn("low_space", disk)
        self.assertIsInstance(disk["low_space"], bool)

    def test_analysis_blocked_when_no_space(self):
        from gui import services
        from gui.services import ServiceError
        orig = services._ANALYSIS_MIN_FREE_BYTES
        services._ANALYSIS_MIN_FREE_BYTES = 10 ** 18
        try:
            with self.assertRaises(ServiceError) as ctx:
                services._ensure_disk_space_for_analysis("x")
            self.assertEqual(ctx.exception.code, 507)
            self.assertIn("磁盘剩余空间不足", str(ctx.exception))
        finally:
            services._ANALYSIS_MIN_FREE_BYTES = orig

    def test_analysis_allowed_with_normal_space(self):
        from gui import services
        services._ensure_disk_space_for_analysis("x")  # 不应抛


class TestBackupsSummary(unittest.TestCase):
    """系统页的备份列表必须与 --rollback 的可用集合同源（2026-11-29）。

    实测缺陷：界面用 glob("index.db.bak-*") 全收，把 ``index.db.bak-clean``、
    ``index.db.bak-manual-20261014-105914`` 这类手工文件也列成"备份"，
    而 rollback **只认时间戳格式**、根本不会用它们。
    用户看到列表却恢不回去，是最糟的误导。
    """

    def setUp(self):
        from gui import migrate
        self.migrate = migrate
        self._dir = Path(tempfile.mkdtemp(prefix="bk_summary_"))
        self.addCleanup(lambda: shutil.rmtree(self._dir, ignore_errors=True))
        self._saved = config.STATE_ROOT
        config.STATE_ROOT = self._dir
        self.addCleanup(lambda: setattr(config, "STATE_ROOT", self._saved))

    def _touch(self, name: str, size: int = 64) -> None:
        (self._dir / name).write_bytes(b"x" * size)

    def test_only_timestamp_backups_are_listed_as_restorable(self):
        self._touch("index.db.bak-20261128-080000")
        self._touch("index.db.bak-20261129-080000")
        self._touch("index.db.bak-clean")
        self._touch("index.db.bak-manual-20261014-105914")

        data = system_service.system_status()["backups"]
        stamps = [it["timestamp"] for it in data["items"]]
        self.assertEqual(stamps, ["20261128-080000", "20261129-080000"],
                         "界面把不能回滚的手工文件也当成备份列出了")
        self.assertEqual(data["count"], 2)
        self.assertEqual(sorted(data["ignored"]),
                         ["index.db.bak-clean", "index.db.bak-manual-20261014-105914"],
                         "不能自动恢复的手工备份必须如实报出，而不是静默隐藏")

    def test_summary_matches_rollback_candidates(self):
        """两处口径同源：界面列出的 == rollback 会考虑的。"""
        self._touch("index.db.bak-20261129-090000")
        self._touch("index.db.bak-weird")

        listed = {it["name"] for it in system_service.system_status()["backups"]["items"]}
        candidates = {p.name for p in self.migrate.list_backups(self._dir)}
        self.assertEqual(listed, candidates)


if __name__ == "__main__":
    unittest.main()
