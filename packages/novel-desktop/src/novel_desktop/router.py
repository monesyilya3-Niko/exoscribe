"""REST 路由表 + 请求分发 + JSON 序列化 + 统一错误码。

响应统一包裹：``{"code": 0, "data": ..., "message": ""}``。
code 约定：0 成功；400 参数错误；403 路径越权（导入限定项目根内）；
404 资源不存在；409 状态冲突；413 请求体超限（>10MB）；500 内部错误。
"""
from __future__ import annotations

import json
import re
import shutil
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from novel_core import config, engine_adapter, services
from novel_core.logging_setup import get_logger
from novel_core.services import ServiceError

_log = get_logger("router")

#: 服务运行时信息（由 GuiServer 在绑定端口后写入）。
#: 为什么不直接读 config：端口被占用时会自动 +1，配置值与实际监听值不同，
#: 「Agent 接入」面板若显示配置值，用户照抄就会连到别的进程。
RUNTIME: dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 0,
    "token_required": False,
    "handshake": False,
    "env_token": False,
    "managed_by": "",
}

# ---------------------------------------------------------------------------
# 响应工具
# ---------------------------------------------------------------------------

def ok(data: Any = None) -> dict[str, Any]:
    return {"code": 0, "data": data, "message": ""}


def err(code: int, message: str) -> dict[str, Any]:
    return {"code": code, "data": None, "message": message}


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------------------
# 处理器
# ---------------------------------------------------------------------------

