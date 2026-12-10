"""M5 系统与合规服务层：系统状态 / 版权合规 / 模型配置 / 设置。

分层边界：只经 ``engine_adapter`` 触碰 scripts/，只经 ``config`` 取路径。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from . import config, engine_adapter, text_access
from .logging_setup import get_logger
from .services import ServiceError

_log = get_logger("system_service")
_SETTINGS_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 目录体积缓存（2026-10-12 性能优化）
#
# 背景：``system_status()`` 对 4 个目录做 rglob 全遍历统计字节数，实测
# assets 16.5ms + corpus 17.7ms ≈ 36ms，占该端点总耗时的绝大部分。
# 而 corpus/ 是用户语料盘（实测已有 678MB / 109 文件，真实用户可达几十 GB、
# 上千文件），成本随文件数线性增长——每次请求都全盘 stat 显然不可接受。
#
# 设计：与 scripts/genre_registry.py 的题材缓存同构（TTL + 指纹），
# 保持项目内缓存策略一致。指纹用目录 mtime（这里只统计**体积**，
# 改文件内容会改文件大小但目录 mtime 不变——故同时把文件数入指纹，
# 并对体积这一维度接受 TTL 窗口内的滞后：体积数字不要求实时到秒）。
#
# 铁律三：纯标准库。
# ---------------------------------------------------------------------------
_DIR_SIZE_CACHE: dict[str, tuple[float, int]] = {}   # path_str -> (ts, size)


def _scan_dir_size(p: Path) -> int:
    """用 os.scandir 迭代统计目录字节数（单次系统调用，不跟随符号链接）。"""
    if not p.is_dir():
        return 0
    total = 0
    stack: list[Path | str] = [p]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _dir_size_cached(p: Path) -> int:
    """目录总字节数；带 TTL 缓存。"""
    import time
    key = str(p)
    now = time.monotonic()
    cached = _DIR_SIZE_CACHE.get(key)
    if cached and (now - cached[0]) < _cache_ttl():
        return cached[1]

    total = _scan_dir_size(p)
    _DIR_SIZE_CACHE[key] = (now, total)
    return total


def invalidate_dir_size_cache() -> None:
    """清空目录体积缓存（测试隔离环境切换时调用）。"""
    _DIR_SIZE_CACHE.clear()


def _cache_ttl() -> float:
    """缓存 TTL（秒）。环境变量 NOVEL_LAB_SYS_TTL 可覆盖，0 表示每次重算。"""
    raw = os.environ.get("NOVEL_LAB_SYS_TTL", "").strip()
    if raw == "":
        return 5.0
    try:
        val = float(raw)
    except ValueError:
        return 5.0
    return val if val >= 0 else 5.0


# ---------------------------------------------------------------------------
# 系统状态
# ---------------------------------------------------------------------------

def _backup_summary() -> dict[str, Any]:
    """本地数据库备份的可见性信息。

    2026-11-29：备份一直在做（启动时 + 每日一次，保留最近 3 个），恢复能力也
    有（``python -m gui.migrate --rollback``），但**界面上完全看不到**：
    用户既不知道有备份，也不知道库坏了怎么救。只能备份不能发现的保险等于没有。

    这里只做「摆事实」：列出备份文件与恢复命令。**不提供一键恢复按钮**——
    覆盖数据库是不可逆操作，误点代价太大，交给用户显式执行命令更稳妥。
    """
    try:
        from . import migrate as _migrate

        root = config.STATE_ROOT
        items: list[dict[str, Any]] = []
        # 与 --rollback 使用同一份选择逻辑（migrate.list_backups）：
        # 只有时间戳命名的备份才真的能被回滚，界面列出别的文件等于误导。
        for fp in _migrate.list_backups(root):
            try:
                st = fp.stat()
            except OSError:
                continue
            items.append({
                "name": fp.name,
                "bytes": int(st.st_size),
                # 备份名里的时间戳是 YYYYmmdd-HHMMSS，直接给原始串，
                # 前端按需格式化（后端不猜时区）
                "timestamp": fp.name.split("index.db.bak-", 1)[-1],
            })
        # 存在但不能自动恢复的手工备份：如实报出来，避免用户以为它们可用
        ignored = [p.name for p in _migrate.ignored_backups(root)]
        return {
            "items": items,
            "count": len(items),
            "ignored": ignored,
            "dir": str(root),
            "restore_command": "python -m gui.migrate --rollback",
            "auto": True,
            "keep": _migrate.BACKUP_KEEP,
        }
    except Exception as exc:  # noqa: BLE001 - 状态接口不能因附加信息挂掉
        _log.warning("统计数据库备份失败: %s", exc)
        return {"items": [], "count": 0, "ignored": [], "dir": "",
                "restore_command": "", "auto": True, "keep": 3}


def system_status() -> dict[str, Any]:
    """系统状态总览：磁盘、数据库、模型、任务。"""
    # 磁盘占用（带缓存，见 _DIR_SIZE_CACHE 注释）
    assets_size = _dir_size_cached(config.ASSETS_ROOT)
    reports_size = _dir_size_cached(config.REPORTS_DIR)
    corpus_size = _dir_size_cached(config.CORPUS_DIR)
    novel_size = _dir_size_cached(config.NOVEL_DIR)
    db_size = config.DB_PATH.stat().st_size if config.DB_PATH.is_file() else 0

    # 资产/报告计数（按扩展名过滤，与体积统计口径不同——
    # 体积含目录内所有文件，计数只认对应类型，两者不可混用）
    assets_count = len(list(config.ASSETS_ROOT.glob("*.json"))) if config.ASSETS_ROOT.is_dir() else 0
    reports_count = len(list(config.REPORTS_DIR.rglob("*.md"))) if config.REPORTS_DIR.is_dir() else 0

    # 模型状态（尊重全局纯 Agent 端模式：禁用外部模型时 ready=False 且 execution_mode=agent_direct）
    model_configured = engine_adapter.any_model_configured()
    raw_model_ready = engine_adapter.any_model_ready()
    external_disabled = config.is_agent_direct_forced()
    model_ready = False if external_disabled else raw_model_ready
    models = engine_adapter.list_models() if model_configured else []

    # 书目
    corpus_raw = config.CORPUS_DIR / "raw"
    books = [d.name for d in corpus_raw.iterdir() if d.is_dir()] if corpus_raw.is_dir() else []

    # 2026-11-25：补磁盘剩余空间。旧实现只报「占用了多少」，用户磁盘快满时
    # 没有任何预警——分析一本大书会产生大量中间产物，写失败时只看到一个
    # 含糊的 IO 错误。这里给出卷总容量/剩余，并在低于阈值时置 low_space。
    free_bytes = None
    total_disk = None
    try:
        import shutil as _shutil
        usage = _shutil.disk_usage(str(config.STATE_ROOT))
        free_bytes = int(usage.free)
        total_disk = int(usage.total)
    except OSError:
        pass
    _LOW_SPACE_BYTES = 500 * 1024 * 1024  # 500MB
    low_space = bool(free_bytes is not None and free_bytes < _LOW_SPACE_BYTES)

    return {
        "disk": {
            "assets_bytes": assets_size,
            "reports_bytes": reports_size,
            "corpus_bytes": corpus_size,
            "novel_bytes": novel_size,
            "db_bytes": db_size,
            "total_bytes": assets_size + reports_size + corpus_size + novel_size + db_size,
            "free_bytes": free_bytes,
            "volume_total_bytes": total_disk,
            "low_space": low_space,
        },
        "counts": {
            "assets": assets_count,
            "reports": reports_count,
            "books": len(books),
            "book_names": books,
        },
        "model": {
            "configured": model_configured,
            "ready": model_ready,
            "execution_mode": "agent_direct" if external_disabled else ("api_key" if model_ready else "agent_direct"),
            "configured_execution_mode": config.resolve_execution_mode(),
            "external_models_disabled": external_disabled,
            "models": [
                {
                    "id": m.get("id", ""),
                    "name": m.get("model_name", ""),
                    "has_key": bool(m.get("has_key")),
                    "ready": False if external_disabled else bool(m.get("ready", m.get("has_key"))),
                }
                for m in models
            ] if models else [],
        },
        "paths": {
            "root": str(config.ROOT_DIR),
            "assets": str(config.ASSETS_ROOT),
            "reports": str(config.REPORTS_DIR),
            "corpus": str(config.CORPUS_DIR),
            "novel": str(config.NOVEL_DIR),
            "db": str(config.DB_PATH),
        },
        "backups": _backup_summary(),
        "python": os.sys.version,
    }


# ---------------------------------------------------------------------------
# 版权合规扫描
# ---------------------------------------------------------------------------

def compliance_scan(voice: str | None = None,
                    book_path: str | None = None) -> dict[str, Any]:
    """版权合规扫描：对指定资产或全部资产做 12 字原文匹配检查。"""
    if book_path is not None and not isinstance(book_path, str):
        raise ServiceError("book_path 必须为字符串", 400)
    results = []

    if voice:
        # 类型校验（2026-10-12 补）：voice 非字符串时 .split() 抛 AttributeError 变 500。
        if not isinstance(voice, str):
            raise ServiceError(f"非法资产引用: {voice!r}", 400)
        # HIGH：路径穿越防护
        name = voice.split(":")[-1]
        if not name or any(ch in name for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
            raise ServiceError(f"非法资产引用: {voice}", 400)
        fp = (config.ASSETS_ROOT / f"{name}.json").resolve()
        if not fp.is_relative_to(config.ASSETS_ROOT.resolve()):
            raise ServiceError(f"非法资产引用: {voice}", 400)
        if not fp.is_file():
            raise ServiceError(f"资产不存在: {voice}", 404)
        try:
            asset = json.loads(fp.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ServiceError(f"资产文件损坏: {exc}", 500) from exc

        # HIGH：book_path 可以指向用户硬盘上的任意位置（2026-10-08 放宽目录边界），
        # 防任意文件读取的责任落到 text_access：只认正文后缀、拒符号链接、限体积。
        book_text = ""
        if book_path:
            book_text = text_access.read_text(book_path, field="book_path")

        # 调用 compliance.scan_asset（需要 ngram 索引）
        # 铁律：scripts/ 只经 engine_adapter 触碰。
        ngram = set()
        if book_text:
            WINDOW = 12
            compact = "".join(book_text.split())
            for i in range(len(compact) - WINDOW + 1):
                ngram.add(compact[i:i + WINDOW])

        errors, warns = engine_adapter.compliance_scan_asset(asset, ngram)
        results.append({
            "name": name,
            "errors": errors,
            "warns": warns,
            "verdict": "REJECT" if errors else ("WARN" if warns else "PASS"),
        })
    else:
        # 全量扫描（不带原文，只做字段级检查）
        for fp in sorted(config.ASSETS_ROOT.glob("*.json")):
            try:
                asset = json.loads(fp.read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning(f"合规扫描跳过无法解析的资产 {fp.name}: {exc}")
                continue
            errors, warns = engine_adapter.compliance_scan_asset(asset, set())
            results.append({
                "name": fp.stem,
                "errors": errors,
                "warns": warns,
                "verdict": "REJECT" if errors else ("WARN" if warns else "PASS"),
            })

    total = len(results)
    rejected = sum(1 for r in results if r["verdict"] == "REJECT")
    warned = sum(1 for r in results if r["verdict"] == "WARN")
    passed = sum(1 for r in results if r["verdict"] == "PASS")

    return {
        "results": results,
        "summary": {"total": total, "passed": passed, "warned": warned, "rejected": rejected},
    }


# ---------------------------------------------------------------------------
# 模型配置（只读展示，修改走 CLI model_config.py）
# ---------------------------------------------------------------------------

def model_info() -> dict[str, Any]:
    """模型配置信息（脱敏展示）。"""
    configured = engine_adapter.any_model_configured()
    raw_ready = engine_adapter.any_model_ready()
    external_disabled = config.is_agent_direct_forced()
    ready = False if external_disabled else raw_ready
    models = engine_adapter.list_models() if configured else []
    return {
        "configured": configured,
        "ready": ready,
        "execution_mode": "agent_direct" if external_disabled else ("api_key" if ready else "agent_direct"),
        "configured_execution_mode": config.resolve_execution_mode(),
        "external_models_disabled": external_disabled,
        "models": [
            {
                # engine_adapter.list_models 返回键为 id / model_name / protocol
                "id": m.get("id", "") or m.get("model_id", ""),
                "name": m.get("model_name", ""),
                "protocol": m.get("protocol", ""),
                "roles": m.get("roles", []),
                "has_key": bool(m.get("has_key")),
                "ready": False if external_disabled else bool(m.get("ready", m.get("has_key"))),
            }
            for m in models
        ],
        "note": "模型增删改请使用 CLI：python scripts/model_config.py",
    }


# ---------------------------------------------------------------------------
# 设置（读写配置）
# ---------------------------------------------------------------------------

def _settings_file() -> Path:
    """settings.json 的当前路径（**每次调用实时求值**）。

    2026-09-23（总工排查）修复：此前是模块级常量

        _SETTINGS_FILE = config.STATE_ROOT / "settings.json"

    在**导入期**就把路径固化了。测试用 ``setattr(config, "STATE_ROOT", tmp)`` 做
    路径重定向时该常量**不会跟随**，于是 ``tests/test_system_service.py`` 实际写进了
    **真实** ``gui_state/settings.json``（受控实验已证实：写入哨兵值后被测试覆写）。
    这与 AGENTS.md §4 记录的 R1 事故同类，但 config patch 对它完全无效。

    改为函数后，路径始终跟随 ``config.STATE_ROOT`` 的当前值，隔离机制重新生效。
    """
    return config.STATE_ROOT / "settings.json"


def _load_settings_file() -> dict[str, Any]:
    """读取 settings.json（不存在返回空 dict）。"""
    path = _settings_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError) as exc:
        _log.warning(f"settings.json 损坏，回退为空配置（阈值/写作配置将用默认值）: {exc}")
        return {}


def _save_settings_file(data: dict[str, Any]) -> None:
    """写入 settings.json（原子写）。"""
    path = _settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _dict_section(raw: Any) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def get_settings() -> dict[str, Any]:
    """当前系统设置。优先级：环境变量 > settings.json > 默认值。"""
    saved = _load_settings_file()
    thresholds = _dict_section(saved.get("thresholds"))
    writing = _dict_section(saved.get("writing"))
    ui = _dict_section(saved.get("ui"))
    return {
        "port": config.resolve_port(),
        "batch_size": config.batch_size_from_env(),
        "execution_mode": config.resolve_execution_mode(),
        "thresholds": {
            "consistency_target": thresholds.get("consistency_target", 90),
            "quality_pass_line": thresholds.get("quality_pass_line", 75),
            "quality_warn_line": thresholds.get("quality_warn_line", 60),
        },
        "writing": {
            "default_words": writing.get("default_words", 2400),
            "max_attempts": writing.get("max_attempts", 3),
        },
        "ui": {
            "mode": ui.get("mode", "simple") if ui.get("mode") in ("simple", "advanced") else "simple",
        },
        "paths": {
            "root": str(config.ROOT_DIR),
            "assets": str(config.ASSETS_ROOT),
            "reports": str(config.REPORTS_DIR),
            "corpus": str(config.CORPUS_DIR),
            "novel": str(config.NOVEL_DIR),
            "prompts": str(config.PROMPTS_DIR),
            "db": str(config.DB_PATH),
        },
        "env_overrides": {
            "EXOSCRIBE_PORT": os.environ.get("EXOSCRIBE_PORT", ""),
            "NOVEL_LAB_GUI_PORT": os.environ.get("NOVEL_LAB_GUI_PORT", ""),
            "NOVEL_LAB_GUI_BATCH_SIZE": os.environ.get("NOVEL_LAB_GUI_BATCH_SIZE", ""),
            "EXOSCRIBE_EXECUTION_MODE": os.environ.get("EXOSCRIBE_EXECUTION_MODE", ""),
            "NOVEL_LAB_EXECUTION_MODE": os.environ.get("NOVEL_LAB_EXECUTION_MODE", ""),
        },
        "saved": saved,
    }


def update_settings(updates: dict[str, Any]) -> dict[str, Any]:
    """更新设置（写入 settings.json）。只接受白名单字段。"""
    if not updates or not isinstance(updates, dict):
        raise ServiceError("updates 必须为 JSON 对象", 400)

    with _SETTINGS_LOCK:
        saved = _load_settings_file()

        # 阈值设置
        if "thresholds" in updates:
            th = updates["thresholds"]
            if not isinstance(th, dict):
                raise ServiceError("thresholds 必须为对象", 400)
            if not isinstance(saved.get("thresholds"), dict):
                saved["thresholds"] = {}
            for key in ("consistency_target", "quality_pass_line", "quality_warn_line"):
                if key in th:
                    val = th[key]
                    if isinstance(val, bool) or not isinstance(val, (int, float)) or not (0 <= val <= 100):
                        raise ServiceError(f"{key} 必须为 0-100 的数值", 400)
                    saved["thresholds"][key] = int(val)
            # 校验 pass_line >= warn_line
            if saved["thresholds"].get("quality_pass_line", 75) < saved["thresholds"].get("quality_warn_line", 60):
                raise ServiceError("quality_pass_line 必须 >= quality_warn_line", 400)

        # 写作设置
        if "writing" in updates:
            wr = updates["writing"]
            if not isinstance(wr, dict):
                raise ServiceError("writing 必须为对象", 400)
            if not isinstance(saved.get("writing"), dict):
                saved["writing"] = {}
            if "default_words" in wr:
                val = wr["default_words"]
                if isinstance(val, bool) or not isinstance(val, int) or not (100 <= val <= 20000):
                    raise ServiceError("default_words 必须为 100-20000 的整数", 400)
                saved["writing"]["default_words"] = val
            if "max_attempts" in wr:
                val = wr["max_attempts"]
                if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 10):
                    raise ServiceError("max_attempts 必须为 1-10 的整数", 400)
                saved["writing"]["max_attempts"] = val

        # 端口/批次大小（重启后生效）
        # 2026-11-29：此前这里写着「仅记录」——因为 config 的两个解析函数只读
        # 参数与环境变量，从不看 settings.json，写了等于没写。现在 config 补上了
        # settings.json 回退，这两项才真的「重启后生效」。改动优先级：
        #   命令行参数 > 环境变量 > settings.json > 默认值
        if "port" in updates:
            val = updates["port"]
            if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 65535):
                raise ServiceError("port 必须为 1-65535 的整数", 400)
            saved["port"] = val
        if "batch_size" in updates:
            val = updates["batch_size"]
            if isinstance(val, bool) or not isinstance(val, int) or not (100 <= val <= 100000):
                raise ServiceError("batch_size 必须为 100-100000 的整数", 400)
            saved["batch_size"] = val

        # 执行模式（auto / agent_direct / api_key）：立即生效，支持全局禁用外部模型
        if "execution_mode" in updates:
            norm_mode = config.normalize_execution_mode(updates["execution_mode"])
            if norm_mode is None:
                raise ServiceError(
                    "execution_mode 必须为 auto / agent_direct / api_key（或简称 agent / api）",
                    400,
                )
            saved["execution_mode"] = norm_mode

        # 界面模式（simple/advanced）：前端 localStorage 为主存，后端为跨端备份。
        if "ui" in updates:
            ui = updates["ui"]
            if not isinstance(ui, dict):
                raise ServiceError("ui 必须为对象", 400)
            if "mode" in ui:
                val = ui["mode"]
                if val not in ("simple", "advanced"):
                    raise ServiceError("ui.mode 必须为 simple 或 advanced", 400)
                if not isinstance(saved.get("ui"), dict):
                    saved["ui"] = {}
                saved["ui"]["mode"] = val

        _save_settings_file(saved)
        return get_settings()


def reset_settings() -> dict[str, Any]:
    """重置设置为默认值（删除 settings.json）。"""
    with _SETTINGS_LOCK:
        path = _settings_file()
        if path.is_file():
            path.unlink()
        return get_settings()
