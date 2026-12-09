"""迁移 CLI：``python -m gui.migrate``（执行 / --check 对账 / --rollback 回滚 / --backup 备份）。

职责（见 DESIGN_gui_persistence §5.2 / §6）：
1. 备份现有 index.db（若有）。
2. 建库（init_schema + apply_migrations）。
3. 扫描 assets/*.json + reports/*.md + corpus/*.txt。
4. 对每个资产 infer_kind / infer_book_id / infer_genre，UPSERT 入库（事务，幂等）。
5. 对账输出 {migrated, assets, reports, books}，与源目录扫描比对。

kind 推断（§6.2）：文件名 + JSON 内容双重判定，**不再用旧 _SUFFIX_KIND 硬编码**；
``trope-library.json`` 靠 ``tropes`` 键、``genre-prose-card-index.json`` 靠 ``cards`` 键识别。
``*-distilled.json``（跨书蒸馏卡）判为 ``distilled``、索引判为 ``prose_card_index``——
二者都是独立 kind，不冒充基础卡（voice/structure/commercial/craft）也不与 ``trope`` 混用；
蒸馏与索引在 ``assets`` 表 ``book_id`` 一律为 NULL。
未命中规则的资产归 ``trope`` 兜底（宁多勿丢），单列 ``unrecognized`` 清单供复核。

仅标准库：argparse / json / os / pathlib / shutil / sqlite3（经 gui.db）。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

# 确保项目根在 sys.path 上（直接 ``python gui/migrate.py`` 也可运行）。
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from . import config, db  # noqa: E402
from .logging_setup import get_logger  # noqa: E402

_log = get_logger("migrate")

# 书卡后缀（book_id 推断用，优先级从长到短，含 distilled）。
_BOOK_CARD_SUFFIXES = (
    "-voice-card-distilled", "-voice-card",
    "-structure-obs-distilled", "-structure-obs",
    "-commercial-obs-distilled", "-commercial-obs",
    "-craft-card-distilled", "-craft-card",
    "-genre-pack",
)

# 蒸馏卡后缀（跨书题材聚合产物）：kind=distilled，须在基础卡后缀之前判定，
# 否则 ``-voice-card`` 会先命中，把蒸馏卡冒充成 voice 基础卡。
_DISTILLED_SUFFIXES = (
    "-voice-card-distilled", "-structure-obs-distilled",
    "-commercial-obs-distilled", "-craft-card-distilled",
)

# 报告后缀 → 报告类型。
_REPORT_SUFFIX = (
    ("-拆书报告.md", "book"),
    ("-笔法分析.md", "craft"),
)

# 备份保留策略：只保留最近 N 个 ``*.bak-*``，超出自动清理最旧的（防运行时堆积）。
BACKUP_KEEP = 3

#: 能被 ``--rollback`` 恢复的备份文件名（时间戳白名单）。
#: 2026-11-29：把它提成模块常量，是因为系统页的「本地备份」列表原先自己
#: 用 glob("index.db.bak-*") 枚举——会把 ``index.db.bak-clean``、
#: ``index.db.bak-manual-20261014-105914`` 这类手工文件也列出来，
#: 而 rollback **只认时间戳格式**、根本不会用它们。用户看到列表却恢不回去，
#: 是最糟的误导。两处口径必须同源，所以这里导出给上层复用。
BACKUP_NAME_RE = re.compile(r"^index\.db\.bak-(\d{8}-\d{6})$")


def list_backups(directory: Path | None = None) -> list[Path]:
    """可回滚的备份列表（仅时间戳命名），按时间从旧到新排序。"""
    parent = directory if directory is not None else db.db_path().parent
    found = [p for p in parent.glob("index.db.bak-*") if BACKUP_NAME_RE.match(p.name)]
    return sorted(found, key=lambda p: BACKUP_NAME_RE.match(p.name).group(1))


def ignored_backups(directory: Path | None = None) -> list[Path]:
    """``*.bak-*`` 里**不能**被 rollback 使用的文件（手工/特殊命名）。

    单独暴露出来是为了「说实话」：它们确实存在、也确实不能自动恢复。
    """
    parent = directory if directory is not None else db.db_path().parent
    return sorted(p for p in parent.glob("index.db.bak-*")
                  if not BACKUP_NAME_RE.match(p.name))


# ---------------------------------------------------------------------------
# 推断规则（§6.2 / 6.3 / 6.5）
# ---------------------------------------------------------------------------

def infer_book_id(stem: str) -> str | None:
    """从文件名反推 book_id（§6.3）。

    书卡去后缀取前缀；题材文风卡 / trope / 索引 / 跨书蒸馏卡 / 题材包返回 None。
    单书名**不要求**含 ``_chosen``：中文书名（如「暮冬念春」）同样合法。
    """
    if not stem:
        return None
    # 题材文风卡 / trope 库 / 索引文件：无归属书。
    if "genre-prose-card-" in stem or stem in ("trope-library", "genre-prose-card-index"):
        return None
    # 跨书蒸馏卡（题材级聚合，无单书归属）：显式覆盖 distilled 后缀，
    # 避免被下面的基础卡后缀剥离出「看似有归属」的前缀。
    if stem.endswith(_DISTILLED_SUFFIXES):
        return None
    # 题材包是 genre 级资产，不是单书卡。
    if stem.endswith("-genre-pack"):
        return None
    # 基础书卡：剥离后缀取前缀（voice/craft/structure/commercial 等）。
    for suffix in _BOOK_CARD_SUFFIXES:
        if stem.endswith(suffix):
            prefix = stem[: -len(suffix)]
            return prefix or None
    # 其他未匹配命名：无明确归属。
    return None


def infer_kind(name: str, content: dict[str, Any]) -> str:
    """文件名 + JSON 内容 → kind（§6.2 优先级从高到低）。

    trope-library 靠 ``tropes`` 键、genre-prose-card-index 靠 ``cards`` 键识别；
    未命中任何规则归 ``trope`` 兜底（宁多勿丢）。
    """
    stem = Path(name).stem if name.endswith(".json") else name
    meta = content.get("meta") if isinstance(content, dict) else None
    meta_kind = (meta or {}).get("kind") if isinstance(meta, dict) else None

    # 1. trope-library（含 tropes 键）→ trope
    if "trope-library" in stem and isinstance(content.get("tropes"), (dict, list)):
        return "trope"
    # 2. genre-prose-card-index（含 cards 键）→ prose_card_index（题材寻址表，
    #    独立 kind；须在通用 genre-prose-card- 之前判定，否则被吞成 prose_card）。
    if "genre-prose-card-index" in stem and isinstance(content.get("cards"), (dict, list)):
        return "prose_card_index"
    # 3. genre-prose-card-*（meta.kind == genre-prose-card）→ prose_card
    if "genre-prose-card-" in stem and meta_kind == "genre-prose-card":
        return "prose_card"
    # 3b. 兜底：文件名即含 genre-prose-card-（即便 meta.kind 缺失）也归 prose_card。
    if "genre-prose-card-" in stem:
        return "prose_card"
    # 4. 跨书蒸馏卡（*-distilled）→ distilled（须在基础卡后缀之前判定）。
    if stem.endswith(_DISTILLED_SUFFIXES):
        return "distilled"
    # 5-9. 基础书卡 / 题材包后缀。
    if stem.endswith("-voice-card"):
        return "voice"
    if stem.endswith("-structure-obs"):
        return "structure"
    if stem.endswith("-commercial-obs"):
        return "commercial"
    if stem.endswith("-craft-card"):
        return "craft"
    if stem.endswith("-genre-pack"):
        return "genre_pack"
    # 兜底（宁多勿丢）。
    return "trope"


def infer_genre(name: str, content: dict[str, Any]) -> str | None:
    """推断 genre（§6.5），优先级从高到低：

    1. ``meta.genre`` 字段（最高优先，既有规则不变）。
    2. 文件名 ``genre-prose-card-genre-{genre}`` 段（既有规则不变）。
    3. ``meta.id`` 以 ``genre-`` 开头 → 去前缀取题材 key（新增，覆盖题材包
       ``genre-campus-redemption`` → ``campus-redemption`` 这种「无 meta.genre」
       的命名形态）。

    返回 None 表示无法推断（不登记 genres 表）。
    """
    meta = content.get("meta") if isinstance(content, dict) else None
    if isinstance(meta, dict):
        g = meta.get("genre")
        if isinstance(g, str) and g:
            return g
    stem = Path(name).stem
    # genre-prose-card-genre-{genre}.json → 提取 {genre}（优先级高于 meta.id）。
    if "genre-prose-card-genre-" in stem:
        return stem.split("genre-prose-card-genre-", 1)[1]
    # meta.id = "genre-{genre}"（题材包命名）→ 去 "genre-" 前缀取题材 key。
    if isinstance(meta, dict):
        gid = meta.get("id")
        if isinstance(gid, str) and gid.startswith("genre-"):
            genre = gid[len("genre-"):].strip()
            if genre:
                return genre
    return None


# ---------------------------------------------------------------------------
# 扫描源目录
# ---------------------------------------------------------------------------

def scan_assets() -> list[Path]:
    """扫描 assets/*.json（平铺）。"""
    root = config.ASSETS_ROOT
    if not root.is_dir():
        return []
    return sorted(root.glob("*.json"))


def scan_reports() -> list[Path]:
    """扫描 reports/*.md。"""
    root = config.REPORTS_DIR
    if not root.is_dir():
        return []
    return sorted(root.glob("*.md"))


def scan_corpus() -> list[Path]:
    """扫描 corpus/ 根目录下的正文文件（排除 raw/sampled/metrics/fanqie 子目录）。

    2026-11-04：扩展名口径与 ``text_access.TEXT_SUFFIXES`` 对齐（.txt + .md），
    否则上传的 .md 书稿不会进库。
    """
    from . import text_access as _ta
    root = config.CORPUS_DIR
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir()
                  if p.is_file() and p.suffix.lower() in _ta.TEXT_SUFFIXES)


# ---------------------------------------------------------------------------
# 备份 / 回滚
# ---------------------------------------------------------------------------

def prune_backups(keep: int = BACKUP_KEEP) -> list[Path]:
    """备份保留策略：只保留最近 ``keep`` 个 ``*.bak-*``，删除更旧的。

    备份文件名形如 ``index.db.bak-{YYYYmmdd-HHMMSS}``，时间戳可直接字符串排序，
    故按名字升序排列即时间先后。保留末位 ``keep`` 个，其余删除。

    ⚠️ ``keep <= 0`` 有**最小保留保护**（2026-10-14 审计修复 D21）：
    原实现 ``keep <= 0`` 时 ``stale = backups`` → **删光全部备份**。
    实测：keep=0 删 3/3、keep=-5 删 2/2。若调用方把配置项（如环境变量
    未设时的空串）转成 0，数据安全网会被静默清空——而备份是 rollback 的
    唯一依托，删光等于失去最后一道恢复手段。
    现改为：``keep < 1`` 一律按 1 处理（至少留一个）。确需清空请显式
    逐个 unlink，不要经由本函数。

    Args:
        keep: 保留的最近备份数量，默认 ``BACKUP_KEEP``（3）。小于 1 按 1 处理。

    Returns:
        被删除的备份路径列表（按从旧到新）。
    """
    parent = db.db_path().parent
    if not parent.is_dir():
        return []
    # ⚠️ 2026-11-29 数据安全修复：只清理**本函数自己能产出的**备份
    # （BACKUP_NAME_RE 时间戳白名单），绝不碰用户手工放的文件。
    #
    # 原实现用 glob("*.bak-*") 全收。备份名是固定宽度时间戳，字符串序即时间序，
    # 但手工文件（如 index.db.bak-clean、index.db.bak-manual-20261014-105914）
    # 的 'c'/'m' 都大于 '2'，在升序里排到**最后**——于是：
    #   · 它们挤占 keep 名额，把真正的时间戳备份挤出保留窗口
    #   · 极端情况（手工文件 ≥ keep）会把**全部可回滚备份删光**，
    #     而 rollback 又不认手工文件 → 用户此后无任何可恢复的备份
    # 实测构造：3 个时间戳 + 2 个手工文件，keep=3 时旧代码会删掉 2 个时间戳备份。
    # 手工文件是用户的资产，本函数无权处置。
    backups = list_backups(parent)
    keep = max(int(keep), 1)   # D21：至少保留 1 个，禁止经此函数删光
    if len(backups) <= keep:
        return []
    stale = backups[: len(backups) - keep]
    removed: list[Path] = []
    for old in stale:
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass
    if removed:
        print(f"[migrate] 备份保留策略：清理最旧 {len(removed)} 个备份"
              f"（保留最近 {keep} 个，目录={parent}）: "
              + ", ".join(p.name for p in removed))
    return removed


def backup() -> Path | None:
    """备份现有 index.db（若有）为 index.db.bak-{ts}，返回备份路径或 None。

    用 SQLite 原生 ``Connection.backup`` API 做在线备份，确保 WAL 未 checkpoint 的
    写入也一并落盘（``shutil.copy2`` 只复制主文件，会丢 WAL 中的最新数据）。

    备份后自动执行 ``prune_backups()``，保证 ``*.bak-*`` 收敛到最近 ``BACKUP_KEEP`` 个。
    """
    src = db.db_path()
    dst: Path | None = None
    if src.is_file():
        ts = time.strftime("%Y%m%d-%H%M%S")
        dst = src.with_name(f"index.db.bak-{ts}")
        # M1：备份逻辑收口到 db.backup_to（db.py 是唯一 import sqlite3 的层）。
        db.backup_to(dst)
    # 保留策略：无论本次是否新建备份，都把备份数量收敛到最近 BACKUP_KEEP 个。
    prune_backups()
    return dst


def _server_is_running() -> bool:
    """检查 GUI server 是否正在运行（B2：防止 rollback 脑裂）。

    读 config.LOCK_PATH 的 pid，用 gui.server 的存活判定；
    锁存在且 pid 存活 → True。
    """
    from .proc import pid_is_alive as _pid_is_alive
    from .proc import read_lock_pid as _read_lock_pid

    lock_path = config.LOCK_PATH
    if not lock_path.is_file():
        return False
    pid = _read_lock_pid(lock_path)
    return pid is not None and _pid_is_alive(pid)


def rollback() -> Path | None:
    """从最新备份恢复 index.db（覆盖当前库），返回恢复的备份路径或 None。

    B1：恢复前校验备份完整性，恢复后校验线上库；任一步失败拒绝覆盖。
    B2：server 运行时拒绝执行，防止跨进程脑裂。
    """
    if _server_is_running():
        raise RuntimeError(
            "GUI 服务正在运行，拒绝执行 rollback（会导致数据脑裂）。"
            "请先停止服务后再试。"
        )
    src = db.db_path()
    # 只认**符合时间戳格式**的备份（2026-10-14 审计修复 D21 第 2 点）：
    # 原实现用 sorted(glob("index.db.bak-*"))[-1] 取"最新"。备份文件名是
    # index.db.bak-{YYYYmmdd-HHMMSS}（固定宽度数字），本函数自身产物排序正确；
    # 但 glob 会**一并匹配非本函数产物**（如手工放的 index.db.bak-manual），
    # 而 'm' > '2' 使其在字符串序中排到最后 → rollback 会去恢复那个手工文件
    # 而非真正最新的备份。实测：存在 index.db.bak-manual 时 latest 指向它。
    #
    # 改为正则白名单 + 按文件名时间戳排序（比 mtime 更可靠：备份可能被复制
    # 到别处再拷回，mtime 会变，而文件名内嵌的时间戳是其固有属性）。
    # 选择逻辑收口到 list_backups()：系统页的备份列表与这里必须同源，
    # 否则会出现「列表里有、却恢不回去」的误导（见 BACKUP_NAME_RE 注释）。
    backups = list_backups(src.parent)
    if not backups:
        return None
    latest = backups[-1]
    # B1：先校验备份，坏备份拒绝恢复。
    db._verify_backup(latest)
    db.close()  # 先关闭连接，避免 Windows 文件锁。
    # B1 原子恢复：先复制到临时文件并校验，通过后再原子替换。
    # 若复制中途失败（磁盘满/权限），原库仍在，不会丢数据。
    tmp = src.parent / f".{src.name}.tmp-restore"
    try:
        shutil.copy2(latest, tmp)
        db._verify_backup(tmp)
        # P0-2 修复（2026-09-29）：旧实现"先删旧库再 rename"不是原子的——
        # unlink 成功后若 rename 失败（如 Windows 杀毒软件占用），当前库已消失
        # 且 finally 还会删掉 tmp，只剩旧备份，备份后产生的数据永久丢失。
        # 新顺序：当前库（含 WAL/SHM）先改名到废弃名，再把 tmp 改名为 src；
        # 任何一步失败都能从废弃名恢复，成功后才删废弃名。
        import uuid
        tag = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        old_files: list[tuple[Path, Path]] = []
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(src) + suffix)
            if p.is_file():
                dep = Path(str(p) + f".deprecated-{tag}")
                p.rename(dep)
                old_files.append((p, dep))
        try:
            tmp.rename(src)
        except OSError:
            for p, dep in old_files:
                try:
                    dep.rename(p)
                except OSError:
                    pass
            raise
        for _, dep in old_files:
            try:
                dep.unlink(missing_ok=True)
            except OSError:
                pass
    finally:
        # 清理残留临时文件（成功时已被 rename，失败时删掉半成品）
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    # B1：恢复后校验线上库。
    db._verify_backup(src)
    # 重建连接指向恢复后的库（下次 get_conn 会因 _conn_path 已清空而重连）。
    db._reset_conn()
    # ── 同步 JSON 派生副本（2026-10-13 审计修复 D11）─────────────────────
    # rollback 原先只恢复 index.db，**不碰** STATE_JSON_DIR 下的派生副本。
    # 而 state_store.load_state() 只读 JSON（不读 SQLite）——实测回滚后
    # SQLite 是 idle/rev=1、JSON 仍是 done/rev=5，**双源分裂**：
    # 服务层按 JSON 认为任务已完成，库却是回滚前的旧状态。
    # SQLite 是权威源，故以它为准重建 JSON。
    _resync_json_from_db()
    return latest


def _resync_json_from_db() -> int:
    """以 SQLite（权威）为准，重建全部 JSON 派生副本。返回重建条数。

    仅处理库中**存在**的 task：JSON 里多出来的（库中无对应行）保持不动——
    那可能是尚未落库的进行中状态，删掉会丢数据。
    """
    try:
        from . import state_store
    except Exception:  # noqa: BLE001 — 循环依赖或环境异常时不阻断回滚
        return 0
    rebuilt = 0
    try:
        rows = db.get_conn().execute(
            "SELECT book_id FROM analysis_tasks").fetchall()
    except Exception:  # noqa: BLE001 — 表不存在（旧库）时无事可做
        return 0
    for row in rows:
        book_id = row["book_id"] if hasattr(row, "keys") else row[0]
        if not book_id:
            continue
        try:
            task = state_store.load_task(book_id)   # 权威源重建
            state_store._save_state_json(task)      # 写回 JSON 副本
            rebuilt += 1
        except Exception as exc:  # noqa: BLE001 — 单条失败不阻断其余
            # 静默跳过会让「重建数量比预期少」无从解释，留痕便于对账
            _log.warning("重建状态副本失败，已跳过 book_id=%s: %s", book_id, exc)
            continue
    return rebuilt


# ---------------------------------------------------------------------------
# 实体入库（UPSERT，幂等）
# ---------------------------------------------------------------------------

def rel_path(fp: Path) -> str:
    """相对化路径：优先映射受管数据根（assets/reports/corpus），其次相对 ROOT_DIR。

    用户数据目录（%LOCALAPPDATA%/暮冬念春）或测试隔离目录（如 assets_root/）不在
    ROOT_DIR 下，且可能含子目录（如 ``assets/<book_id>/...``）。统一编码为规范前缀
    ``assets/...`` / ``reports/...`` / ``corpus/...``，确保与 ``resolve_rel_path`` 严格互逆。
    """
    try:
        return str(fp.relative_to(config.ROOT_DIR))
    except ValueError:
        pass
    for prefix, base in (
        ("assets", config.ASSETS_ROOT),
        ("reports", config.REPORTS_DIR),
        ("corpus", config.CORPUS_DIR),
    ):
        try:
            sub = fp.relative_to(base)
            return str(Path(prefix) / sub)
        except ValueError:
            continue
    return f"{fp.parent.name}/{fp.name}"


def resolve_rel_path(rel: str) -> Path:
    """rel_path 的逆操作：把库里存的相对路径还原为真实文件位置。

    同时支持规范前缀（``assets`` / ``reports`` / ``corpus``）以及当前配置目录自身的
    末段目录名（如隔离环境下的 ``assets_root`` / ``reports_dir`` / ``corpus_dir``）。
    """
    p = Path(rel)
    if p.is_absolute():
        return p
    parts = p.parts
    if len(parts) >= 2:
        mapping = {
            "assets": config.ASSETS_ROOT,
            "reports": config.REPORTS_DIR,
            "corpus": config.CORPUS_DIR,
            config.ASSETS_ROOT.name: config.ASSETS_ROOT,
            config.REPORTS_DIR.name: config.REPORTS_DIR,
            config.CORPUS_DIR.name: config.CORPUS_DIR,
        }
        base = mapping.get(parts[0])
        if base is not None:
            return base.joinpath(*parts[1:])
    return config.ROOT_DIR / rel


# 兼容旧名
_rel_path = rel_path


def _upsert_book(conn: Any, book_id: str, title: str, source_path: str | None,
                 genre: str | None, status: str) -> None:
    """书 UPSERT（幂等）。

    ⚠️ ``status`` 必须参与更新（2026-10-12 审计修复 D4）：
    原实现的 ``DO UPDATE`` 里没有 status，于是 ``books.status`` 永远卡在
    **首次写入**的值。实测：先用 ``_upsert_book(..., 'idle')`` 登记一本仅导入
    未拆的书，拆完后再调 ``_upsert_book(..., 'done')`` —— status 仍是 idle。
    后果：「已拆书」统计永久失真（拆完的书一直算未拆）。

    为什么不是简单的 ``status = excluded.status``：为避免将来调用顺序变化
    造成**降级**（done 被改回 idle），这里只允许「idle → done」单向推进。
    正常迁移路径里三个调用点的集合互斥，本不会互相覆盖；本约束是防线。
    """
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn.execute(
        """
        INSERT INTO books (book_id, title, source_path, genre, status, imported_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(book_id) DO UPDATE SET
            title = excluded.title,
            source_path = COALESCE(excluded.source_path, books.source_path),
            genre = COALESCE(excluded.genre, books.genre),
            status = CASE
                WHEN books.status = 'done' THEN 'done'
                ELSE excluded.status
            END,
            updated_at = excluded.updated_at
        """,
        (book_id, title, source_path, genre, status, now, now),
    )


def _upsert_asset(conn: Any, asset_key: str, kind: str, name: str, path: str,
                  book_id: str | None, genre: str | None, size: int | None,
                  mtime: float | None, meta_json: str) -> None:
    """资产 UPSERT（幂等）。处理 ``asset_key`` 与 ``path`` 两个唯一约束。

    历史行改写的必要性：**存量库被旧代码迁移过**时，老版本把
    ``genre-prose-card-index.json`` 判为 ``trope``、把 ``*-distilled`` 判为
    对应基础卡，库里留有 ``trope:genre-prose-card-index`` 这类旧 kind 行
    （path 与文件一致）。新代码推断出的 ``asset_key`` 与旧行不冲突，但
    ``assets.path`` 是 UNIQUE——只处理 asset_key 会 ``IntegrityError``，
    被 ``db.tx()`` 整体回滚，迁移**永久失败**。

    ⚠️ 为何不能只用链式 ``ON CONFLICT``（2026-10-12 审计修复 D2）：
    SQLite 的链式冲突子句**只处理第一个命中的目标**。当 ``asset_key`` 撞
    行 A、``path`` 撞行 B（两行不同）时，第一子句更新完行 A 后，其
    ``path`` 可能落到行 B 已有的值上，第二子句不再介入 → 抛
    ``UNIQUE constraint failed: assets.path``，整个迁移回滚。

    实测复现（修复前）：
        库中 ('K1','P1') 与 ('K2','P2')
        插入 ('K1', ..., 'P2') → IntegrityError: UNIQUE constraint failed: assets.path

    修法：**先把 path 冲突的历史行原地改写**（UPDATE 成新 asset_key/kind，
    保留 id 与 created_at），再走常规 upsert。这样冲突被拆成两步，
    链式子句不再需要同时处理两个目标。

    为何坚持「原地更新」而非「删旧插新」：assets.id 是主键，被删除后
    AUTOINCREMENT 不复用；历史行原地升级能保持 id 稳定，避免任何按 id
    建立的引用（日志、外部脚本）失效。回归锚点见
    tests/test_migrate.py::test_legacy_rows_upgraded_in_place。
    """
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # 第一步：消解 path 冲突。
    # 若同一 path 已挂在**别的** asset_key 下，说明这是旧代码迁移留下的行。
    existing = conn.execute(
        "SELECT asset_key FROM assets WHERE path = ?", (path,)).fetchone()
    if existing is not None and existing[0] != asset_key:
        holder = conn.execute(
            "SELECT path FROM assets WHERE asset_key = ?", (asset_key,)).fetchone()
        if holder is not None:
            # 双冲突（key 撞行 A、path 撞行 B，两行不同）——两个 UNIQUE 互相牵制，
            # 这是链式 ON CONFLICT 无法表达的根因。删行 A 会让它对应文件的
            # created_at 丢失；删行 B（本次要取代的那行）更符合"新口径覆盖旧口径"。
            # 故删 B 后 INSERT，而不是改写 B。
            conn.execute("DELETE FROM assets WHERE path = ?", (path,))
        else:
            # 仅 path 冲突：原地改写保留 id/created_at（回归锚点见
            # tests/test_migrate.py::test_legacy_rows_upgraded_in_place）。
            conn.execute(
                """UPDATE assets SET asset_key = ?, kind = ?, name = ?, book_id = ?,
                       genre = ?, size = ?, mtime = ?, meta_json = ?, updated_at = ?
                   WHERE path = ?""",
                (asset_key, kind, name, book_id, genre, size, mtime, meta_json, now, path),
            )

    conn.execute(
        """
        INSERT INTO assets (asset_key, kind, name, path, book_id, genre, size, mtime,
                            meta_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(asset_key) DO UPDATE SET
            kind = excluded.kind,
            name = excluded.name,
            path = excluded.path,
            book_id = excluded.book_id,
            genre = excluded.genre,
            size = excluded.size,
            mtime = excluded.mtime,
            meta_json = excluded.meta_json,
            updated_at = excluded.updated_at
        """,
        (asset_key, kind, name, path, book_id, genre, size, mtime, meta_json, now, now),
    )


def _upsert_report(conn: Any, report_key: str, rtype: str, book_id: str | None,
                   path: str, title: str | None, char_count: int | None) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn.execute(
        """
        INSERT INTO reports (report_key, type, book_id, path, title, char_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(report_key) DO UPDATE SET
            type = excluded.type,
            book_id = excluded.book_id,
            path = excluded.path,
            title = excluded.title,
            char_count = excluded.char_count
        """,
        (report_key, rtype, book_id, path, title, char_count, now),
    )


# genres.kind 的合法枚举（schema 契约，见 0001_init.sql / DESIGN §2.2）。
# 「题材来源 kind」只允许这三类；voice/commercial/craft/structure 等**资产** kind
# 不得写入该列（L1：同题材多数资产逐个 UPSERT 会互相覆盖，最终落成 voice 等非法值）。
GENRE_KIND_ENUM = ("genre_pack", "prose_card", "book")
# 题材包优先：genre_pack 的 kind 权威，prose_card/book 仅作降级兜底。
GENRE_KIND_PRIORITY = {"genre_pack": 3, "book": 2, "prose_card": 1}


def _sanitize_genre_kind(kind: str | None) -> str | None:
    """把资产 kind 映射为 genres.kind 的**合法枚举值**；非法/不相关返回 None。

    L1 修复核心：调用方传入的资产 kind（voice/commercial/craft/structure/trope）
    **不在枚举内一律返回 None**，从而既不能覆盖已有值、也不写入非法值。
    """
    if isinstance(kind, str) and kind in GENRE_KIND_ENUM:
        return kind
    return None


def _upsert_genre(conn: Any, name: str, display_name: str | None, kind: str | None) -> None:
    """题材登记：``genres.kind`` 只允许「题材包优先」的合法枚举写入（L1 修复）。

    策略（防后写覆盖）：
    1. 入参 ``kind`` 先过 ``_sanitize_genre_kind``：非枚举（voice/commercial/craft/
       structure/trope）→ None，**不写也不覆盖**。
    2. SQL 的 UPDATE 分支用 ``WHERE`` 子句做优先级裁决——仅当新值的优先级**严格高于**
       现有值时（题材包 genre_pack 胜出），才允许覆盖 ``kind``；同值/降级值一律保持原样。
       ``prose_card``/``book`` 因此只能在「原值为 NULL 或更低优先级」时写入（降级兜底）。
    """
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    sanitized = _sanitize_genre_kind(kind)
    priority = GENRE_KIND_PRIORITY.get(sanitized or "", 0)
    # 拆成两步（2026-10-14 审计修复 D15）：
    #
    # 原实现把 display_name 与 kind 写在**同一条** DO UPDATE 里，并带
    # `WHERE excluded.kind IS NOT NULL` —— 于是当新值的 kind 为 None
    # （典型场景：只想补一个 display_name）时整条 UPDATE 被跳过，
    # display_name 永远补不上。实测：先 _upsert_genre('g', None, None)
    # 再 _upsert_genre('g', '显示名', None)，display_name 仍是 NULL。
    #
    # 两步各自独立裁决：
    #   ① display_name：只要新值非空就补（COALESCE 保证不覆盖已有非空值），
    #      与 kind 的优先级无关。
    #   ② kind：仍按优先级严格高于才覆盖（保持原防后写覆盖策略）。
    # 先 INSERT 保证行存在，再分别 UPDATE。
    conn.execute(
        "INSERT INTO genres (name, display_name, kind, created_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(name) DO NOTHING",
        (name, display_name, sanitized, now),
    )
    # ① display_name：非空即补，不覆盖已有值。
    if display_name:
        conn.execute(
            "UPDATE genres SET display_name = ? "
            "WHERE name = ? AND (display_name IS NULL OR display_name = '')",
            (display_name, name),
        )
    # ② kind：仅当优先级严格高于现有值才覆盖（防后写降级）。
    if sanitized is not None:
        conn.execute(
            """
            UPDATE genres SET kind = ?
            WHERE name = ?
              AND (? > CASE COALESCE(kind, '')
                            WHEN 'genre_pack' THEN 3
                            WHEN 'book'       THEN 2
                            WHEN 'prose_card' THEN 1
                            ELSE 0
                        END)
            """,
            (sanitized, name, priority),
        )


def _report_char_count(fp: Path) -> int:
    """粗略字数：md 文本去空白后的字符数（支撑铁律二统计）。

    用 utf-8-sig 而非 utf-8：报告虽由本应用生成，但用户手工编辑后
    「另存为 UTF-8」（记事本会加 BOM）是常见操作，严格 utf-8 会抛
    UnicodeDecodeError 被这里吞成 0 字——铁律二校验会误判报告不达标
    （2026-11-05）。
    """
    try:
        text = fp.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return 0
    return len("".join(text.split()))


def _load_json(fp: Path) -> dict[str, Any]:
    """读 JSON，失败返回空 dict（不阻断迁移，宁多勿丢靠兜底 kind）。"""
    try:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# 主迁移流程
# ---------------------------------------------------------------------------

def run_migrate() -> dict[str, Any]:
    """建库→迁移→扫描实体→UPSERT→对账。返回统计 dict。

    幂等：asset_key/book_id/report_key 均 UNIQUE + ON CONFLICT UPDATE，重复跑不重复插。
    """
    backup()  # 先备份现有库（若有）。

    db.init_schema()
    applied = db.apply_migrations()

    asset_files = scan_assets()
    report_files = scan_reports()
    corpus_files = scan_corpus()

    # 推断「有资产卡/报告的书」（已拆书）与「已导入未拆书」。
    book_ids_with_assets: set[str] = set()
    for fp in asset_files:
        bid = infer_book_id(fp.stem)
        if bid:
            book_ids_with_assets.add(bid)
    for fp in report_files:
        # 报告 stem 如 ``chireng_chosen-拆书报告`` 不匹配卡后缀，infer_book_id 返回 None；
        # 这里额外按报告后缀剥离出 book_id，保证「仅有报告、无资产卡」的书也被计入已拆书。
        bid = infer_book_id(fp.stem)
        if not bid:
            for suffix, _rk in _REPORT_SUFFIX:
                if fp.name.endswith(suffix):
                    bid = fp.name[: -len(suffix)]
                    break
        if bid:
            book_ids_with_assets.add(bid)

    corpus_by_stem = {fp.stem: fp for fp in corpus_files}
    all_corpus_book_ids = set(corpus_by_stem)

    unrecognized: list[str] = []

    with db.tx() as conn:
        # 1) 书：已拆书（status=done）+ 已导入未拆书（status=idle，D4）。
        for bid in sorted(book_ids_with_assets):
            _upsert_book(conn, bid, bid, None, None, "done")
        for bid in sorted(all_corpus_book_ids - book_ids_with_assets):
            src = _rel_path(corpus_by_stem[bid])
            _upsert_book(conn, bid, bid, src, None, "idle")
        # 兜底：corpus 里已拆书也补 source_path。
        for bid in sorted(all_corpus_book_ids & book_ids_with_assets):
            src = _rel_path(corpus_by_stem[bid])
            _upsert_book(conn, bid, bid, src, None, "done")

        # 2) 资产卡。
        # 同时收集「单书卡 → genre」，供 books.genre 回填（中文书/英文书同理）。
        book_genre_from_voice: dict[str, str] = {}
        for fp in asset_files:
            content = _load_json(fp)
            kind = infer_kind(fp.name, content)
            genre = infer_genre(fp.name, content)
            book_id = infer_book_id(fp.stem)
            stem = fp.stem
            asset_key = f"{kind}:{stem}"
            # 显示名：优先 meta.name，其次 stem。
            meta = content.get("meta") if isinstance(content, dict) else None
            display_name = (meta or {}).get("name") if isinstance(meta, dict) else None
            name = display_name or stem
            st = fp.stat()
            meta_json = json.dumps(meta, ensure_ascii=False) if isinstance(meta, dict) else "{}"
            _upsert_asset(conn, asset_key, kind, name, _rel_path(fp), book_id, genre,
                          st.st_size, st.st_mtime, meta_json)
            if kind == "trope" and not (
                    "trope-library" in stem or "genre-prose-card-index" in stem):
                unrecognized.append(fp.name)
            # 题材登记（genres 表）。
            if genre:
                _upsert_genre(conn, genre, display_name if isinstance(display_name, str) else None, kind)
            # 单书 voice/craft 卡带 genre 时记录，用于回填 books.genre。
            if book_id and genre and kind in ("voice", "craft"):
                book_genre_from_voice.setdefault(book_id, genre)

        # 2b) books.genre 回填：仅在为空时写入，不覆盖已有值。
        for bid, g in sorted(book_genre_from_voice.items()):
            conn.execute(
                "UPDATE books SET genre = COALESCE(genre, ?), updated_at = datetime('now') "
                "WHERE book_id = ? AND (genre IS NULL OR genre = '')",
                (g, bid),
            )

        # 3) 报告。
        for fp in report_files:
            rtype = "book"
            book_id = fp.stem
            for suffix, rk in _REPORT_SUFFIX:
                if fp.name.endswith(suffix):
                    rtype = rk
                    book_id = fp.name[: -len(suffix)]
                    break
            report_key = f"{book_id}:{rtype}"
            _upsert_report(conn, report_key, rtype, book_id, _rel_path(fp), fp.stem,
                           _report_char_count(fp))

    # 对账。
    conn = db.get_conn()
    n_assets = conn.execute("SELECT COUNT(*) AS n FROM assets").fetchone()["n"]
    n_reports = conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"]
    n_books = conn.execute("SELECT COUNT(*) AS n FROM books").fetchone()["n"]
    n_books_done = conn.execute("SELECT COUNT(*) AS n FROM books WHERE status='done'").fetchone()["n"]

    result = {
        "migrated": len(applied),
        "assets": n_assets,
        "assets_on_disk": len(asset_files),
        "reports": n_reports,
        "reports_on_disk": len(report_files),
        "books": n_books,
        "books_done": n_books_done,
        "corpus_on_disk": len(corpus_files),
        "unrecognized": unrecognized,
    }
    return result


def check() -> dict[str, Any]:
    """只读对账：库 vs 源目录 diff，返回缺失/多余清单（不写库）。"""
    asset_files = scan_assets()
    report_files = scan_reports()
    corpus_files = scan_corpus()

    conn = db.get_conn()
    db_assets = {r["path"] for r in db.list_asset_rows(limit=100000)}
    db_reports = {r["path"] for r in db.list_reports()}

    disk_assets = {_rel_path(fp) for fp in asset_files}
    disk_reports = {_rel_path(fp) for fp in report_files}

    missing_assets = sorted(disk_assets - db_assets)
    extra_assets = sorted(db_assets - disk_assets)
    missing_reports = sorted(disk_reports - db_reports)
    extra_reports = sorted(db_reports - disk_reports)

    return {
        "assets": {"disk": len(disk_assets), "db": len(db_assets),
                   "missing": missing_assets, "extra": extra_assets},
        "reports": {"disk": len(disk_reports), "db": len(db_reports),
                    "missing": missing_reports, "extra": extra_reports},
        "corpus_on_disk": len(corpus_files),
        "ok": not (missing_assets or extra_assets or missing_reports or extra_reports),
    }


def prune(dry_run: bool = False) -> dict[str, Any]:
    """删除「路径已不存在」的索引行（assets / reports），修复库与磁盘的永久漂移。

    2026-09-23 新增（总工排查）：``run_migrate()`` 只有 UPSERT，**从不删除**已消失
    文件对应的行。于是删掉 ``reports/`` 下的报告后，``reports`` 表仍留着指向不存在
    文件的记录——GUI 资产库会列出**幽灵报告**，而 ``--check`` 只能"报告"差异
    （``extra`` 列表永远非空），**没有任何手段修复**。本函数补上这个能力。

    只删「相对 ROOT_DIR 的路径确实不存在」的行；**books 表不动**——书是否存在由
    语料/资产决定，删行会让「已拆书」统计失真（业务语义与索引一致性是两件事）。

    Args:
        dry_run: True 时只统计不写库。

    Returns:
        dict: {"assets_pruned": [...], "reports_pruned": [...], "dry_run": bool}
    """
    # 复用 check() 的扫描对账结果作为判据。
    # （曾试过用 config.ROOT_DIR / rel 解析存量相对路径，但 _rel_path 在源目录不在
    #  ROOT_DIR 内时走的是 `<目录名>/<文件名>` 回退分支，解析会失真。）
    diff = check()
    gone_asset_paths = set(diff["assets"]["extra"])
    gone_report_paths = set(diff["reports"]["extra"])

    # ── 安全闸（2026-10-12 审计修复 D7）────────────────────────────────
    # prune 是**破坏性**操作，而它的唯一判据是"磁盘扫描不到"。若源目录
    # 临时不可见（网络盘断开、权限变更、杀软隔离、root 配置错误），
    # scan_assets() 返回空 → 库中每一行都被判为 extra → **整表清空**。
    # 实测复现：assets/ 不存在时，3 行全部进 assets_pruned。
    #
    # 判据：磁盘侧扫到 0 个文件、而库里有行——这几乎只可能是扫描失败而非
    # "用户真的删光了"。此时拒绝执行（dry_run 仍可查看将被删的清单）。
    # 部分不可见（扫到一些、漏掉另一些）无法可靠识别，不在本闸覆盖范围。
    suspicious = []
    if diff["assets"]["disk"] == 0 and diff["assets"]["db"] > 0:
        suspicious.append(f"assets（库中 {diff['assets']['db']} 行，磁盘扫描到 0 个文件）")
    if diff["reports"]["disk"] == 0 and diff["reports"]["db"] > 0:
        suspicious.append(f"reports（库中 {diff['reports']['db']} 行，磁盘扫描到 0 个文件）")

    assets_gone = [(str(r.get("asset_key") or ""), r.get("path"))
                   for r in db.list_asset_rows(limit=100000)
                   if r.get("path") in gone_asset_paths]
    reports_gone = [(str(r.get("report_key") or ""), r.get("path"))
                    for r in db.list_reports()
                    if r.get("path") in gone_report_paths]

    if suspicious and not dry_run:
        raise RuntimeError(
            "prune 已中止：源目录疑似不可见——"
            + "；".join(suspicious)
            + "。这通常意味着路径配置错误或目录暂时无法访问，"
              "继续执行会清空索引表。请确认目录可访问后重试"
              "（dry_run=True 仍可查看将被删除的清单）。"
        )

    if not dry_run and (assets_gone or reports_gone):
        # 破坏性操作：先备份现有库，保证可回滚（与 run_migrate 同口径）。
        backup()
        with db.tx() as conn:
            for key, _rel in assets_gone:
                if key:
                    conn.execute("DELETE FROM assets WHERE asset_key = ?", (key,))
            for key, _rel in reports_gone:
                if key:
                    conn.execute("DELETE FROM reports WHERE report_key = ?", (key,))

    return {
        "assets_pruned": [{"key": k, "path": p} for k, p in assets_gone],
        "reports_pruned": [{"key": k, "path": p} for k, p in reports_gone],
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------

def _print_result(result: dict[str, Any]) -> None:
    print("[migrate] 迁移完成：")
    print(f"  migrated      = {result.get('migrated')}")
    print(f"  assets        = {result.get('assets')} (磁盘 {result.get('assets_on_disk')})")
    print(f"  reports       = {result.get('reports')} (磁盘 {result.get('reports_on_disk')})")
    print(f"  books         = {result.get('books')} (已拆 {result.get('books_done')}, 磁盘语料 {result.get('corpus_on_disk')})")
    if result.get("unrecognized"):
        print(f"  unrecognized  = {result['unrecognized']}")


def sync_asset(fp: Path) -> bool:
    """单文件重索引：组装写完 assets/*.json 后调用，幂等 upsert 进 SQLite。

    **返回是否真的入库**（2026-10-14 审计修复 D12）：
    原先返回 None，且对「文件不存在 / JSON 解析失败 / 非 dict」三类情况
    **静默 return**——调用方（builtin_sync._reindex_copied）无法区分
    "成功入库"与"静默跳过"，把它们一并计入 reindexed，报告数字虚高
    （用户看到"已重索引 5 个"，实际可能只有 2 个真进了库）。

    ``asset_key`` 与 ``path`` 必须与 :func:`run_migrate` / :meth:`AssetIndex._item_id`
    同口径（``f"{kind}:{stem}"`` / ``_rel_path``）：详情定位走
    ``get_asset_by_key(f"{kind}:{name}")``，若重索引用 ``asset_key=stem``，要么另插一行
    重复资产，要么在 path 冲突时把既有行的 ``asset_key`` 静默改写掉，详情查询随即落空。
    """
    from . import db as _db

    fp = Path(fp)
    if not fp.is_file():
        return False
    try:
        content = json.loads(fp.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return False
    if not isinstance(content, dict):
        return False

    stem = fp.stem
    kind = infer_kind(stem, content)
    book_id = infer_book_id(stem)
    genre = infer_genre(stem, content)
    # 显示名口径必须与 run_migrate 一致（2026-10-14 审计修复 D14）：
    # run_migrate 用 `meta.name or stem`，而此处原先写死 `stem`——
    # 同一文件经两条路径入库会得到**不同的 name**，索引口径漂移
    # （GUI 资产库的显示名随入库路径而变）。
    meta = content.get("meta") if isinstance(content, dict) else None
    display_name = (meta or {}).get("name") if isinstance(meta, dict) else None
    name = display_name or stem
    meta_json = json.dumps(content.get("meta", {}), ensure_ascii=False)
    try:
        size = fp.stat().st_size
        mtime = fp.stat().st_mtime
    except OSError:
        size, mtime = None, None

    with _db.tx() as conn:
        _upsert_asset(
            conn, asset_key=f"{kind}:{stem}", kind=kind, name=name, path=_rel_path(fp),
            book_id=book_id, genre=genre, size=size, mtime=mtime, meta_json=meta_json)
    return True


def sync_report(
    fp: Path,
    book_id: str | None = None,
    report_type: str | None = None,
) -> bool:
    """单份报告重索引：报告落盘 reports/*.md 后调用，幂等 upsert 进 SQLite。

    若 SQLite ``reports`` 表尚未初始化，先自动执行 ``init_schema()`` + ``apply_migrations()``，
    确保 ``db.list_reports()``、``asset_index``、``/api/overview``、``/api/stats``、``/api/reports``
    即刻可见最新报告。
    """
    from . import asset_index as _asset_index
    from . import db as _db

    fp = Path(fp)
    if not fp.is_file():
        return False

    rtype = report_type or ""
    bid = book_id or ""
    if not rtype or not bid:
        inferred_type = "book"
        inferred_bid = fp.stem
        for suffix, rk in _REPORT_SUFFIX:
            if fp.name.endswith(suffix):
                inferred_type = rk
                inferred_bid = fp.name[: -len(suffix)]
                break
        if not rtype:
            rtype = inferred_type
        if not bid:
            bid = inferred_bid
    if not bid:
        return False

    if not _db.table_exists("reports"):
        _db.init_schema()
        _db.apply_migrations()

    report_key = f"{bid}:{rtype}"
    rel = _rel_path(fp)
    title = fp.stem
    char_count = _report_char_count(fp)

    with _db.tx() as conn:
        existing = conn.execute(
            "SELECT report_key FROM reports WHERE path = ?",
            (rel,),
        ).fetchone()
        if existing is not None and existing[0] != report_key:
            conn.execute("DELETE FROM reports WHERE path = ?", (rel,))
        _upsert_report(conn, report_key, rtype, bid, rel, title, char_count)

    _asset_index.index.invalidate()
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="novel-lab GUI 数据迁移 CLI")
    parser.add_argument("--check", action="store_true", help="只读对账，不写库")
    parser.add_argument("--prune", action="store_true",
                        help="删除「文件已不存在」的索引行（assets/reports），修复库与磁盘漂移")
    parser.add_argument("--dry-run", action="store_true",
                        help="配合 --prune：只统计将删除的行，不写库")
    parser.add_argument("--rollback", action="store_true", help="从最新备份恢复 index.db")
    parser.add_argument("--backup", action="store_true", help="仅备份现有 index.db")
    parser.add_argument("--sync-builtins", action="store_true",
                        help="增量同步随包内置资产到用户数据目录（只补缺失，永不覆盖）")
    args = parser.parse_args(argv)
    if not args.check and not args.dry_run:
        config.migrate_legacy_state()

    if args.sync_builtins:
        from . import builtin_sync
        result = builtin_sync.sync()
        if result.get("noop"):
            print("[migrate] 随包 assets 目录缺失，跳过同步")
            return 0
        print(f"[migrate] 内置资产同步：随包 {result['shipped_total']} / "
              f"用户目录 {result['runtime_total']}")
        print(f"  本次补齐: {result['copied'] or '无（已是最新）'}")
        if result.get("reindexed"):
            print(f"  已入库 SQLite（UI 即刻可见）: {result['reindexed']}")
        if result["modified"]:
            print(f"  未覆盖（疑似用户修改，需人工裁决）: {result['modified']}")
        if result.get("upgradable"):
            print(f"  官方旧版（有新版，可手动更新）: {result['upgradable']}")
        if result["extra"]:
            print(f"  用户自有（不动）: {len(result['extra'])} 个")
        return 0

    if args.backup:
        p = backup()
        print(f"[migrate] 已备份: {p}" if p else "[migrate] 无现有库，跳过备份")
        return 0

    if args.rollback:
        p = rollback()
        print(f"[migrate] 已回滚: {p}" if p else "[migrate] 无备份可回滚")
        return 0 if p else 1

    if args.prune:
        result = prune(dry_run=args.dry_run)
        a, r = result["assets_pruned"], result["reports_pruned"]
        head = "[migrate] 将清理（dry-run）" if args.dry_run else "[migrate] 已清理"
        print(f"{head}：assets {len(a)} 行 / reports {len(r)} 行")
        for item in a:
            print(f"  - assets  {item['key']}  → {item['path']}（文件不存在）")
        for item in r:
            print(f"  - reports {item['key']}  → {item['path']}（文件不存在）")
        if not a and not r:
            print("  库与磁盘一致，无需清理")
        return 0

    if args.check:
        result = check()
        print("[migrate] 对账结果：")
        print(f"  assets  : 磁盘 {result['assets']['disk']} / 库 {result['assets']['db']}"
              f"  missing={result['assets']['missing']} extra={result['assets']['extra']}")
        print(f"  reports : 磁盘 {result['reports']['disk']} / 库 {result['reports']['db']}"
              f"  missing={result['reports']['missing']} extra={result['reports']['extra']}")
        print(f"  一致    : {'YES' if result['ok'] else 'NO'}")
        return 0 if result["ok"] else 1

    result = run_migrate()
    _print_result(result)
    # 对账：库 vs 磁盘不一致时告警（非 0 退出码，PRD P0-8）。
    mismatch = (result["assets"] != result["assets_on_disk"]
                or result["reports"] != result["reports_on_disk"])
    if mismatch:
        print("[migrate] 警告: 库与磁盘数量不一致，请复核", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
