"""M1 高级分析 + M4 资产写入服务层。

M1：蒸馏 / 题材聚合 / 批量拆书状态
M4：资产编辑 / 新建 / 删除
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from . import config, engine_adapter, migrate
from .logging_setup import get_logger
from .services import ServiceError

_log = get_logger("advanced_service")


def _voice_card_genre(data: Any) -> str | None:
    """安全提取 voice-card 的题材字段，容忍非 dict 顶层或 meta: null。"""
    if not isinstance(data, dict):
        return None
    meta = data.get("meta")
    if not isinstance(meta, dict):
        return None
    genre = meta.get("genre")
    return genre if isinstance(genre, str) else None


# ---------------------------------------------------------------------------
# M1: 蒸馏
# ---------------------------------------------------------------------------

def distill_genre(genre: str, book_names: list[str] | None = None) -> dict[str, Any]:
    """触发题材蒸馏：跨书聚合资产 → distilled JSON。"""
    if not genre or not genre.strip():
        raise ServiceError("genre 不能为空", 400)
    genre = genre.strip()

    # 收集该题材的书
    assets_root = config.ASSETS_ROOT
    books = []
    for fp in sorted(assets_root.glob("*-voice-card.json")):
        if "distilled" in fp.stem:
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8-sig"))
            if _voice_card_genre(data) == genre:
                books.append(fp.stem.replace("-voice-card", ""))
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning(f"跳过无法解析的 voice-card {fp.name}: {exc}")
            continue

    if book_names:
        books = [b for b in books if b in book_names]

    if len(books) < 2:
        raise ServiceError(f"题材 {genre} 仅有 {len(books)} 本书，蒸馏需要 ≥2 本", 400)

    # HIGH：genre 用于拼路径，必须白名单校验
    import re as _re
    if not _re.fullmatch(r"[A-Za-z0-9_-]+", genre):
        raise ServiceError(f"非法 genre 名: {genre!r}", 400)

    # 调用 distill（CRITICAL：必须调 run_distill 而非 distill_genre，后者不写盘）
    # 铁律：scripts/ 只经 engine_adapter 触碰。
    # 写盘门禁失败（payload 不合法）抛 ValueError；这是**可诊断的输入问题**，
    # 必须转成 400 可读错误，否则会冒到路由层变成 500，用户只看到「服务器内部错误」。
    try:
        result = engine_adapter.distill_run(genre, book_names=books)
    except ValueError as exc:
        raise ServiceError(f"蒸馏写盘门禁失败：{exc}", 400) from exc
    written = result.get("written", [])

    # 重索引
    for fp_str in written:
        fp = Path(fp_str)
        if fp.is_file():
            migrate.sync_asset(fp)

    return {
        "genre": genre,
        "books": books,
        "written": [Path(w).name for w in written],
        "dimensions": list(result.get("dimensions", {}).keys()),
    }


def distill_status(genre: str) -> dict[str, Any]:
    """查看题材蒸馏状态：已有 distilled 资产 + 可蒸馏的书。"""
    if not genre or not genre.strip():
        raise ServiceError("genre 不能为空", 400)
    genre = genre.strip()
    # 安全：genre 用于拼 glob 路径，必须白名单校验（与 distill_genre 一致）。
    import re as _re
    if not _re.fullmatch(r"[A-Za-z0-9_-]+", genre):
        raise ServiceError(f"非法 genre 名: {genre!r}", 400)

    # 已有 distilled 资产
    distilled = []
    for fp in sorted(config.ASSETS_ROOT.glob(f"{genre}-*-distilled.json")):
        distilled.append(fp.stem)

    # 可蒸馏的书
    books = []
    for fp in sorted(config.ASSETS_ROOT.glob("*-voice-card.json")):
        if "distilled" in fp.stem:
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8-sig"))
            if _voice_card_genre(data) == genre:
                books.append(fp.stem.replace("-voice-card", ""))
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning(f"跳过无法解析的 voice-card {fp.name}: {exc}")
            continue

    return {
        "genre": genre,
        "books": books,
        "book_count": len(books),
        "distilled_assets": distilled,
        "can_distill": len(books) >= 2,
    }


# ---------------------------------------------------------------------------
# M1: 题材聚合
# ---------------------------------------------------------------------------

def aggregate_genre(genre: str) -> dict[str, Any]:
    """聚合题材包：≥3 本同题材 → genre-pack。"""
    if not genre or not genre.strip():
        raise ServiceError("genre 不能为空", 400)
    genre = genre.strip()

    # 检查书数
    books = []
    for fp in sorted(config.ASSETS_ROOT.glob("*-voice-card.json")):
        if "distilled" in fp.stem:
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8-sig"))
            if _voice_card_genre(data) == genre:
                books.append(fp.stem.replace("-voice-card", ""))
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning(f"跳过无法解析的 voice-card {fp.name}: {exc}")
            continue

    if len(books) < 3:
        raise ServiceError(f"题材 {genre} 仅有 {len(books)} 本书，聚合需要 ≥3 本", 400)

    # HIGH：genre 白名单校验
    import re as _re
    if not _re.fullmatch(r"[A-Za-z0-9_-]+", genre):
        raise ServiceError(f"非法 genre 名: {genre!r}", 400)

    # 聚合需调用 pass5_aggregate 的 CLI 入口；此处同步附带离线特征共性与阈值分布预览
    out_path = config.ASSETS_ROOT / f"{genre}-genre-pack.json"
    preview = {}
    try:
        preview = engine_adapter.preview_aggregate_genre(genre)
    except Exception as exc:  # noqa: BLE001
        _log.warning("生成题材聚合预览失败 %s: %s", genre, exc)

    return {
        "genre": genre,
        "books": books,
        "book_count": len(books),
        "thresholds": preview.get("thresholds", {}),
        "feature_rates": preview.get("feature_rates", {}),
        "prompt": preview.get("prompt", ""),
        "note": f"已在本地完成 {len(books)} 本书特征共性统计；如需 LLM 生成正式题材包可执行：python novel.py 聚合 --genre {genre}",
        "target_path": str(out_path),
    }


# ---------------------------------------------------------------------------
# M1: 批量拆书状态
# ---------------------------------------------------------------------------

def batch_status() -> dict[str, Any]:
    """批量拆书状态：corpus/raw/ 下各书的 pass 完成情况。"""
    raw_root = config.CORPUS_DIR / "raw"
    books = []
    if raw_root.is_dir():
        for child in sorted(raw_root.iterdir()):
            if not child.is_dir():
                continue
            passes = {}
            for p in ["pass1_structure", "pass2_character", "pass3_style", "pass4_commercial", "pass5_craft"]:
                fp = child / f"{p}.json"
                passes[p] = fp.is_file()
            has_assets = any(config.ASSETS_ROOT.glob(f"{child.name}-*.json"))
            books.append({
                "name": child.name,
                "passes": passes,
                "pass_count": sum(1 for v in passes.values() if v),
                "has_assets": has_assets,
            })
    return {"books": books, "total": len(books)}


# ---------------------------------------------------------------------------
# M4: 资产写入
# ---------------------------------------------------------------------------

def _resolve_asset_fp(raw_id_or_name: str, *, allow_kind_prefix: bool, label: str) -> tuple[str, Path]:
    """统一资产名/ID 校验与路径消解（拦截路径穿越、Windows 盘符注入 `D:foo` 与控制字符）。"""
    from . import text_access

    if not isinstance(raw_id_or_name, str):
        raise ServiceError(f"非法{label}: {raw_id_or_name}", 400)
    if allow_kind_prefix and ":" in raw_id_or_name:
        _prefix, _, name = raw_id_or_name.partition(":")
        if ":" in name:
            raise ServiceError(f"非法{label}: {raw_id_or_name}", 400)
    else:
        name = raw_id_or_name
    if (not name or name in (".", "..")
            or any(ch in name for ch in ("/", "\\", "..", ":", "\x00", "\n", "\r"))
            or any(ch in text_access.WIN_ILLEGAL_CHARS for ch in name)
            or name.split(".")[0].upper() in text_access.WIN_RESERVED_NAMES):
        raise ServiceError(f"非法{label}: {raw_id_or_name}", 400)
    assets_root = config.ASSETS_ROOT
    assets_root.mkdir(parents=True, exist_ok=True)
    fp = (assets_root / f"{name}.json").resolve()
    if not fp.is_relative_to(assets_root.resolve()):
        raise ServiceError(f"非法{label}: {raw_id_or_name}", 400)
    return name, fp


def _atomic_write_asset(fp: Path, content: dict[str, Any]) -> None:
    import os
    import threading

    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_name(f"{fp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, fp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def update_asset(kind: str, asset_id: str, content: dict[str, Any]) -> dict[str, Any]:
    """更新资产 JSON 内容（原子写入 + 索引与题材缓存同步）。"""
    if not content or not isinstance(content, dict):
        raise ServiceError("content 必须为 JSON 对象", 400)

    name, fp = _resolve_asset_fp(asset_id, allow_kind_prefix=True, label="资产 ID")
    if not fp.is_file():
        raise ServiceError(f"资产不存在: {asset_id}", 404)

    errs, warns = engine_adapter.validate_asset_card(content, fp.name)
    _atomic_write_asset(fp, content)

    migrate.sync_asset(fp)
    from . import asset_index
    asset_index.index.invalidate()
    engine_adapter.invalidate_genre_cache()

    return {
        "name": name,
        "path": migrate.rel_path(fp),
        "updated": True,
        "validation_warnings": list(errs) + list(warns),
    }


def delete_asset(kind: str, asset_id: str) -> dict[str, Any]:
    """删除资产（移到回收站 + 同步清理 SQLite 与内存索引）。"""
    name, fp = _resolve_asset_fp(asset_id, allow_kind_prefix=True, label="资产 ID")
    if not fp.is_file():
        raise ServiceError(f"资产不存在: {asset_id}", 404)

    rel_fp = migrate.rel_path(fp)
    trash_dir = config.STATE_ROOT / "trash"
    trash_dir.mkdir(parents=True, exist_ok=True)
    import uuid
    ts = time.strftime("%Y%m%d-%H%M%S")
    dst = trash_dir / f"{name}-{ts}-{uuid.uuid4().hex[:6]}.json"
    shutil.move(str(fp), str(dst))

    try:
        from . import db
        if db._db_ready():
            with db.tx() as conn:
                conn.execute(
                    "DELETE FROM assets WHERE path = ? OR asset_key = ?"
                    " OR (instr(asset_key, ':') > 0 AND substr(asset_key, instr(asset_key, ':') + 1) = ?)",
                    (rel_fp, f"{kind}:{name}", name),
                )
    except Exception as exc:  # noqa: BLE001
        _log.warning("清理已删资产的 SQLite 索引行失败 %s: %s", name, exc)

    from . import asset_index
    asset_index.index.invalidate()
    engine_adapter.invalidate_genre_cache()

    return {"name": name, "trashed_to": migrate.rel_path(dst), "deleted": True}


def create_asset(name: str, kind: str, content: dict[str, Any]) -> dict[str, Any]:
    """新建资产（防盘符穿越 + 原子写入 + 索引同步）。"""
    clean_name, fp = _resolve_asset_fp(name, allow_kind_prefix=False, label="资产名")
    if not content or not isinstance(content, dict):
        raise ServiceError("content 必须为 JSON 对象", 400)

    if fp.exists():
        raise ServiceError(f"资产已存在: {clean_name}", 409)

    errs, warns = engine_adapter.validate_asset_card(content, fp.name)
    _atomic_write_asset(fp, content)
    migrate.sync_asset(fp)
    from . import asset_index
    asset_index.index.invalidate()
    engine_adapter.invalidate_genre_cache()

    return {
        "name": clean_name,
        "path": migrate.rel_path(fp),
        "created": True,
        "validation_warnings": list(errs) + list(warns),
    }
