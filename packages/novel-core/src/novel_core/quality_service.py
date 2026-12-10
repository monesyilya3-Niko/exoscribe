"""M3 质检服务层：检查 / 全书质检 / qc(长任务) / 报告清单 / 章节目标解析。

分层边界：只经 ``engine_adapter`` 触碰 scripts/。
长任务并发上限 2（D6）；scratch 结束即删 + 启动自清理（D3）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config, engine_adapter
from .logging_setup import get_logger
from .services import ServiceError, assert_asset_kind

_log = get_logger("quality_service")

# ---------------------------------------------------------------------------
# 任务注册表
# ---------------------------------------------------------------------------
_QUALITY_TASKS: dict[str, dict[str, Any]] = {}
# RLock：qc() 提交路径在外层持锁后还会调 _active_quality_count()（同样拿锁），
# 非重入 Lock 会自死锁（GUI 质检台 QC 按钮曾因此完全不可用）。
_QUALITY_LOCK = threading.RLock()

_ACTIVE_STATUSES = frozenset({"pending", "running"})
_MAX_CONCURRENT_QUALITY = 2
_MAX_TERMINAL_TASKS = 50


def _safe_report_rel(path: Path) -> str:
    """报告路径转相对路径（相对 REPORTS_DIR）。P0 修复：用户数据目录
    （%LOCALAPPDATA%/暮冬念春 等）永不在 ROOT_DIR 下，旧代码
    path.relative_to(config.ROOT_DIR) 在生产环境必抛 ValueError，
    导致每个 QC 任务在落盘后崩溃、报告列表接口 500。"""
    try:
        return str(path.relative_to(config.REPORTS_DIR))
    except ValueError:
        return str(path)


def _prune_terminal_tasks() -> None:
    """清理终态任务，防止注册表无限增长。"""
    with _QUALITY_LOCK:
        terminal = {k: v for k, v in _QUALITY_TASKS.items()
                    if v.get("status") not in _ACTIVE_STATUSES}
        if len(terminal) > _MAX_TERMINAL_TASKS:
            # 按创建时间删除最旧的（task_id 是 uuid4 hex，无时间成分，不能按它排序）。
            to_remove = sorted(terminal.keys(),
                               key=lambda k: terminal[k].get("created_at", 0)
                               )[:len(terminal) - _MAX_TERMINAL_TASKS]
            for k in to_remove:
                del _QUALITY_TASKS[k]


_EXTERNAL_SCRATCH_PREFIX = "qc-external-"
# 外部路径隔离复制的三道上限：单个文件、单目录内的章节文件数、累计字节。
# 目录可以无限大（用户语料盘动辄几十 GB），而 scratch 落在用户数据目录里，
# 不设限就等于让一次质检把自己磁盘写满。
_EXTERNAL_MAX_FILE_BYTES = 50 * 1024 * 1024
_EXTERNAL_MAX_FILES = 2000
_EXTERNAL_MAX_BYTES = 200 * 1024 * 1024
#: 外部目录允许遍历的子目录数上限（防 target 填错成整盘/系统目录）。
_EXTERNAL_MAX_DIRS = 2000


def _external_scratch_task_dir(p: Path) -> Path | None:
    """p 若位于 ``scratch/qc-external-*/`` 隔离副本内，返回那个任务目录；否则 None。"""
    scratch_root = config.STATE_ROOT / "scratch"
    try:
        rel = p.relative_to(scratch_root)
    except ValueError:
        return None
    if not rel.parts or not rel.parts[0].startswith(_EXTERNAL_SCRATCH_PREFIX):
        return None
    return scratch_root / rel.parts[0]


def _is_external_scratch_copy(p: Path) -> bool:
    """判断是否为 resolve_chapter_target 产生的外部隔离副本（文件/目录副本都算）。

    目录副本会嵌套（``<id>/<书名>/子目录/章.txt``），所以按"是否在 qc-external-* 之下"
    判定，不能只看直接父目录名——否则副本认不出来，scratch 永久泄漏。
    """
    d = p if p.is_dir() else p.parent
    return _external_scratch_task_dir(d) is not None


def _cleanup_external_copy(p: Path | str | None) -> None:
    """删除整个外部隔离任务目录。

    P1-5 修复：旧实现只在启动时清 scratch，桌面端常驻会话中多次外部文件
    质检（单文件上限 50MB）可累积至 GB 级磁盘占用，会话内无回收。
    """
    if not p:
        return
    import shutil
    d = Path(p)
    task_dir = _external_scratch_task_dir(d if d.is_dir() else d.parent)
    if task_dir is None:
        return
    shutil.rmtree(task_dir, ignore_errors=True)


def _active_quality_count() -> int:
    with _QUALITY_LOCK:
        return sum(1 for t in _QUALITY_TASKS.values() if t.get("status") in _ACTIVE_STATUSES)


# ---------------------------------------------------------------------------
# 路径安全
# ---------------------------------------------------------------------------

def resolve_chapter_target(target: str, *, novel_dir: str | None = None) -> Path:
    """把前端 target 解析为磁盘上真实存在的章节文件/目录（防路径穿越）。

    - 相对路径：在 NOVEL_DIR / CORPUS_DIR 内查找。
    - 绝对路径在 novel/corpus 内：就地使用，不复制。
    - 绝对路径在 novel/corpus 外：**复制进 scratch 隔离目录**后使用，单文件和整个
      目录都支持（桌面端用户的书稿常在任意位置；复制隔离防 TOCTOU，用完由
      ``_cleanup_external_copy`` 回收）。目录只按章节加载器规则复制 ``*.txt``，
      并受 50MB/单章、2000 文件、200MB 累计三道上限约束。
    """
    import shutil
    import uuid
    # 类型校验（2026-10-12 补）：Path(12345) 抛 TypeError 变 500。
    # target 是 check/book/qc 三个质检入口的公共参数，在此收口。
    if not isinstance(target, str):
        raise ServiceError("target 必须为字符串", 400)
    if not target:
        raise ServiceError("target 不能为空", 400)
    p = Path(target)
    if not p.is_absolute():
        # 相对路径：先试 NOVEL_DIR，再试 CORPUS_DIR
        for root in (config.NOVEL_DIR, config.CORPUS_DIR):
            candidate = root / target
            if candidate.exists():
                p = candidate
                break
        else:
            raise ServiceError(f"target 不存在: {target}", 404)

    resolved = p.resolve()
    allowed_roots = [config.NOVEL_DIR.resolve(), config.CORPUS_DIR.resolve()]
    if any(resolved.is_relative_to(r) for r in allowed_roots):
        if not resolved.exists():
            raise ServiceError(f"target 不存在: {target}", 404)
        return resolved

    # 绝对路径但不在 novel/corpus 内：复制到 scratch 隔离目录后使用
    if not resolved.exists():
        raise ServiceError(f"target 不存在: {target}", 404)
    scratch_dir = config.STATE_ROOT / "scratch" / f"qc-external-{uuid.uuid4().hex[:8]}"
    if resolved.is_file():
        if resolved.stat().st_size > _EXTERNAL_MAX_FILE_BYTES:
            raise ServiceError("文件超过 50MB 上限", 400)
        scratch_dir.mkdir(parents=True, exist_ok=True)
        dest = scratch_dir / resolved.name
        shutil.copy2(resolved, dest)
        return dest
    if resolved.is_dir():
        return _copy_external_chapter_dir(resolved, scratch_dir)
    raise ServiceError("target 既不是文件也不是目录", 400)


def _copy_external_chapter_dir(root: Path, scratch_dir: Path) -> Path:
    """把外部的章节目录按**章节加载器的规则**复制进隔离目录，返回副本根目录。

    为什么要复制而不是就地读：scratch 是稳定快照，避免"质检跑一半用户改文件"的
    TOCTOU，也让副本可被 `_cleanup_external_copy` 精确回收。
    只复制加载器真正会读的 ``*.txt``，并跳过它同样跳过的排除目录，因此质检结果
    与就地读等价；非 ``.txt``（设定笔记、图片、备份）本就不进质检，不复制。

    信任边界没有扩大：旧实现早已允许任意本机绝对路径的单文件进质检，这里只是把
    同一能力对齐到"整本书在一个目录里、且不在 novel/corpus 下"的真实场景。
    """
    import shutil

    is_chapter, excluded = engine_adapter.chapter_scan_rules()
    dest_root = scratch_dir / root.name
    copied = 0
    total_bytes = 0
    skipped_links = 0
    extra_candidates: list[tuple[Path, Path]] = []

    def _abort(msg: str) -> None:
        """超限/出错时把已经复制了一半的 scratch 副本删掉，别留垃圾。"""
        shutil.rmtree(scratch_dir, ignore_errors=True)
        raise ServiceError(msg, 400)

    def _copy_one(src: Path, rel: Path) -> None:
        nonlocal copied, total_bytes
        try:
            size = src.stat().st_size
        except OSError as exc:
            _abort(f"读取章节失败: {rel}（{exc}）")
        if size > _EXTERNAL_MAX_FILE_BYTES:
            _abort(f"单章文件超过 50MB 上限：{rel}")
        if copied + 1 > _EXTERNAL_MAX_FILES or total_bytes + size > _EXTERNAL_MAX_BYTES:
            _abort(
                f"外部目录超出上限（最多 {_EXTERNAL_MAX_FILES} 个章节文件、"
                f"{_EXTERNAL_MAX_BYTES // 1048576}MB）：{root}")
        dest = dest_root / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        except OSError as exc:
            # 深层路径撞 MAX_PATH / 目标盘满 / 源文件被占用：都得变成
            # 400 并清掉半份副本，而不是 FileNotFoundError 冒到路由层变 500。
            _abort(f"复制章节失败: {rel}（{exc}）")
        copied += 1
        total_bytes += size

    walked_dirs = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        walked_dirs += 1
        if walked_dirs > _EXTERNAL_MAX_DIRS:
            # target 被填成 C:\Windows 或整个用户目录时，光走盘就要几十分钟，
            # 还会在深层子目录上撞 MAX_PATH。书稿目录不会有几千个子目录。
            _abort(f"目录子项过多（超过 {_EXTERNAL_MAX_DIRS} 个目录），"
                   f"请把 target 指向书稿目录而不是整个磁盘：{root}")
        rel_dir = Path(dirpath).relative_to(root)
        if any(part.casefold() in excluded for part in rel_dir.parts):
            dirnames[:] = []
            continue
        # 不进入符号链接目录（followlinks=False 已保证），顺手剪掉，避免绕出 root。
        dirnames[:] = [d for d in dirnames if not (Path(dirpath) / d).is_symlink()]
        for name in sorted(filenames):
            # 2026-11-04：与加载器同一判定（扩展名 + 能解析出章号），
            # 避免把 设定.md / readme.md 这类笔记也复制进副本
            if is_chapter(name):
                src = Path(dirpath) / name
                if src.is_symlink():
                    skipped_links += 1
                    continue
                _copy_one(src, src.relative_to(root))
            elif engine_adapter.is_extra_chapter_filename(name):
                src = Path(dirpath) / name
                if src.is_symlink():
                    skipped_links += 1
                    continue
                extra_candidates.append((src, src.relative_to(root)))

    # 2026-12-09（Round K 修复 E2）：目录内无任何正文章节但存在独立番外包时回退复制番外
    if copied == 0 and extra_candidates:
        for src, rel in extra_candidates:
            _copy_one(src, rel)

    if copied == 0:
        raise ServiceError(
            f"目录里没有可质检的章节文件：{root}；"
            "确认章节是 .txt 或 .md 且文件名带章节序号，"
            "并且不在备份/build 这类被排除的子目录里", 400)

    # 若外部项目目录附带 settings/entities.json，一并复制进隔离副本（支撑 L3 设定/实体一致性检测）
    entities_src = root / "settings" / "entities.json"
    if entities_src.is_file() and not entities_src.is_symlink():
        try:
            esize = entities_src.stat().st_size
            if esize <= 5 * 1024 * 1024 and total_bytes + esize <= _EXTERNAL_MAX_BYTES:
                entities_dst = dest_root / "settings" / "entities.json"
                entities_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(entities_src, entities_dst)
        except OSError:
            pass

    _log.info(f"外部目录已隔离复制 {root} → {dest_root}（{copied} 章，{total_bytes} 字节）")
    return dest_root


def _materialize_text(text: str, task_id: str) -> Path:
    """把粘贴文本落到 scratch/<task_id>/ 子目录，避免跨任务污染。

    2026-11-04 修复：文件名此前是 ``input.txt``，而 chapter_loader 的
    章号解析只认 ``chapter-N`` / ``第N章`` / 纯数字等形式——``input`` 取不到
    章号就被归入 ignored，目录里等于没有章节，质检直接报
    「未找到章节文件」。粘贴文本走质检这条路径因此**整体不可用**。

    改名为 ``chapter-001.txt``（章号确定，与落盘约定一致）。
    """
    scratch_dir = config.STATE_ROOT / "scratch" / task_id
    scratch_dir.mkdir(parents=True, exist_ok=True)
    fp = scratch_dir / "chapter-001.txt"
    fp.write_text(text, encoding="utf-8")
    return fp


def clean_stale_scratch() -> int:
    """删除 STATE_ROOT/scratch/ 下全部残留任务目录/文件（进程启动时调用一次）。

    P2-9 修复：旧实现只清一层嵌套，二级以上残留会导致 rmdir 失败被吞掉而永久残留。
    """
    import shutil
    scratch_dir = config.STATE_ROOT / "scratch"
    if not scratch_dir.is_dir():
        return 0
    count = 0
    for item in scratch_dir.iterdir():
        try:
            if item.is_file() or item.is_symlink():
                item.unlink()
                count += 1
            elif item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
                count += 1
        except OSError:
            pass
    return count


# ---------------------------------------------------------------------------
# 同步能力
# ---------------------------------------------------------------------------

def _safe_asset_path(ref: str) -> Path | None:
    """安全解析资产引用路径（防路径穿越）。"""
    # 类型校验（2026-10-12 补）：ref 非字符串时 .split() 抛 AttributeError 变 500。
    # 本函数语义是"非法引用返回 None"，故非字符串同样返回 None。
    if not isinstance(ref, str):
        return None
    name = ref.split(":")[-1]
    if not name or any(ch in name for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
        return None
    fp = (config.ASSETS_ROOT / f"{name}.json").resolve()
    if not fp.is_relative_to(config.ASSETS_ROOT.resolve()):
        return None
    return fp if fp.is_file() else None


def _checked_asset_path(ref: str, expected: str) -> Path | None:
    """解析资产引用 → 读取 JSON → 内容契约校验，返回可用路径。

    - 引用非法 / 文件不存在 / JSON 损坏：返回 None（沿用调用方「跳过该资产」语义）；
    - 内容自证为其它 kind（distilled 当 voice、index 当 prose_card）：抛 ServiceError(400)。

    识别逻辑统一在 ``services.assert_asset_kind``，此处不重复实现。
    """
    fp = _safe_asset_path(ref)
    if fp is None:
        return None
    try:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        _log.warning(f"资产加载失败，跳过该资产 {fp.name}: {exc}")
        return None
    if not isinstance(data, dict):
        _log.warning(f"资产不是 JSON 对象，跳过该资产 {fp.name}: {type(data).__name__}")
        return None
    assert_asset_kind(data, expected, ref)
    return fp


def _require_non_blank_text(text: str | None, *, where: str) -> None:
    """校验待检正文非空白（2026-12-01）。

    原实现只判 ``not text``——空白字符串是真值，于是 ``text="   "`` 能一路
    走到评分函数，返回一个看起来正常的分数（实测一致性命中 23 分、
    单章质检 24 分 FAIL）。用户/Agent 粘错内容时会拿到**假成绩**。
    这里统一在入口拦掉，并说明原因。
    """
    if text is None or not text.strip():
        raise ServiceError(
            f"{where}：正文为空（纯空白不计入评分），请提供实际的章节内容",
            400,
        )


def check(target: str | None = None, text: str | None = None,
          voice: str | None = None, genre_pack: str | None = None) -> dict[str, Any]:
    """单章双维度检查：质量 12 维 + 一致性 5 维。"""
    if not target and not text:
        raise ServiceError("需要 target 或 text", 400)
    if text is not None and not isinstance(text, str):
        # 再往下第一句就要遍历 text；请求体里塞个数字会变成 500，
        # 用户只看到"内部错误"，不知道是 text 这个参数错了。
        raise ServiceError("text 必须为字符串", 400)
    if target:
        fp = resolve_chapter_target(target)
        try:
            if fp.is_dir():
                raise ServiceError("check 需要单章文件，不是目录", 400)
            # P2-8：corpus/novel 内文件此前无大小限制，大文件会 read_text 到 MemoryError。
            # 与外部文件分支统一 50MB 上限。
            try:
                if fp.stat().st_size > 50 * 1024 * 1024:
                    raise ServiceError("文件超过 50MB 上限", 400)
            except OSError as exc:
                raise ServiceError(f"读取章节失败: {exc}", 400) from exc
            try:
                # 走引擎侧的统一解码（UTF-8 → GBK）：只认 UTF-8 会把大量真稿判成"读不了"
                text = engine_adapter.read_chapter_text(fp)
            except (UnicodeError, OSError) as exc:
                raise ServiceError(f"读取章节失败: {exc}", 400) from exc
        finally:
            _cleanup_external_copy(fp)  # P1-5：外部隔离副本用后即删

    # 读取后、评分前统一拦空白：文件本身可能是空文件/只有换行
    _require_non_blank_text(text, where="check")

    gp_data = None
    if genre_pack:
        gp_fp = _safe_asset_path(genre_pack)
        if gp_fp:
            try:
                gp_data = json.loads(gp_fp.read_text(encoding="utf-8-sig"))
                if not isinstance(gp_data, dict):
                    _log.warning(f"题材包不是 JSON 对象，本次检查忽略 {gp_fp.name}: {type(gp_data).__name__}")
                    gp_data = None
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning(f"题材包加载失败，本次检查不带题材约束 {gp_fp.name}: {exc}")

    qc = engine_adapter.chapter_check(text, gp_data)
    result: dict[str, Any] = {"quality": qc}

    if voice:
        voice_fp = _safe_asset_path(voice)
        if voice_fp:
            try:
                voice_data = json.loads(voice_fp.read_text(encoding="utf-8-sig"))
                if not isinstance(voice_data, dict):
                    _log.warning(f"voice-card 不是 JSON 对象，跳过一致性打分 {voice_fp.name}: {type(voice_data).__name__}")
                else:
                    # 内容契约：voice 参数只接受 voice 卡（distilled/index 在此同步 400）。
                    assert_asset_kind(voice_data, "voice", voice)
                    cons = engine_adapter.score_text(voice_data, text, label=target or "粘贴文本")
                    raw = cons.get("raw", {})
                    result["consistency"] = {
                        "score": cons["score"],
                        "dims": {k: float(raw.get(k, 0)) for k in ("voice", "emotion", "narration", "banned", "imagery")},
                        "details": cons.get("details", []),
                    }
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning(f"voice-card 加载失败，跳过一致性打分 {voice_fp.name}: {exc}")

    return result


def book(target: str | None = None, text: str | None = None,
         voice: str | None = None) -> dict[str, Any]:
    """全书质检（重复/连贯/凑字数/乱编/AI味）。"""
    if not target and not text:
        raise ServiceError("需要 target 或 text", 400)
    if text is not None and not isinstance(text, str):
        # 再往下第一句就要遍历 text；请求体里塞个数字会变成 500，
        # 用户只看到"内部错误"，不知道是 text 这个参数错了。
        raise ServiceError("text 必须为字符串", 400)

    # 资产内容契约：voice 只接受 voice 卡。校验必须在 _materialize_text 建 scratch
    # **之前**完成——否则校验抛 400 时清理用的 try/finally 尚未进入，每次调用都会
    # 泄漏一个 scratch 目录（与 qc() 的前置校验对齐）。
    voice_path = None
    if voice:
        vfp = _checked_asset_path(voice, "voice")
        if vfp:
            voice_path = str(vfp)

    chapter_dir: str | None = None
    scratch_fp: Path | None = None
    external_fp: Path | None = None
    try:
        if target:
            fp = resolve_chapter_target(target)
            if _is_external_scratch_copy(fp):
                external_fp = fp
            chapter_dir = str(fp)
        elif text:
            _require_non_blank_text(text, where="book")
            task_id = f"tmp-{uuid.uuid4().hex[:8]}"
            scratch_fp = _materialize_text(text, task_id)
            # HIGH：传单文件路径而非父目录（book_quality_check 支持 is_file）
            chapter_dir = str(scratch_fp)

        return engine_adapter.book_quality_check(chapter_dir, voice_card_path=voice_path)
    finally:
        # MEDIUM：book() 的 scratch 也要清理（D3）
        if scratch_fp and scratch_fp.is_file():
            try:
                scratch_fp.unlink()
                scratch_fp.parent.rmdir()
            except OSError:
                pass
        _cleanup_external_copy(external_fp)  # P1-5：外部隔离副本用后即删


def _readable_target_name(display_target: str) -> str:
    """把质检目标转成人类可读的报告文件名主体。

    2026-11-03：此前直接把 display_target 里的 / 和 \\ 换成下划线，外部路径
    会变成 ``_Users_monesy_AppData_Local_Temp_mudong_qc_txt-q-31f0ed77``——
    用户在「历史质检报告」里完全看不出这是哪本书。

    现在取**最后一段**的名字（目录取 dir 名、文件取 stem），只保留安全字符，
    并限制长度。同一目标的多次质检仍靠 task_id 区分。
    """
    raw = (display_target or "").strip().rstrip("/\\")
    if not raw:
        return "qc"
    # 统一分隔符后分段
    parts = [p for p in raw.replace("\\", "/").split("/") if p and p not in (".", "..")]
    if not parts:
        return "qc"
    tail = parts[-1]
    # 文件名去掉扩展名，目录名原样
    is_file = "." in tail and not tail.startswith(".")
    if is_file:
        tail = tail.rsplit(".", 1)[0]
    # 通用目录名没有辨识度（chapters / text / qc）：上溯一级取书/项目名
    generic = {"chapters", "chapter", "text", "txt", "content", "body", "正文", "章节"}
    if not is_file and tail.lower() in generic and len(parts) >= 2:
        tail = parts[-2]
    safe = re.sub(r"[^\w一-鿿.-]+", "_", tail).strip("._")
    return (safe or "qc")[:40]


def _valid_qc_report_name(name: str) -> bool:
    return (
        isinstance(name, str)
        and name not in (".", "..")
        and re.fullmatch(r"[\w一-鿿.-]{1,200}", name) is not None
    )


def list_qc_reports() -> list[dict[str, Any]]:
    """列出 reports/qc/ 下的历史报告（按时间倒序）。

    2026-11-03：``created_at`` 此前只从报告 JSON 的 meta 里读，而 qc.py
    从未写入该键，列表里的时间永远是空。现在优先读 meta.created_at，
    缺失时回退到文件 mtime（历史报告没有这个字段）。
    """
    qc_dir = config.REPORTS_DIR / "qc"
    reports = []
    if qc_dir.is_dir():
        for fp in qc_dir.glob("*.json"):
            if not _valid_qc_report_name(fp.stem):
                _log.warning(f"跳过名称不安全的质检报告 {fp.name}")
                continue
            try:
                data = json.loads(fp.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    _log.warning(f"跳过非对象质检报告 {fp.name}: {type(data).__name__}")
                    continue
                raw_meta = data.get("meta")
                meta = raw_meta if isinstance(raw_meta, dict) else {}
                created = meta.get("created_at")
                if not created:
                    created = datetime.fromtimestamp(fp.stat().st_mtime).isoformat(timespec="seconds")
                reports.append({
                    "name": fp.stem,
                    "path": _safe_report_rel(fp),
                    "verdict": data.get("verdict", "?"),
                    "total_score": data.get("total_score"),
                    "created_at": created,
                })
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning(f"跳过无法解析的质检报告 {fp.name}: {exc}")
                continue
    # 按时间倒序：文件名不再能代表先后（GUI 落盘带 task_id，CLI 不带）
    reports.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return reports


def get_qc_report(name: str, fmt: str = "md") -> dict[str, Any]:
    """读取一份 QC 历史报告正文（2026-11-23）。

    此前历史列表只能看文件名，点不开也下载不了（前端也没有对应端点）。
    只允许 reports/qc 下的 ``<name>.md`` / ``<name>.json``，name 必须来自
    list_qc_reports 的 stem，禁止路径分隔符与穿越。
    """
    if not _valid_qc_report_name(name):
        raise ServiceError("非法报告名", 400)
    if fmt not in ("md", "json"):
        raise ServiceError("format 只支持 md / json", 400)
    qc_dir = (config.REPORTS_DIR / "qc").resolve()
    fp = (qc_dir / f"{name}.{fmt}").resolve()
    if not fp.is_relative_to(qc_dir):
        raise ServiceError("非法报告路径", 400)
    if not fp.is_file():
        raise ServiceError("报告不存在", 404)
    try:
        content = fp.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ServiceError(f"读取报告失败: {exc}", 500) from exc
    return {"name": name, "format": fmt, "content": content}


# ---------------------------------------------------------------------------
# W14 长任务：qc / qc_task_state
# ---------------------------------------------------------------------------

def qc(target: str | None = None, text: str | None = None,
       voice: str | None = None, genre_pack: str | None = None,
       asset: str | None = None, book: str | None = None,
       novel_dir: str | None = None, llm_hook: bool = False) -> dict[str, Any]:
    """启动 qc 长任务（四层十二维）。并发上限 2（D6）。"""
    task_id = f"q-{uuid.uuid4().hex[:12]}"

    # text 类型校验（2026-10-12 补）。check() / book() 早有此校验，qc() 漏了：
    # 请求体塞 {"text": 12345} 会一路走到 _materialize_text 的 write_text(12345)，
    # 抛 TypeError 变成 500「内部错误」，用户不知道是哪个参数错了。
    # 与另两个入口保持同一措辞与状态码。
    if text is not None and not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)

    # 资产引用类型校验（2026-10-12 补）。注意与「资产不存在」的区别：
    # _checked_asset_path 对非法/缺失引用一律返回 None（调用方"跳过该资产"的语义），
    # 那对「用户没传这个可选资产」是对的；但「传了个数字」是**参数用错**，
    # 静默跳过会让调用方以为生效了。故此处只拦类型错误，不改变缺失即跳过的行为。
    for _field, _val in (("voice", voice), ("genre_pack", genre_pack),
                         ("asset", asset), ("book", book), ("novel_dir", novel_dir)):
        if _val is not None and not isinstance(_val, str):
            raise ServiceError(f"{_field} 必须为字符串", 400)

    # 资产内容契约：voice 只接受 voice 卡。校验必须在建 scratch / 登记任务 / 启动后台
    # 线程**之前**完成——否则错误会被吞进任务注册表，前端只能轮询到 error，而非同步 400。
    voice_path = None
    if voice:
        vfp = _checked_asset_path(voice, "voice")
        if vfp:
            voice_path = str(vfp)

    # 解析章节目录
    external_copy: str | None = None
    if target:
        fp = resolve_chapter_target(target)
        if _is_external_scratch_copy(fp):
            external_copy = str(fp)
        chapter_dir = str(fp if fp.is_dir() else fp)
        display_target = target
    elif text:
        scratch_fp = _materialize_text(text, task_id)
        # HIGH：传子目录路径（scratch/<task_id>/），避免共享 scratch/ 污染
        chapter_dir = str(scratch_fp.parent)
        display_target = f"scratch/{task_id}"
    else:
        raise ServiceError("需要 target 或 text", 400)

    # 解析资产路径
    def _asset_path(ref: str | None) -> str | None:
        if not ref:
            return None
        name = ref.split(':')[-1]
        if not name or any(ch in name for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
            return None
        p = (config.ASSETS_ROOT / f"{name}.json").resolve()
        if not p.is_relative_to(config.ASSETS_ROOT.resolve()):
            return None
        return str(p) if p.is_file() else None

    gp_path = _asset_path(genre_pack)
    asset_path = _asset_path(asset)
    book_path = _asset_path(book)
    nd: str | None = None
    nd_external_copy: str | None = None
    if novel_dir:
        try:
            nd_fp = resolve_chapter_target(novel_dir)
        except Exception:
            _cleanup_external_copy(external_copy)
            raise
        if _is_external_scratch_copy(nd_fp):
            nd_external_copy = str(nd_fp)
        nd = str(nd_fp)

    # MEDIUM：先清理终态任务
    _prune_terminal_tasks()

    # HIGH：并发上限检查 + 登记必须在同一临界区（TOCTOU 修复）
    with _QUALITY_LOCK:
        if _active_quality_count() >= _MAX_CONCURRENT_QUALITY:
            _cleanup_external_copy(external_copy)
            _cleanup_external_copy(nd_external_copy)
            raise ServiceError(f"质检任务已达上限 {_MAX_CONCURRENT_QUALITY}，请等待当前任务完成", 429)
        _QUALITY_TASKS[task_id] = {
            "task_id": task_id, "status": "running", "phase": "qc",
            "created_at": time.time(),
            "target": display_target, "verdict": None, "total_score": None,
            "layers": [], "issues": [], "meta": {},
            "report_json": None, "report_md": None, "error": None,
        }

    thread = threading.Thread(
        target=_run_qc_task,
        args=(task_id, chapter_dir, voice_path, gp_path, asset_path, book_path, nd, llm_hook, display_target, external_copy, nd_external_copy),
        daemon=True, name=f"qc-{task_id}")
    try:
        thread.start()
    except RuntimeError as exc:
        # HIGH：start 失败必须释放并发槽位并回收外部隔离副本
        _cleanup_external_copy(external_copy)
        _cleanup_external_copy(nd_external_copy)
        with _QUALITY_LOCK:
            _QUALITY_TASKS[task_id]["status"] = "error"
            _QUALITY_TASKS[task_id]["error"] = "线程启动失败"
        raise ServiceError("线程启动失败，请稍后重试", 500) from exc
    return {"task_id": task_id, "status": "running", "target": display_target}


def qc_task_state(task_id: str) -> dict[str, Any]:
    """查询 qc 任务状态。"""
    import copy
    with _QUALITY_LOCK:
        t = _QUALITY_TASKS.get(task_id)
        if not t:
            raise ServiceError(f"任务不存在: {task_id}", 404)
        return copy.deepcopy(t)


def _run_qc_task(task_id: str, chapter_dir: str, voice_path: str | None,
                 gp_path: str | None, asset_path: str | None,
                 book_path: str | None, novel_dir: str | None,
                 llm_hook: bool, display_target: str,
                 external_copy: str | None = None,
                 nd_external_copy: str | None = None) -> None:
    """后台线程：跑 qc 并落盘报告。"""
    from . import sse

    try:
        sse.broker.publish({"task_type": "quality", "task_id": task_id, "phase": "running"})

        result = engine_adapter.run_qc(
            chapter_dir, voice_card_path=voice_path, genre_pack_path=gp_path,
            asset_path=asset_path, book_path=book_path, novel_dir=novel_dir,
            enable_llm_hook=llm_hook)

        report = result.get("report", {})
        markdown = result.get("markdown", "")

        # 落盘报告（原子写：唯一 .tmp + os.replace，异常时清理残留）
        def _atomic_write(fp: Path, content: str) -> None:
            tmp = fp.with_name(f".{fp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_text(content, encoding="utf-8")
                os.replace(tmp, fp)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise

        qc_dir = config.REPORTS_DIR / "qc"
        qc_dir.mkdir(parents=True, exist_ok=True)
        safe_name = _readable_target_name(display_target)
        # MEDIUM：文件名加 task_id 防止并发同名覆盖
        json_fp = qc_dir / f"{safe_name}-{task_id}-qc.json"
        md_fp = qc_dir / f"{safe_name}-{task_id}-qc.md"
        _atomic_write(json_fp, json.dumps(report, ensure_ascii=False, indent=2))
        _atomic_write(md_fp, markdown)

        with _QUALITY_LOCK:
            all_issues = report.get("issues", []) or []
            # 与 scripts/book_quality.py 的截断口径保持一致：最多展示 50 条，
            # 但必须把「真实总数」和「是否被截断」一起传出去。
            # 2026-10-29：原先这里直接 [:50] 且不带任何标记，前端看到 50 条
            # 无法分辨"只有 50 个问题"还是"还有更多"——报告 JSON 里有总数，
            # 但实时任务状态这条路径把它丢了。
            _ISSUE_CAP = 50
            _QUALITY_TASKS[task_id].update({
                "status": "done",
                "verdict": report.get("verdict", "?"),
                "total_score": report.get("total_score"),
                "layers": report.get("layers", []),
                "issues": all_issues[:_ISSUE_CAP],
                "total_issues": report.get("total_issues", len(all_issues)),
                "issues_truncated": bool(report.get("issues_truncated")) or len(all_issues) > _ISSUE_CAP,
                "issues_limit": _ISSUE_CAP,
                "meta": report.get("meta", {}),
                "report_json": _safe_report_rel(json_fp),
                "report_md": _safe_report_rel(md_fp),
            })

        sse.broker.publish({
            "task_type": "quality", "task_id": task_id, "phase": "done",
            "verdict": report.get("verdict"), "total_score": report.get("total_score"),
        })

    except Exception as exc:  # noqa: BLE001
        with _QUALITY_LOCK:
            _QUALITY_TASKS[task_id]["status"] = "error"
            _QUALITY_TASKS[task_id]["error"] = str(exc)
        sse.broker.publish({
            "task_type": "quality", "task_id": task_id, "phase": "error", "error": str(exc),
        })

    finally:
        # D3：任务结束即删 scratch 子目录。必须整棵删——逐层 unlink 只能清一层，
        # 带子目录的副本会让 rmdir 失败并被吞掉，形成永久残留（同 P2-9 的教训）。
        import shutil
        task_scratch = config.STATE_ROOT / "scratch" / task_id
        if task_scratch.is_dir():
            shutil.rmtree(task_scratch, ignore_errors=True)
        _cleanup_external_copy(external_copy)  # P1-5：外部隔离副本用后即删
        _cleanup_external_copy(nd_external_copy)
