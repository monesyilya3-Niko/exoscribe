"""端口与批次大小必须真的读 settings.json（2026-11-29）。

问题
----
``system_service.update_settings`` 接受并写入 ``port`` 与 ``batch_size``，
但 ``config.resolve_port`` / ``config.batch_size_from_env`` **只读参数与环境
变量**，从不看 settings.json——设置了永远不生效。

设置页把这两项做成只读展示（配「需重启」chip + 环境变量提示），所以界面上
看不出毛病，但 API 这一层是个只写不读的假开关。

修法
----
两个解析函数都补上 settings.json 回退，保持原有优先级：
    参数 > 环境变量 > settings.json > 默认值
解析失败（文件缺失 / JSON 损坏 / 类型不对）一律回退默认值——
配置问题绝不能让服务起不来。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _isolation  # noqa: E402

from gui import config  # noqa: E402


class TestSettingsFallback(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="cfg_fallback_"))
        # 用既有隔离器：它会把 STATE_ROOT 连同 DB_PATH / LOCK_PATH 等派生常量
        # 一起重定向。手写 mock.patch.object(config, "STATE_ROOT", ...) 会踩
        # test_config_isolation 的守卫（派生常量是导入期快照，带不动）。
        self._iso = _isolation.isolate_paths(self._tmp)
        self._iso.__enter__()
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, ignore_errors=True))

    def tearDown(self):
        self._iso.__exit__(None, None, None)

    def _write(self, data) -> None:
        # 必须写到隔离后的 config.STATE_ROOT——isolation 会把 STATE_ROOT 指到
        # 临时树里的子目录，写 self._tmp 根目录 config 读不到。
        root = config.STATE_ROOT
        root.mkdir(parents=True, exist_ok=True)
        (root / "settings.json").write_text(
            data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def test_defaults_when_no_settings_file(self):
        self.assertEqual(config.batch_size_from_env(), config.DEFAULT_BATCH_SIZE)
        self.assertEqual(config.resolve_port(), config.DEFAULT_PORT)

    def test_settings_json_takes_effect(self):
        self._write({"batch_size": 6000, "port": 8123})
        self.assertEqual(config.batch_size_from_env(), 6000,
                         "settings.json 里的 batch_size 没生效——那就是个假开关")
        self.assertEqual(config.resolve_port(), 8123,
                         "settings.json 里的 port 没生效——「重启后生效」是假的")

    def test_explicit_port_argument_still_wins(self):
        self._write({"port": 8123})
        self.assertEqual(config.resolve_port(9000), 9000)

    def test_env_var_still_wins(self):
        self._write({"batch_size": 6000})
        with mock.patch.object(config, "_ENV_PORT", "7777"), \
             mock.patch.dict(config.os.environ, {"NOVEL_LAB_GUI_BATCH_SIZE": "1234"}):
            self.assertEqual(config.resolve_port(), 7777)
            self.assertEqual(config.batch_size_from_env(), 1234)

    def test_bad_settings_values_fall_back(self):
        """坏值/坏类型不能让服务起不来——一律回退默认。"""
        for bad in ({"batch_size": "6000"}, {"batch_size": -5}, {"port": 0},
                    {"port": 99999}, {"port": True}, {"batch_size": True}):
            self._write(bad)
            self.assertEqual(config.batch_size_from_env(), config.DEFAULT_BATCH_SIZE,
                             f"{bad} 应当回退默认批次")
            self.assertEqual(config.resolve_port(), config.DEFAULT_PORT,
                             f"{bad} 应当回退默认端口")

    def test_corrupt_json_falls_back(self):
        self._write("{ this is not json")
        self.assertEqual(config.batch_size_from_env(), config.DEFAULT_BATCH_SIZE)
        self.assertEqual(config.resolve_port(), config.DEFAULT_PORT)


if __name__ == "__main__":
    unittest.main()
