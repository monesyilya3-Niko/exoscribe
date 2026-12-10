"""M2 写作服务层：注入 / 写作(长任务) / 打分 / 组装 / 手动入库 / 项目列举。

分层边界：只经 ``engine_adapter`` 触碰 scripts/，不直接 import 任何脚本。
长任务并发上限 2（D6）；写入路径唯一为 NOVEL_DIR/<project>（D1）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import config, engine_adapter, migrate, text_access
from .logging_setup import get_logger
from .services import ServiceError, assert_asset_kind

_log = get_logger("writing_service")

# ---------------------------------------------------------------------------
# 任务注册表（进程内，不落库）
# ---------------------------------------------------------------------------
_WRITING_TASKS: dict[str, dict[str, Any]] = {}
# RLock：generate() 提交路径在外层持锁后还会调 _active_writing_count()（同样拿锁），
# 非重入 Lock 会自死锁（与 quality_service._QUALITY_LOCK 同一事故口径）。
_WRITING_LOCK = threading.RLock()

# 章节落盘锁：import_chapter / _run_generate 的"快照旧章节→落盘→记账"三步必须原子化，
# 否则并发重复入库同一章节时两个线程都快照到 old=None，字数与章节数重复累加。
_CHAPTER_WRITE_LOCK = threading.RLock()

_ACTIVE_STATUSES = frozenset({"pending", "running", "scoring", "rewriting"})
_MAX_CONCURRENT_WRITING = 2
_MAX_TERMINAL_TASKS = 50  # 终态任务最多保留 N 个


def _prune_terminal_tasks() -> None:
    """清理终态任务，防止注册表无限增长。"""
    with _WRITING_LOCK:
        terminal = {k: v for k, v in _WRITING_TASKS.items()
                    if v.get("status") not in _ACTIVE_STATUSES}
        if len(terminal) > _MAX_TERMINAL_TASKS:
            # 按创建时间删除最旧的（task_id 是 uuid4 hex，无时间成分，不能按它排序）。
            # 历史任务可能缺 created_at（旧版本注册表），缺省按 0（最旧）处理。
            to_remove = sorted(terminal.keys(),
                               key=lambda k: terminal[k].get("created_at", 0)
                               )[:len(terminal) - _MAX_TERMINAL_TASKS]
            for k in to_remove:
                del _WRITING_TASKS[k]


def _active_writing_count() -> int:
    with _WRITING_LOCK:
        return sum(1 for t in _WRITING_TASKS.values() if t.get("status") in _ACTIVE_STATUSES)


#: Windows 保留名 / 非法字符：单一口径在 text_access（2026-11-05 统一）。
#: 上传文件名与写作项目名是两个"用户提供名字"的入口，必须同口径——
#: 否则同一个 CON 能当项目名过、当上传名也能过，直到落盘才 500。
_WIN_RESERVED_NAMES = text_access.WIN_RESERVED_NAMES
_WIN_ILLEGAL_CHARS = text_access.WIN_ILLEGAL_CHARS

#: 单段路径名上限。Windows 常见限制 255 字符，但项目名还要拼进
#: ``novel/<项目>/chapters/arc-1/chapter-001.txt``，留足余量取 64。
_MAX_PROJECT_NAME_LEN = 64

#: 每卷章数。与 ``scripts/write.py`` 的 ``arc = (chapter_no - 1) // 30 + 1``
#: 必须一致——否则 GUI 与 CLI 会把同一章写到不同目录。
CHAPTERS_PER_ARC = 30


def _arc_for_chapter(chapter_no: int) -> int:
    """章号 → 卷号（1 起）。与 CLI ``scripts/write.py`` 同口径。"""
    return (chapter_no - 1) // CHAPTERS_PER_ARC + 1



def _sanitize_project(project: str) -> str:
    """校验项目名：必须是字符串、非空、可作为 Windows 目录名。

    2026-11-04 加固。此前只拦 ``/ \\ .. 控制字符`` 与 ``default``，实测这些
    名字**能通过校验但建目录必失败**，用户拿到一个 500 而不是可读的 400：

        CON / PRN / AUX / NUL / COM1…（Windows 保留设备名）
        ``项目:测试``（冒号）      → WinError 267 目录名称无效
        ``项目*名``（星号）        → WinError 123 语法不正确
        300 字符的长名             → WinError 3 路径找不到

    补齐三类校验：保留名、``<>:"|?*`` 非法字符、长度上限。
    """
    if not isinstance(project, str):
        # /api/writing/* 的 project 来自请求体；传数字时下面 .strip() 会抛
        # AttributeError，用户端只收到一句"内部错误"，看不出是哪个参数错了。
        raise ServiceError("project 必须为字符串", 400)
    if not project or not project.strip():
        raise ServiceError("project 不能为空", 400)
    p = project.strip()
    if any(ch in p for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
        raise ServiceError(f"非法项目名: {project!r}", 400)
    bad = sorted(set(p) & _WIN_ILLEGAL_CHARS)
    if bad:
        raise ServiceError(
            f"项目名不能包含 {' '.join(bad)}（Windows 文件名非法字符）", 400)
    # 保留名判定用「主名」：CON.txt / CON.tar.gz 在 Windows 上同样非法
    stem = p.split(".")[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        raise ServiceError(
            f"项目名不能使用 Windows 保留名 {p!r}（如 CON / PRN / NUL / COM1）", 400)
    if len(p) > _MAX_PROJECT_NAME_LEN:
        raise ServiceError(
            f"项目名过长（{len(p)} 字符，上限 {_MAX_PROJECT_NAME_LEN}）", 400)
    if p.endswith("."):
        # Windows 会静默吃掉结尾的点，导致目录名与记录名不一致
        raise ServiceError("项目名不能以句点结尾", 400)
    if p == "default":
        raise ServiceError("default 为 CLI 只读项目，请在 GUI 新建项目", 400)
    return p


def _load_asset_json(ref: str) -> dict[str, Any]:
    """把 '<kind>:<id>' 资产引用解析为 JSON dict。CRITICAL：防路径穿越。"""
    # 类型校验（2026-10-12 补）：请求体传 {"voice": 12345} 时下面
    # `":" not in ref` 抛 "argument of type 'int' is not iterable" 变 500。
    if not isinstance(ref, str):
        raise ServiceError(f"资产引用必须为字符串: {ref!r}", 400)
    if not ref or ":" not in ref:
        raise ServiceError(f"非法资产引用: {ref!r}", 400)
    kind, _, asset_id = ref.partition(":")
    name = asset_id[len(f"{kind}:"):] if asset_id.startswith(f"{kind}:") else asset_id
    # CRITICAL：拒绝路径穿越字符
    if not name or any(ch in name for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
        raise ServiceError(f"非法资产引用: {ref!r}", 400)
    fp = (config.ASSETS_ROOT / f"{name}.json").resolve()
    # CRITICAL：resolve 后必须仍在 ASSETS_ROOT 内
    if not fp.is_relative_to(config.ASSETS_ROOT.resolve()):
        raise ServiceError(f"非法资产引用: {ref!r}", 400)
    if not fp.is_file():
        raise ServiceError(f"资产不存在: {ref}", 404)
    try:
        return json.loads(fp.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ServiceError(f"资产文件损坏: {exc}", 500) from exc


def _load_asset_of_kind(ref: str, expected: str) -> dict[str, Any]:
    """加载资产引用并按**内容契约**校验 kind。

    文件名不保证与内容一致（蒸馏卡历史上落成 ``*-voice-card-distilled.json``），
    因此 distilled 当 voice、index 当 prose_card 等错配必须在此同步拒绝（400），
    而不是把错误资产塞进 prompt。识别逻辑统一在 ``services.assert_asset_kind``。
    """
    data = _load_asset_json(ref)
    assert_asset_kind(data, expected, ref)
    return data


def _asset_genre(data: dict) -> str | None:
    """提取资产的题材标识。

    书资产（voice/structure/commercial/craft/distilled）用 ``meta.genre``；
    题材包/文风卡的题材在 ``meta.id`` 里（``genre-<slug>``），``meta.genre``
    为空。未知返回 None（历史资产缺字段时不阻断，避免误伤）。
    """
    meta = data.get("meta", {}) or {}
    g = meta.get("genre")
    if g:
        return str(g)
    aid = meta.get("id", "")
    if isinstance(aid, str) and aid.startswith("genre-"):
        return aid[len("genre-"):]
    return None


def _require_genre_match(voice_data: dict, assets: dict[str, dict | None]) -> None:
    """铁律一：注入时按题材匹配，禁止跨题材污染。

    voice 题材已知、且某可选资产题材已知、两者不一致 → 400。
    任一侧题材未知时不阻断（历史资产缺字段，避免误伤正常注入）。
    tracking_state / context_intent 是写作现场状态，无题材语义，不参与校验；
    prose_card（文风卡）是风格参照物，允许跨题材选用（"通用文风卡"定位，
    tests/test_writing_service.py::test_real_prose_card_accepted 为证），
    调用方不要把 prose_card 传进来。
    """
    voice_genre = _asset_genre(voice_data)
    if not voice_genre:
        return
    for label, data in assets.items():
        if not data:
            continue
        g = _asset_genre(data)
        if g and g != voice_genre:
            raise ServiceError(
                f"题材不一致（铁律一：禁止跨题材污染）：voice 为 {voice_genre!r}，"
                f"{label} 为 {g!r}", 400)


def _atomic_write_json(fp: Path, data: dict) -> None:
    """原子写 JSON：先写临时文件再 os.replace，避免并发同目标 torn-write。

    assemble() 的 4 类资产卡可能被并发组装同一本书；直接 write_text 是截断写，
    并发写会产生损坏的 JSON（读方 500"资产文件损坏"）。与 services 报告写盘同口径。
    """
    # tmp 名必须唯一：并发写同一目标时固定 tmp 名会互相抢占（一方 replace 掉
    # 另一方的 tmp，导致 FileNotFoundError）。
    tmp = fp.with_name(f"{fp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, fp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# 同步能力
# ---------------------------------------------------------------------------

def list_projects() -> list[dict[str, Any]]:
    """枚举 NOVEL_DIR 下项目；始终追加只读项目 default（D1）。

    2026-09-18 修复：此前仅当 ``novel/`` 目录已存在时才返回 default，
    全新环境 GUI 写作台项目列表为空。契约要求 default **恒在**（只读）。
    """
    projects: list[dict[str, Any]] = []
    nd = config.NOVEL_DIR
    try:
        nd.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    if nd.is_dir():
        for child in sorted(nd.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                state_file = child / "state.json"
                name = child.name
                if state_file.is_file():
                    try:
                        loaded = json.loads(state_file.read_text(encoding="utf-8-sig"))
                        if isinstance(loaded, dict):
                            raw_name = loaded.get("name")
                            if isinstance(raw_name, str) and raw_name.strip():
                                name = raw_name
                    except (json.JSONDecodeError, OSError):
                        pass
                projects.append({"id": child.name, "name": name, "read_only": False})
    # CLI 只读 default 项目：无论 novel/ 是否为空都必须出现
    projects.append({"id": "default", "name": "default（CLI 只读）", "read_only": True})

    meta_map = {}
    try:
        from . import db
        rows = db.get_conn().execute(
            "SELECT project, platform, genre, target_words, summary FROM writing_projects_meta"
        ).fetchall()
        for r in rows:
            meta_map[r["project"]] = dict(r)
    except Exception as exc:  # noqa: BLE001 - 元数据缺失不阻断列出项目，但必须留痕
        _log.warning("读取写作项目元数据失败（平台/题材将显示为空）: %s", exc)

    for p in projects:
        m = meta_map.get(p["id"])
        if m:
            p["platform"] = m["platform"]
            p["genre"] = m["genre"]
            p["target_words"] = m["target_words"]
            p["summary"] = m["summary"]
        else:
            p["platform"] = "fanqie"
            p["genre"] = "general"
            p["target_words"] = 1000000
            p["summary"] = ""

    return projects


_PROJECT_ID_RE = re.compile(r"^[^\s/\\]+$")


def _validate_new_project_name(name: str) -> str:
    """校验「新建/改名后的项目名」并返回规范化结果（2026-12-01 抽取）。

    原逻辑内联在 create_project 里；改名功能需要**完全相同**的一套规则，
    否则会出现「这个名字建得出来、却改不进去」的割裂。抽成单一路径。
    """
    if not isinstance(name, str):
        # 请求体里 name 传成数字时，下面 (name or "").strip() 会 AttributeError
        # 冒到路由层变成没有信息量的 500。
        raise ServiceError("项目名必须为字符串", 400)
    clean = (name or "").strip()
    if not clean:
        raise ServiceError("项目名不能为空", 400)
    if len(clean) > 60:
        raise ServiceError("项目名过长（最多 60 个字符）", 400)
    # 控制字符校验（2026-10-12 补）：原正则 [^\s/\\]+ 只挡空白与斜杠，
    # "\x00" 能通过，然后 mkdir 抛 "embedded null character in path" 变 500。
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        raise ServiceError("项目名不能包含控制字符", 400)
    if clean in (".", "..") or not _PROJECT_ID_RE.match(clean):
        # 2026-12-01：原文案只说「不能包含 / 或 \」，但正则 `[^\s/\\]+` 同时禁止
        # **空白字符**。用户输入「我的 小说」得到的是「不能包含 / 或 \」，
        # 完全对不上输入，只能瞎试。这里如实列出被拒原因。
        if any(ch.isspace() for ch in clean):
            raise ServiceError("项目名不能包含空格或其它空白字符（可用下划线替代）", 400)
        raise ServiceError("项目名不能包含 / 或 \\", 400)
    if clean == "default":
        raise ServiceError("default 为 CLI 只读保留项目，不能用作项目名", 400)
    return _sanitize_project(clean)


def create_project(name: str) -> dict[str, Any]:
    """新建写作项目：在 ``config.NOVEL_DIR`` 下建目录并写 ``state.json``。

    安全规则：
    - name 为空 / 超长（>60）→ 400。
    - 目录 id 即 name 本身（首尾空白先去除）：禁止 ``/`` ``\\``、``.``/``..``，
      防止路径穿越出 NOVEL_DIR；``default`` 为 CLI 只读保留 id，禁止占用。
    - 同名目录已存在 → 409（不覆盖已有项目数据）。
    - ``state.json`` 经 ``_atomic_write_json`` 原子写入。
    """
    clean = _validate_new_project_name(name)

    nd = config.NOVEL_DIR
    try:
        nd.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ServiceError(f"无法创建项目目录: {exc}", 500) from exc
    target = nd / clean
    # resolve 防御：即使上层校验有遗漏，解析后仍必须在 NOVEL_DIR 内。
    try:
        resolved = target.resolve()
        if resolved.parent != nd.resolve():
            raise ServiceError("非法项目名", 400)
    except OSError as exc:
        raise ServiceError(f"项目名非法: {exc}", 400) from exc
    if target.exists():
        raise ServiceError(f"项目已存在: {clean}", 409)
    try:
        target.mkdir()
    except OSError as exc:
        raise ServiceError(f"无法创建项目目录: {exc}", 500) from exc
    _atomic_write_json(target / "state.json",
                       {"name": clean, "created_at": time.time()})
    return {"id": clean, "name": clean, "read_only": False}


def rename_project(project: str, new_name: str) -> dict[str, Any]:
    """重命名写作项目（2026-12-01 新增）。

    为什么需要：此前项目只能新建/删除，改名必须「新建 + 手动搬文件」，
    书稿一多就等于做不到。

    做法与原子性：
    1. 新旧名都走与新建**同一套**校验（``_validate_new_project_name``）
    2. 目标目录已存在 → 409；目标名在库里还有残留行 → 409
       （否则 ``writing_projects_meta`` / ``writing_daily_stats`` 主键会撞）
    3. 先在**同一卷**上 ``rename`` 目录（Windows 同卷为原子操作）
    4. 再在**单个事务**里把 5 张表的 project 字段级联更新
    5. 失败时把目录搬回去并报 500——不允许出现「目录改名了、库里还叫旧名」
       这种半新半旧状态
    6. 最后改写 ``state.json`` 的 name（纯展示用；失败只告警不阻断）
    """
    from . import db, writing_extra

    old = _sanitize_project(project)
    new = _validate_new_project_name(new_name)
    if new == old:
        raise ServiceError("新项目名与当前项目名相同", 400)

    novel_root = config.NOVEL_DIR
    try:
        resolved_root = novel_root.resolve()
    except OSError:
        resolved_root = novel_root
    old_dir = novel_root / old
    new_dir = novel_root / new
    if not old_dir.is_dir():
        raise ServiceError(f"项目不存在: {old}", 404)
    try:
        if old_dir.resolve().parent != resolved_root:
            raise ServiceError("非法项目名", 400)
        if new_dir.resolve().parent != resolved_root:
            raise ServiceError("非法项目名", 400)
    except OSError as exc:
        raise ServiceError(f"项目路径无法解析: {exc}", 400) from exc
    if new_dir.exists():
        raise ServiceError(f"目标项目已存在: {new}", 409)

    # 目标名若有库内残留（例如同名的旧项目被手删目录），主键会冲突，
    # 提前拒绝比事务里抛 IntegrityError 更容易解释。
    tables = [t for t in writing_extra._PROJECT_SCOPED_TABLES if db.table_exists(t)]
    conn = db.get_conn()
    leftover = {
        t: conn.execute(f"SELECT count(*) FROM {t} WHERE project = ?", (new,)).fetchone()[0]
        for t in tables
    }
    blocked = {t: n for t, n in leftover.items() if n}
    if blocked:
        raise ServiceError(
            f"目标项目名 {new!r} 在数据库里还有残留记录 {blocked}，"
            "请先清理或换一个名字",
            409,
        )

    try:
        old_dir.rename(new_dir)
    except OSError as exc:
        raise ServiceError(f"重命名项目目录失败：{exc}", 500) from exc

    updated: dict[str, int] = {}
    try:
        with db.tx() as tx:
            for table in tables:
                cur = tx.execute(
                    f"UPDATE {table} SET project = ? WHERE project = ?", (new, old))
                updated[table] = cur.rowcount
    except Exception as exc:  # noqa: BLE001 —— 任何失败都必须回滚目录
        try:
            new_dir.rename(old_dir)
        except OSError as rollback_exc:  # pragma: no cover - 极端磁盘故障
            _log.critical(
                "重命名 %s → %s 时数据库更新失败，且目录回滚也失败：%s",
                old, new, rollback_exc)
            raise ServiceError(
                f"重命名失败且目录回滚失败（{old} → {new}）：{exc}；"
                f"请手动检查 {new_dir}", 500) from exc
        raise ServiceError(f"重命名失败（已回滚目录）：{exc}", 500) from exc

    # state.json 的 name 只用于列表展示，失败不影响一致性
    state_warning = ""
    try:
        state_fp = new_dir / "state.json"
        state: dict[str, Any] = {}
        if state_fp.is_file():
            state = json.loads(state_fp.read_text(encoding="utf-8-sig"))
        state["name"] = new
        state.setdefault("created_at", time.time())
        _atomic_write_json(state_fp, state)
    except (OSError, ValueError, TypeError) as exc:
        state_warning = f"项目已改名，但 state.json 更新失败（显示名可能仍是旧的）：{exc}"
        _log.warning("更新 %s/state.json 失败：%s", new, exc)

    _log.info("项目重命名 %s → %s（更新记录 %s）", old, new, updated)
    return {
        "renamed": True,
        "old_name": old,
        "new_name": new,
        "id": new,
        "updated": updated,
        "warning": state_warning,
    }


def _build_project_context_section(
    project: str | None,
    chapter_no: int | None = None,
    task_outline: str | None = None,
) -> str:
    """组装项目大纲、核心人物卡与本章细纲上下文，供无外部 LLM 时一键复制完整 Prompt。"""
    sections: list[str] = []
    if project and isinstance(project, str) and project.strip() and project.strip() != "default":
        try:
            from . import writing_extra
            outlines = writing_extra.list_outlines(project.strip())
            chars = writing_extra.list_characters(project.strip())
            if chars:
                c_lines = []
                for ch in chars[:12]:
                    role = f"（{ch.get('role')}）" if ch.get("role") else ""
                    desc = str(ch.get("description") or "").strip()
                    c_lines.append(f"- **{ch.get('name')}**{role}：{desc}" if desc else f"- **{ch.get('name')}**{role}")
                sections.append("### 项目人物设定\n" + "\n".join(c_lines))
            if outlines:
                o_lines = []
                for o in outlines[:20]:
                    kind_lbl = "卷纲" if o.get("kind") == "volume" else "章纲"
                    summ = str(o.get("summary") or "").strip()
                    o_lines.append(f"- [{kind_lbl}] {o.get('title')}：{summ}" if summ else f"- [{kind_lbl}] {o.get('title')}")
                sections.append("### 项目大纲脉络\n" + "\n".join(o_lines))
        except Exception as exc:  # noqa: BLE001
            _log.warning("加载项目上下文失败（跳过）%s: %s", project, exc)
    if chapter_no is not None or (task_outline and str(task_outline).strip()):
        head = f"### 本次写作任务（第 {chapter_no} 章）" if chapter_no else "### 本次写作任务"
        body = str(task_outline or "").strip() or "按上方大纲与声线约束完成本章正文。"
        sections.append(f"{head}\n{body}")
    if not sections:
        return ""
    return "\n\n## 当前项目创作上下文\n\n" + "\n\n".join(sections) + "\n"


def list_project_chapters(project: str) -> list[dict[str, Any]]:
    """列出项目已保存章节。"""
    from . import writing_extra
    return writing_extra.list_project_chapters(project)


def delete_project(project: str) -> dict[str, Any]:
    """删除写作项目（目录 + 关联表记录），见 writing_extra.delete_project。"""
    from . import writing_extra
    return writing_extra.delete_project(project)


def delete_project_chapter(project: str, chapter_no: int) -> dict[str, Any]:
    """删除项目指定章节（见 writing_extra.delete_project_chapter）。"""
    from . import writing_extra
    return writing_extra.delete_project_chapter(project, chapter_no)


def get_project_chapter(project: str, chapter_no: int) -> dict[str, Any]:
    """读取项目指定章节正文。"""
    from . import writing_extra
    return writing_extra.get_project_chapter(project, chapter_no)


def inject(voice: str = "", structure: str | None = None, commercial: str | None = None,
           genre_pack: str | None = None, craft: str | None = None,
           distilled: str | None = None, prose_card: str | None = None,
           context_intent: str | None = None, tracking_state: str | None = None,
           save: bool = False, project: str | None = None,
           chapter_no: int | None = None, task_outline: str | None = None) -> dict[str, Any]:
    """资产 → 写作 system prompt（支持有声线卡或纯题材包/文风卡/蒸馏卡驱动，并可拼入项目上下文）。"""
    has_any = any(bool(x and str(x).strip()) for x in (voice, structure, commercial, genre_pack, craft, distilled, prose_card))
    if not has_any:
        raise ServiceError("请至少选择一张声线卡、题材包、文风卡或蒸馏卡", 400)

    structure_data = _load_asset_of_kind(structure, "structure") if structure else None
    commercial_data = _load_asset_of_kind(commercial, "commercial") if commercial else None
    genre_pack_data = _load_asset_json(genre_pack) if genre_pack else None
    craft_data = _load_asset_of_kind(craft, "craft") if craft else None
    distilled_data = _load_asset_of_kind(distilled, "distilled") if distilled else None
    prose_card_data = _load_asset_of_kind(prose_card, "prose_card") if prose_card else None

    injected_kinds: list[str] = []
    if voice and str(voice).strip():
        voice_data = _load_asset_of_kind(voice, "voice")
        injected_kinds.append("voice")
        # 铁律一：注入时按题材匹配，禁止跨题材污染（prose_card 豁免）。
        _require_genre_match(voice_data, {
            "structure": structure_data, "commercial": commercial_data,
            "genre_pack": genre_pack_data, "craft": craft_data,
            "distilled": distilled_data,
        })
    else:
        inferred_genre = (
            _asset_genre(genre_pack_data or {})
            or _asset_genre(distilled_data or {})
            or _asset_genre(craft_data or {})
            or _asset_genre(prose_card_data or {})
            or ""
        )
        voice_data = {
            "meta": {"title": project or "题材驱动创作", "genre": inferred_genre},
            "narration": {},
            "dialogue": {"character_voices": []},
            "emotion_handling": {},
            "imagery": {},
            "banned": {},
        }

    prompt = engine_adapter.build_writing_prompt(
        voice_data,
        structure=structure_data,
        commercial=commercial_data,
        genre_pack=genre_pack_data,
        craft_card=craft_data,
        distilled=distilled_data,
        context_intent=context_intent,
        tracking_state=_load_asset_json(tracking_state) if tracking_state else None,
        genre_prose_card=prose_card_data,
    )
    extra_ctx = _build_project_context_section(project, chapter_no, task_outline)
    if extra_ctx:
        prompt = prompt.rstrip() + extra_ctx

    if structure:
        injected_kinds.append("structure")
    if commercial:
        injected_kinds.append("commercial")
    if genre_pack:
        injected_kinds.append("genre_pack")
    if craft:
        injected_kinds.append("craft")
    if distilled:
        injected_kinds.append("distilled")
    if prose_card:
        injected_kinds.append("prose_card")

    voice_meta = voice_data.get("meta") if isinstance(voice_data.get("meta"), dict) else {}
    saved_path = None
    if save:
        config.PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
        raw_title = voice_meta.get("title")
        title = raw_title if isinstance(raw_title, str) and raw_title else "writing"
        safe = re.sub(r'[^\w\-]', '_', title)[:60] or "writing"
        fp = config.PROMPTS_DIR / f"{safe}-writing-prompt.md"
        tmp = fp.with_name(f".{fp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(prompt, encoding="utf-8")
            os.replace(tmp, fp)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        saved_path = migrate.rel_path(fp)

    return {
        "prompt": prompt,
        "char_count": len(prompt),
        "injected_kinds": injected_kinds,
        "meta": {
            "source_title": voice_meta.get("title", ""),
            "genre": voice_meta.get("genre", ""),
            "saved_path": saved_path,
        },
    }


def score(voice: str, text: str | None = None, chapter_path: str | None = None,
          label: str = "", genre_pack: str | None = None) -> dict[str, Any]:
    """双维度打分：一致性五维 + 章节质量十二维。"""
    # 类型校验（2026-10-12 补）：text 非字符串时一路传到 engine_adapter.score_text
    # 内部才崩，变 500；label 非字符串同理。与 quality_service 三个质检入口
    # 保持同一措辞与状态码。
    if text is not None and not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    if not isinstance(label, str):
        raise ServiceError("label 必须为字符串", 400)
    if not text and not chapter_path:
        raise ServiceError("需要 text 或 chapter_path", 400)
    if chapter_path:
        # HIGH：目录边界不限（2026-10-08，用户稿子常在 novel/ 之外），
        # 由 text_access 保证只读得到正文文件本身。
        text = text_access.read_text(chapter_path, field="chapter_path")

    # 2026-12-01：空白正文必须拦。原先只判 `not text`——`"   "` 是真值，
    # 会一路走到评分函数返回一个看起来正常的分数（实测 23 分），用户/Agent
    # 粘错内容时拿到**假成绩**。章节文件是空文件/只有换行时同样在此拦下。
    if not (text or "").strip():
        raise ServiceError(
            "待评分正文为空（纯空白不计入评分），请提供实际的章节内容",
            400,
        )

    voice_data = _load_asset_of_kind(voice, "voice")
    cons = engine_adapter.score_text(voice_data, text, label=label)
    raw = cons.get("raw", {})
    dims = {
        "voice": float(raw.get("voice", 0)),
        "emotion": float(raw.get("emotion", 0)),
        "narration": float(raw.get("narration", 0)),
        "banned": float(raw.get("banned", 0)),
        "imagery": float(raw.get("imagery", 0)),
    }
    radar = {
        "indicators": [
            {"name": "声线", "max": 35}, {"name": "情绪", "max": 20},
            {"name": "叙述", "max": 15}, {"name": "禁忌", "max": 20},
            {"name": "意象", "max": 10},
        ],
        "series": [{"name": label or "章节", "value": [dims["voice"], dims["emotion"], dims["narration"], dims["banned"], dims["imagery"]]}],
    }

    genre_pack_data = _load_asset_json(genre_pack) if genre_pack else None
    qc = engine_adapter.chapter_check(text, genre_pack_data)
    pass_line, _ = engine_adapter.resolve_thresholds(genre_pack_data)

    cons_score = cons["score"]
    verdict = qc.get("verdict", "FAIL")
    if cons_score < 60:
        verdict = "FAIL"
    elif cons_score < 75 and verdict == "PASS":
        verdict = "WARN"

    return {
        "consistency": {"score": cons_score, "dims": dims, "details": cons.get("details", []), "radar": radar},
        "quality": qc,
        "verdict": verdict,
        "pass_line": pass_line,
    }


def assemble(name: str, genre: str, skip_craft: bool = False) -> dict[str, Any]:
    """组装 pass1-5 → 4 类资产入库。genre 必填（D7）。"""
    # 类型校验（2026-10-12 补）：请求体塞 {"genre": 123} 时 `not genre` 为 False
    # （数字非空），下一句 genre.strip() 直接 AttributeError → 500。
    # name 同理：非字符串会在下面的 `ch in name` 处 TypeError。
    if not isinstance(genre, str):
        raise ServiceError("genre 必须为字符串", 400)
    if not isinstance(name, str):
        raise ServiceError("name 必须为字符串", 400)
    if not genre or not genre.strip():
        raise ServiceError("genre 不能为空（铁律一：题材隔离）", 400)
    genre = genre.strip()
    # HIGH：name 用于拼路径，必须消毒
    if not name or any(ch in name for ch in ("/", "\\", "..", "\x00", "\n", "\r")):
        raise ServiceError(f"非法书名: {name!r}", 400)
    raw_dir = (config.CORPUS_DIR / "raw" / name).resolve()
    if not raw_dir.is_relative_to(config.CORPUS_DIR.resolve()):
        raise ServiceError(f"非法书名: {name!r}", 400)
    if not raw_dir.is_dir():
        raise ServiceError(f"pass 输出目录不存在: {raw_dir}", 404)

    def _load_pass(fname: str) -> dict[str, Any] | None:
        fp = raw_dir / fname
        if not fp.is_file():
            return None
        try:
            return json.loads(fp.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, OSError):
            return None

    pass1 = _load_pass("pass1_structure.json")
    pass2 = _load_pass("pass2_character.json")
    pass3 = _load_pass("pass3_style.json")
    pass4 = _load_pass("pass4_commercial.json")
    pass5 = _load_pass("pass5_craft.json")

    if not pass1:
        raise ServiceError("pass1_structure.json 缺失或损坏", 400)

    metrics_fp = config.CORPUS_DIR / "metrics" / f"{name}.json"
    metrics: dict[str, Any] = {}
    if metrics_fp.is_file():
        try:
            loaded_metrics = json.loads(metrics_fp.read_text(encoding="utf-8-sig"))
            if isinstance(loaded_metrics, dict):
                metrics = loaded_metrics
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning(f"量化指标加载失败，注入提示将不含统计画像 {metrics_fp.name}: {exc}")

    from . import asset_index, db, services, state_store

    manifest_fp = config.CORPUS_DIR / "sampled" / name / "manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_fp.is_file():
        try:
            loaded_manifest = json.loads(manifest_fp.read_text(encoding="utf-8-sig"))
            if isinstance(loaded_manifest, dict):
                manifest = loaded_manifest
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning("采样 manifest 加载失败，将自动合成 %s: %s", manifest_fp.name, exc)

    db_books: list[dict[str, Any]] = []
    try:
        if db._db_ready():
            db_books = db.get_books(book_id=name)
    except Exception as exc:  # noqa: BLE001
        _log.debug("assemble 查询 books 表跳过 %s: %s", name, exc)

    st_state = state_store.load_state(name)
    resolved_title = (
        str(manifest.get("title") or "").strip()
        or (str(db_books[0].get("title") or "").strip() if db_books else "")
        or str(st_state.get("title") or "").strip()
        or name
    )

    raw_indices = manifest.get("selected_indices")
    valid_indices = (
        [int(x) for x in raw_indices if isinstance(x, int) and not isinstance(x, bool) and x >= 1]
        if isinstance(raw_indices, list)
        else []
    )
    if len(valid_indices) < 3:
        ch_count = 0
        for cand in (
            manifest.get("total_chapters"),
            metrics.get("chapter_count"),
            len(pass1.get("chapter_analyses") or []) if isinstance(pass1.get("chapter_analyses"), list) else 0,
            len((services._books_get(name) or {}).get("chapters") or []),
        ):
            if isinstance(cand, int) and not isinstance(cand, bool) and cand > ch_count:
                ch_count = cand
        if ch_count == 0:
            state_idxs = [
                parsed[0]
                for key in (st_state.get("chapter_states") or {})
                if (parsed := state_store.parse_cursor(key)) and parsed[0]
            ]
            if state_idxs:
                ch_count = max(state_idxs)
        ch_count = max(ch_count, 3)
        valid_indices = list(range(1, ch_count + 1))

    manifest["title"] = resolved_title
    manifest["selected_indices"] = valid_indices
    manifest["selected_count"] = len(valid_indices)

    built: list[tuple[Path, dict[str, Any]]] = []

    # voice-card
    if pass2 and pass3:
        voices = engine_adapter.normalize_pass2(pass2)
        narration, dialogue, emotion, imagery, banned = engine_adapter.normalize_pass3(pass3)
        if isinstance(dialogue, dict):
            dialogue.setdefault("dialogue_ratio", metrics.get("dialogue_ratio", 0))
        vc = engine_adapter.assemble_asset_voice_card(
            resolved_title, genre, manifest, metrics, voices,
            narration, dialogue, emotion, imagery, banned)
        sr = (vc.get("narration") or {}).get("sentence_rhythm") or {}
        if not metrics and all(float(sr.get(k) or 0) == 0 for k in ("avg_length", "short_ratio", "long_ratio")):
            vc["meta"]["confidence"] = min(float(vc["meta"].get("confidence", 0.5)), 0.5)
        vc_fp = config.ASSETS_ROOT / f"{name}-voice-card.json"
        built.append((vc_fp, vc))

    # structure-obs
    if pass1:
        so = engine_adapter.assemble_asset_obs("structure", resolved_title, genre, pass1)
        so_fp = config.ASSETS_ROOT / f"{name}-structure-obs.json"
        built.append((so_fp, so))

    # commercial-obs
    if pass4:
        co = engine_adapter.assemble_asset_obs("commercial", resolved_title, genre, pass4)
        co_fp = config.ASSETS_ROOT / f"{name}-commercial-obs.json"
        built.append((co_fp, co))

    # craft-card
    if pass5 and not skip_craft:
        cc = engine_adapter.assemble_asset_craft_card(resolved_title, genre, manifest, metrics, pass5)
        cc_fp = config.ASSETS_ROOT / f"{name}-craft-card.json"
        built.append((cc_fp, cc))

    # 2026-12-09（Round K 修复 E5）：组装前自动定位语料全文并清洗 12-gram 原文重合。
    # GUI/MCP 路径式导入只在 SQLite books 表记录 source_path，不复制百万字文件到 corpus/；
    # 此处优先取 books.source_path，其次查 corpus/<name>.(txt|md)，确保 4 类卡组装后天然合规。
    corpus_text: str | None = None
    corpus_candidates: list[Path] = []
    if db_books and db_books[0].get("source_path"):
        src_val = str(db_books[0]["source_path"]).strip()
        if src_val and not src_val.startswith("curated://"):
            corpus_candidates.append(Path(src_val))
    for suffix in (".txt", "_chosen.txt", ".md", "_chosen.md"):
        corpus_candidates.append(config.CORPUS_DIR / f"{name}{suffix}")
    for cfp in corpus_candidates:
        try:
            if cfp.is_file() and not cfp.is_symlink():
                corpus_text = engine_adapter.read_chapter_text(cfp)
                break
        except (OSError, UnicodeError) as exc:
            _log.debug("assemble 读取原文语料跳过 %s: %s", cfp, exc)

    cleaned_verbatim_total = 0
    if corpus_text:
        cleaned_built: list[tuple[Path, dict[str, Any]]] = []
        for fp, card in built:
            cleaned_card, n_cleaned = engine_adapter.clean_verbatim(card, corpus_text)
            cleaned_verbatim_total += int(n_cleaned or 0)
            cleaned_built.append((fp, cleaned_card))
        built = cleaned_built

    # 先校验全部内存对象，任一存在硬错误则阻断写盘，不覆盖旧资产
    for fp, card in built:
        errs, _warns = engine_adapter.validate_asset_card(card, fp.name)
        if errs:
            raise ServiceError(
                f"资产校验未通过 ({fp.name}): {'; '.join(errs[:3])}",
                400,
            )

    config.ASSETS_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        if not db.table_exists("assets"):
            db.init_schema()
            db.apply_migrations()
    except Exception as exc:  # noqa: BLE001
        _log.warning("assemble 初始化 SQLite 索引表跳过: %s", exc)

    written: list[str] = []
    for fp, card in built:
        _atomic_write_json(fp, card)
        try:
            migrate.sync_asset(fp)
        except Exception as exc:  # noqa: BLE001
            _log.warning("assemble 资产同步 SQLite 失败 %s: %s", fp.name, exc)
        written.append(str(fp.name))

    try:
        latest_books = db.get_books(book_id=name) if db._db_ready() else []
        if latest_books:
            b0 = latest_books[0]
            with db.tx() as conn:
                migrate._upsert_book(
                    conn,
                    name,
                    b0.get("title") or resolved_title,
                    b0.get("source_path"),
                    genre if genre != "unknown" else b0.get("genre"),
                    "done",
                )
    except Exception as exc:  # noqa: BLE001
        _log.warning("assemble 更新 books.status=done 失败 %s: %s", name, exc)

    asset_index.index.invalidate()
    engine_adapter.invalidate_genre_cache()

    return {
        "name": name,
        "genre": genre,
        "written": written,
        "cleaned_verbatim": cleaned_verbatim_total,
    }


def assemble_candidates() -> list[dict[str, Any]]:
    """列出 corpus/raw/ 下可组装的书（有 pass1 即可组装）。"""
    raw_root = config.CORPUS_DIR / "raw"
    candidates = []
    if raw_root.is_dir():
        for child in sorted(raw_root.iterdir()):
            if child.is_dir() and (child / "pass1_structure.json").is_file():
                passes = [p.name for p in child.glob("pass*.json")]
                candidates.append({"name": child.name, "passes": sorted(passes)})
    return candidates


# ---------------------------------------------------------------------------
# W12 长任务：generate / task_state / import_chapter
# ---------------------------------------------------------------------------

def _settings_defaults() -> dict[str, int]:
    """设置页的写作默认值（2026-11-03 修复孤岛配置）。

    此前 ``settings.json`` 里的 ``default_words`` / ``consistency_target``
    能存能读，但生成章节时用的是函数签名里写死的 2400 / 90，用户改了没反应。
    scripts/write.py 不能 import gui/（分层铁律），所以由这一层取出来再传下去。

    读取失败一律退回原默认值，不能让设置文件损坏阻断写作。
    """
    defaults = {"words": 2400, "target_score": 90, "max_attempts": 3}
    try:
        from . import system_service
        saved = system_service._load_settings_file()
    except Exception:  # noqa: BLE001 - 设置不可读不应影响写作
        return defaults
    writing = saved.get("writing") if isinstance(saved, dict) else None
    thresholds = saved.get("thresholds") if isinstance(saved, dict) else None

    def _int_or(v: Any, fallback: int, lo: int, hi: int) -> int:
        if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
            return v
        return fallback

    if isinstance(writing, dict):
        defaults["words"] = _int_or(writing.get("default_words"), 2400, 100, 20000)
        defaults["max_attempts"] = _int_or(writing.get("max_attempts"), 3, 1, 10)
    if isinstance(thresholds, dict):
        defaults["target_score"] = _int_or(thresholds.get("consistency_target"), 90, 0, 100)
    return defaults


def _is_chat_mocked() -> bool:
    """检测测试是否显式 mock 了 llm_chat / llm_client.chat（保留单测走 _run_generate 的能力）。"""
    chat_fn = getattr(engine_adapter, "llm_chat", None)
    if hasattr(chat_fn, "_mock_name") or callable(getattr(chat_fn, "assert_called", None)):
        return True
    try:
        llm_fn = getattr(engine_adapter._get_llm_client(), "chat", None)
        if hasattr(llm_fn, "_mock_name") or callable(getattr(llm_fn, "assert_called", None)):
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


def generate(voice: str, project: str, chapter_no: int, task: str,
             novel_name: str | None = None, prompt: str | None = None,
             genre_pack: str | None = None, words: int | None = None,
             target_score: int | None = None, quality_target: int | None = None,
             save_prompt: bool = False) -> dict[str, Any]:
    """开始写作任务。无模型时同步返回降级指引；有模型时后台线程跑改写循环。

    words / target_score 传 None 表示「未指定」，此时取设置页的默认值
    （default_words / consistency_target），再退回 2400 / 90。
    """
    defaults = _settings_defaults()
    if words is None:
        words = defaults["words"]
    if target_score is None:
        target_score = defaults["target_score"]
    project = _sanitize_project(project)
    if chapter_no < 1:
        raise ServiceError("chapter_no 必须 ≥ 1", 400)
    if chapter_no > _MAX_CHAPTER_NO:
        # 章节号会直接拼成 chapter-%03d.txt 并成为记账/导出的排序键；
        # 10^20 这种值写得进去，但之后列目录、导出、统计都会被它拖乱。
        raise ServiceError(f"chapter_no 过大（最多 {_MAX_CHAPTER_NO}）", 400)

    voice_data = _load_asset_of_kind(voice, "voice")
    novel_dir = config.NOVEL_DIR / project
    engine_adapter.ensure_novel_structure(str(novel_dir), novel_name or project)

    # 构建 system prompt
    gp_data = _load_asset_json(genre_pack) if genre_pack else None
    # 铁律一：注入时按题材匹配，禁止跨题材污染。
    _require_genre_match(voice_data, {"genre_pack": gp_data})
    if not prompt:
        system = engine_adapter.build_writing_prompt(voice_data, genre_pack=gp_data)
    else:
        system = prompt

    pass_line, _ = engine_adapter.resolve_thresholds(gp_data)

    # 先清理终态任务，防止无模型降级分支与正常分支使注册表无限增长
    _prune_terminal_tasks()

    task_id = f"w-{uuid.uuid4().hex[:12]}"

    # 纯 Agent 端强制模式（禁用外部模型）或无模型/未就绪密钥降级（同步返回，不占并发额度）
    forced_agent = config.is_agent_direct_forced()
    if forced_agent or not engine_adapter.any_model_configured() or (
        not engine_adapter.any_model_ready() and not _is_chat_mocked()
    ):
        chapter_path = (novel_dir / "chapters" / f"arc-{_arc_for_chapter(chapter_no)}"
                        / f"chapter-{chapter_no:03d}.txt")
        guide = _build_degrade_guide(
            {"project": project, "chapter_no": chapter_no, "task": task,
             "target_score": target_score, "pass_line": pass_line},
            system, chapter_path, pass_line)
        guide_path = novel_dir / "AI接管写作任务.md"
        guide_path.write_text(guide, encoding="utf-8")
        notice = (
            "当前已启用纯 Agent 端模式（禁用外部模型）：请将指引与 prompt 交给当前 Agent 使用自身模型直接写作，写完后落盘保存。"
            if forced_agent
            else "未配置外部模型：请把指引与 prompt 交给会话内智能写作，写完后用「手动入库」贴回。"
        )
        with _WRITING_LOCK:
            _WRITING_TASKS[task_id] = {
                "task_id": task_id, "status": "degraded", "mode": "no_model",
                "execution_mode": "agent_direct",
                "external_models_disabled": forced_agent,
                "created_at": time.time(),
                "chapter_no": chapter_no, "target_score": target_score,
                "pass_line": pass_line, "prompt": system,
                "guide_markdown": guide,
                "guide_path": migrate.rel_path(guide_path),
                "chapter_path": migrate.rel_path(chapter_path),
                "notice": notice,
                "error": None,
            }
        return _WRITING_TASKS[task_id]

    # MEDIUM：先清理终态任务，防止注册表无限增长
    _prune_terminal_tasks()

    # HIGH：并发上限检查 + 登记必须在同一临界区（TOCTOU 修复）
    with _WRITING_LOCK:
        if _active_writing_count() >= _MAX_CONCURRENT_WRITING:
            raise ServiceError(f"写作任务已达上限 {_MAX_CONCURRENT_WRITING}，请等待当前任务完成", 429)
        req = {
            "project": project, "chapter_no": chapter_no, "task": task,
            "novel_name": novel_name or project, "genre_pack": genre_pack,
            "words": words, "target_score": target_score,
            "quality_target": quality_target or pass_line, "pass_line": pass_line,
            # 最多改写轮数来自设置页（writing.max_attempts）；此前写死 3，
            # 用户在设置里改「最大改写轮数」没有任何效果。
            "max_attempts": defaults["max_attempts"],
        }
        _WRITING_TASKS[task_id] = {
            "task_id": task_id, "status": "running", "mode": "llm",
            "created_at": time.time(),
            "chapter_no": chapter_no, "attempt": 0, "score": None,
            "quality_score": None, "target_score": target_score,
            "pass_line": pass_line, "chapter_path": None,
            "message": "开始生成初稿", "attempts": [], "error": None,
            # 2026-11-03：可取消标记。一次生成最多 N 轮 × LLM 超时（180s），
            # 合计可达数分钟且此前无从中断——用户只能干等。
            "cancelled": False,
        }

    thread = threading.Thread(
        target=_run_generate, args=(task_id, voice_data, system, req),
        daemon=True, name=f"writing-{task_id}")
    try:
        thread.start()
    except RuntimeError as exc:
        # HIGH：start 失败必须释放并发槽位，否则永久占用
        with _WRITING_LOCK:
            _WRITING_TASKS[task_id]["status"] = "error"
            _WRITING_TASKS[task_id]["error"] = "线程启动失败"
        raise ServiceError("线程启动失败，请稍后重试", 500) from exc
    return {"task_id": task_id, "status": "running", "mode": "llm", "chapter_no": chapter_no}


def task_state(task_id: str) -> dict[str, Any]:
    """查询写作任务状态。"""
    import copy
    with _WRITING_LOCK:
        t = _WRITING_TASKS.get(task_id)
        if not t:
            raise ServiceError(f"任务不存在: {task_id}", 404)
        # MEDIUM：锁内 deepcopy，避免嵌套列表被并发修改
        return copy.deepcopy(t)


_MAX_CHAPTER_NO = 100_000
#: 章节标题上限（会拼进正文首行，过长的标题会淹掉正文）。
_MAX_TITLE_CHARS = 200


def _mark_cancelled_locked(task_id: str) -> bool:
    task = _WRITING_TASKS.get(task_id)
    if not task or not task.get("cancelled"):
        return False
    task["status"] = "cancelled"
    task["message"] = "已取消"
    return True


def cancel(task_id: str) -> dict[str, Any]:
    """取消写作任务（2026-11-03）。

    置 cancelled 标记；后台线程在当前 LLM 响应返回后立即丢弃结果并置
    status="cancelled"。正在进行的单次 LLM 调用不会被强行中断（响应体
    读一半丢掉没有意义，也会浪费已花的 token），但结果不会被采用、不会落盘。
    已经结束的任务调用本接口返回其当前状态，不报错（幂等）。
    """
    with _WRITING_LOCK:
        t = _WRITING_TASKS.get(task_id)
        if not t:
            raise ServiceError(f"任务不存在: {task_id}", 404)
        if t.get("status") in _ACTIVE_STATUSES:
            t["cancelled"] = True
            t["message"] = "正在取消（当前轮结束后停止）"
        return {"task_id": task_id, "status": t.get("status"),
                "cancelled": bool(t.get("cancelled"))}


def import_chapter(project: str, chapter_no: int, content: str,
                   novel_name: str | None = None, voice: str | None = None,
                   genre_pack: str | None = None,
                   title: str | None = None) -> dict[str, Any]:
    """手动入库：用户贴回会话内写好的正文 → 落盘 + 双维度打分。"""
    project = _sanitize_project(project)
    if chapter_no < 1:
        raise ServiceError("chapter_no 必须 ≥ 1", 400)
    if chapter_no > _MAX_CHAPTER_NO:
        # 章节号会直接拼成 chapter-%03d.txt 并成为记账/导出的排序键；
        # 10^20 这种值写得进去，但之后列目录、导出、统计都会被它拖乱。
        raise ServiceError(f"chapter_no 过大（最多 {_MAX_CHAPTER_NO}）", 400)
    if title is not None and not isinstance(title, str):
        raise ServiceError("title 必须为字符串", 400)
    # 2026-11-25：标题会作为首行拼进章节正文（见下方 clean_title 分支），
    # 没有长度上限时 1 万字的 title 会把正文淹掉，导出的稿子也直接变脏。
    if isinstance(title, str) and len(title) > _MAX_TITLE_CHARS:
        raise ServiceError(f"章节标题过长（最多 {_MAX_TITLE_CHARS} 字）", 400)
    if not content or not content.strip():
        raise ServiceError("content 不能为空", 400)
    if isinstance(title, str) and title.strip():
        clean_title = re.sub(r"[\r\n]+", " ", title).strip()
        _tsur = next((i for i, ch in enumerate(clean_title) if 0xD800 <= ord(ch) <= 0xDFFF), -1)
        if _tsur >= 0:
            raise ServiceError(
                f"章节标题含无法编码的字符（第 {_tsur + 1} 个字符，U+{ord(clean_title[_tsur]):04X}），"
                "请清理后重试",
                400,
            )
        first_line = content.lstrip().split("\n", 1)[0].strip()
        stripped_first = re.sub(r"^#{1,6}\s*", "", first_line).strip()
        if first_line != clean_title and stripped_first != clean_title:
            content = f"{clean_title}\n\n{content.lstrip()}"
    # 孤立代理字符（\ud800-\udfff）无法编码成 UTF-8（2026-11-05）。
    #
    # 这类字符正常来源不会产生（读文件时严格 utf-8 解码会拒绝），但前端贴文本、
    # 或某些剪贴板工具会带进来。原来一路到落盘才抛 UnicodeEncodeError → 500
    # 「内部错误」，用户不知道是文本里混了坏字符。
    # 现在入口就明确拒绝，并指出位置。
    _sur = next((i for i, ch in enumerate(content) if 0xD800 <= ord(ch) <= 0xDFFF), -1)
    if _sur >= 0:
        raise ServiceError(
            f"正文含无法编码的字符（第 {_sur + 1} 个字符，U+{ord(content[_sur]):04X}），"
            "请清理后重试", 400)

    novel_dir = config.NOVEL_DIR / project
    # 资产内容契约：voice 的加载与 kind 校验必须在 ensure_novel_structure/save_chapter
    # **之前**完成（与 score()/generate() 的顺序一致）。否则校验抛 400 时章节文件已落盘、
    # state.json 的 current_chapter/word_count_today 已被推进——修正后重试还会重复累加字数。
    voice_data = _load_asset_of_kind(voice, "voice") if voice else None

    # 入库幂等：确保目录→快照→落盘→记账四步全在 _CHAPTER_WRITE_LOCK 内，防并发重复入库与 state.json 争用竞态；
    # 重复入库只记字数增量（改短则扣减），不重复累加章节数
    from . import writing_extra
    with _CHAPTER_WRITE_LOCK:
        engine_adapter.ensure_novel_structure(str(novel_dir), novel_name or project)
        old_words = writing_extra.get_chapter_words(project, chapter_no)
        is_new = old_words is None
        chapter_path = engine_adapter.save_chapter(str(novel_dir), chapter_no, content)
        new_words = writing_extra.count_words(content)
        # v2.0.2：码字统计（失败不阻断写作主流程）
        try:
            writing_extra.record_words(project, new_words - (old_words or 0),
                                       chapters=1 if is_new else 0)
        except Exception as exc:  # noqa: BLE001 - 统计失败不阻断落盘，但必须能查
            _log.warning("码字统计写入失败（每日字数/速率将少记本次）: %s", exc)

    result: dict[str, Any] = {
        "chapter_path": migrate.rel_path(chapter_path),
        "chapter_no": chapter_no, "char_count": len(content),
        "overwrote": not is_new,
    }

    if voice_data is not None:
        gp_data = _load_asset_json(genre_pack) if genre_pack else None
        cons = engine_adapter.score_text(voice_data, content, label=f"第{chapter_no}章")
        qc = engine_adapter.chapter_check(content, gp_data)
        pass_line, _ = engine_adapter.resolve_thresholds(gp_data)
        result["consistency_score"] = cons["score"]
        result["quality_score"] = qc.get("score", 0)
        result["quality_verdict"] = qc.get("verdict", "?")
        result["pass_line"] = pass_line

    return result


def _run_generate(task_id: str, voice_data: dict, system: str, req: dict) -> None:
    """后台线程：初稿 + 最多 2 轮改写循环。"""
    from . import sse

    project = req["project"]
    novel_dir = config.NOVEL_DIR / project
    chapter_no = req["chapter_no"]
    target_score = req["target_score"]
    pass_line = req["pass_line"]
    max_attempts = req.get("max_attempts") or 3  # 1 初稿 + (N-1) 改写
    gp_data = _load_asset_json(req["genre_pack"]) if req.get("genre_pack") else None

    try:
        user = f"请写第{chapter_no}章。{req['task']}\n目标字数约{req['words']}字。"
        best_content = None
        best_cons = 0.0
        best_qc = 0
        # 2026-11-25 实测缺陷：写作链路写死 max_tokens=6000。推理型模型
        # （deepseek-4.1-flash 等）会把 6000 全烧在 thinking 上，正文一个字
        # 都留不下 → 返回空正文 → 整个写作任务直接失败。
        # 现在按「目标字数」推算正文所需 token，再为推理留一倍余量。
        # 2026-11-27 再实测：8192 仍不够（两个候选模型都是
        # completion_tokens=8192 / textlen=0），故下限提到 16384；
        # llm_client 还会在「空正文」时自动把预算翻倍重试（上限 32K），
        # 并按模型上下文窗口收紧，两条防线一起兜住。
        write_tokens = max(16384, int(req["words"] * 2.5) + 8192)

        for attempt in range(1, max_attempts + 1):
            with _WRITING_LOCK:
                cancelled = _mark_cancelled_locked(task_id)
            if cancelled:
                sse.broker.publish({"task_type": "writing", "task_id": task_id,
                                    "phase": "cancelled"})
                return
            with _WRITING_LOCK:
                _WRITING_TASKS[task_id]["status"] = "running" if attempt == 1 else "rewriting"
                _WRITING_TASKS[task_id]["attempt"] = attempt
                _WRITING_TASKS[task_id]["message"] = f"第{attempt}稿生成中"

            sse.broker.publish({
                "task_type": "writing", "task_id": task_id,
                "phase": "generating", "attempt": attempt,
                "chapter_no": chapter_no,
            })

            r = engine_adapter.llm_chat(user=user, system=system, task="writing",
                                        max_tokens=write_tokens, temperature=0.8)
            with _WRITING_LOCK:
                cancelled = _mark_cancelled_locked(task_id)
            if cancelled:
                sse.broker.publish({"task_type": "writing", "task_id": task_id,
                                    "phase": "cancelled"})
                return
            content = r.get("text", "")

            # 打分
            with _WRITING_LOCK:
                _WRITING_TASKS[task_id]["status"] = "scoring"
            cons = engine_adapter.score_text(voice_data, content, label=f"第{chapter_no}章")
            qc = engine_adapter.chapter_check(content, gp_data)
            cons_score = cons["score"]
            qc_score = qc.get("score", 0)
            cons_ok = cons_score >= target_score
            qc_ok = qc_score >= pass_line

            attempt_record = {
                "attempt": attempt, "consistency": cons_score, "quality": qc_score,
                "consistency_ok": cons_ok, "quality_ok": qc_ok,
                "issues": qc.get("issues", [])[:5], "char_count": len(content),
            }
            with _WRITING_LOCK:
                _WRITING_TASKS[task_id]["attempts"].append(attempt_record)
                _WRITING_TASKS[task_id]["score"] = cons_score
                _WRITING_TASKS[task_id]["quality_score"] = qc_score

            sse.broker.publish({
                "task_type": "writing", "task_id": task_id,
                "phase": "scored", "attempt": attempt,
                "consistency": cons_score, "quality": qc_score,
                "consistency_ok": cons_ok, "quality_ok": qc_ok,
            })

            if cons_ok and qc_ok:
                best_content = content
                best_cons = cons_score
                best_qc = qc_score
                break

            # MEDIUM：用加权分比较（一致性 60% + 质量 40%），避免高一致性低质量稿胜出
            combined = cons_score * 0.6 + qc_score * 0.4
            best_combined = best_cons * 0.6 + best_qc * 0.4
            if combined > best_combined or best_content is None:
                best_content = content
                best_cons = cons_score
                best_qc = qc_score

            # 构建改写 user prompt
            user = _build_rewrite_user(user, req, cons_score, target_score,
                                       cons.get("details", []), qc.get("issues", []),
                                       voice_data, content)

        # 2026-11-04（P0 数据丢失）：空正文绝不落盘。
        # llm_chat 把 `content: null` 归一成 ""（模型拒答/内容过滤/空 choices 都走这里），
        # 此前空稿仍会被当作「最佳稿」落盘——实测把 3600 字节的已有章节覆盖成 0 字节，
        # 任务状态还是 done、message 写着「完成：一致性 23.0/100，质量 24.0/100」。
        if not (best_content or "").strip():
            with _WRITING_LOCK:
                _WRITING_TASKS[task_id]["status"] = "error"
                _WRITING_TASKS[task_id]["error"] = (
                    "模型未返回任何正文（可能拒答或被内容过滤）。已保留原章节文件，"
                    "未做任何覆盖；请检查模型配置或稍后重试。")
            sse.broker.publish({
                "task_type": "writing", "task_id": task_id, "phase": "error",
                "error": "模型未返回任何正文",
            })
            return

        # 取消与落盘必须原子决断：取消先拿到锁就丢弃，落盘先完成则取消按幂等处理。
        from . import writing_extra
        cancelled = False
        with _CHAPTER_WRITE_LOCK, _WRITING_LOCK:
            if _mark_cancelled_locked(task_id):
                cancelled = True
            else:
                old_words = writing_extra.get_chapter_words(project, chapter_no)
                is_new = old_words is None
                # 2026-11-25：剥掉模型自写的标题行，正文只留内容（外部已按章号命名）。
                final_content = _strip_generated_heading(best_content or "", chapter_no)
                chapter_path = engine_adapter.save_chapter(str(novel_dir), chapter_no, final_content)
                # v2.0.2：码字统计（失败不阻断：统计表异常不得让已落盘的章节任务卡住）；
                # 重复生成同一章节记增量，不重复累加章节数
                try:
                    writing_extra.record_words(
                        project,
                        writing_extra.count_words(final_content) - (old_words or 0),
                        chapters=1 if is_new else 0,
                    )
                except Exception as exc:  # noqa: BLE001 - 统计失败不得卡住已完成任务
                    _log.warning("码字统计写入失败（AI 生成章节未计入每日字数）: %s", exc)
                chapter_rel = migrate.rel_path(chapter_path)
                _WRITING_TASKS[task_id]["status"] = "done"
                _WRITING_TASKS[task_id]["chapter_path"] = chapter_rel
                _WRITING_TASKS[task_id]["message"] = (
                    f"完成：一致性 {best_cons:.1f}/100，质量 {best_qc}/100")

        if cancelled:
            sse.broker.publish({"task_type": "writing", "task_id": task_id,
                                "phase": "cancelled"})
            return
        sse.broker.publish({
            "task_type": "writing", "task_id": task_id,
            "phase": "done", "chapter_no": chapter_no,
            "consistency": best_cons, "quality": best_qc,
            "chapter_path": chapter_rel,
        })

    except Exception as exc:  # noqa: BLE001
        _log.warning("写作生成异常 task_id=%s: %s", task_id, exc)
        # 外部模型失效（如 HTTP 402/401/超时）时，同步落盘 AI 接管指引并把已组装的
        # System Prompt 挂入任务状态，使用户无需重填表单即可一键复制交给外部对话 AI 完成写作。
        chapter_path = (novel_dir / "chapters" / f"arc-{_arc_for_chapter(chapter_no)}"
                        / f"chapter-{chapter_no:03d}.txt")
        guide = _build_degrade_guide(
            {"project": project, "chapter_no": chapter_no, "task": req.get("task", ""),
             "target_score": target_score, "pass_line": pass_line},
            system, chapter_path, pass_line)
        guide_rel = None
        try:
            guide_path = novel_dir / "AI接管写作任务.md"
            guide_path.write_text(guide, encoding="utf-8")
            guide_rel = migrate.rel_path(guide_path)
        except OSError:
            pass
        with _WRITING_LOCK:
            _WRITING_TASKS[task_id]["status"] = "error"
            _WRITING_TASKS[task_id]["error"] = str(exc)
            # 2026-11-25：旧实现只写 error/status，message 仍停留在上一次的
            # 「第N稿生成中」。前端顶栏读 message，于是任务已经失败、界面还
            # 显示「生成中」，用户永远等不到结果。
            _WRITING_TASKS[task_id]["message"] = "生成失败"
            _WRITING_TASKS[task_id]["prompt"] = system
            _WRITING_TASKS[task_id]["guide_markdown"] = guide
            if guide_rel:
                _WRITING_TASKS[task_id]["guide_path"] = guide_rel
        sse.broker.publish({
            "task_type": "writing", "task_id": task_id,
            "phase": "error", "error": str(exc),
        })


def _strip_generated_heading(content: str, chapter_no: int) -> str:
    """剥掉模型自写的章节标题行（2026-11-25 实测缺陷）。

    写作 prompt 只说「请写第 N 章」，没禁止模型输出标题；模型普遍会写
    ``## 第二章`` 或 ``第2章 雪夜`` 当首行，于是落盘的 chapter-NNN.txt
    正文开头带着标题，编辑器里与外部章号重复，用户得手动删。

    只剥**首行确实是章节标题**的情况，正文里同样形式的句子不动：
    首行必须匹配「第N章/回/节/卷·Chapter N」且不超过 40 字、不含句末标点。
    """
    if not content:
        return content
    lines = content.split("\n")
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines):
        return content
    first = lines[idx].strip()
    body = re.sub(r"^#{1,6}\s*", "", first).strip()
    if not (len(body) <= 40 and not any(ch in body for ch in "。！？；…")):
        return content
    if not re.match(r"^(?:#{1,6}\s*)?(?:第\s*[0-9一二三四五六七八九十百千零两]+\s*[章回节卷]"
                    r"|(?:Chapter|CHAPTER)\s*\d+)", body):
        return content
    rest = "\n".join(lines[idx + 1:]).lstrip("\n")
    return rest if rest.strip() else content


def _build_rewrite_user(prev_user: str, req: dict, score: float, target: int,
                        details: list[str], quality_issues: list[str],
                        voice_data: dict, content: str) -> str:
    """构建改写指令：指出扣分点，要求重写。"""
    problems = []
    for d in details[:8]:
        if "偏短" not in d:
            problems.append(d)
    for issue in quality_issues[:5]:
        if isinstance(issue, dict):
            problems.append(f"[质量] {issue.get('detail', '')}")
        else:
            problems.append(f"[质量] {issue}")

    problem_text = "\n".join(f"- {p}" for p in problems) if problems else "- 整体一致性不足"
    # 2026-11-25 实测缺陷：旧实现只给「上一稿 + 扣分点」，**原始创作要求
    # （req['task']）在改写轮里彻底丢失**。模型不知道该写什么，只能据上一稿
    # 瞎猜，改写稿容易跑题、甚至把关键情节改没。prev_user 参数当时也没用上。
    return (
        f"你在改写第{req['chapter_no']}章。\n\n"
        f"【原始创作要求（务必遵守，不要改动核心情节）】\n{req['task']}\n"
        f"【目标字数】约{req['words']}字\n\n"
        f"【上一稿得分】一致性 {score:.1f}/100（目标 {target}）\n"
        f"【需要改善的问题】\n{problem_text}\n\n"
        f"请在**保留原始创作要求所定情节**的前提下改写，"
        f"重点解决上面的问题；不要新增无关支线，不要把已写好的关键场景删掉。\n\n"
        f"上一稿全文：\n{content}"
    )


def _build_degrade_guide(req: dict, prompt: str, chapter_path: Path, pass_line: int) -> str:
    """组装无模型降级指引 Markdown。"""
    return (
        f"# 内置智能接管写作任务（无外部模型模式）\n\n"
        f"## 任务\n"
        f"- 项目：{req['project']}\n"
        f"- 章节：第{req['chapter_no']}章\n"
        f"- 要点：{req['task']}\n"
        f"- 目标一致性分：{req['target_score']}/100\n"
        f"- 章节质量及格线：{pass_line}/100\n\n"
        f"## 写作要求（System Prompt）\n\n{prompt}\n\n"
        f"## 完成后\n"
        f"1. 将正文保存到：`{chapter_path}`\n"
        f"2. 或在 GUI「手动入库」贴回正文\n"
        f"3. 验收命令：`python novel.py 检查 {chapter_path} --voice <voice-card路径>`\n"
    )