def _h_import(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    path = (body or {}).get("path", "")
    if not path:
        raise ServiceError("缺少 path 参数", 400)
    if not isinstance(path, str):
        raise ServiceError("path 必须为字符串", 400)
    # M8 在这里加过"导入路径必须在项目目录内"的墙（防任意文件读取）。2026-10-08 撤掉：
    # 用户要拆的书本来就放在项目外，那句 403 和质检的"路径放不进去"是同一句话。
    # 任意文件读取的防线改落在内容上——services.import_book 走 _secure_read_text：
    # 只收 .txt、不跟随符号链接、非常规文件拒绝、100MB 封顶。
    batch_size = _safe_batch_size((body or {}).get("batch_size"))
    return ok(services.import_book(path, batch_size))


def _samples_dir() -> Path:
    """内置示例语料目录：与 gui/ 同级的 samples/（原创内容，随安装包发布）。

    注意：corpus/ 是 gitignore 的版权语料区，示例必须放在 samples/ 才能
    随 git archive 进入安装包，且不触发打包安全自检的 corpus 泄漏告警。
    """
    from novel_core import config as _config
    # GUI_DIR = <install>/gui → samples 在 <install>/samples
    d = Path(_config.GUI_DIR).resolve().parent / "samples"
    return d


def _h_list_books(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """列出已导入的书（2026-11-03 补）。

    此前没有任何「我的书」端点——用户导入一本书后只能操作刚导入的那本，
    刷新页面就再也找不回来（正文在内存 LRU 里，状态在 state 文件里，
    但前端不知道 book_id）。管理员后台有 /api/admin/books，普通工作台没有。
    """
    from novel_core import db as _db
    status = params.get("status")
    if status is not None and not isinstance(status, str):
        raise ServiceError("status 必须为字符串", 400)
    rows = _db.get_books(status=status or None)

    def _src_missing(p: Any) -> bool:
        """源文件是否已不存在。

        2026-11-27：旧实现原样返回 source_path，用户删掉或临时目录被清理后
        书单里仍留着一本「待拆」的书——点进去 404、永远拆不了，看着像软件坏了。
        这里显式标记，前端据此提示重新导入或删除（不静默隐藏，避免用户以为数据丢了）。
        """
        if not p or not isinstance(p, str):
            return False
        try:
            return not Path(p).exists()
        except OSError:
            return False

    items = [{
        "book_id": r.get("book_id"),
        "title": r.get("title") or r.get("book_id"),
        "genre": r.get("genre"),
        "status": r.get("status"),
        "source_path": r.get("source_path"),
        "source_missing": _src_missing(r.get("source_path")),
        "imported_at": r.get("imported_at"),
        "updated_at": r.get("updated_at"),
    } for r in rows]
    return ok({"total": len(items), "books": items})


def _h_list_samples(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """GET /api/samples：列出内置示例语料（供新手一键导入试手）。"""
    d = _samples_dir()
    items = []
    if d.is_dir():
        for fp in sorted(d.glob("示例-*.txt")):
            try:
                size = fp.stat().st_size
                # 快速数章节数
                chapters = 0
                with fp.open("r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if line.startswith("第") and "章" in line[:12]:
                            chapters += 1
                            if chapters > 999:
                                break
            except OSError:
                continue
            # 从文件名提取题材名：示例-校园救赎.txt → 校园救赎
            genre = fp.stem.replace("示例-", "")
            items.append({
                "name": fp.name,
                "genre": genre,
                "size": size,
                "chapters": chapters,
            })
    return ok({"samples": items})


def _h_import_sample(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """POST /api/samples/import：一键导入内置示例语料。

    body: {"name": "示例-校园救赎.txt"}。安全：name 必须严格匹配
    示例文件名白名单（示例-*.txt），不接受路径分隔符，防止目录遍历。
    """
    from novel_core import config as _config
    name = (body or {}).get("name", "")
    if not name or not isinstance(name, str):
        raise ServiceError("缺少 name 参数", 400)
    # 白名单校验：只允许 示例-<题材>.txt，且不含路径分隔符
    import re as _re
    if not _re.fullmatch(r"示例-[^/\\]+\.txt", name):
        raise ServiceError("非法示例文件名", 400)
    src = _samples_dir() / name
    # 解析后必须仍在 samples 目录内（纵深防御）
    try:
        resolved = src.resolve()
    except OSError as exc:
        raise ServiceError("示例文件不存在", 404) from exc
    if not resolved.is_relative_to(_samples_dir().resolve()) or not resolved.is_file():
        raise ServiceError("示例文件不存在", 404)
    # 复制到用户语料目录（防重名），再走标准导入流程
    _config.CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    dest = services.unique_corpus_path(name)
    shutil.copy2(resolved, dest)
    batch_size = _safe_batch_size((body or {}).get("batch_size"))
    try:
        return ok(services.import_book(str(dest), batch_size))
    except Exception:
        # P2-2：导入失败删掉已复制的副本，不在 corpus 留垃圾文件。
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _h_get_book(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    book_id = params["book_id"]
    return ok(services.get_book(book_id))


def _h_get_chapter(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    book_id = params["book_id"]
    idx = _safe_int(params.get("idx"), -1, "idx")
    if idx < 0:
        raise ServiceError("缺少或非法 idx", 400)
    return ok(services.get_chapter(book_id, idx))


def _h_split_batch(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    book_id = params["book_id"]
    idx = _safe_int(params.get("idx"), -1, "idx")
    if idx < 0:
        raise ServiceError("缺少或非法 idx", 400)
    batch_size = _safe_batch_size((body or {}).get("batch_size"))
    return ok(services.split_chapter_batches(book_id, idx, batch_size))


def _h_start(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    book_id = (body or {}).get("book_id", "")
    genre = (body or {}).get("genre", "unknown")
    model_id = (body or {}).get("model_id")
    batch_size = _safe_batch_size((body or {}).get("batch_size"))
    if not book_id:
        raise ServiceError("缺少 book_id", 400)
    return ok(services.start_analysis(book_id, genre, model_id, batch_size))


def _h_pause(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    book_id = (body or {}).get("book_id", "")
    if not book_id:
        raise ServiceError("缺少 book_id", 400)
    return ok(services.pause(book_id))


def _h_resume(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    book_id = (body or {}).get("book_id", "")
    if not book_id:
        raise ServiceError("缺少 book_id", 400)
    genre = (body or {}).get("genre")
    model_id = (body or {}).get("model_id")
    return ok(services.resume(book_id, genre, model_id))


def _h_retry_failed(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    book_id = (body or {}).get("book_id", "")
    if not book_id:
        raise ServiceError("缺少 book_id", 400)
    return ok(services.retry_failed(book_id))


def _h_status(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    book_id = params.get("book_id")
    return ok(services.get_status(book_id))


def _h_asset(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    book_id = params.get("book_id", "")
    if not book_id:
        raise ServiceError("缺少 book_id", 400)
    raw_ch = params.get("chapter", 0)
    raw_bi = params.get("batch", 0)
    if isinstance(raw_ch, float) or isinstance(raw_bi, float):
        raise ServiceError("chapter/batch 必须为整数", 400)
    chapter_index = _safe_int(raw_ch, 0, "chapter")
    batch_index = _safe_int(raw_bi, 0, "batch")
    pass_name = params.get("pass", "")
    if not pass_name:
        raise ServiceError("缺少 pass", 400)
    return ok(services.get_asset(book_id, chapter_index, batch_index, pass_name))


def _h_models(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    external_disabled = config.is_agent_direct_forced()
    raw_ready = engine_adapter.any_model_ready()
    effective_ready = False if external_disabled else raw_ready
    models = engine_adapter.list_models()
    if external_disabled:
        models = [{**m, "ready": False} for m in models]
    return ok({
        "models": models,
        "any_configured": engine_adapter.any_model_configured(),
        "any_ready": effective_ready,
        "execution_mode": "agent_direct" if external_disabled else ("api_key" if effective_ready else "agent_direct"),
        "configured_execution_mode": config.resolve_execution_mode(),
        "external_models_disabled": external_disabled,
    })


# ---------------------------------------------------------------------------
# 阶段一新增端点
# ---------------------------------------------------------------------------

def _h_overview(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_overview())


def _h_list_assets(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    kind = params.get("kind") or None
    genre = params.get("genre") or None
    book_id = params.get("book_id") or None
    # limit 缺省 = 不限制（内部仍受 500 硬上限）。此前这里与 asset_index 各写了一个
    # 50 的默认值，两处都要改才能真正返回全部；只改下层会被这里的默认覆盖，
    # 2026-10-29 实测踩过一次（改完 asset_index 后 /api/assets 仍是 50）。
    raw_offset = params.get("offset", "0")
    raw_limit = params.get("limit")
    if isinstance(raw_offset, float) or isinstance(raw_limit, float):
        raise ServiceError("offset/limit 必须为整数", 400)
    offset = _safe_int(raw_offset if raw_offset != "" else 0, 0, "offset")
    limit = _safe_int(raw_limit, 500, "limit") if raw_limit not in (None, "") else None
    if offset < 0 or (limit is not None and limit <= 0):
        raise ServiceError("offset 必须 >= 0 且 limit 必须为正整数", 400)
    return ok(services.list_assets(kind, genre, book_id, offset, limit))


def _h_list_tropes(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.list_tropes())

def _h_stats(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_stats())


def _h_asset_detail(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    kind = params["kind"]
    asset_id = params["id"]
    return ok(services.get_asset_detail(kind, asset_id))


def _h_list_reports(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.list_reports())


def _h_get_report(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    report_id = params["id"]
    return ok(services.get_report(report_id))


def _h_book_results(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    book_id = params["book_id"]
    return ok(services.get_book_results(book_id))


def _h_book_scores(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    book_id = params["book_id"]
    return ok(services.get_book_scores(book_id))


def _h_full_analysis(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    book_id = (body or {}).get("book_id", "")
    genre = (body or {}).get("genre", "unknown")
    model_id = (body or {}).get("model_id")
    if not book_id:
        raise ServiceError("缺少 book_id", 400)
    return ok(services.run_full_analysis(book_id, genre, model_id))


def _h_offline_analysis(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    b = body or {}
    book_id = b.get("book_id", "")
    genre = b.get("genre", "unknown")
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("缺少 book_id", 400)
    if genre is not None and not isinstance(genre, str):
        raise ServiceError("genre 必须为字符串", 400)
    return ok(services.offline_analyze_book(book_id, genre or "unknown"))


def _h_analyze_takeover_get(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import unquote

    book_id = unquote(str(params.get("book_id") or ""))
    pass_name = params.get("pass_name")
    if pass_name is not None and not isinstance(pass_name, str):
        raise ServiceError("pass_name 必须为字符串", 400)
    return ok(services.get_takeover_bundle(book_id, pass_name=pass_name or None))


def _h_analyze_takeover_post(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import unquote

    b = body or {}
    book_id = unquote(str(params.get("book_id") or ""))
    return ok(services.save_takeover_pass(book_id, b.get("pass_name"), b.get("content")))


def _h_book_reports_generate(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import unquote

    b = body or {}
    book_id = unquote(str(params.get("book_id") or ""))
    genre = b.get("genre")
    assemble = b.get("assemble")
    if genre is not None and not isinstance(genre, str):
        raise ServiceError("genre 必须为字符串", 400)
    if assemble is not None and not isinstance(assemble, bool):
        raise ServiceError("assemble 必须为布尔值", 400)
    return ok(services.generate_book_reports(book_id, genre=genre, assemble=assemble))


def _h_genres(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """P0-4：题材列表（前端下拉唯一来源，与后端校验同源）。"""
    from novel_core import engine_adapter
    return ok({"genres": engine_adapter.known_genres()})


# ---------------------------------------------------------------------------
# W15 阶段二：写作（M2）+ 质检（M3）端点
# ---------------------------------------------------------------------------

def _h_writing_projects(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    return ok(writing_service.list_projects())


def _h_writing_project_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    b = body or {}
    return ok(writing_service.create_project(b.get("name") or ""))


def _h_writing_project_rename(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """重命名写作项目（2026-12-01 新增）：目录、state.json 与库内五张表一起改。"""
    from urllib.parse import unquote

    from novel_core import writing_service
    b = body or {}
    project = unquote(params.get("project") or "")
    new_name = b.get("name")
    if new_name is not None and not isinstance(new_name, str):
        raise ServiceError("name 必须为字符串", 400)
    return ok(writing_service.rename_project(project, new_name or ""))


def _h_writing_project_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """删除写作项目（2026-12-01 新增）。

    此前项目建出来就删不掉：拼错名字或试验项目会在列表里永久挂着，目录与
    outlines/characters/notes/daily_stats/meta 五张表的行也一直留着。
    """
    from urllib.parse import unquote

    from novel_core import writing_service
    project = unquote(params.get("project") or "")
    return ok(writing_service.delete_project(project))


def _h_writing_project_chapters(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import unquote

    from novel_core import writing_service
    project = unquote(params.get("project") or "")
    return ok({"project": project, "chapters": writing_service.list_project_chapters(project)})


def _h_writing_project_chapter_get(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import unquote

    from novel_core import writing_service
    project = unquote(params.get("project") or "")
    cno = _safe_int(params.get("chapter_no"), 1, "chapter_no")
    return ok(writing_service.get_project_chapter(project, cno))


def _h_writing_project_chapter_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """删除单章（2026-12-01 新增）。

    此前全仓没有章节删除接口，用户写错章号/重复导入后只能去文件系统手删。
    """
    from urllib.parse import unquote

    from novel_core import writing_service
    project = unquote(params.get("project") or "")
    cno = _safe_int(params.get("chapter_no"), 1, "chapter_no")
    return ok(writing_service.delete_project_chapter(project, cno))


def _h_writing_inject(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    b = body or {}
    return ok(writing_service.inject(
        voice=b.get("voice", ""), structure=b.get("structure"),
        commercial=b.get("commercial"), genre_pack=b.get("genre_pack"),
        craft=b.get("craft"), distilled=b.get("distilled"),
        prose_card=b.get("prose_card"), context_intent=b.get("context_intent"),
        tracking_state=b.get("tracking_state"), save=bool(b.get("save")),
        project=b.get("project"),
        chapter_no=_safe_int_or_none(b.get("chapter_no"), "chapter_no"),
        task_outline=b.get("task_outline")))


def _safe_int(value: Any, default: int, field: str) -> int:
    """安全 int 转换：非法值返回 400 而非 500。"""
    if value is None:
        return default
    if isinstance(value, bool):
        raise ServiceError(f"{field} 必须为整数", 400)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ServiceError(f"{field} 必须为整数", 400) from exc


def _safe_int_or_none(value: Any, field: str) -> int | None:
    """同 _safe_int，但 None 原样返回（让调用方决定默认值来自哪里）。

    2026-11-03：写作参数 words / target_score 的默认值应来自设置页，
    不是路由层写死的 2400 / 90。因此这里不能替调用方补默认值。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ServiceError(f"{field} 必须为整数", 400)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ServiceError(f"{field} 必须为整数", 400) from exc


def _safe_chapter_no(value: Any, field: str) -> int:
    """章节序号必须是**精确整数**。

    `_safe_int` 会把 2.5 静默截断成 2——而章节号是要落盘成 `chapter-002.txt`
    并参与字数记账的，静默截断等于让用户第 2 章的内容被"第 2.5 章"覆盖掉。
    bool 同理：`true` 不该变成第 1 章。
    """
    if isinstance(value, bool):
        raise ServiceError(f"{field} 必须为整数", 400)
    if isinstance(value, float) and not value.is_integer():
        raise ServiceError(f"{field} 必须为整数", 400)
    return _safe_int(value, 0, field)


def _safe_batch_size(value: Any) -> int | None:
    """P2-B6：batch_size 非法值返回 400 而非透传导致 500。"""
    if value is None:
        return None
    bs = _safe_int(value, 0, "batch_size")
    if bs <= 0:
        raise ServiceError("batch_size 必须为正整数", 400)
    return bs


def _h_writing_generate(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    b = body or {}
    # --- string guards (optional fields: None→pass, wrong type→400) ---
    _voice = b.get("voice", "")
    if _voice is not None and not isinstance(_voice, str):
        raise ServiceError("voice 必须为字符串", 400)
    _project = b.get("project", "")
    if _project is not None and not isinstance(_project, str):
        raise ServiceError("project 必须为字符串", 400)
    _task = b.get("task", "")
    if _task is not None and not isinstance(_task, str):
        raise ServiceError("task 必须为字符串", 400)
    _novel_name = b.get("novel_name")
    if _novel_name is not None and not isinstance(_novel_name, str):
        raise ServiceError("novel_name 必须为字符串", 400)
    _prompt = b.get("prompt")
    if _prompt is not None and not isinstance(_prompt, str):
        raise ServiceError("prompt 必须为字符串", 400)
    _genre_pack = b.get("genre_pack")
    if _genre_pack is not None and not isinstance(_genre_pack, str):
        raise ServiceError("genre_pack 必须为字符串", 400)
    # --- int guards: reject bool/float before handing to _safe_int ---
    def _guard_int(v: Any, field: str) -> Any:
        if isinstance(v, bool):
            raise ServiceError(f"{field} 必须为整数", 400)
        if isinstance(v, float):
            raise ServiceError(f"{field} 必须为整数", 400)
        return v
    _raw_words = _guard_int(b.get("words"), "words")
    _raw_target_score = _guard_int(b.get("target_score"), "target_score")
    _raw_quality_target = b.get("quality_target")
    if _raw_quality_target is not None:
        if isinstance(_raw_quality_target, bool) or isinstance(_raw_quality_target, float):
            raise ServiceError("quality_target 必须为整数", 400)
    return ok(writing_service.generate(
        voice=_voice, project=_project,
        chapter_no=_safe_chapter_no(b.get("chapter_no"), "chapter_no"),
        task=_task,
        novel_name=_novel_name, prompt=_prompt,
        # 2026-11-03：words / target_score 未指定时传 None，由 writing_service
        # 取设置页的 default_words / consistency_target（此前这里写死 2400/90，
        # 导致设置页的两项形同虚设）。
        genre_pack=_genre_pack,
        words=_safe_int_or_none(_raw_words, "words"),
        target_score=_safe_int_or_none(_raw_target_score, "target_score"),
        quality_target=_raw_quality_target,
        save_prompt=bool(b.get("save_prompt"))))


def _h_writing_task(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    return ok(writing_service.task_state(params["task_id"]))


def _h_writing_task_cancel(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """取消写作任务（2026-11-03）。"""
    from novel_core import writing_service
    task_id = params.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ServiceError("task_id 必须为非空字符串", 400)
    return ok(writing_service.cancel(task_id))


def _h_writing_import_chapter(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    b = body or {}
    _project = b.get("project", "")
    if _project is not None and not isinstance(_project, str):
        raise ServiceError("project 必须为字符串", 400)
    _content = b.get("content", "")
    if _content is not None and not isinstance(_content, str):
        raise ServiceError("content 必须为字符串", 400)
    _novel_name = b.get("novel_name")
    if _novel_name is not None and not isinstance(_novel_name, str):
        raise ServiceError("novel_name 必须为字符串", 400)
    _voice = b.get("voice")
    if _voice is not None and not isinstance(_voice, str):
        raise ServiceError("voice 必须为字符串", 400)
    _genre_pack = b.get("genre_pack")
    if _genre_pack is not None and not isinstance(_genre_pack, str):
        raise ServiceError("genre_pack 必须为字符串", 400)
    _title = b.get("title")
    if _title is not None and not isinstance(_title, str):
        raise ServiceError("title 必须为字符串", 400)
    return ok(writing_service.import_chapter(
        project=_project,
        chapter_no=_safe_chapter_no(b.get("chapter_no"), "chapter_no"),
        content=_content, novel_name=_novel_name,
        voice=_voice, genre_pack=_genre_pack, title=_title))


def _h_writing_score(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    b = body or {}
    _voice = b.get("voice", "")
    if _voice is not None and not isinstance(_voice, str):
        raise ServiceError("voice 必须为字符串", 400)
    _text = b.get("text")
    if _text is not None and not isinstance(_text, str):
        raise ServiceError("text 必须为字符串", 400)
    _chapter_path = b.get("chapter_path")
    if _chapter_path is not None and not isinstance(_chapter_path, str):
        raise ServiceError("chapter_path 必须为字符串", 400)
    _label = b.get("label", "")
    if _label is not None and not isinstance(_label, str):
        raise ServiceError("label 必须为字符串", 400)
    return ok(writing_service.score(
        voice=_voice, text=_text,
        chapter_path=_chapter_path, label=_label))


def _h_writing_assemble(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    b = body or {}
    return ok(writing_service.assemble(
        name=b.get("name", ""), genre=b.get("genre", ""),
        skip_craft=bool(b.get("skip_craft"))))


def _h_writing_assemble_candidates(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_service
    return ok(writing_service.assemble_candidates())


# --- 写作增值功能（v2.0.2）：大纲 / 人物卡 / 便签 / 统计 / 导出 ---

def _h_writing_outlines_list(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    return ok(writing_extra.list_outlines(params.get("project") or ""))


def _h_writing_outline_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    for _k in ("project", "kind", "title", "summary", "status"):
        _v = b.get(_k)
        if _v is not None and not isinstance(_v, str):
            raise ServiceError(f"{_k} 必须为字符串", 400)
    _raw_sort = b.get("sort_order")
    if isinstance(_raw_sort, float):
        raise ServiceError("sort_order 必须为整数", 400)
    return ok(writing_extra.create_outline(
        b.get("project") or "", kind=b.get("kind") or "chapter",
        title=b.get("title") or "", summary=b.get("summary") or "",
        status=b.get("status") or "planned",
        sort_order=_safe_int(_raw_sort, 0, "sort_order")))


def _h_writing_outline_update(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    oid = _safe_int(params.get("oid"), 0, "oid")
    b = body or {}
    kw: dict[str, Any] = {}
    for _k in ("kind", "title", "summary", "status"):
        if _k in b and b[_k] is not None:
            if not isinstance(b[_k], str):
                raise ServiceError(f"{_k} 必须为字符串", 400)
            kw[_k] = b[_k]
    if "sort_order" in b and b["sort_order"] is not None:
        if isinstance(b["sort_order"], float):
            raise ServiceError("sort_order 必须为整数", 400)
        kw["sort_order"] = _safe_int(b["sort_order"], 0, "sort_order")
    return ok(writing_extra.update_outline(oid, **kw))


def _h_writing_outline_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    oid = _safe_int(params.get("oid"), 0, "oid")
    writing_extra.delete_outline(oid)
    return ok({"deleted": True})


def _h_writing_outlines_reorder(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    project = b.get("project")
    order_ids = b.get("order_ids")
    if not isinstance(project, str) or not project:
        raise ServiceError("project 必须为非空字符串", 400)
    if not isinstance(order_ids, list):
        raise ServiceError("order_ids 必须为列表", 400)
    # 细节：_safe_int callers 需拒 bool；order_ids 元素也应拒 bool/float
    for _oid in order_ids:
        if isinstance(_oid, bool) or isinstance(_oid, float):
            raise ServiceError(f"order_ids 元素必须为整数: {_oid!r}", 400)
    return ok(writing_extra.reorder_outlines(project, order_ids))


def _h_writing_characters_list(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    return ok(writing_extra.list_characters(params.get("project") or ""))


def _h_writing_character_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    for _k in ("project", "name", "role", "description"):
        _v = b.get(_k)
        if _v is not None and not isinstance(_v, str):
            raise ServiceError(f"{_k} 必须为字符串", 400)
    _extra = b.get("extra")
    if _extra is not None and not isinstance(_extra, dict):
        raise ServiceError("extra 必须为对象", 400)
    return ok(writing_extra.create_character(
        b.get("project") or "", b.get("name") or "",
        role=b.get("role") or "", description=b.get("description") or "",
        extra=_extra))


def _h_writing_character_update(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    cid = _safe_int(params.get("cid"), 0, "cid")
    b = body or {}
    kw: dict[str, Any] = {}
    for _k in ("name", "role", "description"):
        if _k in b and b[_k] is not None:
            if not isinstance(b[_k], str):
                raise ServiceError(f"{_k} 必须为字符串", 400)
            kw[_k] = b[_k]
    if "extra" in b and b["extra"] is not None:
        if not isinstance(b["extra"], dict):
            raise ServiceError("extra 必须为对象", 400)
        kw["extra"] = b["extra"]
    return ok(writing_extra.update_character(cid, **kw))


def _h_writing_character_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    cid = _safe_int(params.get("cid"), 0, "cid")
    writing_extra.delete_character(cid)
    return ok({"deleted": True})


def _h_writing_notes_list(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    return ok(writing_extra.list_notes(params.get("project") or ""))


def _h_writing_note_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    for _k in ("project", "title", "content"):
        _v = b.get(_k)
        if _v is not None and not isinstance(_v, str):
            raise ServiceError(f"{_k} 必须为字符串", 400)
    return ok(writing_extra.create_note(
        b.get("project") or "",
        title=b.get("title") or "",
        content=b.get("content") or "",
    ))


def _h_writing_note_update(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    nid = _safe_int(params.get("nid"), 0, "nid")
    b = body or {}
    kw: dict[str, Any] = {}
    for _k in ("title", "content"):
        if _k in b and b[_k] is not None:
            if not isinstance(b[_k], str):
                raise ServiceError(f"{_k} 必须为字符串", 400)
            kw[_k] = b[_k]
    return ok(writing_extra.update_note(nid, **kw))


def _h_writing_note_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    nid = _safe_int(params.get("nid"), 0, "nid")
    writing_extra.delete_note(nid)
    return ok({"deleted": True})


def _h_writing_stats(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    raw_days = params.get("days")
    if raw_days is None or raw_days == "":
        days = 30
    else:
        if isinstance(raw_days, float):
            raise ServiceError("days 必须为整数", 400)
        days = _safe_int(raw_days, 30, "days")
    return ok(writing_extra.get_stats(params.get("project") or "", days=days))


def _h_writing_export(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    fmt = params.get("format") or params.get("fmt") or "txt"
    if fmt is not None and not isinstance(fmt, str):
        raise ServiceError("format 必须为字符串", 400)
    _project = params.get("project") or ""
    if _project is not None and not isinstance(_project, str):
        raise ServiceError("project 必须为字符串", 400)
    return ok(writing_extra.export_project(_project, fmt=fmt))


def _h_writing_deslop(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import deslop_service
    b = body or {}
    text = b.get("text")
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    lang = b.get("lang", "auto")
    if lang is not None and not isinstance(lang, str):
        raise ServiceError("lang 必须为字符串", 400)
    return ok(deslop_service.analyze_deslop(text, lang=lang))


def _h_writing_count_words(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    text = b.get("text")
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    mode = b.get("mode", "auto")
    if not isinstance(mode, str):
        raise ServiceError("mode 必须为字符串", 400)
    return ok(writing_extra.count_words_i18n(text, mode=mode))


def _h_writing_tension_analysis(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    text = b.get("text")
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    benchmark = b.get("benchmark", "classic")
    if not isinstance(benchmark, str):
        raise ServiceError("benchmark 必须为字符串", 400)
    segments_count = b.get("segments_count", 10)
    if not isinstance(segments_count, int) or isinstance(segments_count, bool):
        raise ServiceError("segments_count 必须为整数", 400)
    return ok(writing_extra.analyze_tension_curve(text, benchmark=benchmark, segments_count=segments_count))


def _h_writing_golden_three_tension(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    chapters = b.get("chapters")
    if not isinstance(chapters, (list, tuple)) or len(chapters) == 0:
        raise ServiceError("chapters 必须为非空列表", 400)
    for idx, ch in enumerate(chapters):
        if not isinstance(ch, str):
            raise ServiceError(f"第 {idx + 1} 章必须为字符串", 400)
    benchmark = b.get("benchmark", "classic")
    if not isinstance(benchmark, str):
        raise ServiceError("benchmark 必须为字符串", 400)
    points_per_chapter = b.get("points_per_chapter", 10)
    if not isinstance(points_per_chapter, int) or isinstance(points_per_chapter, bool):
        raise ServiceError("points_per_chapter 必须为整数", 400)
    return ok(writing_extra.analyze_golden_three_tension(
        chapters, benchmark=benchmark, points_per_chapter=points_per_chapter,
    ))


def _h_writing_reader_retention(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    chapters = b.get("chapters")
    if not isinstance(chapters, (list, tuple)) or len(chapters) == 0:
        raise ServiceError("chapters 必须为非空列表", 400)
    for idx, ch in enumerate(chapters):
        if not isinstance(ch, str):
            raise ServiceError(f"第 {idx + 1} 章必须为字符串", 400)
    benchmark = b.get("benchmark", "classic")
    if not isinstance(benchmark, str):
        raise ServiceError("benchmark 必须为字符串", 400)
    points_per_chapter = b.get("points_per_chapter", 10)
    if not isinstance(points_per_chapter, int) or isinstance(points_per_chapter, bool):
        raise ServiceError("points_per_chapter 必须为整数", 400)
    return ok(writing_extra.estimate_reader_retention(
        chapters, benchmark=benchmark, points_per_chapter=points_per_chapter,
    ))


def _h_quality_check(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import quality_service
    b = body or {}
    _target = b.get("target")
    if _target is not None and not isinstance(_target, str):
        raise ServiceError("target 必须为字符串", 400)
    _text = b.get("text")
    if _text is not None and not isinstance(_text, str):
        raise ServiceError("text 必须为字符串", 400)
    _voice = b.get("voice")
    if _voice is not None and not isinstance(_voice, str):
        raise ServiceError("voice 必须为字符串", 400)
    _genre_pack = b.get("genre_pack")
    if _genre_pack is not None and not isinstance(_genre_pack, str):
        raise ServiceError("genre_pack 必须为字符串", 400)
    return ok(quality_service.check(
        target=_target, text=_text,
        voice=_voice, genre_pack=_genre_pack))


def _h_quality_book(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import quality_service
    b = body or {}
    _target = b.get("target")
    if _target is not None and not isinstance(_target, str):
        raise ServiceError("target 必须为字符串", 400)
    _text = b.get("text")
    if _text is not None and not isinstance(_text, str):
        raise ServiceError("text 必须为字符串", 400)
    _voice = b.get("voice")
    if _voice is not None and not isinstance(_voice, str):
        raise ServiceError("voice 必须为字符串", 400)
    return ok(quality_service.book(
        target=_target, text=_text, voice=_voice))


def _h_quality_qc(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import quality_service
    b = body or {}
    _target = b.get("target")
    if _target is not None and not isinstance(_target, str):
        raise ServiceError("target 必须为字符串", 400)
    _text = b.get("text")
    if _text is not None and not isinstance(_text, str):
        raise ServiceError("text 必须为字符串", 400)
    _voice = b.get("voice")
    if _voice is not None and not isinstance(_voice, str):
        raise ServiceError("voice 必须为字符串", 400)
    _genre_pack = b.get("genre_pack")
    if _genre_pack is not None and not isinstance(_genre_pack, str):
        raise ServiceError("genre_pack 必须为字符串", 400)
    _asset = b.get("asset")
    if _asset is not None and not isinstance(_asset, str):
        raise ServiceError("asset 必须为字符串", 400)
    _book = b.get("book")
    if _book is not None and not isinstance(_book, str):
        raise ServiceError("book 必须为字符串", 400)
    _novel_dir = b.get("novel_dir")
    if _novel_dir is not None and not isinstance(_novel_dir, str):
        raise ServiceError("novel_dir 必须为字符串", 400)
    return ok(quality_service.qc(
        target=_target, text=_text, voice=_voice,
        genre_pack=_genre_pack, asset=_asset, book=_book,
        novel_dir=_novel_dir, llm_hook=bool(b.get("llm_hook"))))


def _h_quality_task(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import quality_service
    return ok(quality_service.qc_task_state(params["task_id"]))


def _h_quality_reports(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import quality_service
    return ok(quality_service.list_qc_reports())


def _h_quality_report_get(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import quality_service
    fmt = params.get("format") or "md"
    if not isinstance(fmt, str):
        raise ServiceError("format 必须为字符串", 400)
    return ok(quality_service.get_qc_report(params["name"], fmt))


# --- M5 系统与合规 handlers ---

def _h_system_status(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import system_service
    return ok(system_service.system_status())


def _h_system_agent_info(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    """「Agent 接入」信息：让创作者知道 Agent 该怎么连这个服务。

    2026-11-30（S4）：桌面端与 Agent 端共用同一份数据，但用户此前无从得知
    Agent 的地址/令牌/命令——只能靠翻文档。这里把它摊在界面上：真实监听地址、
    是否启用令牌、数据目录、可直接复制的命令清单。
    """
    from novel_core import __version__ as core_version
    from novel_core import config

    host = str(RUNTIME.get("host") or "127.0.0.1")
    port = int(RUNTIME.get("port") or 0)
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    base_url = f"http://{display_host}:{port}" if port else ""
    token_required = bool(RUNTIME.get("token_required"))
    handshake = bool(RUNTIME.get("handshake"))
    env_token = bool(RUNTIME.get("env_token"))
    if env_token:
        auth_mode = "env_token"
    elif handshake:
        auth_mode = "desktop_auto"
    else:
        auth_mode = "none"
    data_dir = str(config.STATE_ROOT)
    model_ready = bool(engine_adapter.any_model_ready())
    llm_mode = "api_key" if model_ready else "agent_direct"

    commands = [
        {
            "id": "health",
            "label": "探活",
            "command": "novel health",
            "desc": "确认 Agent 能连上当前服务",
        },
        {
            "id": "models",
            "label": "模型与执行模式",
            "command": "novel models list",
            "desc": "查看 API Key 状态（有 Key 走外部模型，无 Key 自动由 Agent 直接接管）",
        },
        {
            "id": "books",
            "label": "书籍列表",
            "command": "novel books",
            "desc": "列出两个产品共用的书库",
        },
        {
            "id": "status",
            "label": "系统状态",
            "command": "novel status",
            "desc": "磁盘 / 数据库 / 模型配置",
        },
        {
            "id": "capabilities",
            "label": "能力清单",
            "command": "novel capabilities",
            "desc": "查看所有工具、文本检查与导出命令",
        },
        {
            "id": "shell",
            "label": "终端工作台",
            "command": "novel shell",
            "desc": "进入交互式终端工作台（自动发现或拉起后台服务）",
        },
        {
            "id": "mcp",
            "label": "MCP 服务",
            "command": "novel mcp",
            "desc": "以标准 MCP stdio 协议接入 AI 客户端（支持自动拉起服务）",
        },
        {
            "id": "mcp-config",
            "label": "MCP 配置生成",
            "command": "novel mcp-config --human",
            "desc": "一键生成 Claude / Cursor / Codex / Antigravity MCP 接入配置",
        },
        {
            "id": "api",
            "label": "任意接口",
            "command": "novel api GET /api/overview",
            "desc": "逃生口：未封装成命令的接口也能直接调",
        },
    ]
    mcp_snippet = {
        "transport": "stdio",
        "auto_serve": True,
        "capabilities": ["tools", "resources", "prompts"],
        "command": "novel",
        "args": ["mcp"],
        "dev_command": {
            "command": "python",
            "args": ["-m", "novel_cli", "mcp"],
        },
        "config_json": {
            "mcpServers": {
                "novel-lab": {
                    "command": "novel",
                    "args": ["mcp"],
                }
            }
        },
        "fallback_config_json": {
            "mcpServers": {
                "exoscribe": {
                    "command": "python",
                    "args": ["-m", "novel_cli", "mcp"],
                    "env": {
                        "PYTHONPATH": str(config.ROOT_DIR / "packages" / "novel-cli" / "src"),
                        "NOVEL_LAB_HOME": str(config.ROOT_DIR),
                        "PYTHONIOENCODING": "utf-8",
                    },
                }
            }
        },
    }
    return ok({
        "base_url": base_url,
        "host": display_host,
        "port": port,
        "token_required": token_required,
        "auth_mode": auth_mode,
        "handshake": handshake,
        "managed_by": str(RUNTIME.get("managed_by") or ""),
        # Agent 接入（2026-12-01）：桌面/服务启动时会把持久 Agent 令牌写进
        # service.json，CLI 发现服务后自动读取，用户无需手工配置。
        "agent_token_file": str(config.agent_token_file()),
        "service_file": str(config.STATE_ROOT / "service.json"),
        "service_written": bool(RUNTIME.get("service_file")),
        "data_dir": data_dir,
        "data_dir_shared": True,
        "agent_version": core_version,
        "model_ready": model_ready,
        "llm_mode": llm_mode,
        "cli": {
            "command": "novel",
            "aliases": ["novel", "exoscribe"],
            "install_cmd": "pip install -e packages/novel-cli",
            "dev_hint": "set PYTHONPATH=packages\\novel-cli\\src",
        },
        "mcp": mcp_snippet,
        "commands": commands,
    })


def _h_compliance_scan(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import system_service
    b = body or {}
    return ok(system_service.compliance_scan(
        voice=b.get("voice"), book_path=b.get("book_path")))


def _h_model_info(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import system_service
    return ok(system_service.model_info())


def _h_get_settings(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import system_service
    return ok(system_service.get_settings())


def _h_update_settings(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import system_service
    return ok(system_service.update_settings(body or {}))


def _h_reset_settings(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import system_service
    return ok(system_service.reset_settings())


# --- 模型管理 handlers ---

def _h_list_models(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.list_models())


def _h_get_model(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.get_model(params["model_id"]))


def _h_add_model(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.add_model(body or {}))


def _h_update_model(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.update_model(params["model_id"], body or {}))


def _h_delete_model(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.delete_model(params["model_id"]))


def _h_set_model_key(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    b = body or {}
    return ok(model_service.set_api_key(params["model_id"], b.get("api_key", "")))


def _h_test_model(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.test_model(params["model_id"]))


def _h_get_presets(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import model_service
    return ok(model_service.get_presets())


# --- 文风集成 handlers ---

def _h_analyze_style(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import style_service
    b = body or {}
    return ok(style_service.analyze_style(b.get("text", ""), b.get("name", "")))


def _h_save_style(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import style_service
    b = body or {}
    return ok(style_service.save_style(b.get("name", ""), b.get("style_card", {})))


def _h_list_styles(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import style_service
    return ok({"styles": style_service.list_styles()})


def _h_get_style(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import style_service
    return ok(style_service.get_style(params["name"]))


def _h_delete_style(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import style_service
    return ok(style_service.delete_style(params["name"]))


def _h_apply_style(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import style_service
    b = body or {}
    return ok(style_service.apply_style_prompt(b.get("style_name", ""), b.get("base_prompt", "")))


# --- 多平台适配 handlers ---

def _h_list_platforms(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    return ok({"platforms": platform_service.list_platforms()})


def _h_get_platform(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    return ok(platform_service.get_platform(params["platform_id"]))


def _h_check_compliance(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    b = body or {}
    return ok(platform_service.check_chapter_compliance(
        b.get("platform_id", ""), b.get("chapter_text", ""), b.get("chapter_title", "")))


def _h_format_chapter(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    b = body or {}
    # 2026-11-25：字段名与同组的 /platform/check、/platform/diagnose 统一
    # （那两个用 chapter_text / chapter_title）。旧实现只认 title / content，
    # 调用方按文档习惯传 chapter_text 时正文被静默丢弃——返回 200 与
    # 只有标题的空壳稿，一个字都不报错，最坏会直接贴给编辑。
    title = b.get("chapter_title", b.get("title", ""))
    content = b.get("chapter_text", b.get("content", ""))
    if not isinstance(content, str) or not content.strip():
        raise ServiceError(
            "chapter_text 不能为空（也接受 content 作为别名）；"
            "只传 title 会产出没有正文的空章节", 400)
    return ok(platform_service.format_chapter(
        b.get("platform_id", ""),
        _safe_chapter_no(b.get("chapter_num"), "chapter_num"),
        title, content))


def _h_export_book(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    b = body or {}
    return ok(platform_service.export_book_for_platform(
        b.get("platform_id", ""), b.get("book_dir", "")))


def _h_diagnose_chapter(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    b = body or {}
    return ok(platform_service.diagnose_chapter(
        b.get("platform_id", ""),
        b.get("chapter_text", ""),
        b.get("chapter_title", ""),
        b.get("chapter_num", 1),
    ))


def _h_litrpg_stat_box(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    b = body or {}
    text = b.get("text", "")
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    return ok({"stat_boxes": platform_service.parse_stat_box(text)})


def _h_royalroad_format(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import platform_service
    b = body or {}
    title = b.get("title", "")
    text = b.get("text", "")
    head = b.get("author_note_head", "")
    foot = b.get("author_note_foot", "")
    wrap = b.get("wrap_stat_boxes", True)
    if title is not None and not isinstance(title, str):
        raise ServiceError("title 必须为字符串", 400)
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    if head is not None and not isinstance(head, str):
        raise ServiceError("author_note_head 必须为字符串", 400)
    if foot is not None and not isinstance(foot, str):
        raise ServiceError("author_note_foot 必须为字符串", 400)
    if wrap is not None and not isinstance(wrap, (bool, int, str)):
        raise ServiceError("wrap_stat_boxes 必须为布尔值", 400)
    # 2026-12-01：空正文原先**静默返回 200 + 空 formatted**。调用方把字段名
    # 写成 content（本接口认 text）时，拿到的是一个"成功"的空文稿，最坏会
    # 直接贴给编辑。与 /platform/format 保持同一口径：空正文一律 400。
    if not text.strip():
        raise ServiceError(
            "text 不能为空（正文请放 text 字段；author_note_head/foot 只放作者的话）",
            400,
        )
    return ok({
        "formatted": platform_service.format_royalroad_chapter(
            title, text, head, foot, wrap_stat_boxes=bool(wrap)
        )
    })



# --- M1 高级分析 handlers ---

def _h_distill_status(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    return ok(advanced_service.distill_status(params["genre"]))


def _h_distill_run(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    return ok(advanced_service.distill_genre(params["genre"]))


def _h_aggregate(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    return ok(advanced_service.aggregate_genre(params["genre"]))


def _h_batch_status(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    return ok(advanced_service.batch_status())


# --- M4 资产写入 handlers ---

def _h_asset_update(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    b = body or {}
    return ok(advanced_service.update_asset(
        params["kind"], params["id"], b.get("content", {})))


def _h_asset_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    return ok(advanced_service.delete_asset(params["kind"], params["id"]))


def _h_asset_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import advanced_service
    b = body or {}
    return ok(advanced_service.create_asset(
        b.get("name", ""), b.get("kind", ""), b.get("content", {})))


# ---------------------------------------------------------------------------
# 管理员系统（/api/admin/*）：会话鉴权由 server 层完成，此处只做业务分发。
# 上下文经 query 注入：_admin_user / _admin_ip。
# ---------------------------------------------------------------------------

def _admin_ctx(params: dict[str, Any]) -> tuple[str, str]:
    return (str(params.get("_admin_user", "") or ""),
            str(params.get("_admin_ip", "") or "-"))


def _h_admin_me(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    user, _ = _admin_ctx(params)
    return ok({"loggedIn": True, "username": user,
               "mustChangePassword": admin.needs_password_change(user)})


def _h_admin_dashboard(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    return ok(admin.get_dashboard())


def _h_admin_books(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import state_store
    out = []
    for b in state_store.list_books_summary():
        book_id = b.get("book_id", "")
        try:
            detail = services.get_book(book_id)
            total = detail.get("total_chapters", 0)
        except Exception:  # noqa: BLE001
            total = 0
        out.append({
            "bookId": book_id,
            "title": b.get("title", ""),
            "status": b.get("status", "idle"),
            "totalChapters": total,
            "doneBatches": b.get("done", 0),
        })
    return ok(out)


def _h_admin_book_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    user, ip = _admin_ctx(params)
    return ok(admin.delete_book(params["book_id"], user, ip))


def _h_admin_assets(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    kind = params.get("kind") or None
    genre = params.get("genre") or None
    # 管理后台需要看到**全部**资产：此前不传 limit，落到 list_assets 的默认 50，
    # 于是资产超过 50 个时（2026-10-29 实测 107 个）后台列表静默截断，
    # 管理员既看不到剩余资产、也无从翻页（该端点没有 offset 参数）。
    # 这里显式取满上限（list_assets 内部 clamp 到 500），保留分页参数以备将来。
    try:
        offset = int(params.get("offset", "0") or "0")
        limit = int(params.get("limit", "500") or "500")
    except ValueError as exc:
        raise ServiceError("offset/limit 必须为整数", 400) from exc
    return ok(services.list_assets(kind=kind, genre=genre, offset=offset, limit=limit))


def _h_admin_asset_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin, advanced_service
    user, ip = _admin_ctx(params)
    result = advanced_service.delete_asset(params["kind"], params["asset_id"])
    admin.audit(user, ip, "admin.asset.delete",
                f"{params['kind']}:{params['asset_id']}")
    return ok(result)


def _h_admin_reports(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.list_reports())


def _h_admin_audit(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    raw_limit = params.get("limit")
    if raw_limit is None or raw_limit == "":
        limit = 100
    else:
        if isinstance(raw_limit, bool):
            raise ServiceError("limit 必须为整数", 400)
        if isinstance(raw_limit, float):
            raise ServiceError("limit 必须为整数", 400)
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise ServiceError("limit 必须为整数", 400) from exc
    # optional string fields guard
    for _k in ("action", "username", "since", "until"):
        _v = params.get(_k)
        if _v is not None and not isinstance(_v, str):
            raise ServiceError(f"{_k} 必须为字符串", 400)
    return ok(admin.read_audit(limit,
                              action=str(params.get("action", "") or ""),
                              username=str(params.get("username", "") or ""),
                              since=params.get("since") or None,
                              until=params.get("until") or None))


def _h_admin_change_password(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    user, ip = _admin_ctx(params)
    b = body or {}
    # 2026-11-25 实测缺陷：这里只认 camelCase 的 oldPassword/newPassword。
    # 调用方按同组其它端点（如 /api/admin/login 的 username/password）习惯
    # 传 old_password/new_password 时，两个值都被当成空串，于是报
    # 「新密码至少 8 位」——密码明明有 14 位，用户完全看不出是字段名错了。
    # 现在两种写法都接受；两个字段都没给则明确说缺哪个。
    old_pw = b.get("oldPassword", b.get("old_password"))
    new_pw = b.get("newPassword", b.get("new_password"))
    if old_pw is None or new_pw is None:
        raise ServiceError(
            "缺少字段 oldPassword/newPassword（也接受 old_password/new_password）", 400)
    admin.change_password(user, str(old_pw), str(new_pw), ip)
    return ok({"changed": True})


def _h_admin_sessions(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    current_sid = str(params.get("_admin_sid", "") or "")
    return ok(admin.list_sessions(current_sid))


def _h_admin_session_revoke(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import admin
    user, ip = _admin_ctx(params)
    admin.revoke_session(params["sid"], user, ip)
    return ok({"revoked": True})


# ---------------------------------------------------------------------------
# 创作增值工具与实操库处理器
# ---------------------------------------------------------------------------

def _h_tools_names(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    kind = params.get("kind", "character")
    if kind is not None and not isinstance(kind, str):
        raise ServiceError("kind 必须为字符串", 400)
    kind = str(kind or "character")
    style = params.get("style", "xianxia")
    if style is not None and not isinstance(style, str):
        raise ServiceError("style 必须为字符串", 400)
    style = str(style or "xianxia")
    gender = params.get("gender", "all")
    if gender is not None and not isinstance(gender, str):
        raise ServiceError("gender 必须为字符串", 400)
    gender = str(gender or "all")
    raw_count = params.get("count")
    if raw_count is None or raw_count == "":
        count = 10
    else:
        if isinstance(raw_count, bool):
            raise ServiceError("count 必须为整数", 400)
        if isinstance(raw_count, float):
            raise ServiceError("count 必须为整数", 400)
        try:
            count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise ServiceError("count 必须为整数", 400) from exc
    return ok(services.generate_names(kind=kind, style=style, gender=gender, count=count))


def _h_tools_poison_check(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    b = body or {}
    text = b.get("text", "")
    if not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    return ok(services.scan_poison(text))


def _h_tools_goldfingers(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_goldfingers())


def _h_tools_hooks(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_hooks())


def _h_tools_taboos(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_taboos())


def _h_tools_shuangdians(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_shuangdians())


def _h_tools_worlds(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_worlds())


def _h_tools_dialogues(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_dialogues())


def _h_tools_characters(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_characters())


def _h_tools_emotions(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    return ok(services.get_emotions())


# ---------------------------------------------------------------------------
# 小说精华数据库处理器
# ---------------------------------------------------------------------------

def _h_essence_stats(_params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    return ok(essence_service.get_overall_stats())


def _h_essence_books_list(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    return ok({"books": essence_service.list_books(genre=params.get("genre"), platform=params.get("platform"))})


def _h_essence_book_get(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    return ok(essence_service.get_book(params["book_id"]))


def _h_essence_book_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    return ok(essence_service.delete_book(params["book_id"]))


def _h_essence_analyze_macro(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    b = body or {}
    text = b.get("text")
    title = b.get("title")
    if not isinstance(text, str) or not text.strip():
        raise ServiceError("text 必须为非空字符串", 400)
    if not isinstance(title, str) or not title.strip():
        raise ServiceError("title 必须为非空字符串", 400)
    for _k in ("genre", "platform", "book_id"):
        if _k in b and b[_k] is not None and not isinstance(b[_k], str):
            raise ServiceError(f"{_k} 必须为字符串", 400)
    genre = (b.get("genre") or "").strip() or "general"
    platform = (b.get("platform") or "").strip() or "general"
    res = essence_service.extract_macro_essence(text, title, genre=genre, platform=platform)
    book_id = (b.get("book_id") or "").strip() or f"essence_{int(time.time())}"
    essence_service.create_or_update_book(
        book_id=book_id,
        title=title,
        genre=genre,
        platform=platform,
        total_chapters=res["total_chapters"],
        total_chars=res["total_chars"],
        meta=res,
    )
    if b.get("auto_save_assets", True):
        for sa in res.get("suggestedAssets", []):
            try:
                essence_service.create_asset(
                    book_id=book_id,
                    category=sa.get("category", "style"),
                    title=sa.get("title", f"《{title}》精华资产"),
                    summary=sa.get("summary", ""),
                    content=sa.get("content", ""),
                    tags=f"{genre},{platform}",
                    genre=genre,
                    platform=platform,
                )
            except Exception as exc:  # noqa: BLE001
                _log.warning("自动保存精华派生资产失败 book_id=%s: %s", book_id, exc)
    return ok({"book_id": book_id, **res})


def _h_essence_assets_list(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    return ok({"assets": essence_service.list_assets(
        book_id=params.get("book_id"),
        category=params.get("category"),
        tag=params.get("tag"),
        genre=params.get("genre"),
        platform=params.get("platform"),
        query=params.get("query") or params.get("q"),
    )})


def _h_essence_asset_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    b = body or {}
    return ok(essence_service.create_asset(
        book_id=b.get("book_id") or b.get("bookId") or "",
        category=b.get("category", ""),
        title=b.get("title", ""),
        content=b.get("content", ""),
        summary=b.get("summary", ""),
        tags=b.get("tags", ""),
        genre=b.get("genre", "general"),
        platform=b.get("platform", "general"),
        rating=_safe_int(b.get("rating"), 5, "rating"),
        user_note=b.get("user_note") or b.get("userNote") or "",
    ))


def _h_essence_asset_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    asset_id = _safe_int(params.get("asset_id"), 0, "asset_id")
    return ok(essence_service.delete_asset(asset_id))


def _h_essence_adopt(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    b = body or {}
    asset_id_raw = b.get("asset_id") if b.get("asset_id") is not None else b.get("assetId")
    project = b.get("project")
    target_kind = b.get("target_kind") or b.get("targetKind") or "outline"
    if asset_id_raw is None:
        raise ServiceError("缺少 asset_id", 400)
    asset_id = _safe_int(asset_id_raw, 0, "asset_id")
    return ok(essence_service.adopt_asset_to_project(asset_id, project, target_kind=target_kind))


def _h_essence_book_adopt_all(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    book_id = params["book_id"]
    b = body or {}
    project = b.get("project") or "default"
    return ok(essence_service.adopt_book_to_project(book_id, project))


def _h_writing_project_meta_get(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    return ok(writing_extra.get_project_meta(params["project"]))


def _h_writing_project_meta_update(params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import writing_extra
    b = body or {}
    # target_words 仅接受 int / 数字字符串 / None；其余（list/dict/bool/…）400。
    # 另做防御：若后续 writing_extra 内部用 int() / str() 等宽松转换，
    # 仍由本层抛出 400，而非冒成 500。
    tw = b.get("target_words")
    if tw is not None:
        if isinstance(tw, bool) or not isinstance(tw, (int, str)):
            raise ServiceError("target_words 必须为整数", 400)
        if isinstance(tw, str):
            try:
                tw = int(tw.strip())
            except (ValueError, AttributeError) as exc:
                raise ServiceError("target_words 必须为整数", 400) from exc
        b["target_words"] = tw
    try:
        return ok(writing_extra.update_project_meta(
            project=params["project"],
            platform=b.get("platform"),
            genre=b.get("genre"),
            target_words=b.get("target_words"),
            summary=b.get("summary"),
            meta=b.get("meta"),
        ))
    except (TypeError, ValueError) as exc:
        raise ServiceError("target_words 必须为整数", 400) from exc


def _h_essence_chains_list(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    book_id = params.get("book_id") or params.get("bookId") or None
    return ok({"chains": essence_service.list_chains(book_id)})


def _h_essence_chain_create(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    b = body or {}
    # clue_name/title 必须为字符串（非字符串时后续拼接/判断变 500）
    # 注意：用显式 None 检查而非 `or`，避免空字符串跳过类型分支
    raw_clue = b.get("clue_name") if b.get("clue_name") is not None else b.get("title")
    if raw_clue is None:
        clue: str = ""
    elif isinstance(raw_clue, str):
        clue = raw_clue
    else:
        raise ServiceError("clue_name 必须为字符串", 400)
    cat = b.get("category", "")
    # 类型校验（2026-10-12 补）：cat 非字符串时 `cat not in clue` 抛
    # "argument of type 'int' is not iterable" 变 500。
    # 这里选择**报错**而非静默降级为 ""：category 是调用方显式传入的业务字段，
    # 静默忽略会让"传了但没生效"无处可查，与本项目「400 时指名出错参数」的口径一致。
    if not isinstance(cat, str):
        raise ServiceError("category 必须为字符串", 400)
    if cat and cat not in clue:
        clue_full = f"{clue}·{cat}"
    else:
        clue_full = clue

    raw_book_id = b.get("book_id") if "book_id" in b else b.get("bookId")
    if raw_book_id is not None and not isinstance(raw_book_id, str):
        raise ServiceError("book_id 必须为字符串", 400)
    for _sk in ("description", "hook_text", "payoff_text", "status", "analysis"):
        if _sk in b and b[_sk] is not None and not isinstance(b[_sk], str):
            raise ServiceError(f"{_sk} 必须为字符串", 400)

    hook_ch = b.get("hook_chapter") if b.get("hook_chapter") is not None else b.get("plant_chapter")
    payoff_ch = b.get("payoff_chapter") if b.get("payoff_chapter") is not None else b.get("climax_chapter")
    reveal_ch = b.get("reveal_chapter") if b.get("reveal_chapter") is not None else b.get("revealChapter")
    for _ik, _iv in (("hook_chapter", hook_ch), ("payoff_chapter", payoff_ch), ("reveal_chapter", reveal_ch)):
        if isinstance(_iv, float):
            raise ServiceError(f"{_ik} 必须为整数", 400)

    desc = b.get("description") or ""
    hook_txt = b.get("hook_text") if b.get("hook_text") is not None else desc
    analysis_txt = b.get("analysis") if b.get("analysis") is not None else desc

    return ok(essence_service.create_chain(
        book_id=raw_book_id or "",
        clue_name=clue_full,
        hook_chapter=_safe_int(hook_ch, 1, "hook_chapter"),
        payoff_chapter=_safe_int(payoff_ch, 1, "payoff_chapter"),
        hook_text=hook_txt or "",
        payoff_text=b.get("payoff_text") or "",
        status=b.get("status") or "planted",
        analysis=analysis_txt or "",
        # 用户显式填写的显露章（2026-11-05）：此前 router 根本不读这个字段，
        # 前端有输入框却永远不生效。同时兼容 snake_case 与 camelCase。
        reveal_chapter=_safe_int_or_none(reveal_ch, "reveal_chapter"),
    ))


def _h_essence_chain_delete(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    chain_id = _safe_int(params.get("chain_id"), 0, "chain_id")
    return ok(essence_service.delete_chain(chain_id))


def _h_essence_export_outline(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    book_id = params.get("book_id", "")
    content = essence_service.export_book_outline_markdown(book_id)
    return ok({"book_id": book_id, "bookId": book_id, "markdown": content})


def _h_essence_export_beats(params: dict[str, Any], _body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    book_id = params.get("book_id", "")
    content = essence_service.export_chapter_beats_markdown(book_id)
    return ok({"book_id": book_id, "bookId": book_id, "markdown": content})


def _h_essence_constitution_check(_params: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from novel_core import essence_service
    b = body or {}
    text = b.get("text") if b.get("text") is not None else b.get("content")
    # 与 deslop/qc 同口径：非字符串直接 400，避免服务层静默按"合规"放过脏输入
    if text is not None and not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    text = text or ""
    rules = b.get("rules")
    characters_forbidden = (
        b.get("characters_forbidden")
        if "characters_forbidden" in b
        else b.get("charactersForbidden")
    )
    return ok(essence_service.check_constitution_compliance(
        text=text, rules=rules, characters_forbidden=characters_forbidden
    ))




# ---------------------------------------------------------------------------
# 路由表
# ---------------------------------------------------------------------------

# (method, 正则, handler)。命名捕获组通过正则分组名传入 params。
ROUTES: list[tuple[str, re.Pattern, Callable[[dict, dict], dict]]] = [
    ("POST", re.compile(r"^/api/import$"), _h_import),
    # 已导入书清单（2026-11-03）：此前只有管理员后台能看书列表
    ("GET", re.compile(r"^/api/books$"), _h_list_books),
    ("GET", re.compile(r"^/api/samples$"), _h_list_samples),
    ("POST", re.compile(r"^/api/samples/import$"), _h_import_sample),
    ("GET", re.compile(r"^/api/book/(?P<book_id>[^/]+)$"), _h_get_book),
    ("GET", re.compile(r"^/api/book/(?P<book_id>[^/]+)/chapter/(?P<idx>\d+)$"), _h_get_chapter),
    ("POST", re.compile(r"^/api/book/(?P<book_id>[^/]+)/chapter/(?P<idx>\d+)/batch$"), _h_split_batch),
    ("POST", re.compile(r"^/api/analyze/start$"), _h_start),
    ("GET", re.compile(r"^/api/genres$"), _h_genres),
    ("POST", re.compile(r"^/api/analyze/pause$"), _h_pause),
    ("POST", re.compile(r"^/api/analyze/resume$"), _h_resume),
    ("POST", re.compile(r"^/api/analyze/retry-failed$"), _h_retry_failed),
    ("GET", re.compile(r"^/api/status$"), _h_status),
    ("GET", re.compile(r"^/api/asset$"), _h_asset),
    ("GET", re.compile(r"^/api/config/models$"), _h_models),
    # 阶段一新增端点（概览/资产/报告/拆书结果/一键分析）。
    ("GET", re.compile(r"^/api/overview$"), _h_overview),
    ("GET", re.compile(r"^/api/assets$"), _h_list_assets),
    ("GET", re.compile(r"^/api/tropes$"), _h_list_tropes),
    ("GET", re.compile(r"^/api/stats$"), _h_stats),
    ("GET", re.compile(r"^/api/assets/(?P<kind>[^/]+)/(?P<id>[^/]+)$"), _h_asset_detail),
    ("GET", re.compile(r"^/api/reports$"), _h_list_reports),
    ("GET", re.compile(r"^/api/reports/(?P<id>[^/]+)$"), _h_get_report),
    ("GET", re.compile(r"^/api/book/(?P<book_id>[^/]+)/results$"), _h_book_results),
    ("GET", re.compile(r"^/api/book/(?P<book_id>[^/]+)/scores$"), _h_book_scores),
    ("POST", re.compile(r"^/api/book/(?P<book_id>[^/]+)/reports$"), _h_book_reports_generate),
    ("POST", re.compile(r"^/api/analyze/full$"), _h_full_analysis),
    ("POST", re.compile(r"^/api/analyze/offline$"), _h_offline_analysis),
    ("GET", re.compile(r"^/api/analyze/takeover/(?P<book_id>[^/]+)$"), _h_analyze_takeover_get),
    ("POST", re.compile(r"^/api/analyze/takeover/(?P<book_id>[^/]+)$"), _h_analyze_takeover_post),
    # W15 阶段二：写作（M2）
    ("GET", re.compile(r"^/api/writing/projects$"), _h_writing_projects),
    ("POST", re.compile(r"^/api/writing/projects$"), _h_writing_project_create),
    ("DELETE", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)$"), _h_writing_project_delete),
    ("POST", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)/rename$"), _h_writing_project_rename),
    ("GET", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)/chapters$"), _h_writing_project_chapters),
    ("GET", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)/chapters/(?P<chapter_no>\d+)$"), _h_writing_project_chapter_get),
    ("DELETE", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)/chapters/(?P<chapter_no>\d+)$"), _h_writing_project_chapter_delete),
    ("POST", re.compile(r"^/api/writing/inject$"), _h_writing_inject),
    ("POST", re.compile(r"^/api/writing/generate$"), _h_writing_generate),
    ("GET", re.compile(r"^/api/writing/tasks/(?P<task_id>[^/]+)$"), _h_writing_task),
    ("POST", re.compile(r"^/api/writing/tasks/(?P<task_id>[^/]+)/cancel$"), _h_writing_task_cancel),
    ("POST", re.compile(r"^/api/writing/chapters$"), _h_writing_import_chapter),
    ("POST", re.compile(r"^/api/writing/score$"), _h_writing_score),
    ("POST", re.compile(r"^/api/writing/assemble$"), _h_writing_assemble),
    ("GET", re.compile(r"^/api/writing/assemble-candidates$"), _h_writing_assemble_candidates),
    ("GET", re.compile(r"^/api/writing/outlines$"), _h_writing_outlines_list),
    ("POST", re.compile(r"^/api/writing/outlines$"), _h_writing_outline_create),
    ("POST", re.compile(r"^/api/writing/outlines/reorder$"), _h_writing_outlines_reorder),
    ("PUT", re.compile(r"^/api/writing/outlines/(?P<oid>\d+)$"), _h_writing_outline_update),
    ("DELETE", re.compile(r"^/api/writing/outlines/(?P<oid>\d+)$"), _h_writing_outline_delete),
    ("GET", re.compile(r"^/api/writing/characters$"), _h_writing_characters_list),
    ("POST", re.compile(r"^/api/writing/characters$"), _h_writing_character_create),
    ("PUT", re.compile(r"^/api/writing/characters/(?P<cid>\d+)$"), _h_writing_character_update),
    ("DELETE", re.compile(r"^/api/writing/characters/(?P<cid>\d+)$"), _h_writing_character_delete),
    ("GET", re.compile(r"^/api/writing/notes$"), _h_writing_notes_list),
    ("POST", re.compile(r"^/api/writing/notes$"), _h_writing_note_create),
    ("PUT", re.compile(r"^/api/writing/notes/(?P<nid>\d+)$"), _h_writing_note_update),
    ("DELETE", re.compile(r"^/api/writing/notes/(?P<nid>\d+)$"), _h_writing_note_delete),
    ("GET", re.compile(r"^/api/writing/stats$"), _h_writing_stats),
    ("GET", re.compile(r"^/api/writing/export$"), _h_writing_export),
    ("POST", re.compile(r"^/api/writing/deslop$"), _h_writing_deslop),
    ("POST", re.compile(r"^/api/writing/count-words$"), _h_writing_count_words),
    ("POST", re.compile(r"^/api/writing/tension-analysis$"), _h_writing_tension_analysis),
    ("POST", re.compile(r"^/api/writing/golden-three-tension$"), _h_writing_golden_three_tension),
    ("POST", re.compile(r"^/api/writing/reader-retention$"), _h_writing_reader_retention),
    # W15 阶段二：质检（M3）
    ("POST", re.compile(r"^/api/quality/check$"), _h_quality_check),
    ("POST", re.compile(r"^/api/quality/book$"), _h_quality_book),
    ("POST", re.compile(r"^/api/quality/qc$"), _h_quality_qc),
    ("GET", re.compile(r"^/api/quality/tasks/(?P<task_id>[^/]+)$"), _h_quality_task),
    ("GET", re.compile(r"^/api/quality/reports$"), _h_quality_reports),
    ("GET", re.compile(r"^/api/quality/reports/(?P<name>[^/]+)$"), _h_quality_report_get),
    # M5 系统与合规
    ("GET", re.compile(r"^/api/system/status$"), _h_system_status),
    ("GET", re.compile(r"^/api/system/agent-info$"), _h_system_agent_info),
    ("POST", re.compile(r"^/api/system/compliance$"), _h_compliance_scan),
    ("GET", re.compile(r"^/api/system/models$"), _h_model_info),
    ("GET", re.compile(r"^/api/system/settings$"), _h_get_settings),
    ("PUT", re.compile(r"^/api/system/settings$"), _h_update_settings),
    ("POST", re.compile(r"^/api/system/settings/reset$"), _h_reset_settings),
    # M1 高级分析
    ("GET", re.compile(r"^/api/advanced/distill/(?P<genre>[^/]+)$"), _h_distill_status),
    ("POST", re.compile(r"^/api/advanced/distill/(?P<genre>[^/]+)$"), _h_distill_run),
    ("GET", re.compile(r"^/api/advanced/aggregate/(?P<genre>[^/]+)$"), _h_aggregate),
    ("GET", re.compile(r"^/api/advanced/batch-status$"), _h_batch_status),
    # M4 资产写入
    ("PUT", re.compile(r"^/api/assets/(?P<kind>[^/]+)/(?P<id>[^/]+)$"), _h_asset_update),
    ("DELETE", re.compile(r"^/api/assets/(?P<kind>[^/]+)/(?P<id>[^/]+)$"), _h_asset_delete),
    ("POST", re.compile(r"^/api/assets$"), _h_asset_create),
    # 模型管理
    ("GET", re.compile(r"^/api/models$"), _h_list_models),
    ("POST", re.compile(r"^/api/models$"), _h_add_model),
    ("GET", re.compile(r"^/api/models/presets$"), _h_get_presets),
    ("GET", re.compile(r"^/api/models/(?P<model_id>[^/]+)$"), _h_get_model),
    ("PUT", re.compile(r"^/api/models/(?P<model_id>[^/]+)$"), _h_update_model),
    ("DELETE", re.compile(r"^/api/models/(?P<model_id>[^/]+)$"), _h_delete_model),
    ("POST", re.compile(r"^/api/models/(?P<model_id>[^/]+)/key$"), _h_set_model_key),
    ("POST", re.compile(r"^/api/models/(?P<model_id>[^/]+)/test$"), _h_test_model),
    # 文风集成
    ("POST", re.compile(r"^/api/style/analyze$"), _h_analyze_style),
    ("POST", re.compile(r"^/api/style/save$"), _h_save_style),
    ("GET", re.compile(r"^/api/style/list$"), _h_list_styles),
    ("GET", re.compile(r"^/api/style/(?P<name>[^/]+)$"), _h_get_style),
    ("DELETE", re.compile(r"^/api/style/(?P<name>[^/]+)$"), _h_delete_style),
    ("POST", re.compile(r"^/api/style/apply$"), _h_apply_style),
    # 多平台适配
    ("GET", re.compile(r"^/api/platform/list$"), _h_list_platforms),
    ("GET", re.compile(r"^/api/platform/(?P<platform_id>[^/]+)$"), _h_get_platform),
    ("POST", re.compile(r"^/api/platform/check$"), _h_check_compliance),
    ("POST", re.compile(r"^/api/platform/diagnose$"), _h_diagnose_chapter),
    ("POST", re.compile(r"^/api/platform/format$"), _h_format_chapter),
    ("POST", re.compile(r"^/api/platform/export$"), _h_export_book),
    ("POST", re.compile(r"^/api/platform/litrpg/stat-box$"), _h_litrpg_stat_box),
    ("POST", re.compile(r"^/api/platform/royalroad/format$"), _h_royalroad_format),
    # 管理员系统（会话鉴权由 server 层 _check_auth 完成；login 由 server 直接处理）
    ("GET", re.compile(r"^/api/admin/me$"), _h_admin_me),
    ("GET", re.compile(r"^/api/admin/dashboard$"), _h_admin_dashboard),
    ("GET", re.compile(r"^/api/admin/books$"), _h_admin_books),
    ("DELETE", re.compile(r"^/api/admin/books/(?P<book_id>[^/]+)$"), _h_admin_book_delete),
    ("GET", re.compile(r"^/api/admin/assets$"), _h_admin_assets),
    ("DELETE", re.compile(r"^/api/admin/assets/(?P<kind>[^/]+)/(?P<asset_id>[^/]+)$"), _h_admin_asset_delete),
    ("GET", re.compile(r"^/api/admin/reports$"), _h_admin_reports),
    ("GET", re.compile(r"^/api/admin/audit$"), _h_admin_audit),
    ("POST", re.compile(r"^/api/admin/change-password$"), _h_admin_change_password),
    ("GET", re.compile(r"^/api/admin/sessions$"), _h_admin_sessions),
    ("DELETE", re.compile(r"^/api/admin/sessions/(?P<sid>[^/]+)$"), _h_admin_session_revoke),
    # 创作增值工具与实操库
    ("GET", re.compile(r"^/api/tools/names$"), _h_tools_names),
    ("POST", re.compile(r"^/api/tools/poison-check$"), _h_tools_poison_check),
    ("GET", re.compile(r"^/api/tools/goldfingers$"), _h_tools_goldfingers),
    ("GET", re.compile(r"^/api/tools/hooks$"), _h_tools_hooks),
    ("GET", re.compile(r"^/api/tools/taboos$"), _h_tools_taboos),
    ("GET", re.compile(r"^/api/tools/shuangdians$"), _h_tools_shuangdians),
    ("GET", re.compile(r"^/api/tools/worlds$"), _h_tools_worlds),
    ("GET", re.compile(r"^/api/tools/dialogues$"), _h_tools_dialogues),
    ("GET", re.compile(r"^/api/tools/characters$"), _h_tools_characters),
    ("GET", re.compile(r"^/api/tools/emotions$"), _h_tools_emotions),
    # 小说精华数据库
    ("GET", re.compile(r"^/api/essence/stats$"), _h_essence_stats),
    ("GET", re.compile(r"^/api/essence/books$"), _h_essence_books_list),
    ("GET", re.compile(r"^/api/essence/books/(?P<book_id>[^/]+)$"), _h_essence_book_get),
    ("DELETE", re.compile(r"^/api/essence/books/(?P<book_id>[^/]+)$"), _h_essence_book_delete),
    ("POST", re.compile(r"^/api/essence/analyze$"), _h_essence_analyze_macro),
    ("GET", re.compile(r"^/api/essence/assets$"), _h_essence_assets_list),
    ("POST", re.compile(r"^/api/essence/assets$"), _h_essence_asset_create),
    ("DELETE", re.compile(r"^/api/essence/assets/(?P<asset_id>[^/]+)$"), _h_essence_asset_delete),
    ("POST", re.compile(r"^/api/essence/adopt$"), _h_essence_adopt),
    ("GET", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)/meta$"), _h_writing_project_meta_get),
    ("POST", re.compile(r"^/api/writing/projects/(?P<project>[^/]+)/meta$"), _h_writing_project_meta_update),
    ("GET", re.compile(r"^/api/essence/chains$"), _h_essence_chains_list),
    ("POST", re.compile(r"^/api/essence/chains$"), _h_essence_chain_create),
    ("DELETE", re.compile(r"^/api/essence/chains/(?P<chain_id>[^/]+)$"), _h_essence_chain_delete),
    ("GET", re.compile(r"^/api/essence/books/(?P<book_id>[^/]+)/export-outline$"), _h_essence_export_outline),
    ("GET", re.compile(r"^/api/essence/books/(?P<book_id>[^/]+)/export-beats$"), _h_essence_export_beats),
    ("POST", re.compile(r"^/api/essence/books/(?P<book_id>[^/]+)/adopt-all$"), _h_essence_book_adopt_all),
    ("POST", re.compile(r"^/api/essence/constitution/check$"), _h_essence_constitution_check),
]


def dispatch(method: str, path: str, body: dict[str, Any], query: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """路由分发。返回 (响应 payload, 或 None 表示非 API 路由)。

    对于 SSE 端点返回特殊标记 ``__sse__`` 让 server 层接管长连接。
    """
    # SSE 端点
    if method == "GET" and path == "/api/events":
        return None, "__sse__"

    for m, pattern, handler in ROUTES:
        if m != method:
            continue
        match = pattern.match(path)
        if match:
            params = match.groupdict()
            # MEDIUM：query 只补缺，不覆盖 path 捕获组
            for k, v in query.items():
                params.setdefault(k, v)
            return handler(params, body), None

    return None, None


_MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MB


def read_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    """读取 JSON 请求体。L4：非法 Content-Length 返回 400；超大 body 返回 413。"""
    # chunked 传输编码缺口：http.server 不解码 chunked，若客户端以
    # Transfer-Encoding: chunked 发送且 Content-Length 为 0，会绕过长度校验。
    # 此处理论上仅影响带代理的环境（代理可能重写头），浏览器 fetch 正常发 JSON
    # 时不会同时带 chunked；仍做明确阻断以避免静默绕过。
    te = handler.headers.get("Transfer-Encoding", "") or ""
    if "chunked" in te.lower():
        raise ServiceError("不支持 chunked 传输编码", 400)
    raw_len = handler.headers.get("Content-Length", "0") or "0"
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise ServiceError("Content-Length 非法", 400) from exc
    if length < 0:
        raise ServiceError("Content-Length 非法", 400)
    if length == 0:
        return {}
    if length > _MAX_BODY_BYTES:
        raise ServiceError("请求体过大", 413)
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ServiceError("请求体不是合法 JSON", 400) from exc
    # P2-1 修复：JSON 数组/字符串等非对象会导致调用方 .get() 抛 AttributeError 转 500。
    if not isinstance(data, dict):
        raise ServiceError("请求体必须是 JSON 对象", 400)
    return data

_MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB（长篇 txt 上传上限）


def _parse_content_disposition(value: str) -> tuple[str, str]:
    """解析 Content-Disposition，返回 (name, filename)。

    支持 filename="..."（含转义引号）与 RFC2231 filename*=utf-8''%XX 形式
    （中文文件名）。name 缺失时返回 ""。
    """
    from urllib.parse import unquote

    name = ""
    filename = ""
    # RFC2231 优先（含百分号编码的中文文件名）
    m = re.search(r"filename\*\s*=\s*([^;\s]+)", value, re.IGNORECASE)
    if m:
        raw_fn = m.group(1).strip().strip("\"'")
        if raw_fn.count("'") >= 2:
            _charset, _lang, raw_fn = raw_fn.split("'", 2)
        try:
            filename = unquote(raw_fn, encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            filename = raw_fn
    else:
        m = re.search(r'filename\s*=\s*"((?:[^"\\]|\\.)*)"', value)
        if m:
            filename = m.group(1).replace('\\"', '"').replace("\\\\", "\\")
    m = re.search(r'name\s*=\s*"((?:[^"\\]|\\.)*)"', value)
    if m:
        name = m.group(1)
    # 浏览器直发 raw UTF-8 中文文件名时（头按 latin-1 解码后为乱码），尝试恢复。
    if filename:
        try:
            filename = filename.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name, filename


def parse_multipart_upload(raw: bytes, content_type: str) -> tuple[str, bytes, dict[str, str]]:
    """解析 multipart/form-data，返回 (文件名, 文件字节, 文本字段)。

    手工边界扫描实现（纯 bytes 操作），替代此前的 stdlib email 解析器：
    实测 email 包解析 100MB 级 body 时产生约 10 倍瞬时内存放大（服务 RSS
    峰值约 3.1GB）；此处改为切片提取，峰值约为 body 的 2 倍（raw + 文件切片）。
    只取第一个带文件名的 part 为上传文件；其余 form-data 文本 part 进 fields。

    已知边界截断局限：文件内容中若出现与 boundary 完全相同的字节序列
    （后跟 CRLF + Content-Disposition 头），会被误判为分段分隔符。
    浏览器生成的随机 boundary 碰撞概率可忽略；若未来发现误截断，
    可将分隔符判定收紧为「boundary 后必须跟 CRLF + Content-Disposition 头」。
    """
    m = re.search(r"boundary=([^;]+)", content_type or "", re.IGNORECASE)
    if not m:
        raise ServiceError("Content-Type 缺少 boundary", 400)
    boundary = m.group(1).strip().strip("\"'")
    if not boundary or len(boundary) > 200:
        raise ServiceError("boundary 非法", 400)
    try:
        delim = b"--" + boundary.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ServiceError("boundary 非法", 400) from exc

    if not raw.startswith(delim):
        raise ServiceError("multipart 解析失败", 400)

    filename = ""
    file_bytes = b""
    fields: dict[str, str] = {}
    pos = len(delim)
    while True:
        if raw[pos:pos + 2] == b"--":
            break  # 结束分隔符 --boundary--
        if raw[pos:pos + 2] != b"\r\n":
            raise ServiceError("multipart 解析失败", 400)
        pos += 2

        hdr_end = raw.find(b"\r\n\r\n", pos)
        if hdr_end < 0:
            raise ServiceError("multipart 解析失败", 400)
        try:
            headers = raw[pos:hdr_end].decode("latin-1")
        except Exception as exc:  # noqa: BLE001
            raise ServiceError("multipart 解析失败", 400) from exc
        body_start = hdr_end + 4

        next_d = raw.find(b"\r\n" + delim, body_start)
        if next_d < 0:
            raise ServiceError("multipart 解析失败", 400)
        body = raw[body_start:next_d]
        pos = next_d + 2 + len(delim)  # 越过 \r\n--boundary，回到循环头部

        disp = ""
        part_ctype = ""
        for line in headers.split("\r\n"):
            low = line.lower()
            if low.startswith("content-disposition:"):
                disp = line.split(":", 1)[1]
            elif low.startswith("content-type:"):
                part_ctype = line.split(":", 1)[1].strip()
        pname, pfilename = _parse_content_disposition(disp)
        if pfilename and not filename:
            filename = pfilename
            file_bytes = body
        elif not pfilename and pname and "form-data" in disp.lower():
            charset = "utf-8"
            cm = re.search(r"charset=([^\s;]+)", part_ctype, re.IGNORECASE)
            if cm:
                charset = cm.group(1).strip().strip("\"'")
            try:
                fields[pname] = body.decode(charset, errors="replace")
            except LookupError:
                fields[pname] = body.decode("utf-8", errors="replace")
    if not filename:
        raise ServiceError("未找到上传文件（form 字段名应为 file）", 400)
    return filename, file_bytes, fields
