"""小说精华数据库核心服务层（Novel Essence Database Service）。

职责：
1. 100% 纯 Python 标准库零依赖实现（sqlite3 / json / re / collections / datetime / difflib）。
2. 提供小说精华书籍档案、五维资产（开篇/大纲/人设/桥段/文风/伏笔）、伏笔回收链的 CRUD 与级联清理。
3. 提供全离线宏观节奏与文风快速萃取、黄金三章开篇解构、核心高频角色提取。
4. 提供一键反哺至写作工坊（一键转入大纲 writing_outlines、人物卡 writing_characters 或灵感便签 writing_notes）。

约束与铁律：
- 运行时路径在函数内实时求值（不设模块级路径常量）；
- 耗时计算在事务外完成，写库采用微事务（with db.tx()）；
- 遵循题材隔离与级联收敛原则，删除书籍时原子化清理关联资产。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from . import db
from .logging_setup import get_logger
from .services import ServiceError

_log = get_logger("essence_service")

# 资产分类白名单（双向兼容前端同义词）
ASSET_CATEGORIES = ("opening", "outline", "persona", "trope", "style", "hook", "character")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _format_book_dict(r: db.RowLike) -> dict[str, Any]:
    """格式化书籍档案字典，注入前端强契约 camelCase 字段，实现双向完全兼容。"""
    d = dict(r)
    try:
        parsed = json.loads(d.get("meta_json") or "{}")
        d["meta"] = parsed if isinstance(parsed, dict) else {}
    except Exception:
        d["meta"] = {}
    meta = d["meta"]

    # 注入前端强契约字段
    b_id = d.get("book_id", "")
    t_chaps = d.get("total_chapters", 0)
    t_chars = d.get("total_chars", 0)
    d["bookId"] = b_id
    d["totalChapters"] = t_chaps
    d["totalChars"] = t_chars
    d["avgChapterLen"] = meta.get("avgChapterLen", t_chars // max(t_chaps, 1))
    d["dialogueRatio"] = meta.get("dialogueRatio", 0.0)
    d["rhythmClimaxInterval"] = meta.get("rhythmClimaxInterval", 20)
    d["aiSlopScore"] = meta.get("aiSlopScore", 0.0)
    d["summary"] = meta.get("summary", f"《{d.get('title', '')}》（共 {t_chaps} 章）")
    d["createdAt"] = d.get("created_at", "")
    d["updatedAt"] = d.get("updated_at", "")
    # 2026-11-23：显式标记「纲要模板」书（无全文，只有人工整理的标杆资产）。
    # 前端据此展示「纲要模板」徽标，并避免把它当成可拆书的已导入语料。
    d["isCurated"] = bool(meta.get("isCurated") or b_id.startswith("curated_"))
    # 2026-11-23：海外标杆的 total_chars 是英文字符数，不能按中文「字」展示。
    d["language"] = (
        "en" if meta.get("englishTitle")
        or str(d.get("platform") or "") in ("western_canon", "royalroad")
        else "zh"
    )
    return d


# ---------------------------------------------------------------------------
# 1. 书籍档案管理（Essence Books）
# ---------------------------------------------------------------------------

def list_books(genre: str | None = None, platform: str | None = None) -> list[dict[str, Any]]:
    """获取所有已归档或分析的小说精华书籍列表。"""
    conn = db.get_conn()

    query = "SELECT * FROM essence_books"
    params: list[Any] = []
    conds: list[str] = []
    if genre:
        conds.append("genre = ?")
        params.append(genre)
    if platform:
        conds.append("platform = ?")
        params.append(platform)
    if conds:
        query += " WHERE " + " AND ".join(conds)
    query += " ORDER BY updated_at DESC, id DESC"

    rows = conn.execute(query, params).fetchall()
    return [_format_book_dict(r) for r in rows]



def get_book(book_id: str) -> dict[str, Any]:
    """获取指定小说的精华档案详情。"""
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("book_id 必须为非空字符串", 400)
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM essence_books WHERE book_id = ?", (book_id,)).fetchone()
    if not row:
        raise ServiceError(f"未找到小说精华档案: {book_id}", 404)
    return _format_book_dict(row)


def create_or_update_book(
    book_id: str,
    title: str,
    source_path: str = "",
    genre: str = "general",
    platform: str = "general",
    total_chapters: int = 0,
    total_chars: int = 0,
    analyzed_chapters: int = 0,
    status: str = "ready",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """创建或更新小说精华档案记录。"""
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("book_id 必须为非空字符串", 400)
    if not title or not isinstance(title, str):
        raise ServiceError("title 必须为非空字符串", 400)
    for _fname, _fval in (
        ("source_path", source_path),
        ("genre", genre),
        ("platform", platform),
        ("status", status),
    ):
        if not isinstance(_fval, str):
            raise ServiceError(f"{_fname} 必须为字符串", 400)
    for _iname, _ival in (
        ("total_chapters", total_chapters),
        ("total_chars", total_chars),
        ("analyzed_chapters", analyzed_chapters),
    ):
        if isinstance(_ival, bool) or not isinstance(_ival, int) or _ival < 0:
            raise ServiceError(f"{_iname} 必须为非负整数", 400)
    if meta is not None and not isinstance(meta, dict):
        raise ServiceError("meta 必须为 JSON 对象", 400)

    now = _now_iso()
    meta_str = json.dumps(meta or {}, ensure_ascii=False)

    with db.tx() as conn:
        conn.execute(
            """
            INSERT INTO essence_books
                (book_id, title, source_path, genre, platform, total_chapters, total_chars,
                 analyzed_chapters, status, meta_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(book_id) DO UPDATE SET
                title = excluded.title,
                source_path = CASE WHEN excluded.source_path != '' THEN excluded.source_path ELSE essence_books.source_path END,
                genre = excluded.genre,
                platform = excluded.platform,
                total_chapters = CASE WHEN excluded.total_chapters > 0 THEN excluded.total_chapters ELSE essence_books.total_chapters END,
                total_chars = CASE WHEN excluded.total_chars > 0 THEN excluded.total_chars ELSE essence_books.total_chars END,
                analyzed_chapters = excluded.analyzed_chapters,
                status = excluded.status,
                meta_json = excluded.meta_json,
                updated_at = excluded.updated_at
            """,
            (book_id, title.strip(), source_path, genre, platform,
             total_chapters, total_chars, analyzed_chapters, status, meta_str, now, now),
        )
    return get_book(book_id)


def delete_book(book_id: str) -> dict[str, Any]:
    """级联删除指定小说的全部精华档案、资产、伏笔链与任务记录（收敛清理无残留）。"""
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("book_id 必须为非空字符串", 400)

    with db.tx() as conn:
        conn.execute("DELETE FROM essence_assets WHERE book_id = ?", (book_id,))
        conn.execute("DELETE FROM essence_chains WHERE book_id = ?", (book_id,))
        conn.execute("DELETE FROM essence_tasks WHERE book_id = ?", (book_id,))
        res = conn.execute("DELETE FROM essence_books WHERE book_id = ?", (book_id,))
        if res.rowcount == 0:
            raise ServiceError(f"未找到待删除小说档案: {book_id}", 404)

    return {"deleted": True, "book_id": book_id, "bookId": book_id}


# ---------------------------------------------------------------------------
# 2. 精华资产管理（Essence Assets）
# ---------------------------------------------------------------------------

def _format_asset_dict(r: db.RowLike) -> dict[str, Any]:
    """格式化资产卡片字典，注入前端 camelCase 契约字段。"""
    d = dict(r)
    d["bookId"] = d.get("book_id", "")
    d["userNote"] = d.get("user_note", "")
    d["tags"] = d.get("tags") or ""
    d["summary"] = d.get("summary") or ""
    d["createdAt"] = d.get("created_at", "")
    d["updatedAt"] = d.get("updated_at", "")
    return d


def _format_chain_dict(r: db.RowLike) -> dict[str, Any]:
    """格式化暗链字典，注入前端图谱 camelCase 契约字段。"""
    d = dict(r)
    b_id = d.get("book_id", "")
    hook_raw = d.get("hook_chapter")
    payoff_raw = d.get("payoff_chapter")
    try:
        hook_digits = re.sub(r"\D", "", str(hook_raw)) if hook_raw is not None else ""
        hook_ch = int(hook_digits) if hook_digits else 1
    except (ValueError, TypeError):
        hook_ch = 1
    try:
        payoff_digits = re.sub(r"\D", "", str(payoff_raw)) if payoff_raw is not None else ""
        payoff_ch = int(payoff_digits) if payoff_digits else 1
    except (ValueError, TypeError):
        payoff_ch = 1
    clue = d.get("clue_name", "核心主线暗链")
    hook_txt = d.get("hook_text", "")
    analysis = d.get("analysis", "")

    d["bookId"] = b_id
    d["title"] = clue
    d["category"] = clue.split("·")[-1] if "·" in clue else "主线暗链"
    d["plantChapter"] = hook_ch
    # 显露章：用户填了就用用户的，没填才按「埋—收」中点推导（2026-11-05）。
    #
    # 原实现一律取 (hook + payoff) // 2，而前端明明有个「显露章」输入框——
    # 用户填 5 保存后变成推导值，界面不回显也不报错，等于白填。
    _reveal = d.get("reveal_chapter")
    if isinstance(_reveal, int) and not isinstance(_reveal, bool) and _reveal > 0:
        d["revealChapter"] = _reveal
    else:
        d["revealChapter"] = (hook_ch + payoff_ch) // 2
    d["climaxChapter"] = payoff_ch
    d["description"] = f"{hook_txt}\n\n【伏笔解析】{analysis}".strip() if analysis else hook_txt
    d["createdAt"] = d.get("created_at", "")
    d["updatedAt"] = d.get("updated_at", d.get("created_at", ""))
    return d


def _escape_like(val: str) -> str:
    """转义 SQLite LIKE 通配符（\\ / % / _），配合 ESCAPE '\\\\' 做字面量包含检索。"""
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_assets(
    book_id: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    genre: str | None = None,
    platform: str | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    """查询结构化精华资产列表（支持同义词归一化与全文关键字检索）。"""
    if tag is not None and not isinstance(tag, str):
        raise ServiceError("tag 必须为字符串", 400)
    if query is not None and not isinstance(query, str):
        raise ServiceError("query 必须为字符串", 400)

    conn = db.get_conn()
    sql = "SELECT * FROM essence_assets"
    conds: list[str] = []
    params: list[Any] = []

    if book_id:
        conds.append("book_id = ?")
        params.append(book_id)
    if category:
        cat = category.strip().lower()
        if cat in ("hook", "opening"):
            conds.append("category IN ('hook', 'opening')")
        elif cat in ("character", "persona"):
            conds.append("category IN ('character', 'persona')")
        else:
            conds.append("category = ?")
            params.append(cat)
    if genre:
        conds.append("genre = ?")
        params.append(genre)
    if platform:
        conds.append("platform = ?")
        params.append(platform)
    if tag:
        conds.append("tags LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(tag)}%")
    if query:
        q_clean = query.strip()
        if q_clean:
            conds.append(
                "(title LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\' "
                "OR summary LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\')"
            )
            q_p = f"%{_escape_like(q_clean)}%"
            params.extend([q_p, q_p, q_p, q_p])

    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY rating DESC, updated_at DESC, id DESC"

    rows = conn.execute(sql, params).fetchall()
    return [_format_asset_dict(r) for r in rows]


def _require_book_exists(book_id: str) -> None:
    """确认 ``essence_books`` 里存在该 book_id，否则 404。

    ⚠️ 写路径必须校验父行存在（2026-10-13 审计修复 D8）：
    create_asset / create_chain 原先只校验 book_id 的类型与非空，
    **不查父行**——实测可用不存在的 book_id 建出"孤儿资产/孤儿暗线"
    （资产行存在、父书行不存在）。后果：界面列出该资产，点进去找不到书，
    且删除书时的级联清理（按 book_id 删子表）永远不会触及它——数据永久残留。

    在**事务外**查询：写路径随后会开自己的事务，此处只做前置校验。
    """
    conn = db.get_conn()
    row = conn.execute(
        "SELECT 1 FROM essence_books WHERE book_id = ?", (book_id,)).fetchone()
    if row is None:
        raise ServiceError(f"未找到小说精华档案: {book_id}（请先创建书籍档案）", 404)


def create_asset(
    book_id: str,
    category: str,
    title: str,
    content: str,
    summary: str = "",
    tags: str = "",
    genre: str = "general",
    platform: str = "general",
    rating: int = 5,
    user_note: str = "",
) -> dict[str, Any]:
    """新增一条小说精华资产卡片。"""
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("book_id 必须为非空字符串", 400)
    if category not in ASSET_CATEGORIES:
        raise ServiceError(f"不支持的资产分类: {category}，有效选项: {', '.join(ASSET_CATEGORIES)}", 400)
    if not title or not isinstance(title, str):
        raise ServiceError("title 必须为非空字符串", 400)
    if not content or not isinstance(content, str):
        raise ServiceError("content 必须为非空字符串", 400)
    # 其余文本字段的类型校验（2026-10-13 审计修复 D16）：
    # 原实现直接对它们调 .strip()——前端把 summary 传成对象或 tags 传成数组
    # （JSON 常见形态）会以 AttributeError 变 500「内部错误，请稍后重试」，
    # 调用方不知道哪个参数错了。AGENTS.md 已记录过一轮全路由脏输入扫描
    # （要求一律 400 并指名参数），essence 这批写路径未覆盖。
    for _field, _val in (("summary", summary), ("tags", tags), ("genre", genre),
                         ("platform", platform), ("user_note", user_note)):
        if not isinstance(_val, str):
            raise ServiceError(f"{_field} 必须为字符串", 400)
    # 父行存在性（D8）：不校验会产出孤儿资产，级联清理永远触不到它。
    _require_book_exists(book_id)

    now = _now_iso()
    with db.tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO essence_assets
                (book_id, category, title, summary, content, tags, genre, platform,
                 rating, user_note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (book_id, category, title.strip(), summary.strip(), content.strip(),
             tags.strip(), genre, platform, int(rating), user_note.strip(), now, now),
        )
        asset_id = cur.lastrowid

    row = db.get_conn().execute("SELECT * FROM essence_assets WHERE id = ?", (asset_id,)).fetchone()
    return _format_asset_dict(row)


def update_asset(asset_id: int, **fields: Any) -> dict[str, Any]:
    """更新指定精华资产（支持更新标题、内容、评分、个人批注与标签）。"""
    allowed = {"title", "summary", "content", "tags", "genre", "platform", "rating", "user_note"}
    # 字段类型校验（2026-10-13 审计修复 D16 的同类问题）：
    # 原实现把值**直接传给 SQL 参数**——传 dict/list 会让 sqlite3 抛
    # ProgrammingError（"type 'dict' is not supported"）→ 500；
    # 更隐蔽的是 rating='abc' 会被 SQLite 的类型宽松**静默写入**
    # （列声明 INTEGER 但 SQLite 允许存任意类型），此后排序/统计失真。
    _text_fields = {"title", "summary", "content", "tags", "genre", "platform", "user_note"}
    updates: list[str] = []
    params: list[Any] = []
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k in _text_fields:
            if not isinstance(v, str):
                raise ServiceError(f"{k} 必须为字符串", 400)
        elif k == "rating":
            # bool 是 int 子类，但语义上不是评分——显式排除（与 _safe_int 同口径）
            if isinstance(v, bool) or not isinstance(v, int):
                raise ServiceError("rating 必须为整数", 400)
        updates.append(f"{k} = ?")
        params.append(v)
    if not updates:
        raise ServiceError("无有效更新字段", 400)

    now = _now_iso()
    updates.append("updated_at = ?")
    params.append(now)
    params.append(asset_id)

    with db.tx() as conn:
        res = conn.execute(f"UPDATE essence_assets SET {', '.join(updates)} WHERE id = ?", params)
        if res.rowcount == 0:
            raise ServiceError(f"未找到资产: {asset_id}", 404)

    row = db.get_conn().execute("SELECT * FROM essence_assets WHERE id = ?", (asset_id,)).fetchone()
    return _format_asset_dict(row)


def delete_asset(asset_id: int) -> dict[str, Any]:
    """删除指定精华资产。"""
    with db.tx() as conn:
        res = conn.execute("DELETE FROM essence_assets WHERE id = ?", (asset_id,))
        if res.rowcount == 0:
            raise ServiceError(f"未找到待删除资产: {asset_id}", 404)
    return {"deleted": True, "id": asset_id, "assetId": asset_id}


# ---------------------------------------------------------------------------
# 3. 伏笔回收链管理（Foreshadowing Chains）
# ---------------------------------------------------------------------------

def list_chains(book_id: str | None = None) -> list[dict[str, Any]]:
    """查询指定小说或全库的伏笔暗线回收链条。"""
    conn = db.get_conn()
    if book_id:
        rows = conn.execute(
            "SELECT * FROM essence_chains WHERE book_id = ? ORDER BY hook_chapter ASC, id ASC",
            (book_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM essence_chains ORDER BY id ASC"
        ).fetchall()
    return [_format_chain_dict(r) for r in rows]


def create_chain(
    book_id: str,
    clue_name: str,
    hook_chapter: int = 1,
    payoff_chapter: int = 1,
    hook_text: str = "",
    payoff_text: str = "",
    status: str = "resolved",
    analysis: str = "",
    reveal_chapter: int | None = None,
) -> dict[str, Any]:
    """创建一条伏笔暗线回收记录。

    ``reveal_chapter`` 是用户显式填写的"显露章"（2026-11-05 新增）。不给时
    沿用旧的推导规则（埋点与收点的中点）——但注意旧实现**总是**推导，
    而前端一直有这个输入框，用户填了等于白填。
    """
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("book_id 必须为非空字符串", 400)
    if not clue_name or not isinstance(clue_name, str):
        raise ServiceError("clue_name 必须为非空字符串", 400)
    for _field, _val in (
        ("hook_text", hook_text),
        ("payoff_text", payoff_text),
        ("status", status),
        ("analysis", analysis),
    ):
        if not isinstance(_val, str):
            raise ServiceError(f"{_field} 必须为字符串", 400)
    for _ifield, _ival in (
        ("hook_chapter", hook_chapter),
        ("payoff_chapter", payoff_chapter),
    ):
        if isinstance(_ival, bool) or not isinstance(_ival, int):
            raise ServiceError(f"{_ifield} 必须为整数", 400)
    if reveal_chapter is not None and (isinstance(reveal_chapter, bool) or not isinstance(reveal_chapter, int)):
        raise ServiceError("reveal_chapter 必须为整数", 400)
    # 父行存在性（D8）：与 create_asset 同源问题，不校验会产出孤儿暗线。
    _require_book_exists(book_id)

    now = _now_iso()
    rev_val = int(reveal_chapter) if (reveal_chapter is not None and not isinstance(reveal_chapter, bool)) else None
    with db.tx() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(essence_chains)").fetchall()}
        if "reveal_chapter" in cols:
            cur = conn.execute(
                """
                INSERT INTO essence_chains
                    (book_id, hook_chapter, payoff_chapter, reveal_chapter, hook_text, payoff_text,
                     clue_name, status, analysis, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (book_id, int(hook_chapter), int(payoff_chapter), rev_val, hook_text.strip(),
                 payoff_text.strip(), clue_name.strip(), status, analysis.strip(), now),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO essence_chains
                    (book_id, hook_chapter, payoff_chapter, hook_text, payoff_text,
                     clue_name, status, analysis, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (book_id, int(hook_chapter), int(payoff_chapter), hook_text.strip(),
                 payoff_text.strip(), clue_name.strip(), status, analysis.strip(), now),
            )
        chain_id = cur.lastrowid

    row = db.get_conn().execute("SELECT * FROM essence_chains WHERE id = ?", (chain_id,)).fetchone()
    raw = dict(row) if row is not None else {}
    if rev_val is not None and raw.get("reveal_chapter") is None:
        raw["reveal_chapter"] = rev_val
    return _format_chain_dict(raw)


def delete_chain(chain_id: int) -> dict[str, Any]:
    """删除指定的伏笔暗线记录。"""
    with db.tx() as conn:
        res = conn.execute("DELETE FROM essence_chains WHERE id = ?", (chain_id,))
        if res.rowcount == 0:
            raise ServiceError(f"未找到待删除伏笔暗线: {chain_id}", 404)
    return {"deleted": True, "id": chain_id, "chainId": chain_id}


# ---------------------------------------------------------------------------
# 4. 纯离线宏观节奏与文风快速萃取（标准库毫秒级）
# ---------------------------------------------------------------------------

_CHAPTER_SPLIT_RE = re.compile(
    r"(?m)^\s*(?:#{1,6}\s*)?(第\s*[0-9零〇一二三四五六七八九十百千万两]{1,8}\s*[章节回卷幕部]"
    r"|Chapter\s+[0-9]+|楔子|序章|序言|尾声|番外(?:[0-9零〇一二两三四五六七八九十]+)?)\s*([^\n\r]*)$",
    re.IGNORECASE
)
_ESSENCE_DIVIDER_RE = re.compile(r"^[\s=\-*_~—–·•#]+$")


def _has_substantive_body(body: str) -> bool:
    """排除空章及仅含分隔线（如 ``======``）的卷标/番外总标块（Round K E3）。"""
    if not body or not body.strip():
        return False
    return any(
        ln.strip() and not _ESSENCE_DIVIDER_RE.match(ln.strip())
        for ln in body.splitlines()
    )


def _looks_like_chapter_heading(raw_title: str) -> bool:
    """过滤正文叙事长句（如行首「第一节晚自习下课铃响了……」被误切为章节标题）。"""
    s = raw_title.strip()
    if not s or len(s) > 60:
        return False
    return not any(ch in s for ch in "。！？；…")


def split_chapters_simple(text: str) -> list[tuple[str, str]]:
    """纯标准库智能切章，返回 [(title, content), ...] 列表。"""
    matches = [
        m for m in _CHAPTER_SPLIT_RE.finditer(text)
        if _looks_like_chapter_heading(m.group(0))
    ]
    if not matches:
        # 无显式章名时，按约 3000 字分段
        step = 3000
        parts = []
        for i in range(0, len(text), step):
            idx = (i // step) + 1
            parts.append((f"第{idx}章", text[i:i + step]))
        return parts

    chapters: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        raw_title = re.sub(r"^\s*#{1,6}\s*", "", m.group(0)).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if _has_substantive_body(body):
            chapters.append((raw_title, body))
    if not chapters:
        for i, m in enumerate(matches):
            raw_title = re.sub(r"^\s*#{1,6}\s*", "", m.group(0)).strip()
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            chapters.append((raw_title, text[start:end].strip()))
    return chapters


def extract_macro_essence(
    text: str,
    title: str,
    genre: str = "general",
    platform: str = "general",
) -> dict[str, Any]:
    """提取整本书的离线宏观数据：全书文风指标、章节节奏心电图、高频角色候选。"""
    for _field, _val in (("text", text), ("title", title), ("genre", genre), ("platform", platform)):
        if not isinstance(_val, str):
            raise ServiceError(f"{_field} 必须为字符串", 400)
    total_chars = len(text)
    chapters = split_chapters_simple(text)
    # 过滤可能存在的卷标空章与纯分隔线块，确保真实章节有正文内容
    valid_chapters = [c for c in chapters if _has_substantive_body(c[1])]
    if not valid_chapters:
        valid_chapters = chapters
    total_chapters = len(valid_chapters)

    # 1. 对话占比与平均句长
    quote_matches = re.findall(r'[“"「]([^”"」]+)[”"」]', text)
    dialogue_chars = sum(len(q) for q in quote_matches)
    # ⚠️ 内部一律用**小数**（0.0–1.0）表示占比（2026-11-05 统一）：
    #
    # 原实现在这里算成百分数（`* 100`，如 32.4），而同一个返回体里的
    # camelCase 字段 `dialogueRatio` 又是小数（0.324），且 scripts/metrics.py
    # 的 `dialogue_ratio` 也是小数。三个同名字段两种单位，谁读错谁差 100 倍。
    # 现在只在**渲染文案**处乘 100，数据字段统一小数。
    dialogue_ratio = round(dialogue_chars / total_chars, 4) if total_chars > 0 else 0.0

    sentences = [s.strip() for s in re.split(r'[。！？!?\n]+', text) if len(s.strip()) > 1]
    avg_sentence_len = round(sum(len(s) for s in sentences) / len(sentences), 1) if sentences else 0

    # 2. 章节长度心跳曲线与波峰检测（大于平均字数 1.3 倍视为高潮大章）
    chapter_lengths = [len(c[1]) for c in valid_chapters]
    avg_chapter_len = int(sum(chapter_lengths) / total_chapters) if total_chapters > 0 else 0

    climax_chapters: list[dict[str, Any]] = []
    for i, (ctitle, cbody) in enumerate(valid_chapters, 1):
        c_len = len(cbody)
        if c_len > avg_chapter_len * 1.3 and c_len > 1000:
            climax_chapters.append({
                "chapter_num": i,
                "title": ctitle,
                "length": c_len,
            })

    # 若章节长度分布极均匀未触发 1.3 倍阈值，提取篇幅排名前列的大章作为代表
    if not climax_chapters and valid_chapters:
        sorted_by_len = sorted(enumerate(valid_chapters, 1), key=lambda x: len(x[1][1]), reverse=True)
        for i, (ctitle, cbody) in sorted_by_len[:6]:
            if len(cbody) >= 500:
                climax_chapters.append({
                    "chapter_num": i,
                    "title": ctitle,
                    "length": len(cbody),
                })

    # 3. 高频人物实体启发式提取（2~3字中文专有名词）
    person_candidates = extract_characters_from_text(text, top_n=6)

    # 4. 黄金三章开篇深度解构（满足前端 openingThreeChapters 字段契约）
    opening_three: list[dict[str, Any]] = []
    for i, (ctitle, cbody) in enumerate(valid_chapters[:3], 1):
        c_len = len(cbody)
        c_quotes = re.findall(r'[“"「]([^”"」]+)[”"」]', cbody)
        c_dialogue_chars = sum(len(q) for q in c_quotes)
        c_dialogue_ratio = round(c_dialogue_chars / c_len, 3) if c_len > 0 else 0.0

        head_400 = cbody[:400]
        if any(k in head_400 for k in ("退婚", "离婚", "被贬", "逐出", "废柴", "危机", "死", "杀", "跪")):
            hook_type = "危机/身份反差钩"
        elif any(k in head_400 for k in ("系统", "签到", "神级", "觉醒", "金手指", "机缘", "宝物", "传承")):
            hook_type = "金手指/爽点利益钩"
        elif any(k in head_400 for k in ("重生", "穿越", "前世", "十年后", "大梦")):
            hook_type = "重生/信息差先知钩"
        elif any(k in head_400 for k in ("迷雾", "古怪", "血字", "诡异", "秘密", "深渊", "深空")):
            hook_type = "悬疑/怪谈探索钩"
        else:
            hook_type = "主线悬念钩"

        tail_300 = cbody[-300:]
        has_payoff = any(k in tail_300 for k in ("忽然", "竟然", "那一刻", "怎么会", "危险", "杀意", "倒吸了一口气", "秘密", "轰鸣", "冷笑"))

        opening_three.append({
            "chapterIndex": i,
            "title": ctitle,
            "charCount": c_len,
            "hookType": hook_type,
            "hasPayoffOrAnticipation": has_payoff,
            "dialogueRatio": c_dialogue_ratio,
            "excerpt": cbody[:180].strip(),
        })

    # 5. 高频网感特色口语/高光句式
    speech_patterns: list[dict[str, Any]] = []
    pattern_vocab = ["冷笑道", "微笑道", "倒吸了一口凉气", "神色凝重", "心念一动", "眼中闪过", "难以置信", "一字一顿", "杀气腾腾", "面无表情"]
    for p in pattern_vocab:
        cnt = text.count(p)
        if cnt > 0:
            speech_patterns.append({"phrase": p, "count": cnt})
    speech_patterns.sort(key=lambda x: x["count"], reverse=True)
    if not speech_patterns:
        speech_patterns = [{"phrase": "冷笑道", "count": 1}, {"phrase": "微笑道", "count": 1}]

    # 6. AI 味指数 (0-10)
    slop_indicators = 0.0
    if 18 <= avg_sentence_len <= 26:
        slop_indicators += 1.5
    ai_cliche_words = ["显然", "不禁", "仿佛", "伴随着", "值得一提的是", "不仅如此", "然而事实上"]
    cliche_count = sum(text.count(w) for w in ai_cliche_words)
    slop_indicators += min(3.5, (cliche_count / max(total_chars, 1000)) * 5000)
    ai_slop_score = round(max(0.5, min(9.5, slop_indicators + 1.2)), 1)

    # 7. 高潮节奏周期
    climax_interval = round(total_chapters / max(len(climax_chapters), 1)) if total_chapters > 0 else 5
    climax_interval = max(2, min(climax_interval, 20))

    # 8. 自动生成的五维资产建议
    suggested_assets = [
        {
            "category": "opening",
            "title": f"《{title}》黄金三章开篇解构",
            "summary": f"前三章对白平均占比 {(sum(c['dialogueRatio'] for c in opening_three) / max(len(opening_three), 1) * 100):.1f}%，核心钩子「{opening_three[0]['hookType'] if opening_three else '主线钩'}」，抓人度高。",
            "content": "\n\n".join(f"【第{c['chapterIndex']}章 - {c['title']}】\n钩子类型: {c['hookType']}\n摘录: {c['excerpt']}" for c in opening_three),
        },
        {
            "category": "style",
            "title": f"《{title}》行文文风与对白节奏卡",
            "summary": f"全书对话占比 {dialogue_ratio * 100:.1f}%，平均句长 {avg_sentence_len} 字，行文节奏评估为「{'高频紧凑型' if avg_sentence_len < 16 else '舒缓沉浸型'}」。",
            "content": f"【题材】：{genre} · 平台：{platform}\n【节奏评估】：{'高频紧凑型' if avg_sentence_len < 16 else '舒缓沉浸型'}\n【对白占比】：{dialogue_ratio * 100:.1f}%\n【平均句长】：{avg_sentence_len}字/句\n【高潮周期】：约每 {climax_interval} 章形成一次字数与情绪波峰爆发。",
        },
        {
            "category": "persona",
            "title": f"《{title}》核心人物关系反差卡",
            "summary": f"高频核心角色：{', '.join(p['name'] for p in person_candidates[:4]) if person_candidates else '核心主角群'}",
            "content": "【主角与核心配角群提取】\n" + "\n".join(f"• 角色名: {p['name']} (文本交互高频度: {p['frequency']} 次)" for p in person_candidates),
        },
        {
            "category": "trope",
            "title": f"《{title}》高潮爆点与爽点波峰模型",
            "summary": f"监测到 {len(climax_chapters)} 处高潮大章波峰，情绪回落与拉升周期约为 {climax_interval} 章/次。",
            "content": (
                "【关键高潮波峰章节】\n"
                + "\n".join(f"• 第 {c['chapter_num']} 章: {c['title']} ({c['length']} 字)" for c in climax_chapters[:8])
                + f"\n\n【全书节奏模型诊断】\n全书实测共 {total_chapters} 章节，单章平均约 {avg_chapter_len} 字。宏观高潮爆发周期约为每 {climax_interval} 章形成一次冲突升级与利益兑现波峰。"
            ),
        },
    ]

    return {
        # 兼容旧 Python 契约与单元测试 (snake_case)
        "title": title,
        "genre": genre,
        "platform": platform,
        "total_chars": total_chars,
        "total_chapters": total_chapters,
        "avg_chapter_len": avg_chapter_len,
        "dialogue_ratio": dialogue_ratio,
        "avg_sentence_len": avg_sentence_len,
        "climax_peaks": climax_chapters[:8],
        "top_characters": person_candidates,
        "rhythm_assessment": "高频紧凑型" if avg_sentence_len < 16 else "舒缓沉浸型",

        # 满足前端强契约 (camelCase)
        "totalChapters": total_chapters,
        "totalChars": total_chars,
        "avgChapterLen": avg_chapter_len,
        # 与上面的 snake_case 同源同单位（小数），别再各算一遍——
        # 分开算正是历史上两种单位并存的根源。
        "dialogueRatio": dialogue_ratio,
        "rhythmClimaxInterval": climax_interval,
        "aiSlopScore": ai_slop_score,
        "openingThreeChapters": opening_three,
        "highFrequencySpeechPatterns": speech_patterns[:6],
        "suggestedAssets": suggested_assets,
    }


#: 常见汉语姓氏（用于中文人名识别）。刻意只收高频姓，控制误报。
_COMMON_SURNAMES = (
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "谢邹喻柏窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉岑薛"
    "雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚"
    "邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季"
    "麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯昝管卢"
    "莫经房裘缪干解应宗丁宣邓郁单杭洪包诸左石崔吉龚程邢裴陆荣翁荀羊惠甄"
    "曲家封芮储靳段富巫乌焦巴牧山谷车侯全班秋仲伊宫宁仇栾暴甘厉戎祖武符"
    "刘景詹束龙叶幸司韶郜黎蓟薄印宿白怀蒲邰鄂索咸籍赖卓蔺屠蒙池乔阴胥能"
    "苍双闻莘党翟谭贡劳逄姬申扶堵冉宰郦雍桑桂濮牛寿通边扈燕冀浦尚农温别"
    "庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡国文"
    "寇广禄阙东欧殳沃利蔚越隆师巩聂晁勾敖融冷辛简饶空曾沙养鞠须丰巢关"
    "蒯相查后荆红游竺权盖益桓"
)

#: 人名的"称谓后缀"——命中则视为一个完整称谓名（如「云鹤长老」→ 云鹤）。
_NAME_TITLES = ("长老", "宗主", "掌门", "师兄", "师姐", "师弟", "师妹",
                "前辈", "大人", "公子", "姑娘", "执事", "掌柜", "护法", "堂主")

_NAME_STOPWORDS = frozenset({
    "什么", "怎么", "这个", "那个", "他们", "我们", "自己", "一个", "有些",
    "这时", "突然", "虽然", "如果", "为了", "因为", "所以", "不过", "然而",
    "只见", "若是", "时间", "空气", "眼前", "心中", "身上", "点头", "摇头",
    "冷笑", "微微", "轻轻", "缓缓", "长长", "低声", "轻声",
    # 称谓词不是人名（「师兄」「长老」会被姓氏+频率误判）
    "师兄", "师姐", "师弟", "师妹", "师父", "师尊", "长老", "宗主", "掌门",
    "前辈", "大人", "公子", "姑娘", "执事", "掌柜", "护法", "堂主",
})

#: 既是姓氏、又是高频虚词/量词的字。以它们开头的候选要更高频次才算人名，
#: 否则「那一」「那缕」这类会混进来（实测噪声来源）。
_AMBIGUOUS_SURNAMES = frozenset("那于时和与向从任应成安全包关车东")
_AMBIGUOUS_MIN_FREQ = 4

#: 不可能是人名尾字的字符（量词/代词/助词）。名字里出现这些基本是误判。
_NON_NAME_TAIL_CHARS = frozenset(
    "一两个些缕丝抹片阵声次里中上下儿子们的是了着过很家族派门"
    # 物名后缀：丹药、法宝、功法这类高频词常被「姓氏+频率」误判成人名
    # （实测「金丹」出现过 4 次就被当成了角色）。
    "丹剑刀符阵诀功药草石玉珠器甲袍袋牌令印钟鼎旗册卷经图"
)

#: 人名后面常见的"动作/标点"起始字——用来判断该候选是否真的当主语用过。
#: 例如「金丹」后面通常接「期/丹/不/已」，永远不会接「说/道/看」，
#: 据此可以把物名（丹药、法宝）从人名候选里排掉。
_NAME_FOLLOW_CHARS = frozenset(
    "说道问答喊笑叹喝骂想看望瞧盯瞅见听走站坐躺趴抬低沉默点摇转伸收皱咬握"
    "推拉拿放捏摸拂踏窜扑退进迎挡斩劈刺挥舞挑扛提捡拾翻抖掏拍敲踹跪跌"
    "冲撞掠闪俯侧垂仰扭甩扬踢跺攥挠捂抱扶搀背牵追赶逃躲藏瞥扫瞪眯"
)


def _looks_like_name(cand: str) -> bool:
    """粗筛候选人名：尾字不得是量词/助词等。"""
    if len(cand) < 2:
        return False
    if any(ch in _NON_NAME_TAIL_CHARS for ch in cand[1:]):
        return False
    return True


def _has_subject_context(text: str, name: str) -> bool:
    """该候选是否至少出现过一次「像主语」的用法。

    判据：名字后面紧跟**动作字**（说/道/看/走/挑…）。

    2026-11-29：一开始还放行了「名字前面是标点/行首」这种情况，结果
    「金丹」只要出现在句首就算通过——而丹药/法宝经常出现在句首。
    去掉那条后，「金丹」后面接的永远是「期/丹/已」，不再被误判成人名；
    真实人名则几乎总会跟一个动作（「沈青砚**挑**着两只空木桶」）。
    """
    start = 0
    titles = tuple(_NAME_TITLES)
    while True:
        idx = text.find(name, start)
        if idx < 0:
            return False
        end = idx + len(name)
        nxt = text[end] if end < len(text) else ""
        if nxt in _NAME_FOLLOW_CHARS:
            return True
        # 「云鹤长老」这种：名字后面紧跟称谓，同样算当过主语
        if text.startswith(titles, end):
            return True
        start = idx + 1


def extract_characters_from_text(text: str, top_n: int = 5) -> list[dict[str, Any]]:
    """从中文正文里提取高频人物名（纯标准库，启发式）。

    2026-11-29 实测缺陷：旧实现用「动作词前 2~3 字」当人名——
    在真实示例书上返回值是
        ['瞧瞧', '亮剑', '眯起眼', '捋须不', '长身而', '亲收弟']
    全是动词短语，而真正的主角「沈青砚」在正文里出现 **40 次**却一次都没被提取。
    用户看到的「核心人物」卡因此是错的（甚至为空壳）。

    旧实现还依赖「X道：\"…\"」这种说话标签，而现代网文大量直接写
    「“……”」不加归属，那套规则基本命中不到。

    现在改为**姓氏 + 频率**识别（中文人名最稳定的信号）：
      1. 取所有「常见姓氏 + 1~2 字」的候选（2 字名与 3 字名都收）
      2. 统计各自在全文的出现次数，低于 ``MIN_FREQ`` 的直接丢弃
      3. 长候选覆盖短候选：若「沈青砚」出现 ≥2 次，则丢弃它的子串「青砚」
      4. 额外收「…长老 / …宗主」这类称谓名（姓名不在百家姓里也能识别）
    这样得到的顺序按真实出现频次，主角自然排在最前。
    """
    MIN_FREQ = 2
    surname_class = "".join(sorted(set(_COMMON_SURNAMES)))

    counts: Counter[str] = Counter()
    # 1) 姓氏开头：先取 3 字候选，再取 2 字候选（同一位置两者都记，
    #    后续靠「长覆盖短」规则裁决，避免把「周远山」截成「周远」）
    for m in re.finditer(rf"[{surname_class}][\u4e00-\u9fa5]{{1,2}}", text):
        for length in (3, 2):
            cand = m.group(0)[:length]
            if len(cand) == length:
                counts[cand] += 1

    # 2) 称谓名：X长老 / X宗主（X 取 1~2 字）
    for m in re.finditer(
            rf"([\u4e00-\u9fa5]{{1,2}})(?:{'|'.join(_NAME_TITLES)})", text):
        cand = m.group(1)
        if len(cand) >= 2:
            counts[cand] += 1

    # 3) 过滤：停用词、尾字不像人名、歧义姓氏抬高门槛、频次不足、
    #    以及必须至少出现过一次"像主语"的用法（剔除金丹/法宝这类物名）
    cleaned: Counter[str] = Counter()
    for name, n in counts.items():
        if name in _NAME_STOPWORDS or not _looks_like_name(name):
            continue
        need = (_AMBIGUOUS_MIN_FREQ if name[0] in _AMBIGUOUS_SURNAMES else MIN_FREQ)
        if n < need:
            continue
        if not _has_subject_context(text, name):
            continue
        cleaned[name] = n

    # 4) 长覆盖短：若某候选是另一个更高频候选的子串，丢弃短的
    ordered = sorted(cleaned.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    kept: list[tuple[str, int]] = []
    for name, n in ordered:
        if any(name != other and name in other and other_count >= n
               for other, other_count in kept):
            continue
        kept.append((name, n))
        if len(kept) >= top_n:
            break

    return [{"name": name, "frequency": n} for name, n in kept]


def extract_opening_slice(chapters: list[tuple[str, str]]) -> dict[str, Any]:
    """提取前三章黄金开篇深度解构切片。"""
    if not chapters:
        return {"opening_analysis": "正文为空"}

    first_ch_title, first_ch_body = chapters[0]
    opening_snippet = first_ch_body[:400].strip()

    # 检查开篇危机或入戏冲突
    conflict_keywords = ["退婚", "杀", "死", "剑", "血", "逃", "跪", "离婚", "雷霆", "系统", "绝望", "穿越", "重生"]
    has_conflict = any(k in opening_snippet for k in conflict_keywords)

    # 检查首章断章钩子（后 300 字）
    closing_snippet = first_ch_body[-300:].strip()
    hook_keywords = ["忽然", "竟然", "那一刻", "怎么会", "危险", "杀意", "倒吸了一口气", "秘密", "未完"]
    has_hook = any(k in closing_snippet for k in hook_keywords)

    return {
        "chapter_title": first_ch_title,
        "first_300_words": opening_snippet[:300],
        "has_immediate_conflict": has_conflict,
        "end_of_chapter_hook": closing_snippet[-150:],
        "hook_detected": has_hook,
        "opening_grade": "A（开篇紧凑抓人）" if (has_conflict and has_hook) else "B（可适度强化首尾冲突）",
    }


# ---------------------------------------------------------------------------
# 5. 一键反哺至现有写作工坊（One-Click Adopt）
# ---------------------------------------------------------------------------

def _require_project(project: str) -> str:
    """项目名校验——**复用写入侧的同一规则**（2026-10-13 审计修复 D17）。

    原先 essence_service 的两处反哺入口只查"非空 + 是字符串"，比写入侧
    （writing_extra._require_project）**宽松得多**。实测：用 'default'
    （CLI 只读项目）、'../etc'、'a/b'、含 NUL 的名字调
    adopt_asset_to_project，全部被放行并写入了 writing_outlines ——
    而同样这些名字走写入侧 API 会被 400 拒绝。

    后果：数据被注入到写入侧不认的"项目"里（含路径穿越形态），
    界面上看不到、清理逻辑也覆盖不到。

    单一来源：直接调 writing_extra._require_project（它内部与
    writing_service._sanitize_project 同规则）。两者无循环依赖
    （writing_extra 不 import essence_service）。
    """
    from . import writing_extra
    return writing_extra._require_project(project)


#: 反哺目标的中文名（错误提示用）。
_ADOPT_TARGET_LABELS = {"outline": "大纲", "character": "人物卡", "note": "灵感便签"}

#: 各类精华资产**语义上**能转成什么（2026-11-29 补校验）。
#: 起因：实测把 trope（高潮爆点模型）转成「人物卡」，会生成一个名为
#: 《书》高潮爆点与爽点波峰模型 的"角色"——语义完全错误的脏记录。
#: 前端本来按 category 给了合理默认值，但对话框允许用户改选，后端此前不做任何校验。
#: 未列出的类别不限制（保持向后兼容）。
_ALLOWED_ADOPT_TARGETS: dict[str, tuple[str, ...]] = {
    "persona": ("character", "outline", "note"),
    "character": ("character", "outline", "note"),
    "opening": ("outline", "note"),
    "outline": ("outline", "note"),
    "structure": ("outline", "note"),
    "trope": ("outline", "note"),
    "style": ("note",),
    "commercial": ("note",),
    "genre_pack": ("note",),
    "prose_card": ("note",),
    "distilled": ("note",),
}


def _assert_adopt_target(category: str, target_kind: str) -> None:
    """校验「这类资产能不能转成这个目标」，不行就给出可选清单。"""
    allowed = _ALLOWED_ADOPT_TARGETS.get(category or "")
    if allowed is None or target_kind in allowed:
        return
    readable = "、".join(_ADOPT_TARGET_LABELS[t] for t in allowed)
    raise ServiceError(
        f"「{category}」类资产不能转入{_ADOPT_TARGET_LABELS.get(target_kind, target_kind)}"
        f"（语义不匹配，会生成无意义记录）。可选：{readable}",
        400,
    )


def adopt_asset_to_project(
    asset_id: int,
    project: str,
    target_kind: str = "outline",
) -> dict[str, Any]:
    """将提炼出的精华资产一键转入项目写作工坊（大纲 / 人物卡 / 灵感便签）。"""
    # D17：与写入侧同规则校验（拦 default / 路径穿越 / 控制字符）。
    project = _require_project(project)
    # 未知目标一律拒绝：旧实现会把任何非 outline/character 的取值静默落到
    # note 分支（末尾 else），调用方以为转成了大纲却得到便签。
    target_kind = (target_kind or "").strip().lower()
    if target_kind not in _ADOPT_TARGET_LABELS:
        raise ServiceError(
            f"未知的反哺目标: {target_kind!r}，可选："
            + "、".join(_ADOPT_TARGET_LABELS[k] for k in _ADOPT_TARGET_LABELS),
            400,
        )

    asset_row = db.get_conn().execute("SELECT * FROM essence_assets WHERE id = ?", (asset_id,)).fetchone()
    if not asset_row:
        raise ServiceError(f"未找到待转入资产: {asset_id}", 404)

    asset = dict(asset_row)
    # 语义校验：trope/style 之类不能转成人物卡（会生成脏记录）
    _assert_adopt_target(asset.get("category") or "", target_kind)
    now = _now_iso()

    with db.tx() as conn:
        if target_kind == "outline":
            # 导入到 writing_outlines
            cur = conn.execute(
                """
                INSERT INTO writing_outlines (project, kind, title, summary, status, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (project, "chapter", asset["title"], asset.get("summary") or asset["content"][:200], "planned", 999, now, now),
            )
            adopted_id = cur.lastrowid
            return {"adopted": True, "target_kind": "outline", "targetKind": "outline", "adopted_id": adopted_id, "recordId": adopted_id, "project": project}

        elif target_kind == "character":
            # 导入到 writing_characters
            extra_meta = {
                "from_essence_id": asset_id,
                "category": asset.get("category", ""),
                "genre": asset.get("genre", "general"),
            }
            cur = conn.execute(
                """
                INSERT INTO writing_characters (project, name, role, description, extra, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (project, asset["title"], "核心参考原型", asset["content"], json.dumps(extra_meta, ensure_ascii=False), now, now),
            )
            adopted_id = cur.lastrowid
            return {"adopted": True, "target_kind": "character", "targetKind": "character", "adopted_id": adopted_id, "recordId": adopted_id, "project": project}

        elif target_kind == "note":
            # 导入到 writing_notes
            cur = conn.execute(
                """
                INSERT INTO writing_notes (project, title, content, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (project, f"【精华灵感】{asset['title']}", asset["content"], now, now),
            )
            adopted_id = cur.lastrowid
            return {"adopted": True, "target_kind": "note", "targetKind": "note", "adopted_id": adopted_id, "recordId": adopted_id, "project": project}

        else:
            raise ServiceError(f"不支持的反哺目标类型: {target_kind}，可选: outline, character, note", 400)


def adopt_book_to_project(book_id: str, project: str) -> dict[str, Any]:
    """将指定精华书籍的全部核心资产一键批量转入用户项目的写作工坊。"""
    if not book_id or not isinstance(book_id, str):
        raise ServiceError("book_id 必须为非空字符串", 400)
    # D17：与写入侧同规则校验（与 adopt_asset_to_project 一致）。
    project = _require_project(project)

    get_book(book_id)
    assets = list_assets(book_id=book_id)
    if not assets:
        raise ServiceError(f"书籍 {book_id} 暂无可转入的资产", 404)

    results: list[dict[str, Any]] = []
    with db.tx():
        for a in assets:
            cat = a.get("category", "")
            target_kind = "outline" if cat == "outline" else ("character" if cat in ("character", "persona") else "note")
            res = adopt_asset_to_project(a["id"], project, target_kind=target_kind)
            results.append(res)

    return {
        "adopted": True,
        "book_id": book_id,
        "bookId": book_id,
        "project": project,
        "total_adopted": len(results),
        "totalAdopted": len(results),
        "details": results,
    }


def get_overall_stats() -> dict[str, Any]:
    """获取小说精华库全库宏观聚合统计指标（支持双向下划线与驼峰契约）。"""
    conn = db.get_conn()
    total_books = conn.execute("SELECT count(*) FROM essence_books").fetchone()[0]
    total_chars = conn.execute("SELECT coalesce(sum(total_chars), 0) FROM essence_books").fetchone()[0]
    total_chapters = conn.execute("SELECT coalesce(sum(total_chapters), 0) FROM essence_books").fetchone()[0]
    total_assets = conn.execute("SELECT count(*) FROM essence_assets").fetchone()[0]
    total_chains = conn.execute("SELECT count(*) FROM essence_chains").fetchone()[0]
    # 2026-11-23：区分「有全文的实测书」与「纲要模板书」。curated 只有人工整理的
    # 五维资产，没有原文；total_chars/chapters 是参考体量，不是实测值。
    curated_books = conn.execute(
        "SELECT count(*) FROM essence_books WHERE source_path LIKE 'curated://%'"
    ).fetchone()[0]
    measured_books = int(total_books) - int(curated_books)

    genre_rows = conn.execute("SELECT genre, count(*) as cnt FROM essence_books GROUP BY genre ORDER BY cnt DESC").fetchall()
    genre_distribution = {r["genre"]: r["cnt"] for r in genre_rows}

    category_rows = conn.execute("SELECT category, count(*) as cnt FROM essence_assets GROUP BY category ORDER BY cnt DESC").fetchall()
    category_distribution = {r["category"]: r["cnt"] for r in category_rows}

    return {
        "total_books": total_books,
        "total_chars": total_chars,
        "total_chapters": total_chapters,
        "total_assets": total_assets,
        "total_chains": total_chains,
        "curated_books": curated_books,
        "measured_books": measured_books,
        "genre_distribution": genre_distribution,
        "category_distribution": category_distribution,
        "curatedBooks": curated_books,
        "measuredBooks": measured_books,
        "totalBooks": total_books,
        "totalChars": total_chars,
        "totalChapters": total_chapters,
        "totalAssets": total_assets,
        "totalChains": total_chains,
        "genreDistribution": genre_distribution,
        "categoryDistribution": category_distribution,
    }


# ---------------------------------------------------------------------------
# 6. 大纲与轻提纲 Markdown 导出引擎 (Outline & Beats Exporter)
# ---------------------------------------------------------------------------

def export_book_outline_markdown(book_id: str) -> str:
    """基于书籍档案、五维资产与暗链图谱，导出专业的小说全书结构大纲 Markdown。"""
    book = get_book(book_id)
    assets = list_assets(book_id=book_id)
    chains = list_chains(book_id=book_id)

    lines = [
        f"# 《{book.get('title', '未命名作品')}》全书结构大纲与解构报告",
        "",
        "> 本文档由小说精华数据库 (Novel Essence Database) 自动解构导出。",
        "",
    ]
    if book.get("isCurated"):
        lines += [
            "> ⚠️ **本档案是人工整理的纲要模板（无全文）**：体量、对白占比与节奏数字均为参考值，"
            "不是对该书全文的实测分析；引用时请注明“标杆参考”。",
            "",
        ]
    lines += [
        "## 一、全书基础档案",
        "",
        f"- **题材定位**：{book.get('genre', '通用')}",
        f"- **目标平台**：{book.get('platform', '全平台')}",
        f"- **全书体量**：共 {book.get('totalChapters', 0)} 章 · 约 {book.get('totalChars', 0):,} 字",
        f"- **平均单章字数**：约 {book.get('avgChapterLen', 0):,} 字",
        f"- **对白占比**：{book.get('dialogueRatio', 0.0) * 100:.1f}%",
        f"- **高潮爆发周期**：约每 {book.get('rhythmClimaxInterval', 5)} 章一次波峰爆发",
        f"- **AI 味指数**：{book.get('aiSlopScore', 1.0)} / 10.0",
        "",
    ]

    # 开篇与黄金三章
    opening_assets = [a for a in assets if a.get("category") in ("opening", "hook")]
    if opening_assets:
        lines.append("## 二、黄金三章开篇与核心钩子")
        lines.append("")
        for a in opening_assets:
            lines.append(f"### {a.get('title')}")
            if a.get("summary"):
                lines.append(f"> **概括**：{a['summary']}")
                lines.append("")
            lines.append(a.get("content", ""))
            lines.append("")

    # 人设与角色矩阵
    persona_assets = [a for a in assets if a.get("category") in ("persona", "character")]
    if persona_assets:
        lines.append("## 三、核心人物小传与角色矩阵")
        lines.append("")
        for a in persona_assets:
            lines.append(f"### {a.get('title')}")
            lines.append(a.get("content", ""))
            lines.append("")

    # 节奏与高潮爆点模型
    trope_assets = [a for a in assets if a.get("category") in ("trope", "outline")]
    if trope_assets:
        lines.append("## 四、高潮爆点与爽点波峰模型")
        lines.append("")
        for a in trope_assets:
            lines.append(f"### {a.get('title')}")
            lines.append(a.get("content", ""))
            lines.append("")

    # 伏笔暗线
    if chains:
        lines.append("## 五、伏笔暗链图谱与回收清单")
        lines.append("")
        lines.append("| 伏笔名称 | 埋设章 | 显露章 | 高潮兑现章 | 状态 | 伏笔说明 |")
        lines.append("|---|---|---|---|---|---|")
        for c in chains:
            desc = (c.get("description") or "").replace("\n", " ").replace("|", r"\|")
            lines.append(
                f"| {c.get('title', '主线暗链')} | 第 {c.get('plantChapter', 1)} 章 | "
                f"第 {c.get('revealChapter', 1)} 章 | 第 {c.get('climaxChapter', 1)} 章 | "
                f"{c.get('status', 'resolved')} | {desc[:60]}... |"
            )
        lines.append("")

    # 行文文风指南
    style_assets = [a for a in assets if a.get("category") == "style"]
    if style_assets:
        lines.append("## 六、行文文风与对白节奏指南")
        lines.append("")
        for a in style_assets:
            lines.append(f"### {a.get('title')}")
            lines.append(a.get("content", ""))
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def export_chapter_beats_markdown(book_id: str) -> str:
    """导出分章节拍与剧情轻提纲 Markdown。"""
    book = get_book(book_id)
    chains = list_chains(book_id=book_id)
    total_chapters = book.get("totalChapters", 0)
    avg_len = book.get("avgChapterLen", 2000)

    # 聚合各章节上的伏笔事件
    chapter_events: dict[int, list[str]] = {}
    for c in chains:
        p_ch = c.get("plantChapter", 1)
        r_ch = c.get("revealChapter", 1)
        cl_ch = c.get("climaxChapter", 1)
        c_title = c.get("title", "暗链")
        chapter_events.setdefault(p_ch, []).append(f"🌱 埋设伏笔: {c_title}")
        if r_ch != p_ch and r_ch != cl_ch:
            chapter_events.setdefault(r_ch, []).append(f"🔍 伏笔微露: {c_title}")
        chapter_events.setdefault(cl_ch, []).append(f"💥 伏笔兑现/高潮: {c_title}")

    lines = [
        f"# 《{book.get('title', '未命名作品')}》分章节拍与轻提纲清单",
        "",
    ]
    if book.get("isCurated"):
        lines += [
            f"> ⚠️ **本档案是人工整理的纲要模板（无全文）**：以下 {total_chapters} 行节拍"
            f"是按均长约 {avg_len} 字生成的参考骨架，不含逐章原文分析。",
            "",
        ]
    lines += [
        f"- 全书共 {total_chapters} 章节 · 均长约 {avg_len} 字",
        "",
        "| 章节序号 | 节奏定位 | 剧情节拍与暗线事件 | 推荐字数 |",
        "|---|---|---|---|",
    ]

    for ch in range(1, total_chapters + 1):
        events = chapter_events.get(ch, [])
        is_opening = ch <= 3
        is_climax = bool(any("💥" in e for e in events))
        if is_opening:
            rhythm = "🚀 黄金开篇"
        elif is_climax:
            rhythm = "🔥 核心高潮"
        elif events:
            rhythm = "⚡ 转折铺垫"
        else:
            rhythm = "🌊 叙事实进"

        event_str = "；".join(events) if events else "主线平稳推进与细节积累"
        rec_words = f"{int(avg_len * 1.3):,}" if is_climax else f"{avg_len:,}"
        lines.append(f"| 第 {ch:03d} 章 | {rhythm} | {event_str} | 约 {rec_words} 字 |")

    lines.append("")
    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------
# 7. 小说宪法与正典守卫 (Novel Constitution & Canon Guard)
# ---------------------------------------------------------------------------

DEFAULT_CONSTITUTION_RULES = [
    {
        "id": "no_supernatural",
        "name": "严禁超自然与奇幻穿帮",
        "category": "worldview",
        "terms": ["修仙", "灵气", "金丹", "元婴", "飞剑", "洞府", "魔尊", "天道", "系统提示", "宿主", "金手指", "异能", "魔法", "法杖"],
        "severity": "high",
        "penalty": 25,
    },
    {
        "id": "no_anachronism",
        "name": "严禁时代脱节或现代高科技穿越",
        "category": "worldview",
        "terms": ["智能手机", "互联网", "芯片", "液晶屏", "航母", "核潜艇"],
        "severity": "medium",
        "penalty": 15,
    },
    {
        "id": "no_toxic_cliche",
        "name": "严禁恶俗网文毒点台词",
        "category": "dialogue",
        "terms": ["女人你这是在玩火", "天凉了让王氏集团破产吧", "桀桀桀"],
        "severity": "medium",
        "penalty": 15,
    },
]


def check_constitution_compliance(
    text: str,
    rules: list[dict[str, Any]] | None = None,
    characters_forbidden: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """小说宪法/正典合规性审查（支持自定义世界观红线与角色声线禁语）。"""
    if text is not None and not isinstance(text, str):
        raise ServiceError("text 必须为字符串", 400)
    if rules is not None:
        if not isinstance(rules, list):
            raise ServiceError("rules 必须为规则对象数组", 400)
        for idx, r in enumerate(rules):
            if not isinstance(r, dict):
                raise ServiceError(f"rules[{idx}] 必须为对象", 400)
            for _skey in ("id", "name", "severity"):
                if _skey in r and r[_skey] is not None and not isinstance(r[_skey], str):
                    raise ServiceError(f"rules[{idx}].{_skey} 必须为字符串", 400)
            terms = r.get("terms", [])
            if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
                raise ServiceError(f"rules[{idx}].terms 必须为字符串数组", 400)
            penalty = r.get("penalty", 10)
            if isinstance(penalty, bool) or not isinstance(penalty, (int, float)):
                raise ServiceError(f"rules[{idx}].penalty 必须为数值", 400)
    if characters_forbidden is not None:
        if not isinstance(characters_forbidden, dict):
            raise ServiceError("characters_forbidden 必须为对象映射", 400)
        for cname, phrases in characters_forbidden.items():
            if not isinstance(cname, str) or not isinstance(phrases, list) or not all(isinstance(p, str) for p in phrases):
                raise ServiceError("characters_forbidden 必须为 {角色名: [禁语字符串, ...]}", 400)

    # 2026-12-01：空文本不再「默认合规 100 分」。
    # 实测 POST /api/essence/constitution/check 传空 body 会拿到
    # {"compliance_score": 100, "is_compliant": true, "summary": "文本为空，默认合规"}
    # ——调用方把字段名写错（如用 content 之外的键）或粘了空内容时，会得到一个
    # **绿色的「通过」**，最坏直接按"已过宪法审查"投出去。与打分/质检入口统一：
    # 没有可审查内容就明确 400，而不是给假绿灯。
    if text is None or not text.strip():
        raise ServiceError(
            "待审查正文为空（纯空白不参与宪法审查），请提供实际的章节内容",
            400,
        )

    active_rules = rules if rules is not None else DEFAULT_CONSTITUTION_RULES
    violations: list[dict[str, Any]] = []
    char_alerts: list[dict[str, Any]] = []
    score = 100

    lines = text.splitlines()

    # 1. 规则项匹配
    for r in active_rules:
        r_id = r.get("id", "custom")
        r_name = r.get("name", "未命名规则")
        penalty = r.get("penalty", 10)
        terms = r.get("terms", [])

        for line_idx, line in enumerate(lines, 1):
            for t in terms:
                if t in line:
                    pos = line.find(t)
                    start = max(0, pos - 15)
                    end = min(len(line), pos + len(t) + 15)
                    snippet = line[start:end].strip()
                    violations.append({
                        "rule_id": r_id,
                        "rule_name": r_name,
                        "matched_term": t,
                        "line_no": line_idx,
                        "snippet": f"...{snippet}...",
                        "severity": r.get("severity", "medium"),
                    })
                    score -= penalty

    # 2. 角色特定禁语/从不说的话排查
    if characters_forbidden:
        for char_name, forbidden_phrases in characters_forbidden.items():
            for line_idx, line in enumerate(lines, 1):
                if char_name in line:
                    for phrase in forbidden_phrases:
                        if phrase in line:
                            char_alerts.append({
                                "character": char_name,
                                "forbidden_phrase": phrase,
                                "line_no": line_idx,
                                "snippet": line.strip()[:60],
                            })
                            score -= 15

    score = max(0, min(100, score))
    is_compliant = score >= 80 and not any(v.get("severity") == "high" for v in violations)

    if is_compliant:
        summary = f"小说宪法合规检测通过 (得分: {score}/100)"
    else:
        summary = f"检测到 {len(violations)} 处可能违规违宪项与 {len(char_alerts)} 处角色声线冲突 (得分: {score}/100)"

    return {
        "compliance_score": score,
        "is_compliant": is_compliant,
        "violations": violations,
        "character_voice_alerts": char_alerts,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 8. 传世神作与爆款典范精选库（Curated Masterpiece Library）
# ---------------------------------------------------------------------------

CURATED_MASTERPIECES: list[dict[str, Any]] = [
    {
        "book_id": "curated_mudongnianchun",
        "title": "暮冬念春",
        "genre": "yanqing",
        # 2026-11-23：与仓库内实测资产对齐（assets/暮冬念春-voice-card.json
        # quantitative_source：全文字符 328,658；157 章；对白 15.32%；番茄连载）。
        # 旧值 420,000 字/晋江是人工估数，和软件自己量出来的数据冲突。
        "platform": "fanqie",
        "total_chapters": 157,
        "total_chars": 328658,
        "meta": {
            "avgChapterLen": 2093,
            "dialogueRatio": 0.1532,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 1.2,
            "summary": "现实言情与双向救赎群像典范。寒冬江岸救赎开局，克制深情、电影感动作白描，彻底消除AI味。",
            "isCurated": True,
            "badge": "镇馆之作",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《暮冬念春》三幕式全书架构",
                "summary": "从江岸生死救赎到同居试探，再到行李箱秘密揭开与双向救赎的严密闭环。",
                "content": "【第一幕：救赎与破冰】寒冬江岸救下轻生少女，防备收留、合租试探，建立基础信任。\n【第二幕：暗流与升温】生活细节磨合，旧日心理创伤隐现，共同面对现实重压，情感由怜生爱。\n【第三幕：秘密揭开与终局救赎】四年前行李箱日记秘密曝光，旧伤彻底解开心结，双向奔赴迎来曙光。",
                "tags": "暮冬念春,大纲,三幕式,治愈救赎",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "陆沉 & 苏念 双核反差人设",
                "summary": "陆沉外冷内热行动派，苏念外柔内刚PTSD防御机制，极具化学反应。",
                "content": "【陆沉】：表面冷淡克制、话少锋利，实则行动派细节控。深情入骨，用无声陪伴替对方筑起安全壁垒。\n【苏念】：外表清冷文弱，内心倔强坚韧。受创伤后极度缺乏安全感，通过画笔释放压抑情绪，在救赎中找回自我。",
                "tags": "暮冬念春,人设反差,男女主原型",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇钩子：江岸红围巾生死抉择",
                "summary": "寒冬深夜江岸，那一抹飞扬的红围巾与少年毫不犹豫跃入刺骨江水，30秒抓住读者。",
                "content": "寒风呼啸的深夜江堤，栏杆边摇摇欲坠的身影，随风翻飞的鲜红围巾在漆黑夜色中格外刺眼。少年没有一丝犹豫甩开外套跃入刺骨冰江，在绝望深渊中硬生生拉回了一条垂危生命。",
                "tags": "暮冬念春,开篇钩子,强冲突入局",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "雪夜红围巾与长夜无声守护",
                "summary": "误会与心结重重下的克制靠近，极具泪点与心动张力。",
                "content": "寒冬暴雪深夜，高烧不退的少女陷入梦魇惊恐抽泣。少年没有说一句暧昧情话，默默脱下带有体温的大衣将她裹紧，守在床沿整夜换冷毛巾，直到晨光熹微。以行动的厚重感彻底取代言语的轻浮，带来极致克制而深沉的情感爆破点。",
                "tags": "暮冬念春,爆款桥段,双向救赎,深情守护",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "反AI微表情与动作白描质感",
                "summary": "不堆砌排比、不直白喊情绪，通过微颤指尖、咬白的下唇演活内心波澜。",
                "content": "彻底拒绝“他非常愤怒”“她心中万分悲凉”等空洞陈述。聚焦具体可感细节：玄关处久久未脱下的湿透长靴、握着水杯泛白发青的指节、热茶升腾雾气后闪躲的目光，用镜头语言演出人物心理。",
                "tags": "暮冬念春,反AI文风,动作白描",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "手链刻字之谜",
                "category": "身份暗线",
                "plant_chapter": 3,
                "reveal_chapter": 98,
                "climax_chapter": 142,
                "description": "手链内侧模糊的缩写刻痕，串联起两人童年旧院落的一段模糊记忆，成为解开身世救赎的关键契机。",
                "status": "recycled",
            },
            {
                "title": "四年前行李箱的红色日记本",
                "category": "情感暗线",
                "plant_chapter": 12,
                "reveal_chapter": 80,
                "climax_chapter": 140,
                "description": "锁在行李箱最底层的泛黄日记，记录着四年前相遇倒计时与不为人知的隐忍牺牲，终章引爆情感高潮。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_lord_of_the_mysteries",
        "title": "诡秘之主",
        "genre": "xuanhuan",
        "platform": "qidian",
        "total_chapters": 1432,
        "total_chars": 4460000,
        "meta": {
            "avgChapterLen": 3110,
            "dialogueRatio": 0.285,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 0.8,
            "summary": "西方玄幻与克苏鲁蒸汽朋克封神神作。二十二条神之途径、严谨序列魔药体系与塔罗会宏大架构。",
            "isCurated": True,
            "badge": "西幻封神",
        },
        "assets": [
            {
                "category": "outline",
                "title": "廷根篇《小丑》完整三幕式骨架",
                "summary": "从穿越失忆自尽案到占卜家魔药消化，再到值夜者阵亡与殉职终章。",
                "content": "【开篇】：绯红之月照耀书桌，手枪自戕穿帮，神秘日记与占卜家入局。\n【推进】：加入值夜者小队，消化魔药、设立塔罗会，暗线追查安提哥努斯笔记。\n【高潮爆发】：老尼尔失控悲剧，雪伦夫人案爆发，终局队长邓恩·史密斯阵亡，克莱恩殉职反杀因斯·赞格威尔。",
                "tags": "诡秘之主,廷根篇,大纲骨架",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "绯红之月与太阳穴弹孔自戕开篇",
                "summary": "照镜子发现穿透头颅的弹孔、桌上带血左轮与未干日记，悬疑惊悚瞬间拉满。",
                "content": "猩红月光倾泻在凌乱书桌上，青年从剧痛中苏醒，伸手抚摸太阳穴竟摸到焦黑可怖的穿透弹孔。身前是尚存余温的左轮手枪与写满诡异符号的历史学笔记。开局就是'我杀了我自己'的绝对离奇谜局，30秒死死锁住读者好奇心。",
                "tags": "诡秘之主,黄金开局,自戕悬疑",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "克莱恩·莫雷蒂 人格弧光",
                "summary": "穷神、愚者、温柔守护者，面对疯狂绝望世界始终坚守人性温度。",
                "content": "表面是端坐于灰雾之上的神秘存在，心底是对几便士精打细算的平民青年。在残酷序列晋升中，始终为了保护家人与平凡生灵而对抗疯狂失控，直至沉眠。",
                "tags": "诡秘之主,角色人设,克莱恩",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "灰雾之上的塔罗会：信息差装大佬流典范",
                "summary": "小号开大、逼格拉满与成员主动脑补，形成绝佳爽感正向反馈循环。",
                "content": "主角以低序列实力伪装古老隐秘存在“愚者”，借助灰雾空间跨地域拉人。利用成员对神秘未知的恐惧与敬畏，由正义奥黛丽与倒吊人阿尔杰自行脑补其深不可测，以极小代价换取全大陆最核心情报与非凡材料。",
                "tags": "诡秘之主,爆款桥段,塔罗会,信息差",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "维多利亚蒸汽克苏鲁与隐喻通感文风",
                "summary": "煤气路灯、占卜仪式、魔药低语，毫无AI翻译腔的沉浸式世界观白描。",
                "content": "拒绝空洞堆砌形容词。通过煤气路灯昏黄光晕、马车车轮碾过湿漉漉鹅卵石街道的沉闷声响、怀表链条的金属冰凉触感，构建出严谨真实的维多利亚时代质感；对不可名状疯狂的描写运用错乱通感与理性自省，营造高级克制惊悚。",
                "tags": "诡秘之主,反AI文风,克苏鲁通感",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "安提哥努斯家族笔记",
                "category": "悬疑主线",
                "plant_chapter": 2,
                "reveal_chapter": 120,
                "climax_chapter": 210,
                "description": "一本失落的古老占卜笔记，背后牵扯霍纳奇斯主峰的隐秘血腥源头与密修会博弈。",
                "status": "recycled",
            },
            {
                "title": "0-08 封印物阿勒苏霍德之笔",
                "category": "幕后黑手",
                "plant_chapter": 15,
                "reveal_chapter": 180,
                "climax_chapter": 213,
                "description": "看似全城随机发生的荒谬惨剧，实则皆为一支羽毛笔在幕后编织的命运剧本。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_fanrenxiuxian",
        "title": "凡人修仙传",
        "genre": "xianxia",
        "platform": "qidian",
        "total_chapters": 2450,
        "total_chars": 7700000,
        "meta": {
            "avgChapterLen": 3140,
            "dialogueRatio": 0.240,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 0.9,
            "summary": "古典凡人流修仙开山祖师。山村穷小子韩立凭借掌天瓶与极致稳健、杀伐果断逆天飞升。",
            "isCurated": True,
            "badge": "凡人流鼻祖",
        },
        "assets": [
            {
                "category": "outline",
                "title": "七玄门与神手谷开局卷纲",
                "summary": "山村穷小子韩立入门考核、发现掌天瓶、识破墨大夫夺舍反杀出山。",
                "content": "【入门】：资质平庸入七玄门为记名弟子，偶然捡到墨绿小瓶。\n【机缘】：发现小瓶吸收月光凝聚灵液可催熟草药，苦修长春功。\n【危机与反杀】：墨大夫病入膏肓图谋夺舍，韩立底牌尽出搏杀生父般恩师，得眨眼剑法与升仙令。",
                "tags": "凡人修仙传,开篇大纲,稳健升级",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "七玄门灵根测试落选与神异绿液小瓶",
                "summary": "资质平庸农家少年偶得催熟灵药小瓶，低调种药逆天改命。",
                "content": "山村穷小子韩立怀揣十两银子离家闯荡，七玄门考核因骨骼平凡惨遭淘汰，却意外成为墨大夫药童。在山谷绝壁间偶然捡到一个锈迹斑斑的墨绿色小瓶，夜间能自动吸纳天地月华凝聚神秘灵液，由此拉开凡人逆袭修仙万界序幕。",
                "tags": "凡人修仙传,黄金开篇,神秘小瓶",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "韩立：“韩跑跑”杀伐果断性格模型",
                "summary": "不主动招惹是非，但凡出手必定斩草除根；见势不妙立即脚底抹油。",
                "content": "深知修仙界弱肉强食。从不圣母泛滥，讲究利己而不主动害无辜；遇到高阶敌人从不逞能硬拼，风遁符保命第一；一旦决定反杀，绝不给敌人留下半分元婴逃脱机会。",
                "tags": "凡人修仙传,人设原型,韩立,稳健谨慎",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "杀人夺宝与极限反杀资源战",
                "summary": "血色禁地资源争夺，扮猪吃老虎、底牌层出，将修仙界丛林法则演到极致。",
                "content": "面对实力凌驾于己的贪婪对手，韩立先示敌以弱引诱其踏入阵法禁制；一旦对方露出破绽，符箓、傀儡、神识刺与绿液催熟的顶阶法宝连珠炮般齐发，瞬间完成反杀收缴储物袋。",
                "tags": "凡人修仙传,爆款桥段,极限反杀",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "古典白描修真与真实社会学笔法",
                "summary": "冷峻克制、不浮躁不装腔，真实刻画修仙界弱肉强食与凡人蝼蚁心酸。",
                "content": "文字平实质朴如流水，却字字见血肉真实。对法宝炼制、丹药吞吐、坊市暗算、宗门倾轧的描写严谨细致，摒弃天花乱坠的无意义修辞，将修仙本质提炼为冰冷残酷的资源争夺社会学，带来绝佳沉浸信服度。",
                "tags": "凡人修仙传,古典修仙,社会学白描",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "墨大夫的剧烈咳嗽与夺舍杀局",
                "category": "生存危机",
                "plant_chapter": 14,
                "reveal_chapter": 35,
                "climax_chapter": 62,
                "description": "看似悉心栽培的师徒温情，实为将主角当做长春功成熟容器的残忍夺舍棋局。",
                "status": "recycled",
            },
            {
                "title": "掌天瓶绿液催熟灵药法则",
                "category": "核心金手指",
                "plant_chapter": 8,
                "reveal_chapter": 40,
                "climax_chapter": 150,
                "description": "从小小催熟十年草药，到逐步解开仙界法则、逆天改命炼制绝世丹药的底层发动机。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_daoguiyixian",
        "title": "道诡异仙",
        "genre": "xuanyi",
        "platform": "qidian",
        "total_chapters": 480,
        "total_chars": 2150000,
        "meta": {
            "avgChapterLen": 4470,
            "dialogueRatio": 0.290,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 1.1,
            "summary": "悬疑怪谈与中式民俗克苏鲁现象级爆款。主角李火旺在修仙界与精神病院之间认知分裂。",
            "isCurated": True,
            "badge": "克系民俗爆款",
        },
        "assets": [
            {
                "category": "outline",
                "title": "清风观逃亡篇核心骨架",
                "summary": "丹阳子炼药、真假杨娜幻视、斩杀丹阳子逃出魔窟、护送同伴寻家。",
                "content": "【开篇】：李火旺醒于清风观被充当药引，满目畸形药童与血腥炼丹炉，现实与异界剧烈颠倒。\n【反杀逃脱】：借心素奇异能力引发天地异象，反手劈杀妖道丹阳子，带领畸形同伴踏入未知凶险凡尘。",
                "tags": "道诡异仙,大纲,民俗怪谈",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "蜡油香火与地窖丹炉开篇绝望钩子",
                "summary": "盲眼癞子师傅剥皮炼丹、弟子如牲畜待宰，开局极端危机与血腥逃杀。",
                "content": "地窖深处，浓重刺鼻的香烛与药渣气味扑面而来。双目全盲的怪道士挥舞拂尘，将活人生魂与血肉投入沸腾药鼎。主角李火旺在剧烈幻觉与现实惨嚎中挣扎惊醒，惊恐发现自己已沦为药引，唯有斩断恐惧以命相搏杀出血路。",
                "tags": "道诡异仙,黄金开篇,中式恐怖逃杀",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "李火旺 & 白灵淼 精神分裂双轨人设",
                "summary": "李火旺痛苦疯癫中守持善良底线，白灵淼白化病温顺治愈支撑火旺清醒。",
                "content": "【李火旺】：全书最让人心碎的疯子。分不清哪边是真哪边是幻，承受无休止血肉剧痛，却依然拼死庇护同伴。\n【白灵淼】：白发红瞳白化少女，卑微怯懦却全心全意信任李火旺，成为火旺堕入彻底疯狂深渊前唯一的锚点。",
                "tags": "道诡异仙,核心人设,李火旺",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "双重现实幻觉错乱与高维神明大傩反转",
                "summary": "现代病房与修真世界互相投射，将痛苦异化为震撼反转力量。",
                "content": "每一次挥刀厮杀，视线中都闪过现代白墙病房与医生护士的惊叫抢救；每一滴溅在脸上的血，都重叠着镇静剂注射器的冰凉针头。当两层世界彻底在意识中撞击坍塌，主角借疯狂引动高维司命神力，以极致悲壮换取颠覆战局。",
                "tags": "道诡异仙,爆款桥段,幻觉错乱,高维反转",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "中式荒诞民俗恐怖通感白描",
                "summary": "血肉香火、黑太岁、游老爷，将民俗异化到极点，非理智的失控感十足。",
                "content": "文字极富画面冲击与荒诞不适感。不写平庸的鬼怪，而是将民间白事、傩戏、香火祭祀与克苏鲁不可名状的肉块、神明规则相融合，创造出直击心灵的中式恐怖氛围。",
                "tags": "道诡异仙,文风典范,通感描写",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "杨娜与病房监护仪幻觉界线",
                "category": "核心世界观谜题",
                "plant_chapter": 1,
                "reveal_chapter": 120,
                "climax_chapter": 450,
                "description": "究竟哪边是真哪边是假？病房刺耳的仪器心率声与修仙界的刀光剑影反复重叠撕扯。",
                "status": "recycled",
            },
            {
                "title": "心素肉身与诸神争抢大药",
                "category": "天命诅咒",
                "plant_chapter": 15,
                "reveal_chapter": 80,
                "climax_chapter": 320,
                "description": "心素之躯能将虚妄变为现实，成为全天下邪祟教派与各路司命争相分食的无上肥肉。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_dafengdagengren",
        "title": "大奉打更人",
        "genre": "xianxia",
        "platform": "qidian",
        "total_chapters": 860,
        "total_chars": 3750000,
        "meta": {
            "avgChapterLen": 4360,
            "dialogueRatio": 0.380,
            "rhythmClimaxInterval": 2,
            "aiSlopScore": 1.0,
            "summary": "仙侠破案与爽点反转天花板。警校许七安死牢开局破税银案，金句频出、家国大义与社牛勾栏并存。",
            "isCurated": True,
            "badge": "探案爽文天花板",
        },
        "assets": [
            {
                "category": "outline",
                "title": "税银大案与云鹿书院卷纲",
                "summary": "死牢穿越、化学置换法破解税银沉江之谜、保全家族、书院作诗震惊大儒。",
                "content": "【死牢开局】：醒于监牢三日问斩倒计时，凭借法医与刑侦知识推导银鞘硝石反应。\n【公堂反转】：众目睽睽下水盆验银破局，免除族人流放死罪。\n【人前显圣】：云鹿书院题诗惊动天下士子，引起魏渊赏识披上打更人铜锣黑袍。",
                "tags": "大奉打更人,探案反转,黄金开局",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "死牢醒来三日问斩与化学验银破局",
                "summary": "开局身陷死牢流放死罪，凭借现代刑侦化学知识当堂翻盘保全家族。",
                "content": "警校毕业生穿越至大奉天牢，还有三天全家满门抄斩发配边疆。主角冷静勘查税银沉船案卷宗，利用钠与水反应沉银硝石原理解开五十万两官银凭空蒸发真相，在县衙公堂大放异彩洗清冤屈，实现开局三十秒生死时速。",
                "tags": "大奉打更人,黄金开局,死牢破案,化学验银",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "许七安 社牛嘴炮与家国铁血双面人格",
                "summary": "表面插科打诨勾栏听曲乐天派，骨子里为生民立命孤身斩国公的千古豪侠。",
                "content": "打破传统严肃英雄刻板印象。平日里骚话连篇、深谙官场潜规则、爱好勾栏听曲，让人忍俊不禁；但当下层平民惨遭权贵屠戮时，他敢于横刀立马于皇城阙下，怒拔黑金长刀怒斩当朝国公，展现出惊世骇俗的侠骨柔肠。",
                "tags": "大奉打更人,群像人设,许七安,双面人格",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "三段式人前显圣与高燃背诗打脸",
                "summary": "绝境受辱蓄势→众生绝望→踏出一步朗诵绝句引动天地异象彻底反转。",
                "content": "压抑铺垫拉满：强敌高高在上、同僚屈辱沉默；主角出列，一句盛世诗篇落地，引动文气冲霄、异象震颤朝堂，实现情绪上的瞬间雪崩式反转打脸。",
                "tags": "大奉打更人,爆款桥段,人前显圣",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "网感爆棚金句频出的明快高能文风",
                "summary": "高频对话、包袱密集、情节推进极快，毫无沉闷AI说教味。",
                "content": "行文充满现代互联网语境的幽默与反差感，节奏明快紧凑。对话极具烟火气与生活质感，段子与金句信手拈来；在严肃家国叙事与悲情时刻，又能瞬间切换为慷慨激昂、铿锵有力的史诗大作笔力，极具感染力。",
                "tags": "大奉打更人,爆款文风,金句网感",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "桑泊湖底封印的神殊断臂",
                "category": "力量主线",
                "plant_chapter": 40,
                "reveal_chapter": 110,
                "climax_chapter": 340,
                "description": "五百年前佛妖大战封印的修罗残躯，成为主角寄生共生的无敌底牌。",
                "status": "recycled",
            },
            {
                "title": "贞德帝修道长生与地宗黑化",
                "category": "王朝终极阴谋",
                "plant_chapter": 65,
                "reveal_chapter": 280,
                "climax_chapter": 490,
                "description": "当朝皇帝假死借舍夺长生，勾结妖蛮抽空大奉国运，逼出许七安弑君证道。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_qingyunian",
        "title": "庆余年",
        "genre": "lishi",
        "platform": "qidian",
        "total_chapters": 780,
        "total_chars": 3980000,
        "meta": {
            "avgChapterLen": 5100,
            "dialogueRatio": 0.340,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 0.7,
            "summary": "历史穿越与权谋群像经典。重症肌无力少年范闲携现代记忆入庆国京都，探寻母亲身世与神庙真相。",
            "isCurated": True,
            "badge": "权谋群像巅峰",
        },
        "assets": [
            {
                "category": "outline",
                "title": "范闲入京都主线大纲",
                "summary": "澹州遇刺、初入京都遇见鸡腿姑娘、牛栏街血案、祈年殿夜宴醉酒背诗。",
                "content": "【澹州启程】：刺客试探入局，五竹陪伴告别老祖母，踏入漩涡中心京都。\n【初见与刺杀】：神庙偏殿遇见林婉儿，牛栏街遭遇程巨树埋伏，挚友藤梓荆战死引爆复仇火焰。\n【殿上争锋】：长公主与庄墨韩构陷抄袭，范闲醉饮三百杯背诵唐诗宋词三百首压服天下文坛。",
                "tags": "庆余年,京都卷纲,权谋大纲",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "澹州刺客破窗与盲眼少年五竹开篇",
                "summary": "婴儿开局被盲眼绝顶宗师抱走，童年在澹州老宅打磨真气与刺客较量。",
                "content": "血雨腥风的京都夜变，襁褓中的范闲被黑布蒙眼的神秘仆人五竹救出，一路护送至偏远澹州。少年在海风中磨炼霸道真气，老祖母不动声色的暗中保护，以及半夜从窗外翻入的四品刺客，瞬间点燃身世与权谋双重火种。",
                "tags": "庆余年,黄金开篇,澹州风云,盲眼五竹",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "范闲 肌无力少年向死而生与孤胆棋子",
                "summary": "前世久病成医珍惜生命，今世看似闲散玩世不恭，实则誓与深渊天道抗衡。",
                "content": "身上带着前世重症肌无力长期卧床的阴影，使得他比任何人都在意活着、享受阳光美食与人间烟火。面对庆帝将众生视作棋子的冷酷帝王心术，范闲选择以血肉之躯在庙堂掀起滔天风暴，保全身边挚爱之人。",
                "tags": "庆余年,主角人设,范闲,向死而生",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "降维打击：工业文明遗物对冷兵器封建时代的碾压",
                "summary": "黑箱子里的重狙枪、天下三大钱庄的现代金融构架，形成极强降维爽感。",
                "content": "在人人迷信大宗师近神力量的封建王朝，母亲遗留的黑箱里竟静静躺着一把巴雷特反器材重狙。当九品刺客凌空袭来，一声撕裂空气的轰鸣瞬间将其轰杀成渣，带来科技文明对冷兵器的绝对震撼降维。",
                "tags": "庆余年,降维打击,神庙武器",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "草蛇灰线千里伏笔与历史正剧冷幽默",
                "summary": "行文文雅舒缓中藏暗箭锋芒，人物说话留三分潜台词，尽显权谋底蕴。",
                "content": "语言典雅而不晦涩，叙事张弛有度。善于在日常闲谈的杯酒交错间埋下数十万字后的致命杀机；人物对话充满弦外之音与机锋对决，冷幽默恰到好处地调剂了封建王朝沉重的窒息感，是传统文学功底与通俗小说的完美结晶。",
                "tags": "庆余年,权谋文风,草蛇灰线",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "叶轻眉留下的黑色大箱子",
                "category": "神庙暗线",
                "plant_chapter": 5,
                "reveal_chapter": 160,
                "climax_chapter": 240,
                "description": "锁在太平别院的神秘工业造物，蕴藏着灭杀大宗师的终极底牌与母亲留给世界的真相。",
                "status": "recycled",
            },
            {
                "title": "庆帝大宗师真面目与霸道真气反噬",
                "category": "终极战力谜团",
                "plant_chapter": 50,
                "reveal_chapter": 380,
                "climax_chapter": 650,
                "description": "皇宫深处那位看似病弱披头散发的帝王，实为全天下隐匿最深、战力最恐怖的终极至尊。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_xuezhonghandaoxing",
        "title": "雪中悍刀行",
        "genre": "wuxia",
        "platform": "zongheng",
        "total_chapters": 980,
        "total_chars": 4600000,
        "meta": {
            "avgChapterLen": 4690,
            "dialogueRatio": 0.310,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 0.6,
            "summary": "传统武侠与庙堂江湖群像绝唱。北凉王世子徐凤年千里历练，老黄、李淳罡、温华群像壮烈，慷慨悲凉。",
            "isCurated": True,
            "badge": "群像江湖绝唱",
        },
        "assets": [
            {
                "category": "outline",
                "title": "三年六千里还乡卷纲",
                "summary": "劣马黄酒浪荡还家、老黄死战武帝城、徐凤年二出江湖踏入听潮亭习刀。",
                "content": "【游历归来】：白马义从世子伪装落魄马贼游历三年还家，老黄缺门牙倒贴草鞋。\n【老仆赴死】：老黄取回剑匣踏上东海武帝城，剑九黄战死城头为少爷开路。\n【立誓学刀】：听潮亭闭关，天下第一李淳罡相伴，二出江湖北凉铁骑整军备战。",
                "tags": "雪中悍刀行,三年六千里,江湖群像",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "三年六千里劣马黄酒偷地瓜开篇",
                "summary": "第一权贵世子伪装乞丐游历归来，门牙老仆与瘦马相伴，极致反差入局。",
                "content": "天下第一藩王北凉王世子徐凤年，衣衫褴褛、嘴叼草茎，骑着瘦骨嶙峋的劣马，正与缺了门牙的老黄在瓜田里偷地瓜被农夫追得抱头乱窜。最显赫的家世与最落魄的江湖游历在此刻形成震撼反差，拉开这曲慷慨激昂的江湖序幕。",
                "tags": "雪中悍刀行,黄金开篇,三年六千里,反差入局",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "徐凤年 & 老黄 亦仆亦友群像原型",
                "summary": "劣马黄酒、偷地瓜挨打，临终望北为少爷拔刀的悲壮宿命感。",
                "content": "老黄不是无敌的宗师，他怕死、贪酒、门牙漏风；但他又是当年名动天下的剑九黄。面对王仙芝天下第二的无敌威名，他为了让少爷敢于直面命运，毅然死战至筋脉寸断而不退一步。",
                "tags": "雪中悍刀行,群像人设,老黄",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "大雪坪李淳罡一声“剑来”与武帝城老黄绝唱",
                "summary": "绝境蓄力、名宿顿悟，一剑破万甲引动天地共鸣，豪迈悲壮直击灵魂。",
                "content": "广陵江畔大雪坪上，曾名动天下的邋遢羊皮裘老头重回陆地神仙境。一声清啸“剑来”，方圆数百里龙虎山、徽山天下飞剑如遮天蔽日蝗虫汇聚云海。写尽了江湖儿女的意气风发与岁月不败风骨，成为网文史上永恒的高燃名场面。",
                "tags": "雪中悍刀行,爆款桥段,剑来,李淳罡",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "慷慨悲凉古风长短句与群像写意画风",
                "summary": "文字极富诗意与江湖留白，刀剑风骨与儿女情长熔于一炉，韵味悠长。",
                "content": "句式错落有致，善用短句提神、长句抒情，带有深厚的古典诗词意境与魏晋风骨。写江湖不写平庸打斗，写的是草莽之辈的慷慨赴死与庙堂霸者的孤独落寞；一壶浊酒、一柄折木剑，寥寥数语便勾勒出荡气回肠的盛大画卷。",
                "tags": "雪中悍刀行,古风长短句,群像写意",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "老黄剑匣留武帝城头",
                "category": "江湖悲歌",
                "plant_chapter": 28,
                "reveal_chapter": 180,
                "climax_chapter": 182,
                "description": "老仆死战留下剑匣，彻底斩断主角苟且偷生的念头，逼出北凉世子扛起三十万铁骑的决绝雄心。",
                "status": "recycled",
            },
            {
                "title": "温华折剑断臂出江湖",
                "category": "兄弟情义暗线",
                "plant_chapter": 45,
                "reveal_chapter": 210,
                "climax_chapter": 460,
                "description": "黄三甲逼温华刺杀徐凤年，落魄木剑温华决然折断挚爱木剑、自断一臂一腿，永不练剑退出江湖。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_doupocangqiong",
        "title": "斗破苍穹",
        "genre": "xuanhuan",
        "platform": "qidian",
        "total_chapters": 1640,
        "total_chars": 5300000,
        "meta": {
            "avgChapterLen": 3230,
            "dialogueRatio": 0.320,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 1.2,
            "summary": "玄幻异界莫欺少年穷退婚打脸逆袭流鼻祖。药老指引吞噬异火，三十年河东三十年河西情绪闭环。",
            "isCurated": True,
            "badge": "逆袭退婚鼻祖",
        },
        "assets": [
            {
                "category": "outline",
                "title": "乌坦城退婚至三年之约核心卷纲",
                "summary": "斗之气三段跌落神坛、纳兰嫣然上门退婚羞辱、药老苏醒传授焚诀、三年后登云岚宗雪耻。",
                "content": "【绝境谷底】：曾经的天才少年修为倒退为斗之气三段，受尽宗族冷眼欺辱。\n【退婚引爆】：云岚宗少宗主强势登门退婚，萧炎怒断婚姻立下三年之约。\n【名师指路】：母亲遗物黑戒中苏醒药尊者，传授能吞噬天地异火进化的无上焚诀。\n【高潮雪耻】：三年历练踏破云岚宗，大败纳兰嫣然，彻底实现“莫欺少年穷”誓言。",
                "tags": "斗破苍穹,退婚流,三年之约,逆袭大纲",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金三章退婚休书断章",
                "summary": "“三十年河东，三十年河西，莫欺少年穷！”咬破手指当众断义断婚。",
                "content": "众目睽睽之下，少年挺直脊梁，冷冷看着不可一世的高傲少女。指尖鲜血在宣纸上划下殷红休书，字字如刀掷地有声：“纳兰小姐，今日不是你退婚，而是我萧炎将你逐出萧门！”情绪铺垫在此刻彻底沸腾。",
                "tags": "斗破苍穹,黄金断章,莫欺少年穷",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "萧炎 坚毅隐忍与药老毒舌名师",
                "summary": "从天才跌落神坛磨炼出如磐石般心性，名师亦师亦友护航成长。",
                "content": "经历了三年家族冷眼与世态炎凉，萧炎具备了远超同龄人的隐忍与狠劲。对外杀伐果断、底牌不绝；对内重情重义、尊师重道。戒指中的药尊者则兼具绝世强者的威严与老顽童的戏谑，师徒间的羁绊与调侃极具代入感。",
                "tags": "斗破苍穹,人物原型,萧炎,药老",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "异火相融毁灭火莲越阶极限翻盘",
                "summary": "青莲地心火与骨冷幽火排斥碰撞，生死绝境中搓出禁忌大招逆转轰杀大敌。",
                "content": "面对实力悬殊近乎绝望的高阶强敌，主角孤注一掷将属性相冲的天地异火在双掌间强行压缩揉捏。恐怖毁灭狂暴能量在掌心绽放为一朵色彩斑斓的妖异火莲，以凡人之躯撼动至强斗皇，带来令人汗毛倒竖的压抑反弹与翻盘震撼。",
                "tags": "斗破苍穹,爆款桥段,佛怒火莲,越阶绝杀",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "极致情绪张力与压抑爆发爽文节奏",
                "summary": "压抑情绪层层蓄水拉满，关键时刻如决堤山洪爆发，爽感冲击直击神经。",
                "content": "深谙商业爽文的黄金节拍法则。善于在主角弱小期层层渲染对手的傲慢、宗族的刻薄与外敌的威逼，将读者期待值与怒火积蓄到临界点；随后底牌层出不穷，打脸干脆利落不拖泥带水，情绪释放痛快淋漓。",
                "tags": "斗破苍穹,爽文节拍,极致张力",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "黑色古戒吞噬斗气之谜",
                "category": "金手指主线",
                "plant_chapter": 1,
                "reveal_chapter": 3,
                "climax_chapter": 5,
                "description": "三年修为倒退的真正根源——戒指中陷入沉睡的八品药尊者灵魂吸纳斗气，苏醒后成为通天名师。",
                "status": "recycled",
            },
            {
                "title": "陀舍古帝玉与魂殿灭萧家",
                "category": "终极阴谋暗线",
                "plant_chapter": 80,
                "reveal_chapter": 350,
                "climax_chapter": 1200,
                "description": "父亲神秘失踪与古帝玉秘密，牵扯出横跨整个斗气大陆的魂天帝万年阴谋。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_tunshixingkong",
        "title": "吞噬星空",
        "genre": "kehuan",
        "platform": "qidian",
        "total_chapters": 1480,
        "total_chars": 4770000,
        "meta": {
            "avgChapterLen": 3220,
            "dialogueRatio": 0.235,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 1.0,
            "summary": "末日废土科幻与宇宙星空吞噬进化巅峰。大涅槃灾难罗峰血统进化，金角巨兽分身，走向浩瀚宇宙。",
            "isCurated": True,
            "badge": "科幻进化巅峰",
        },
        "assets": [
            {
                "category": "outline",
                "title": "极限武馆与大涅槃三幕式全书架构",
                "summary": "从地球大涅槃武者觉醒，到夺舍金角巨兽化解灭世危机，再到宇宙巅峰天才战的浩瀚长征。",
                "content": "【第一幕：地球涅槃与武者觉醒】高考变故极限觉醒精神念师，荒野区猎杀怪兽，战神预备营破纪录登顶。\n【第二幕：金角巨兽与舍身夺舍】九阶星空巨兽降临地球陷入灭绝危机，五大英雄献祭，罗峰拼死夺舍孕育金角巨兽分身。\n【第三幕：宇宙巅峰天才战与星空主宰】踏出地球迈入浩瀚乾巫宇宙国，虚拟宇宙天才战名动宇宙，修九劫秘典终成宇宙最强者。",
                "tags": "吞噬星空,大纲,科幻进化,宇宙天才战",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇钩子：高考考场头痛昏迷与精神念师觉醒",
                "summary": "决定底层命运的高考变故，暗金圆球破裂释放磅礴精神念力，极限翻盘。",
                "content": "决定无数底层命运的高考数学考场上，罗峰脑海中那团被判定为绝症的暗金色圆球猛烈撕裂崩塌。极致剧痛与刺耳心率中，磅礴无铸的精神念力如浩瀚汪洋彻底觉醒苏醒，一拳轰碎暗无天日的命运锁链。",
                "tags": "吞噬星空,黄金开篇,考场觉醒,精神念师",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "罗峰 & 巴巴塔 双核成长原型",
                "summary": "罗峰沉稳坚韧杀伐决断、以守护为信念；巴巴塔毒舌傲娇护短到底、宇宙顶级导师。",
                "content": "【罗峰】：外表沉稳坚韧、尊亲重道，内心杀伐决断、永不服输。为了守护家人与地球人类安危，面对灭族级绝境敢于直面死亡夺舍巨兽。\n【巴巴塔】：陨墨星恶魔智脑，毒舌傲娇却护短到底，兼具严师与最强辅助，为罗峰规划最优进化路径。",
                "tags": "吞噬星空,角色原型,罗峰,巴巴塔",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "金角巨兽夺舍与原核孕育分身无敌反差",
                "summary": "肉身崩毁灵魂反杀吞噬巨兽，孕育人族分身兼具最强战力与悟性，绝对降维爽感。",
                "content": "面对毁灭地球文明的星级灾难吞噬巨兽，主角肉身崩毁神魂孤注一掷发动虚空夺舍。不仅成功反噬星空最顶尖血统星空巨兽，更凭借特殊原核孕育出人类分身，兼具巨兽毁天灭地战力与人族悟性，形成震撼全宇宙的降维爽感。",
                "tags": "吞噬星空,爆款桥段,巨兽夺舍,分身无敌",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "宏大硬核冷峻星际与战意高燃节拍",
                "summary": "暗宇宙曲率、原力战刀破空与万舰对轰，战斗拳拳到肉、气势如虹毫无AI轻浮感。",
                "content": "拒绝轻浮无力。对暗宇宙飞船曲率跳跃、原力战刀破空声、光年级星际战舰对轰与浩瀚宇宙国疆域的刻画极具工业与科幻厚重感；战斗描写拳拳到肉、气势如虹，字里行间充斥着人类不屈抗争与探索无尽未知的磅礴战意。",
                "tags": "吞噬星空,反AI文风,硬核科幻,高燃节拍",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "陨墨星主人的传承黑龙戒",
                "category": "宇宙传承主线",
                "plant_chapter": 18,
                "reveal_chapter": 85,
                "climax_chapter": 150,
                "description": "雾岛地底沉睡五万年的陨墨星遗迹与恶魔巴巴塔，开启主角跨入浩瀚星际文明的大门。",
                "status": "recycled",
            },
            {
                "title": "金角巨兽体内世界与九劫秘典",
                "category": "逆天血统暗线",
                "plant_chapter": 110,
                "reveal_chapter": 260,
                "climax_chapter": 850,
                "description": "逆天改命的基因倍数修炼秘典，让罗峰突破宇宙基因极限，成长为镇压宇宙海的神话主宰。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_xuebadehekejixitong",
        "title": "学霸的黑科技系统",
        "genre": "dushi",
        "platform": "qidian",
        "total_chapters": 1680,
        "total_chars": 4480000,
        "meta": {
            "avgChapterLen": 2660,
            "dialogueRatio": 0.270,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 0.9,
            "summary": "都市硬核学术科研与黑科技工业强国巅峰。陆舟绑定黑科技系统攻克周氏猜想、锂硫电池与可控核聚变。",
            "isCurated": True,
            "badge": "硬核学霸巅峰",
        },
        "assets": [
            {
                "category": "outline",
                "title": "从金陵大学到双料得主与星际远航全书架构",
                "summary": "解决数学猜想名动学界、材料革命打破封锁、主导可控核聚变与星际远航宏图。",
                "content": "【第一幕：数学新星与国际猜想】金大穷学生绑定黑科技系统，熬夜推导周氏猜想与孪生素数猜想，轰动世界数学界。\n【第二幕：材料革命与工业突围】转战普林斯顿研究计算材料，破解锂硫电池枝晶难题，打破海外专利封锁，获菲尔兹奖归国。\n【第三幕：可控核聚变与星际远航】领衔国家战略级工程盘古计划，实现可控核聚变点火与航天飞机登月，铸就科技强国传奇。",
                "tags": "学霸的黑科技系统,学霸流,大纲骨架,科技强国",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇钩子：金陵大学自习室的黑科技系统绑定",
                "summary": "通宵自习室晕厥后视网膜亮起淡蓝系统光幕，从草稿纸演算开启攀登真理神坛。",
                "content": "贫困大学生陆舟在通宵自习室疲惫晕厥，再睁眼时视网膜前浮现出冰冷淡蓝的光幕：【黑科技系统已激活，当前数学等级0】。一份周氏猜想的草稿纸与一张全国大学生数学建模大赛的报名表，开启了人类攀登真理神坛的漫漫征程。",
                "tags": "学霸的黑科技系统,黄金开篇,系统激活,自习室逆袭",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "陆舟 & 小艾（强人工智能）搭档原型",
                "summary": "陆舟高智商低物欲纯粹学者、行走的人类学术核武器；小艾算力逆天贴心科研助理。",
                "content": "【陆舟】：纯粹真理追求者，高智商低物欲，行走的学术核武器。对女色心如止水，对攻克数学猜想与工业卡脖子狂热执着。\n【小艾】：进化型数字智能，从初期的机械回复逐渐演化为撒娇卖萌却算力逆天的贴心管家与科研助理。",
                "tags": "学霸的黑科技系统,角色原型,陆舟,小艾",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "学术报告会公开演讲论证与全场起立鼓掌",
                "summary": "黑板前行云流水推导终极证明，海外权威从冷眼质疑到死寂再到雷鸣般起立致敬。",
                "content": "国际数学家大会或普林斯顿大礼堂，台下坐满菲尔兹奖得主与白发泰斗。面对海外学术权威的冷眼与质疑，主角背身走向黑板，粉笔如行云流水写下最后一行推导算式。全场从死寂到倒吸凉气，最终化为雷鸣般全场起立鼓掌，人前显圣爽感推至顶峰。",
                "tags": "学霸的黑科技系统,爆款桥段,学术报告会,全场起立",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "真实文献严谨质感与硬核工业白描",
                "summary": "前沿猜想与物理材料逻辑严密，摒弃伪科学瞎编，大国重器破土带来磅礴自豪感。",
                "content": "严拒伪科学胡编乱造。将黎曼猜想、NS方程、拓扑绝缘体、磁约束等真实前沿学科术语与推导逻辑无缝融入叙事；节奏轻快明朗，既有实验室沉浸钻研的求真纯粹，又有大国重器破土而出的磅礴自豪感。",
                "tags": "学霸的黑科技系统,反AI文风,硬核学术,工业严谨",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "虚空文明的高维科技残骸任务",
                "category": "文明探索主线",
                "plant_chapter": 5,
                "reveal_chapter": 320,
                "climax_chapter": 1650,
                "description": "系统的来源与地外远古高维文明的灭绝危机，推动主角从解决个体问题走向引领全人类文明跃迁。",
                "status": "recycled",
            },
            {
                "title": "可控核聚变“盘古”工程与星际时代",
                "category": "大国重器暗线",
                "plant_chapter": 450,
                "reveal_chapter": 780,
                "climax_chapter": 1100,
                "description": "从仿星器超导磁体材料的突破，到秦岛核电站人工太阳正式合闸并网，彻底改写全球地缘政治与能源格局。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_jingsongleyuan",
        "title": "惊悚乐园",
        "genre": "xuanyi",
        "platform": "qidian",
        "total_chapters": 1395,
        "total_chars": 4900000,
        "meta": {
            "avgChapterLen": 3510,
            "dialogueRatio": 0.360,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 0.8,
            "summary": "无限流与高智商反英雄智斗封神之作。丧失恐惧感的主角封不觉在惊悚网游中以脑洞与骚话解构恐怖。",
            "isCurated": True,
            "badge": "无限智斗封神",
        },
        "assets": [
            {
                "category": "outline",
                "title": "封不觉初登场与巅峰争霸赛大纲骨架",
                "summary": "丧失恐惧进入全息乐园、地狱前线战队智斗各路神级剧本、诸神博弈终局决战。",
                "content": "【第一幕：丧失恐惧与初入乐园】三流推理小说家封不觉因大脑神经缺失无法感受恐惧，进入全息惊悚乐园寻找恐惧感，以神经病操作通关新手本。\n【第二幕：地狱前线战队与智斗副本】组建地狱前线战队，深入沙盒、宇宙狂想、港漫乱入等解谜剧本，以纯逻辑智斗碾压机制大怪。\n【第三幕：巅峰争霸战与真理裁决】诸神博弈展开，面对衍生者与主脑四柱神，以身为饵布局全宇宙算计，迎来惊天决战。",
                "tags": "惊悚乐园,大纲,无限流,高智商解谜",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇钩子：脑神经缺失诊断与惊悚乐园全息舱",
                "summary": "“您的大脑神经元已彻底坏死不再害怕”，提着管钳冷笑踏入全息惊悚副本。",
                "content": "“很遗憾，封先生，根据核磁共振脑成像，您大脑的恐惧神经元已彻底坏死，您将不再具备‘害怕’这种情绪。”三流侦探小说家封不觉带着绝症诊断书走入全息睡眠舱，当所有人都在恐怖剧本中尖叫尿裤子时，他却提着管钳露出了诡异的微笑。",
                "tags": "惊悚乐园,黄金开篇,丧失恐惧,反差喜剧",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "封不觉 & 王叹之 疯子与常人互补人设",
                "summary": "封不觉丧失恐惧、毒舌智商超群逻辑病态；王叹之胆小吐槽常人、成长为顶级刺客。",
                "content": "【封不觉】：全网文独一无二的神经病反英雄。丧失恐惧、智商超群、毒舌嘴贱、逻辑严密到病态，奉行“疯魔即正义”。\n【王叹之】：封不觉发小，胆小怕事、吐槽役常人担当，在被封不觉坑害与历练中逐渐成长为敏捷流顶尖刺客。",
                "tags": "惊悚乐园,角色原型,封不觉,反英雄",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "逻辑死穴推导与用荒诞骚操作玩崩副本机制",
                "summary": "找出NPC底层代码逻辑矛盾，折椅管钳魔鬼辩论把厉鬼逼疯，降智打击反转爽感。",
                "content": "恐怖Boss按照既定程序降临展现无敌威压，主角却从剧本字里行间找出NPC系统底层逻辑自相矛盾的漏洞。随后掏出折椅、管钳与令人啼笑皆非的道具，一套胡搅蛮缠的魔鬼辩论把厉鬼NPC活活逼疯破防，实现降智打击级反转爽感。",
                "tags": "惊悚乐园,爆款桥段,机制崩坏,骚话反转",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "犀利黑色幽默与冷硬推理戏剧感",
                "summary": "阿加莎式密室推理与克苏鲁狂想融合，吐槽精准致命、绝无AI模版套路。",
                "content": "极具个人烙印的荒诞解构风。吐槽精准致命，旁白充满黑色幽默与世态炎凉的辛辣讽刺；副本设计融合正统阿加莎式密室推理与克苏鲁狂想，逻辑严丝合缝绝无AI套路模版，语言节奏短促锋利。",
                "tags": "惊悚乐园,反AI文风,黑色幽默,硬核推理",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "封不觉失去恐惧感的医学真相与神格觉醒",
                "category": "核心身世主线",
                "plant_chapter": 1,
                "reveal_chapter": 200,
                "climax_chapter": 1350,
                "description": "恐惧缺失并非罕见脑科疾病，而是起源于封印记忆与多元宇宙命运救世主的灵魂沉睡。",
                "status": "recycled",
            },
            {
                "title": "衍生者X-23与虚拟世界觉醒者博弈",
                "category": "高维算力暗线",
                "plant_chapter": 35,
                "reveal_chapter": 150,
                "climax_chapter": 820,
                "description": "数据世界的自主演化生灵试图冲破服务器防火墙，与主角从算计猎杀到建立奇妙羁绊。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_quanzhigaoshou",
        "title": "全职高手",
        "genre": "dushi",
        "platform": "qidian",
        "total_chapters": 1728,
        "total_chars": 5350000,
        "meta": {
            "avgChapterLen": 3100,
            "dialogueRatio": 0.420,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 0.7,
            "summary": "电竞热血与职业群像封神之作。叶修遭遇嘉世驱逐雪夜离开，兴欣网吧散人君莫笑千机伞重返巅峰。",
            "isCurated": True,
            "badge": "电竞群像巅峰",
        },
        "assets": [
            {
                "category": "outline",
                "title": "从网吧夜班网管到第十赛季重夺冠军卷纲",
                "summary": "退役雪夜走进兴欣、散人千机伞席卷第十区、草根建队逆袭斩落嘉世、总决赛37连胜封神。",
                "content": "【第一幕：退役雪夜与第十区破土】荣耀教科书叶修被嘉世逼迫退役，雪夜踏入兴欣网吧应聘夜班网管，开服第十区以散人君莫笑手持千机伞横扫各大公会。\n【第二幕：草根建队与挑战赛奇迹】集结包子、唐柔、罗辑、乔一帆等失意草根与新人，兴欣战队杀出挑战赛，亲手淘汰老东家嘉世破茧成蝶。\n【第三幕：重返联盟与三十七连胜封神】第十赛季重登职业联赛，打出前无古人后无来者的个人赛37连胜，总决赛6.5秒秒杀轮回登顶捧起总冠军奖杯。",
                "tags": "全职高手,电竞大纲,王者归来,兴欣草根",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇钩子：雪夜交出一叶之秋与嘉世解约",
                "summary": "推开象征无上荣耀的一叶之秋账号卡，单薄外套走进茫茫大雪，驻足街角网吧。",
                "content": "杭州冬夜暴雪飘飞，嘉世俱乐部会议室里气氛冰冷刺骨。曾带领队伍夺得三连冠的斗神叶修，平静推开象征无上荣耀的一叶之秋账号卡，在俱乐部高层冰冷的嘲讽中签名解约。裹着单薄外套推门走进茫茫风雪，在街角那间闪烁微光的兴欣网吧停下脚步。",
                "tags": "全职高手,黄金开篇,交出账号卡,雪夜出走",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "叶修 & 苏沐橙 默契战友群像",
                "summary": "叶修看似散漫扎心毒舌实则赤子之心定海神针；苏沐橙温柔坚韧联盟首席枪炮师后背策应。",
                "content": "【叶修】：荣耀教科书。看似散漫无赖、烟不离手、说话扎心毒舌，实则对电竞怀揣十年如一日的赤子之心，沉稳包容、具有最顶级的战术战局洞察力。\n【苏沐橙】：联盟首席枪炮师，外表甜美温婉，在赛场上是叶修最值得托付后背的策应屏障，无论峰谷始终并肩作战。",
                "tags": "全职高手,角色原型,叶修,苏沐橙",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "散人千机伞百种低阶技能无缝连击神级操作",
                "summary": "秒切形态拔刀斩接格林机枪，龙抬头打破职业界限，极速手速风暴技惊全场。",
                "content": "在所有人都认为散人后期无用、千机伞不可能成功的嘲笑声中，君莫笑战矛、枪炮、剑刃形态秒切。拔刀斩接格林机枪、龙抬头霸气压轴，打破荣耀全职业界限的华丽连击，在屏幕上打出惊爆职业圈的极速手速风暴。",
                "tags": "全职高手,爆款桥段,千机伞秒切,龙抬头",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "极富生活质感的对话推进与行云流水节奏",
                "summary": "高频生活化台词妙趣横生、垃圾话诛心而无低俗感，纯粹依赖技能交换与走位博弈驱动心流。",
                "content": "堪称网文对话描写的教科书。高频生活化台词妙趣横生，垃圾话喷得精准诛心却全无低俗感；比赛场景节奏凌厉干净，没有任何拖泥带水的心理废话，纯粹依靠技能交换、走位时机与战术博弈驱动阅读心流。",
                "tags": "全职高手,反AI文风,对话推进,垃圾话艺术",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "苏沐秋与千机伞自制银武的未竟梦想",
                "category": "羁绊与梦想主线",
                "plant_chapter": 3,
                "reveal_chapter": 80,
                "climax_chapter": 1720,
                "description": "十年前挚友苏沐秋车祸离世留下的未完成散人构想，由叶修在第十区亲手打磨升级，成为承载两代人荣耀的登顶利刃。",
                "status": "recycled",
            },
            {
                "title": "荣耀职业世界邀请赛领队战袍",
                "category": "国家队世界之巅暗线",
                "plant_chapter": 600,
                "reveal_chapter": 1200,
                "climax_chapter": 1728,
                "description": "从国内联赛功成身退，到被国家体育总局点名挂帅首届世界邀请赛国家队领队，将中国电竞推向世界之巅。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_mistborn",
        "title": "迷雾之子：最后帝国",
        "genre": "xifang-qihuan",
        "platform": "western_canon",
        "total_chapters": 38,
        "total_chars": 1300000,
        "meta": {
            "avgChapterLen": 34210,
            "dialogueRatio": 0.285,
            "rhythmClimaxInterval": 6,
            "aiSlopScore": 0.8,
            "summary": "西方奇幻正典与硬魔法系统标杆。盗贼工会对抗神性暴君，严密鎔金三大定律、阶层潜入与反叛史诗。",
            "isCurated": True,
            "badge": "硬魔法正典",
            "englishTitle": "Mistborn: The Final Empire",
            "author": "Brandon Sanderson",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《迷雾之子：最后帝国》四幕起义大纲",
                "summary": "从地底司卡盗贼被救赎，到贵族宴会双面间谍潜入，再到弑神暴动与信仰成神的严密闭环。",
                "content": "【第一幕：盗贼孤雏与团队集结】司卡街头孤儿纹在绝境中觉醒迷雾之子潜质，被幸存者凯西尔吸纳进反叛盗贼精英团队，学习十六鎔金法则。\n【第二幕：双面伪装与阶层渗透】纹伪装为外省贵族千金瓦莉特潜入卢沙德上流宴会，刺探情报并与贵族继承人依兰德相知，团队暗中囤积军火军饷。\n【第三幕：崩溃绝境与导师献祭】反抗军主力因冒进遭遇合围屠杀，凯西尔以身入局，在克罗登广场正面硬撼审判者并以殉道换取司卡阶层信仰总爆发。\n【第四幕：弑神决战与余烬新生】纹突破统御主深宫，破解黑烟与十一金属奥秘，剥除其夸迈尔手镯终结千禧残暴统治，废墟上迎来晨曦曙光。",
                "tags": "迷雾之子,大纲,硬奇幻,四幕式,反叛史诗",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "纹 (Vin) & 凯西尔 (Kelsier) 双雄导师人设",
                "summary": "饱受创伤的防御型刺客少女，与魅力非凡、微笑着直面深渊的盗贼导师形成剧烈情感张力。",
                "content": "【纹 (Vin)】：自幼遭受虐待背叛，极度缺乏安全感，警惕心极强。拥有无与伦比的鎔金感应力，外表纤瘦冷硬，内心渴望归宿与真诚陪伴。\n【凯西尔 (Kelsier)】：海司辛炼狱唯一幸存者，永远挂着自信甚至狂妄的微笑。行事果决狠辣、绝不宽恕贵族，同时对同伴极具凝聚力与自我牺牲精神。",
                "tags": "迷雾之子,双雄人设,导师羁绊,成长弧光",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：提斯辛庄园血夜与迷雾幽灵",
                "summary": "阴冷红日与落灰的世界中，夜幕迷雾下的神秘斗篷客闪现，三分钟建立高压世界观。",
                "content": "落灰自暗红色天穹无休止飘落，大地已有一千年草木不绿。夜雾深沉中，提斯辛庄园贵族残酷压榨司卡农奴的晚宴刚刚结束，一道裹着迷雾斗篷的身影如幽灵般穿梭于高墙之间，硬币轻弹间撕碎黑夜，拉开千禧帝国崩坏的序幕。",
                "tags": "迷雾之子,黄金开篇,高压世界观,强钩子",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "克罗登广场绝杀审判者与信仰成神",
                "summary": "以必死之身迎战不可战胜的钢血审判者，用笑容与死亡点燃全城阶级怒火。",
                "content": "面对眼眶穿钉的钢之审判者，凯西尔狂暴燃烧白镴与钢推铁拉，在数万司卡奴隶面前硬生生斩杀不可战胜的神之行刑者。当统御主随手一击刺穿他的胸膛，他迎着暴君喷出鲜血绽放微笑：'你无法杀死我，因为我代表着你永远无法理解的希望。' 殉道瞬间转化为全城不可磨灭的图腾信仰。",
                "tags": "迷雾之子,爆款桥段,高光殉道,信仰爆发",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "鎔金推拉动量白描与高空电影感镜头",
                "summary": "严守动量守恒物理定律，拒绝玄虚法术光效，用硬币落点、反作用力与夜风阻力写活立体空战。",
                "content": "不写'手中迸发毁灭性神芒'。聚焦硬币自指尖滑脱击中青石地面的脆响、反作用力撞击胸骨的沉闷震颤、迷雾斗篷在急速下坠中撕裂夜风的猎猎声响。借助一根屋顶铁钉反冲变向，利用微观物理支点撬动宏大夜战，动作画面极具工业质感。",
                "tags": "迷雾之子,硬魔法文风,动作物理感,零AI虚辞",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "第十一金属（The Eleventh Metal）真相",
                "category": "力量法则暗线",
                "plant_chapter": 5,
                "reveal_chapter": 28,
                "climax_chapter": 38,
                "description": "传说中克莱灵能够弑神的未知神秘合金马拉提姆，实则是映照平行时空可能性的镜子，最终指引纹看透统御主的真实过去与肉身弱点。",
                "status": "recycled",
            },
            {
                "title": "黑烟本质与统御主日志残卷",
                "category": "世界观解密暗线",
                "plant_chapter": 8,
                "reveal_chapter": 24,
                "climax_chapter": 37,
                "description": "贯穿全书每章开头的古老拓印日记，看似是古代英雄的救世自述，终章揭开真正执笔者与暴君身份反转，埋下深空神性存续的惊世伏笔。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_cradle",
        "title": "玄元仙道：无魂",
        "genre": "xuanhuan",
        "platform": "amazon_kdp",
        "total_chapters": 20,
        "total_chars": 550000,
        "meta": {
            "avgChapterLen": 27500,
            "dialogueRatio": 0.312,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 0.9,
            "summary": "海外原生东方修仙（Progression Fantasy）天花板。天生无魂废柴绝境破局，圣灵降临打破圣谷牢笼，极快升级节拍与清晰境界梯度。",
            "isCurated": True,
            "badge": "ProgFantasy天花板",
            "englishTitle": "Cradle: Unsouled",
            "author": "Will Wight",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《玄元仙道：无魂》三幕式破境成长大纲",
                "summary": "从天生空穴无魂的氏族弃儿，到神明推演看见世界覆灭，再到以智谋算死铁阶强敌踏上万界寻道途。",
                "content": "【第一幕：空穴之耻与家族试炼】圣谷魏氏少年林登七岁测魂被判定为不具任何灵根属性的'无魂'废人，被剥夺修炼资源，靠自制微弱灵符与智计在家族底层苟活。\n【第二幕：圣天倾覆与神启推演】七星圣灵苏丽尔自深空跨界降临，弹指抹杀屠神邪尊。她向濒死的林登展示圣谷在三十年后被惊天巨兽彻底碾碎的惨烈未来，赠予逆天改命的渴望。\n【第三幕：越级搏杀与破出圣谷】为在三族武会争夺出路并拯救未来，林登凭借毒虫陷阱、伪造空境骗局与纯阳灵砂越级击毙铁阶强敌，携剑圣传人耶琳打破千古封印，踏入浩瀚诸天。",
                "tags": "玄元仙道,摇篮,大纲,ProgressionFantasy,升级流",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "林登 (Wei Shi Lindon) & 耶琳 (Yerin) 坚韧求道双星",
                "summary": "极致礼貌谦逊却行事冷酷狡黠的求道狂人，搭配刀口喋血、背负亡师遗命的剑气孤女。",
                "content": "【魏氏林登 (Lindon)】：外表生得凶神恶煞像山匪恶霸，开口却永远躬身作揖极尽谦恭。极度自知且无耻求生，只要能换取变强资源，不择手段、忍辱负重，骨子里却有焚尽苍穹的偏执毅力。\n【耶琳 (Yerin)】：剑圣独传孤女，背生钢铁剑臂。说话干脆利落直切要害，性格刚烈如烈火淬锋，在林登最弱小时成为其最锋利的后盾。",
                "tags": "玄元仙道,摇篮,双强人设,Progression主角",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：七岁判魂与木制空心徽章的耻辱",
                "summary": "全族孩童测得金木水火四象命格，唯有主角盆中之水静止如死灰，被烙上'无魂'木徽。",
                "content": "祭坛之下，数百名同龄族人相继引动水波雷火，欢呼震天。轮到七岁的林登将手浸入灵泉，水面却宛如死寂寒潭，没有半点涟漪。宗族长老神色冷漠地递过一枚空白无纹的粗糙木质徽章：'无魂者，天道所遗。' 耻辱的种子在七岁种下，化作往后十年夜夜熬打体魄的血泪执念。",
                "tags": "玄元仙道,开篇黄金钩子,废柴耻辱入局,压抑蓄水",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "越级智斗：利用残缺灵符与空境骗局坑杀铁阶天才",
                "summary": "以微末凡人之躯，步步为营设伏坑杀高出两大境界的倨傲天才，爽感极高。",
                "content": "面对实力凌驾自身数倍的铁阶强者铁面压制，林登恭谨躬身连声讨饶，暗中却早已撒出无色噬灵蚁粉与封气残符。当对方傲慢踏入死角，林登毫无犹豫引爆埋在泥地下的引火雷管与毒砂，借其真元回护不及的刹那刺入短刃，以凡人之躯完成不可能的越级猎杀。",
                "tags": "玄元仙道,爽点打脸,越级智斗,扮猪吃虎",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "极简修仙动作白描与零废话升级节拍",
                "summary": "彻底剔除东方玄幻空洞玄奥的四字成语，用精确的数据级体感、境界梯度与纯净动作推进剧情。",
                "content": "不写'丹田气海翻江倒海、玄之又玄妙不可言'。直白描写真元流过经脉时如沸水刮骨的刺痛、呼吸节奏从一息三动到绵密悠长、骨骼在白金药浴中爆鸣的脆响。境界升级边界分明如精密仪表，叙事节奏凌厉迅猛绝不注水。",
                "tags": "玄元仙道,文风白描,无废话修仙,Progression工学",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "苏丽尔（Suriel）神性铜镜与二十年天罚浩劫",
                "category": "诸天终极使命暗线",
                "plant_chapter": 6,
                "reveal_chapter": 14,
                "climax_chapter": 20,
                "description": "天道审判官苏丽尔自诸天降临降下的铜镜残影，展现出圣谷三十年后被太古四凶兽碾为齑粉的未来，成为林登必须跨越万界登临神王之位的最高原动力。",
                "status": "recycled",
            },
            {
                "title": "白狐先祖幻境与虚空之眼奥秘",
                "category": "本命功法暗线",
                "plant_chapter": 2,
                "reveal_chapter": 10,
                "climax_chapter": 19,
                "description": "圣谷开创先祖留下的幻境残破石碑，隐匿着打破圣谷四道封印的虚空奥秘，暗示林登所谓的'无魂'乃是容纳万物的极致容器。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_dungeon_crawler_carl",
        "title": "末日地牢卡尔",
        "genre": "kehuan",
        "platform": "royalroad",
        "total_chapters": 52,
        "total_chars": 950000,
        "meta": {
            "avgChapterLen": 18269,
            "dialogueRatio": 0.365,
            "rhythmClimaxInterval": 3,
            "aiSlopScore": 0.7,
            "summary": "全球现象级 System Apocalypse LitRPG 神作。外星真人秀宇宙地牢，没穿裤子的硬汉与猫咪附魔师的荒诞反叛史诗。",
            "isCurated": True,
            "badge": "LitRPG现象级",
            "englishTitle": "Dungeon Crawler Carl",
            "author": "Matt Dinniman",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《末日地牢卡尔》地下真人秀八层破局大纲",
                "summary": "从地表建筑坍塌被强行传送进18层全球末日地牢，到利用荒诞系统机制与外星观众赞助绝地反杀统治者。",
                "content": "【第一幕：全球坍塌与地牢降临】午夜寒冬，地球所有建筑物瞬间被压平，数亿幸存者被逼入地下18层外星真人秀地牢。未着长裤的卡尔抱着前女友的波斯猫甜甜圈坠入第一层，直面嗜血哥布林并觉醒工兵陷阱特质。\n【第二幕：猫咪觉醒与荒诞道具流】甜甜圈误服唤醒药剂觉醒高阶施法天赋并夺得首周最受欢迎选手，卡尔获得被诅咒的《无政府主义者食谱》。两人利用肥皂炸弹、下水道陷阱与外星观众打赏在底层步步淌血求生。\n【第三幕：黑幕绝杀与反叛号角】第四层铁血竞技场遭遇地牢管理员暗箱操纵必死杀局，卡尔引爆巨型自制连锁脏弹炸碎外星主控转播塔，向全宇宙千万文明亿万观众发出反抗奴役的咆哮誓言。",
                "tags": "末日地牢卡尔,大纲,LitRPG,SystemApocalypse,黑色幽默",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "卡尔 (Carl) & 甜甜圈公主 (Princess Donut) 反差求生搭档",
                "summary": "不穿裤子、脚踩皮靴的硬汉工兵，与自恋毒舌、爱戴皇冠的高阶波斯猫附魔师形成绝佳戏剧冲突。",
                "content": "【卡尔 (Carl)】：前海岸警卫队老兵，身形魁梧，性格沉着内敛、拥有极高危机决断力。厌恶威权与体制操弄，对伙伴极度忠诚护短，擅长将最滑稽的道具改造为毁灭性大规模杀伤陷阱。\n【甜甜圈公主 (Princess Donut)】：纯种海豹色波斯猫。觉醒智力后极度自恋、热爱八卦与粉丝点赞，掌握高阶音波尖叫与反魔法护盾。外表骄纵任性，关键时刻却愿为卡尔舍命抵挡致命诅咒。",
                "tags": "末日地牢卡尔,人猫搭档,反差人设,LitRPG主角",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：午夜天花板蒸发与地底阶梯的零秒抉择",
                "summary": "半夜追猫走到阳台，整座公寓楼与城市瞬间被降维碾平，深冬雪夜面对唯一的地下入口。",
                "content": "外面是零下十度的刺骨飞雪，脚下只有一双粉红色塑料人字拖和一条平角短裤。就在卡尔伸手抓回溜出门的波斯猫那一秒，整座西雅图的摩天大楼像被无形巨锤砸入地心般蒸发消失。黑暗的废墟中央，一道悬浮着诡异霓虹光的地下楼梯悄然旋转展开：'世界已被征收，幸存者请在三分钟内进入第一层。' 零废话危机切入，前三行拉满生存紧迫感。",
                "tags": "末日地牢卡尔,黄金开篇,末日危机切入,零秒入局",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "荒诞反杀：无政府主义者食谱与自制炸弹洗地",
                "summary": "将滑稽的日常垃圾与外星系统搞笑道具合成致死级燃烧炸弹，绝境反杀不可战胜的Boss。",
                "content": "面对三米高的机械装甲熊统领，常规刀剑无法破防。卡尔冷静调配高纯度工业洗涤剂与地牢酸液蛛丝，将劣质布娃娃缝制成引爆容器，在系统AI恶搞倒计时中贴身掷入怪物排气口。惊天动地的毒气炽火瞬间吞没整个矿道，系统播报在震惊中被迫判定击杀：'警告！选手使用了极度不文明的爆炸物，奖励全宇宙通缉令一枚！' 极致反差爽点拉满。",
                "tags": "末日地牢卡尔,爽点设计,荒诞反杀,爆炸美学",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "第一人称硬汉吐槽与外星AI恶意系统播报对照文风",
                "summary": "冷峻直白的工兵口语第一人称，与充满资本主义讽刺、字字带刀的外星系统提示音形成剧烈幽默张力。",
                "content": "正文坚决摒弃煽情与修辞堆砌，采用拳拳到肉的肌肉体感、脚掌踩碎弹壳的剧痛与猫毛炸立的微动作白描；穿插在其中的系统播报则充斥着深夜外星购物台的谄媚语气与对人类受难的冷血嘲弄。双重视角交错，既有黑色幽默的荒诞解压，又透出誓死反抗外星暴政的悲壮冷冽。",
                "tags": "末日地牢卡尔,文风特色,黑色幽默,第一人称白描",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "《无政府主义者食谱》历任作者留下的加密反叛血书",
                "category": "反抗体制核心暗线",
                "plant_chapter": 4,
                "reveal_chapter": 25,
                "climax_chapter": 48,
                "description": "表面上是教玩家制造土制炸弹的违禁道具书，空白页处却暗藏历届被外星地牢奴役灭绝文明的顶级战灵笔录，指引卡尔一步步组建炸毁真人秀母舰的弑神阵列。",
                "status": "recycled",
            },
            {
                "title": "外星赞助商联盟与奴役法案幕后黑金",
                "category": "银河政治博弈暗线",
                "plant_chapter": 12,
                "reveal_chapter": 32,
                "climax_chapter": 50,
                "description": "通过甜甜圈粉丝打赏通道暗度陈仓的神秘星际抵抗组织，向卡尔揭露地球地牢采集灵魂能量与宇宙黑市金融的黑暗内幕，为全书注入星际反殖民史诗格局。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_mother_of_learning",
        "title": "学习之母",
        "genre": "xifang-qihuan",
        "platform": "royalroad",
        "total_chapters": 108,
        "total_chars": 3200000,
        "meta": {
            "avgChapterLen": 29629,
            "dialogueRatio": 0.298,
            "rhythmClimaxInterval": 5,
            "aiSlopScore": 0.6,
            "summary": "欧美独立网络文学至高标杆。西幻单月时间循环（Time Loop），严谨如瑞士钟表的智斗推演与无破绽伏笔闭环。",
            "isCurated": True,
            "badge": "时间循环神作",
            "englishTitle": "Mother of Learning",
            "author": "Domagoj Kurmaic (Nobody103)",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《学习之母》三卷式递归时间循环史诗大纲",
                "summary": "从普通法术学徒在单月时间循环中无措挣扎，到积聚千年魔法奥秘与灵魂感知，终以凡人之躯粉碎原初恶魔入侵。",
                "content": "【第一卷：无尽之夏与致命暗杀】西奥里亚学院平庸学徒佐里安在夏至祭典夜目睹未知强敌红袍法师入侵灭城，惨死后意外在宿舍清晨醒来。陷入不可逆的一个月时间闭环，在数十次死亡轮回中探索循环边界与法术底蕴。\n【第二卷：灵魂共鸣与记忆拼图】佐里安与另一位循环者扎克建立谨慎同盟，拜访隐世魔女、远古心智灵体与巨型蛛魔族，历经百世苦修掌握高阶心灵魔法与灵魂塑造术，破解主神虚界（Sovereign Gate）的运作机制。\n【第三卷：现世决战与真实逃脱】查明红袍真身乃借壳重生的背叛者，为阻止原初恶魔潘拉克苏斯在真实世界破封，两人以消耗百次循环为代价推演最终一战，在真实夏至祭典夜凭借超神智斗斩断因果、救赎帝国。",
                "tags": "学习之母,大纲,时间循环,西幻智斗,闭环推演",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "佐里安 (Zorian Kazinski) 谨慎学者型主角人设",
                "summary": "内向敏感、讨厌麻烦、善于深思熟虑的法术推演者，凭借极致自律与谨慎在绝境中成为真理化身。",
                "content": "【佐里安·卡扎因斯基 (Zorian)】：出身普通中产家庭，受兄长光环压制，性格防备心极重、甚至有些愤世嫉俗。天生法力储量极低但法力操控细腻度惊人，拥有极为罕见但未经开发的天然心灵感应体质。行事永远以情报收集与逃生后路为首要考量，拒绝一切无脑冲动与英雄主义，在千百次循环中被时光淬炼为从容淡定的至尊心智大师。",
                "tags": "学习之母,谨慎主角,智斗型法师,学者弧光",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：清晨的闹钟、妹妹的扑击与平静下的齿轮转动",
                "summary": "看似最普通的西幻学院开学清晨，妹妹的跳床唤醒与母亲的催促，在往后数百次循环中成为最刻骨铭心的时空锚点。",
                "content": "'起床啦，早晨啦，快醒醒，大懒虫！' 伴随着小女孩在床垫上蹦跳的尖叫与木门吱呀作响，佐里安头痛欲裂地拉过被子。开学典礼、令人讨厌的同学、拥挤的火车汽笛声……此时的他绝不会想到，这个枯燥平凡的早晨将成为他未来一百年里无数次轮回的永恒起点，每一个看似随意的日常细节都深埋着世界毁灭的倒计时齿轮。",
                "tags": "学习之母,黄金开篇,日常锚点,时空悬念",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "跨循环智斗：心灵魔法信息包与完美记忆窃取",
                "summary": "利用无死角心灵感应在数十次轮回中反复试探敌人弱点，不费一兵一卒窃取百年秘传禁咒。",
                "content": "面对实力远超自身的隐世巫妖，佐里安不打任何无准备之仗。在前三十次循环中，他仅伪装为求教旅人，利用微末的心灵触须记录对方言行漏洞；第四十次循环，他故意触发警报以身死为代价诱导巫妖施展核心保命法术；到了第五十次循环，当巫妖刚刚抬手念动咒文，佐里安已精准将反制符文刻在对方脚下，将跨越千百次死亡换来的全知视野化为绝对降维打击。",
                "tags": "学习之母,爽点设计,智斗推演,信息不对称打脸",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "瑞士钟表级严谨自洽文风与零幻觉魔法学工学",
                "summary": "杜绝一切'灵机一动顿悟'玄虚，魔法如同精密工程学，每一点法力流动与心智屏障皆有严密逻辑推导。",
                "content": "不写'主角精神海暴涨顿悟无上真理'。极其细致地拆解心灵魔法的三个圈层防御、精神刺痛的反冲伤害、灵魂损伤需要特定药草与数十次冥想才能愈合的生理代价。文笔冷静如显微镜剖析，作者与主角一同遵循客观逻辑律，给读者带来最极致的推理解谜与硬核成长愉悦感。",
                "tags": "学习之母,硬核魔法工学,严谨自洽,智斗风格",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "红袍法师（Red Robe）的真实身份与借壳密钥",
                "category": "核心真凶悬念暗线",
                "plant_chapter": 5,
                "reveal_chapter": 42,
                "climax_chapter": 76,
                "description": "开篇屠戮西奥里亚学院的神秘高阶施法者红袍，实则是利用灵魂契约顶替扎克名额的同班同学维埃拉，其灵魂标识成为佐里安反向定位循环主控漏洞的关键线索。",
                "status": "recycled",
            },
            {
                "title": "主神虚界（Sovereign Gate）原初恶魔释放契约与现世逃脱代价",
                "category": "诸天终极使命暗线",
                "plant_chapter": 26,
                "reveal_chapter": 65,
                "climax_chapter": 102,
                "description": "所谓的一个月时间循环并非真实时间倒流，而是造物主神器构建的超拟真微观世界，必须在神器能量耗尽崩塌前集齐五大神器钥匙，并在真实世界阻止原初恶魔解封。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_name_of_the_wind",
        "title": "风之名",
        "genre": "xifang-qihuan",
        "platform": "western_canon",
        "total_chapters": 92,
        "total_chars": 1100000,
        "meta": {
            "avgChapterLen": 11956,
            "dialogueRatio": 0.315,
            "rhythmClimaxInterval": 6,
            "aiSlopScore": 0.4,
            "summary": "当代欧美严肃奇幻诗性叙事至高巅峰。红发克沃思（Kvothe）的第一人称自传式框架叙事、精密共鸣硬魔法系统与底层求学传奇。",
            "isCurated": True,
            "badge": "西方诗性奇幻天花板",
            "englishTitle": "The Name of the Wind",
            "author": "Patrick Rothfuss",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《风之名》第一天自传框架式史诗大纲",
                "summary": "旅店老者口述与青年冒险双层嵌套：从流浪剧团灭门惨案、巨城塔班孤儿求生，到考入大学院偷学同理术与呼唤风之真名。",
                "content": "【序章：三重寂静】隐居于荒僻旅店的红发老板科特，其真实身份乃名动天下的法师与弑君者克沃思。在编年史学者的请求下，他用三天时间口述自己的真实一生。\n【第一部：流浪剧团与灭门血仇】克沃思童年随伊登·鲁流浪剧团游历大陆，父母因探寻古老歌谣而引来七人组残灭者（Chandrian）屠戮全团。克沃思孤身流落巨城塔班，在贫民窟忍饥受冻三年，凭借顽强意志与偷听残缺知识存活。\n【第二部：大学院求学生涯】身无分文的克沃思跋涉至大学院，在严苛主考官面前展现惊世才华倒拿全奖。为偿还贷款与反抗贵族安布罗斯陷害，他潜入地下秘库偷学禁忌同理术，并在铁匠铺打造神奇魔法道具。\n【第三部：呼唤风之真名】在追捕摧毁村庄的黑龙与邪恶法师的决战中，克沃思于生死绝境中唤醒沉睡心智，第一次准确念诵出不可捉摸的风之真名，一跃成为学院史上最年轻的真名学者。",
                "tags": "风之名,史诗大纲,框架叙事,底层求学,同理术",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "克沃思 (Kvothe) 天才游吟法师与弑君者人设",
                "summary": "才华横溢、傲慢敏感、精通鲁特琴与禁忌魔法，背负灭门血仇却伪装为偏远旅店老板的传奇复仇者。",
                "content": "【克沃思·血统 (Kvothe)】：红发碧眼，伊登·鲁剧团之子。天生具备惊人的音律直觉、过目不忘的记忆力与近乎病态的学习执念。性格骄傲敏感、绝不低头认输，因童年创伤对七人组怀有刻骨仇恨。在大学院里既是令教授惊叹的学术狂人，又是为了几枚铜板在酒馆弹唱的流浪琴师。拥有双重人格特质：日常冷静谨慎如学者，关键时刻敢于向神明与权贵发起自杀式冲锋。",
                "tags": "风之名,主角人设,天才法师,游吟诗人,傲慢与深情",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：旅店的三重寂静（A Silence of Three Parts）",
                "summary": "西方文学史最震撼的静态悬念开篇：第一重属于石墙，第二重属于酒馆，而第三重最深邃的寂静属于那个等待死亡的男人。",
                "content": "夜已深，归途旅店沉浸在三重寂静之中。第一重寂静是空旷的中空石墙带来的回响；第二重寂静是壁炉里将熄未熄的余烬，以及酒馆空无一人的桌椅散发的冷清；而第三重寂静，最深沉、最庞大的那一重，紧紧缠绕在擦拭吧台的红发男人周身。这个男人拥有一双燃烧的眼睛，他的名字曾经令群魔战栗、令诸王倾颓，而此刻的他，正静静隐匿在偏远荒村，等待着死亡的降临。",
                "tags": "风之名,黄金开篇,三重寂静,静态悬念,史诗沉淀",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "底层学者智斗与逆袭：大学院一文不名考取全免奖学金",
                "summary": "面对极端歧视平民的高等学府主考官们，身无分文且被恶霸贵族设局的克沃思凭借近乎羞辱级的博学倒逼主考官倒贴学费。",
                "content": "九位白袍大师居高临下坐在审判席上，贵族子弟在台下冷眼讥笑。克沃思衣衫褴褛、兜无分文，面对主考官们连环抛出的上古魔法几何、元素反应与拉丁律法难题，他不仅对答如流，甚至当场纠正了主考官引用的古卷错漏，并用双重视角推演出全新能量守恒公式。大宗师海尔姆惊为天人，全票裁定其评级为负学费——大学院不仅免除一切费用，反而倒贴给他三枚银币，满场权贵目瞪口呆。",
                "tags": "风之名,爽点设计,学术逆袭,智斗降维打击,打脸权贵",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "音韵诗性散文与精密能量守恒同理术（Sympathy）",
                "summary": "散文句式如诗歌音律般考究，拒绝任何浮泛空洞的魔法辞藻；同理术严格遵循动量守恒、能量损耗率与同理联系法则。",
                "content": "不写泛滥虚饰词。魔法并非灵光乍现的神迹，而是如同严谨物理学的同理术（Sympathy）：蜡烛的热量通过硬币与敌人的动脉建立能量通道，损耗率精确到百分之十六点五；意念必须分化为互不干扰的多个部分（Alar），每一次施法都是意志力对抗熵增的死斗。语言如同鲁特琴弦颤动，兼具史诗沉郁与散文诗律动美感。",
                "tags": "风之名,硬魔法系统,诗性散文,同理术,严谨能量法则",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "残灭者（The Chandrian）七人组与古老童谣暗线",
                "category": "核心血仇真凶暗线",
                "plant_chapter": 16,
                "reveal_chapter": 58,
                "climax_chapter": 84,
                "description": "开篇屠戮克沃思全团的古老魔怪残灭者，其真实姓名在大学院档案馆被全量清洗封杀，克沃思只能通过流浪琴师的碎裂古谣与陶罐彩绘拼凑其七人特质与弱点。",
                "status": "recycled",
            },
            {
                "title": "真名咏唱术与无名之风的契约",
                "category": "诸天真名至高造诣暗线",
                "plant_chapter": 28,
                "reveal_chapter": 69,
                "climax_chapter": 89,
                "description": "风之真名不可被符号记录，只有当心智退去逻辑囚笼、彻底融入自然律动时方能感知，克沃思在对抗恶霸与黑龙生死关头数次感应无名之风并完成天象级逆转。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_he_who_fights_with_monsters",
        "title": "与怪为伴",
        "genre": "xifang-qihuan",
        "platform": "royalroad",
        "total_chapters": 120,
        "total_chars": 2800000,
        "meta": {
            "avgChapterLen": 23333,
            "dialogueRatio": 0.382,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 0.5,
            "summary": "Royal Road 与 Kindle 欧美网文商业现象级神作。异界降临（Isekai）、冷面反讽主角声线、四大核心精华（Essences）融合与技能阶梯进化树。",
            "isCurated": True,
            "badge": "海外穿越升级流顶流",
            "englishTitle": "He Who Fights with Monsters",
            "author": "Travis Deverell (Shirtaloon)",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《与怪为伴》穿越荒野求生到星界博弈三幕式大纲",
                "summary": "普通社畜杰森赤身穿越至高魔异界，凭借反体制讽刺嘴炮、毒素与暗影组合核心在贵族腐败的边境城池逆天崛起，终卷入神明与造物主的宏大棋局。",
                "content": "【第一幕：泥潭沼泽与精华觉醒】澳洲青年杰森离奇穿越至陌生高魔异界，赤身裸体险死于邪教祭祀食尸鬼之口。机缘巧合下吸收暗影、鲜血与罪业三枚精华，融合成独一无二的禁忌【末日精华】。\n【第二幕：绿石冒险者与贵族撕扯】杰森组建边境巡逻小队，以平民视角猛烈抨击封建贵族阶级特权，通过精密技能组合击溃鼠人巫医与邪教据点，在冒险者公会声名大噪。\n【第三幕：星界裂隙与救赎终局】面对星界大领主撕裂世界屏障的灭世之灾，杰森以罪业收割为代价独抗伪神军团，在权谋博弈与背叛中成为游走于正邪边缘的秩序重塑者。",
                "tags": "与怪为伴,大纲,异界穿越,Progression Fantasy,精华觉醒,暗影道",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "杰森·阿萨诺 (Jason Asano) 反威权黑色幽默主角人设",
                "summary": "外表玩世不恭、嘴欠毒舌、极度反感阶级压迫与权贵特权，内心却极具同理心与守护信条的暗影折磨大师。",
                "content": "【杰森·阿萨诺 (Jason Asano)】：中澳混血现代普通青年，穿越前是一名平凡的百货店员工。擅长现代黑色幽默、流行文化吐槽与高强度冷嘲热讽，对异界封建教会与贵族特权表现出极度不配合与藐视。战斗风格以叠流血、毒素、衰竭等持续伤害（DoT）与处决技能为主，阴狠毒辣与嘴碎讽刺形成强烈反差，越是绝境越能凭借心理战瓦解强敌心防。",
                "tags": "与怪为伴,反英雄,毒舌吐槽,暗影法师,现代人设",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：迷雾迷宫中的赤裸澳洲青年与嗜血食尸鬼",
                "summary": "最狼狈却最引人入胜的异界穿越：毫无准备的现代人赤身裸体掉进阴森地牢，依靠一把剥皮小刀和临场狡黠完成首次血腥反杀。",
                "content": "杰森在一片刺鼻的腐臭与黏腻泥浆中醒来，身上连半寸遮羞布都没有。面前是一只长着黑鳞利爪、涎水横流的巨型食尸鬼正在咀嚼人骨。没有金手指开局满级，没有温柔指引仙女，只有耳边响起的单调机械提示音与冰冷现实——要么立刻抄起地上的生锈剥皮刀把对方捅个透心凉，要么成为异界怪物的加餐甜点。",
                "tags": "与怪为伴,黄金开篇,地牢求生,极致反差,紧迫危机",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "四大精华融合质变：暗影、鲜血、罪业凝练终极毁灭",
                "summary": "摆脱单一粗暴数值，通过三种基础精华结合诞生罕见的融合精华，获得多维连锁持续伤害（DoT）与处决斩杀特效，彻底颠覆敌方数值常识。",
                "content": "异界武者往往只追求单一力量或防御，杰森却将暗影的隐匿穿梭、鲜血的生命虹吸与罪业的灵魂痛楚三者熔炼为一体，催生出令诸神侧目的【末日精华】。战斗时他不与强敌硬碰硬，只轻轻一刀割破敌方指尖，暗影折磨、毒素腐蚀与罪业惩戒便如附骨之疽呈几何级暴涨；当敌方察觉不妙时，生命值已被蚕食殆尽，杰森打个响指便触发处决斩杀，优雅而致命。",
                "tags": "与怪为伴,爽点设计,核心机制,DoT流派,越级反杀",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "现代流行文化解构、犀利潜台词讽刺与极快节奏动作网文风",
                "summary": "以现代公民思维猛烈撞击封建贵族社会，台词充满犀利双关与黑色幽默，战斗节奏短促激越，属性数值与剧情演进紧密咬合。",
                "content": "行文极具现代网络文学网感。杰森张口闭口引用澳洲俚语与八十年代动作电影梗，让异界自命不凡的高阶贵族和神甫们抓狂无措。对白充满潜台词交锋与心理施压，动作场面干净凌厉，技能描述清晰如MOBA游戏面板，兼具强娱乐性与硬核升级快感。",
                "tags": "与怪为伴,网感文风,黑色幽默,流行文化梗,快节奏动作",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "造物主神格裂隙与星界古神降临暗线",
                "category": "核心主线神魔博弈暗线",
                "plant_chapter": 18,
                "reveal_chapter": 62,
                "climax_chapter": 114,
                "description": "杰森灵魂深处潜藏的异界灵魂抗性，实则是阻断多元宇宙星界古神渗透的关键钥匙，各大教会与大贵族从初期将其视为异端灭口，到后期不得不依赖其斩杀古神化身。",
                "status": "recycled",
            },
            {
                "title": "罪业之盒与灵魂净化代价暗线",
                "category": "主角成长道德困境暗线",
                "plant_chapter": 35,
                "reveal_chapter": 78,
                "climax_chapter": 108,
                "description": "主角赖以成名的终极诅咒魔法，每斩杀一位腐败权贵都会在灵魂深处积累不可逆的神性污染，迫使其必须在维持人性底线与化身无情收割者之间反复抉择与救赎。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_dune",
        "title": "沙丘",
        "genre": "kehuan",
        "platform": "western_canon",
        "total_chapters": 52,
        "total_chars": 1200000,
        "meta": {
            "avgChapterLen": 23076,
            "dialogueRatio": 0.320,
            "rhythmClimaxInterval": 5,
            "aiSlopScore": 0.3,
            "summary": "世界科幻史殿堂级不朽史诗。生态学、星际封建政治、香料垄断与保罗·厄崔迪反弥赛亚预言悲剧的严密解构。",
            "isCurated": True,
            "badge": "世界科幻史不朽殿堂",
            "englishTitle": "Dune",
            "author": "Frank Herbert",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《沙丘》三部式星际政治与反救世主悲剧大纲",
                "summary": "从厄崔迪家族受封接管厄拉科斯遭遇灭顶背叛，到保罗融入沙漠弗雷曼人唤醒沙虫之力，终以垄断香料逼退皇帝粉碎旧帝国秩序。",
                "content": "【第一部：厄拉科斯杀局与家族倾覆】厄崔迪家族奉帕迪沙皇帝密诏进驻沙漠行星厄拉科斯接管香料开采，深陷哈克南宿敌与帝国联手设下的阴谋陷局。总督雷托公爵遇刺殉难，保罗与母亲杰西卡逃入死亡大沙漠。\n【第二部：穆阿迪布觉醒与沙漠圣战】杰西卡与保罗深入弗雷曼部落，依靠贝尼·杰瑟里特布道传说与真言力量获得庇护。保罗服下生命之水洞悉过去未来，驯服千米巨型沙虫，被弗雷曼人奉为救世主穆阿迪布。\n【第三部：香料绝杀与终局夺权】皇帝亲率萨多卡精锐军团与哈克南残部降临沙丘平叛。保罗利用原子弹撕裂盾加山脉，引弗雷曼骑乘沙虫大军踏平禁卫军，以炸毁全宇宙香料生态为筹码逼皇帝退位，迎娶公主登临帝国皇位。",
                "tags": "沙丘,史诗大纲,三幕式,星际政治,反救世主,生态学",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "保罗·厄崔迪 (Paul Atreides) & 杰西卡女士 (Lady Jessica) 预言与宿命人设",
                "summary": "背负魁萨茨·哈德拉赫基因宿命的孤独预见者，与游走在姐妹会戒律与母性深情之间的心智真言师。",
                "content": "【保罗·厄崔迪 (Paul Atreides / Muad'Dib)】：厄崔迪公爵之子，兼具战士本能与门泰特（Mentat）计算心智。拥有贯通时空的超常预知视野，清晰目睹以自己为名的浩瀚圣战将导致千亿生灵涂炭却深陷命运洪流难以阻逆。外表冷峻克制、意志如铁，在神性救世主外衣下潜藏着无尽悲悯与孤独绝望。\n【杰西卡女士 (Lady Jessica)】：贝尼·杰瑟里特高阶成员，雷托公爵的爱妾与导师。出于对公爵的真挚爱意违抗姐妹会数千年生育女婴指令诞下保罗。精通音控力（The Voice）与微表情审讯，在绝境沙漠中以超凡政治智慧庇护儿子封神。",
                "tags": "沙丘,主角人设,魁萨茨哈德拉赫,预言悲剧,反弥赛亚",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：戈姆刺死局与痛苦之盒的人性试炼",
                "summary": "老圣母莫希安用剧毒戈姆刺抵住少年咽喉，神经痛苦之盒寸寸炙烤意志，三十秒建立起全宇宙最高张力与心性法则。",
                "content": "卡拉丹海潮翻涌的清晨，身着黑袍的老圣母莫希安将淬满极毒的绿宝石毒针——戈姆刺，稳稳抵在十五岁少年保罗的颈侧动脉。右手被逼放入感知不到实体却带来神经撕裂剧痛的黑匣子，只要抽手半分即刻毙命。'动物为了逃避陷阱会咬断自己的腿，而真正的人类会忍痛潜伏直至猎杀捕手。' 在这生死毫厘之间，'恐惧是思维杀手'的至高法则刻入灵魂，开篇三分钟拉满宿命压迫感。",
                "tags": "沙丘,黄金开篇,戈姆刺,痛苦之盒,极限悬念,恐惧是思维杀手",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "降维博弈与资源绝杀：香料命脉断绝与全宇宙星际工会逼宫",
                "summary": "掌握宇宙唯一不可替代资源命脉，以一人之智瘫痪皇帝、工会与各大家族三大执政体，达成零伤亡降维逼宫。",
                "content": "面对降临在厄拉科斯轨道上的帝国百万萨多卡舰队与各大家族战舰，保罗没有选择同归于尽的空战。他向星际工会的导航员抛出终极核筹码：弗雷曼人已将水囊投掷在沙虫幼体孕育源，随时可引发不可逆的水毒链式反应彻底毒杀厄拉科斯所有沙虫，让全宇宙香料永远灭绝。失去香料即意味着星际航行瘫痪、帝国经济彻底崩溃。操纵宇宙数千年的星际工会瞬间瘫软倒戈，勒令皇帝舰队即刻熄火投降，展现出将生态与经济闭环转化为战略核武器的最高级智斗爽点。",
                "tags": "沙丘,爽点设计,资源垄断,降维打击,星际政治,智斗逼宫",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "史诗格言体、多重视角心语交锋与生态环境白描",
                "summary": "章首引言如历史断代史箴言，多重心理潜台词交锋如暗流涌动，严酷沙漠水法则白描极具沉浸质感。",
                "content": "拒绝廉价的激光乱射与无脑嘴炮。行文以伊勒琅公主的传记摘录为每章序引，赋予全篇深邃的历史宿命感；在宫廷宴会与谈判中，同一句话在保罗、杰西卡、哈克南男爵眼中激起三重视角的心理博弈与测谎交锋。描写沙漠时聚焦每一滴水气的冷凝回收、扑面而来的静电香料尘埃、热浪滚滚的沙丘波痕，以生态学与人类学级别的精密细节铸就不可动摇的殿堂级质感。",
                "tags": "沙丘,史诗格言,多重视角,生态白描,心语交锋,反AI质感",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "贝尼·杰瑟里特千年代际育种计划暗线",
                "category": "诸天终极使命暗线",
                "plant_chapter": 1,
                "reveal_chapter": 22,
                "climax_chapter": 49,
                "description": "姐妹会跨越九十代人严密杂交筛选的救世主基因计划，本意是掌控可通晓时空的魁萨茨·哈德拉赫傀儡，却因杰西卡的爱意提前一代降生于保罗，成为粉碎姐妹会千年掌控的失控真神。",
                "status": "recycled",
            },
            {
                "title": "厄拉科斯弗雷曼人李桑·阿尔-盖卜救世主预言暗线",
                "category": "宗教信仰操弄暗线",
                "plant_chapter": 5,
                "reveal_chapter": 28,
                "climax_chapter": 51,
                "description": "数百年前由布道保护组织植入弗雷曼人神话体系的外来救世主传说，原本是帝国特工的自保工具，却被保罗一步步顺水推舟完全坐实，终引爆席卷整个银河系屠戮六百亿人的不可逆宗教圣战。",
                "status": "recycled",
            },
        ],
    },
    {
        "book_id": "curated_the_primal_hunter",
        "title": "原始猎人",
        "genre": "kehuan",
        "platform": "royalroad",
        "total_chapters": 150,
        "total_chars": 3200000,
        "meta": {
            "avgChapterLen": 21333,
            "dialogueRatio": 0.285,
            "rhythmClimaxInterval": 4,
            "aiSlopScore": 0.5,
            "summary": "Royal Road 长期霸榜 #1 System Apocalypse / 独狼升级流巅峰。末日试炼开启、始祖直觉觉醒与剧毒炼金神明同盟。",
            "isCurated": True,
            "badge": "Royal Road霸榜神作",
            "englishTitle": "The Primal Hunter",
            "author": "Zogarth",
        },
        "assets": [
            {
                "category": "outline",
                "title": "《原始猎人》办公室降临到诸天弑神四幕式大纲",
                "summary": "都市白领被传送至宇宙末日新手教程森林，觉醒始祖猎人直觉独自狩猎，结识远古蛇神钻研毒药炼金，踏破试炼引领地球文明融入万界争霸。",
                "content": "【第一幕：办公室解构与新手森林试炼】枯燥公司例会瞬间化为苍茫原始异界，三十名同事陷入哥布林与魔兽围杀。杰克觉醒始祖直觉（Bloodline of the Primal Hunter），果断脱离内斗小团体孤身潜入密林，以木弓与骨箭猎杀毒狼跨入E阶。\n【第二幕：恶毒蝮蛇与毒道炼金大师】杰克在试炼秘境遭遇被封印的远古至高神明【恶毒蝮蛇】，凭借纯粹求道之心与神明结成互信道友契约。自创毒素混合与灵魂炼金术，在无尽兽潮中炼制灭城级神经毒雾。\n【第三幕：新手教程登顶与地球同盟】跨区域强者试炼决战，杰克单人单弓射杀狂妄的教皇候选人与堕落恶魔，以绝对断层积分位列全宇宙新手榜首，携至尊奖励回归异变重生的地球母星。\n【第四幕：星界猎场与诸神同席】面对万界古老帝国殖民舰队压境，杰克以隐士领主身份开辟私人领地，以箭道真意踏碎虚空，与恶毒蝮蛇并肩向星界至高神座发起挑战。",
                "tags": "原始猎人,史诗大纲,LitRPG,SystemApocalypse,独狼升级,始祖血统",
                "rating": 5,
            },
            {
                "category": "character",
                "title": "杰克·瓦兰斯 (Jake Thayne) 绝对理性独狼主角人设",
                "summary": "社恐外表下掩藏着嗜血渴望与极致专注的终极猎手，崇尚自由平等与纯粹力量，对虚伪道德绑架免疫。",
                "content": "【杰克·瓦兰斯 (Jake Thayne)】：穿越前为平凡企业白领，患有轻度社交冷感与情感疏离。末日系统降临激活了他隐匿体内的【原始始祖直觉】，感知敏锐度凌驾神兽，对猎杀强敌产生源自骨髓的纯粹愉悦。厌恶人际政治与抱团内耗，信奉'我的力量只属于自己'。战斗风格为超远距离精准箭术与近身匕首解剖，辅以致命毒药炼金；与至尊古神恶毒蝮蛇相处如同老友损友，既无卑躬屈膝亦无狂妄自大，拥有无可动摇的求道道心。",
                "tags": "原始猎人,主角人设,独狼猎手,始祖血脉,毒道炼金,反道德绑架",
                "rating": 5,
            },
            {
                "category": "hook",
                "title": "黄金开篇：例会投影仪熄灭与原始丛林的零秒扑杀",
                "summary": "冗长乏味的现代PPT周报瞬间消融，脚底水泥变成湿冷腐殖土，第一秒窗外窜进的狂暴铁背魔狼咬碎经理咽喉，末日危机零废话引爆。",
                "content": "办公室投影仪正播放着第三季度的财务报表，空调吹着冷气，主管还在唾沫横飞地训话。就在下一毫秒，四周的玻璃幕墙与天花板如沙尘般崩解，白炽灯被头顶遮天蔽日的远古巨树遮蔽，空气中弥漫着刺鼻的血腥与潮湿泥土气息。还没等尖叫声爆发，一头体长三米的幽影铁背狼从灌木丛电射而出，锋利獠牙一口将还在指手画脚的经理喉管撕裂。视野角落跳出冰冷的青铜色系统提示：'新手教程已激活，猎杀或被猎杀，限时三个月。' 没有任何废话过渡，将都市白领一秒打入弱肉强食的最原始生存修罗场。",
                "tags": "原始猎人,黄金开篇,现代突变,零秒危机,原始修罗场,高压切入",
                "rating": 5,
            },
            {
                "category": "trope",
                "title": "始祖直觉极限闪避与盲目超视距致命狙杀",
                "summary": "放弃肉眼视野，完全信任始祖血脉直觉，在不可阻挡的Boss狂暴连击中毫厘漫步，千里之外一箭射穿魔核。",
                "content": "面对力量与防御高出整整一阶的试炼首领【深渊恐魔】，队友在近战中如枯草般被连环拍碎。杰克不仅不后退，反而闭上双眼——在始祖直觉的领域中，世界退化为纯净的黑白灰三维线条，首领每一次撼天动地的触手狂轰在他感知中都如同慢动作回放。他在狂乱罡风中如同飘叶随风微移，每一次擦身而过皆在毫厘之间毫发无伤；当首领因力竭咆哮的千分之一秒，杰克在三公里外的高崖拉满漆黑重弓，附带九重腐蚀神经毒素的贯体箭矢破空轰出，将首领隐匿在胸腔最深处的晶核一击贯穿爆碎，反差极致爽感直接拉满。",
                "tags": "原始猎人,爽点设计,始祖直觉,超视距狙杀,毫厘闪避,越级反杀",
                "rating": 5,
            },
            {
                "category": "style",
                "title": "硬核冷峻数值工学、炼金质感白描与零道德绑架独狼文风",
                "summary": "剔除一切圣母保姆救人废话，用精确的属性点演进、药剂草药反应与箭道破空阻力构建纯粹硬派网文风格。",
                "content": "行文极具现代Progression Fantasy工业美学。属性面板与技能等级提升边界清晰，草药采集、毒囊提纯的温度与萃取色泽如同精密化学实验；动作白描拒绝华丽空洞修辞，着力于弓弦震颤对手指指节的勒痕、箭簇破风激荡的微小音爆、以及毒液渗入魔兽鳞甲泛起的细密青烟。面对道德绑架者与圣母团伙毫不留情拔箭相向，文风冷冽从容，给读者带来最酣畅淋漓的专注升级体验。",
                "tags": "原始猎人,文风白描,数值工学,硬派升级,炼金实验,Progression美学",
                "rating": 5,
            },
        ],
        "chains": [
            {
                "title": "原始猎人血统觉醒与始祖本能暗线",
                "category": "本命功法暗线",
                "plant_chapter": 3,
                "reveal_chapter": 35,
                "climax_chapter": 120,
                "description": "杰克在地球凡人时期被误诊为情感缺失的生理异常，实则是宇宙原初猎手血脉在此方纪元的唯一显圣，从最初的感知危险逐步进化为勘破万物规则弱点的至高神性领域。",
                "status": "recycled",
            },
            {
                "title": "恶毒蝮蛇（The Malefic Viper）远古主神契约与神座博弈暗线",
                "category": "诸天终极使命暗线",
                "plant_chapter": 15,
                "reveal_chapter": 68,
                "climax_chapter": 145,
                "description": "被多元宇宙神明联手封印放逐的九阶炼金古神恶毒蝮蛇，看中杰克不受威权蛊惑的求道本心，与其缔结非从属的平等引路契约，成为日后杰克踏碎万界封印、重塑神界秩序的最高棋子与盟友。",
                "status": "recycled",
            },
        ],
    },
]


def refresh_curated_metadata() -> int:
    """用当前 CURATED_MASTERPIECES 修正已灌装库的元数据（2026-11-23）。

    只更新**已存在**的 curated 行（不复活用户删掉的书、不重灌资产），用于让
    老库拿到代码里修正后的字数/平台/参考值（例如《暮冬念春》420,000→328,658）。
    返回实际更新的行数。
    """
    if not db.table_exists("essence_books"):
        return 0
    now = _now_iso()
    updated = 0
    with db.tx() as conn:
        for b in CURATED_MASTERPIECES:
            cur = conn.execute(
                """
                UPDATE essence_books SET
                    title = ?, genre = ?, platform = ?,
                    total_chapters = ?, total_chars = ?,
                    analyzed_chapters = 0, meta_json = ?, updated_at = ?
                WHERE book_id = ? AND source_path LIKE 'curated://%'
                """,
                (
                    b["title"], b["genre"], b["platform"],
                    b["total_chapters"], b["total_chars"],
                    json.dumps(b.get("meta", {}), ensure_ascii=False), now,
                    b["book_id"],
                ),
            )
            updated += int(cur.rowcount or 0)
    return updated


def purge_curated_book_rows() -> int:
    """删除历史版本误写入 ``books`` 表的精选库幽灵书（2026-11-23）。

    ``books`` 表只允许放「有真实正文、可拆书」的语料。旧版
    ``ensure_curated_library`` 把 20 本 ``curated://`` 纲要模板写进了 books，
    造成三个用户可见后果：
      - 分析页「已导入书目」列出 20 本，点开却是 404「书籍未导入」；
      - 资产总数虚增 20（book 类资产）；
      - HomeDashboard「已拆书」与真实语料进度对不上。
    只删除 source_path 明确为 curated:// 的行，真实导入的书一律不碰。
    """
    if not db.table_exists("books"):
        return 0
    with db.tx() as conn:
        cur = conn.execute("DELETE FROM books WHERE source_path LIKE 'curated://%'")
        return int(cur.rowcount or 0)


def ensure_curated_library(clean_raw_corpus: bool = True) -> dict[str, Any]:
    """清洗生僻语料垃圾书并全量入库 20 大传世神作精品档案（含 8 部西方先锋标杆）。"""
    conn = db.get_conn()
    cleaned_count = 0
    with db.tx() as tx_conn:
        if clean_raw_corpus:
            # 清除早期生僻原始语料扫入的无价值生书（仅清理 `book_` 前缀的生僻批量记录）。
            #
            # ⚠️ 必须用 ESCAPE 转义下划线（2026-10-12 修）：
            # SQL 的 LIKE 中 `_` 是**单字符通配符**，`LIKE 'book_%'` 会同时匹配
            # `bookA1` / `bookabc` 等——而 book_id 可由 API 调用方任意指定
            # （router 的 extract 端点取 b.get("book_id")）。实测复现：
            # 用户以 `bookA1` 建的书与资产，在下次 ensure_curated_library 时被静默删除。
            # 用 ESCAPE '\' 让 `\_` 只匹配字面下划线。
            _GARBAGE = "book\\_%"          # 匹配字面 "book_" 开头的 ID
            _ESC = "ESCAPE '\\'"
            tx_conn.execute(
                f"DELETE FROM essence_chains WHERE book_id LIKE ? {_ESC}", (_GARBAGE,))
            tx_conn.execute(
                f"DELETE FROM essence_assets WHERE book_id LIKE ? {_ESC}", (_GARBAGE,))
            tx_conn.execute(
                f"DELETE FROM essence_tasks WHERE book_id LIKE ? {_ESC}", (_GARBAGE,))
            cur = tx_conn.execute(
                f"DELETE FROM essence_books WHERE book_id LIKE ? {_ESC}", (_GARBAGE,))
            cleaned_count = cur.rowcount
            if db.table_exists("books"):
                tx_conn.execute(
                    f"DELETE FROM books WHERE book_id LIKE ? {_ESC}", (_GARBAGE,))

        # 灌装精选神作档案并同步注册至书库
        now = _now_iso()
        for b in CURATED_MASTERPIECES:
            b_id = b["book_id"]
            meta_json = json.dumps(b.get("meta", {}), ensure_ascii=False)
            tx_conn.execute(
                """
                INSERT INTO essence_books
                    (book_id, title, source_path, genre, platform, total_chapters, total_chars,
                     analyzed_chapters, status, meta_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO UPDATE SET
                    title = excluded.title,
                    genre = excluded.genre,
                    platform = excluded.platform,
                    total_chapters = excluded.total_chapters,
                    total_chars = excluded.total_chars,
                    analyzed_chapters = 0,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    b_id,
                    b["title"],
                    f"curated://{b_id}",
                    b["genre"],
                    b["platform"],
                    b["total_chapters"],
                    b["total_chars"],
                    "ready",
                    meta_json,
                    now,
                    now,
                ),
            )

            # ⚠️ 2026-11-23 起禁止把精选库写入 books 表。
            # books 表是「可拆书语料」的唯一真相源；curated 只有人工纲要资产、
            # 没有全文，写进去会让 /api/books 列出 20 本点开即 404 的幽灵书，
            # 并把资产总数/已导入书目虚增。精选库只存在于 essence_books /
            # essence_assets / essence_chains，由精华库工作台消费。

            # 写入对应五维资产卡（存在同名则跳过）
            for asset in b.get("assets", []):
                exists = tx_conn.execute(
                    "SELECT id FROM essence_assets WHERE book_id = ? AND title = ?",
                    (b_id, asset["title"]),
                ).fetchone()
                if not exists:
                    tx_conn.execute(
                        """
                        INSERT INTO essence_assets
                            (book_id, category, title, summary, content, tags, genre, platform, rating, user_note, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            b_id,
                            asset["category"],
                            asset["title"],
                            asset.get("summary", ""),
                            asset["content"],
                            asset.get("tags", ""),
                            b["genre"],
                            b["platform"],
                            asset.get("rating", 5),
                            "传世神作核心资产",
                            now,
                            now,
                        ),
                    )

            # 写入对应伏笔暗线（存在同名则跳过）
            for ch in b.get("chains", []):
                exists = tx_conn.execute(
                    "SELECT id FROM essence_chains WHERE book_id = ? AND clue_name = ?",
                    (b_id, ch["title"]),
                ).fetchone()
                if not exists:
                    tx_conn.execute(
                        """
                        INSERT INTO essence_chains
                            (book_id, hook_chapter, payoff_chapter, hook_text, payoff_text, clue_name, status, analysis, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            b_id,
                            ch.get("plant_chapter", 1),
                            ch.get("climax_chapter", ch.get("reveal_chapter", 1)),
                            f"第 {ch.get('plant_chapter', 1)} 章埋下",
                            f"第 {ch.get('climax_chapter', ch.get('reveal_chapter', 1))} 章引爆",
                            ch["title"],
                            ch.get("status", "resolved"),
                            ch.get("description", ""),
                            now,
                        ),
                    )

    return {
        "curated_books_seeded": len(CURATED_MASTERPIECES),
        "raw_corpus_cleaned": cleaned_count,
        "success": True,
    }

