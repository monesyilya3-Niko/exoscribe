"""HTTP 服务入口：起 ThreadingHTTPServer、挂路由、静态托管、SSE、优雅停机。

新增（W09）：单实例锁 + 常驻入口（``python -m gui.server``）+ 优雅关闭刷盘。
"""
from __future__ import annotations

import gzip
import hmac
import json
import mimetypes
import os
import queue
import re
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from novel_core import admin, auto_backup, config, db, services, text_access

# 直接执行兼容：`python3 gui/server.py`（不走 `python -m gui.server`）时，
# 脚本目录是 gui/ 而非仓库根，手动把仓库根加入 sys.path；-m 方式下已存在则 no-op。
from . import router

#: 是否把每条 HTTP 访问记录以 INFO 落盘。默认关闭（降为 DEBUG），
#: 需要排查访问链路时设 NOVEL_LAB_ACCESS_LOG=1。
_ACCESS_LOG_ENABLED = os.environ.get("NOVEL_LAB_ACCESS_LOG", "").strip() in ("1", "true", "yes")
from novel_core.logging_setup import get_logger, setup_logging
from novel_core.services import ServiceError
from novel_core.services import unique_corpus_path as _unique_corpus_path
from novel_core.sse import broker

_log = get_logger("server")

# 访问日志里必须脱敏的查询参数。这些值本身就是凭据：
# - `auth`：NOVEL_LAB_TOKEN 的查询参数形式；
# - `handshake`：桌面端 main.js 用 `/?handshake=<token>` 把身份握手令牌交给前端，
#   这条 GET 请求行会被下面的访问日志原样记录；
# - `handshake_token`：EventSource 发不了自定义头，SSE 只能把同一个令牌放查询串。
# 令牌一旦落进 gui.log，读到日志的人就等于拿到桌面版的调用凭据。
_SENSITIVE_QUERY_RE = re.compile(r"([?&])(auth|handshake_token|handshake)=([^ \r\n&]*)", re.I)


def _mask_sensitive_query(line: str) -> str:
    """把请求行里的敏感查询参数值替换成 ``***``，保留参数名与其它参数。"""
    return _SENSITIVE_QUERY_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}=***", line)


#: 服务发现文件（与 novel_cli.discovery 同一约定）。
SERVICE_FILE_NAME = "service.json"


def _service_file_path() -> Path:
    return config.STATE_ROOT / SERVICE_FILE_NAME


def write_service_file(host: str, port: int, *, token: str,
                       token_required: bool, managed_by: str = "") -> Path:
    """把定位信息写进 ``<数据根>/service.json``，供 ``novel`` CLI 自动发现。

    2026-12-01：桌面端此前**从不写**这个文件（只有 ``novel serve`` 写），而
    「Agent 接入」面板却让用户去跑 ``novel health`` —— 安装版上必然「未找到服务
    描述文件」。这里与 CLI 的 ``write_service`` 保持同一份字段契约，并额外带上
    Agent 令牌（CLI 读取后作为 ``X-Auth-Token`` 发送）。
    """
    path = _service_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from novel_core import __version__ as core_version
    except Exception:  # noqa: BLE001
        core_version = ""
    managed = (
        managed_by
        or os.environ.get("EXOSCRIBE_MANAGED_BY")
        or os.environ.get("NOVEL_LAB_MANAGED_BY")
        or "server"
    ).strip()
    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": int(port),
        "token_required": bool(token_required),
        "token": token,
        "auth_header": "X-Auth-Token",
        "managed_by": managed,
        "started_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "version": core_version,
    }
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)  # 原子替换，避免 CLI 读到半个文件
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def clear_service_file() -> None:
    path = _service_file_path()
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                pid = raw.get("pid")
                if (
                    isinstance(pid, int)
                    and not isinstance(pid, bool)
                    and pid > 0
                    and pid != os.getpid()
                    and _pid_is_alive(pid)
                ):
                    return
    except (OSError, ValueError, TypeError):
        pass
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _stop_signal_path(pid: int | None = None) -> Path:
    target = os.getpid() if pid is None else int(pid)
    return config.STATE_ROOT / f".stop.{target}"


def announce_initial_password(initial_pw: str) -> Path | None:
    """把管理员初始密码交到用户手上；成功返回指引文件路径，写不进去返回 None。

    密码只写进数据目录下的指引文件（改密后由 admin.change_password 自动删除），
    **不进日志**：gui.log 会随轮转长期留存，写进去等于把凭据另存一份没人负责清理的副本。
    只有指引文件写不出来时才退回日志——那时它是唯一还能把密码交付出去的通道。
    """
    hint_fp = config.STATE_ROOT / admin.ADMIN_HINT_FILE_NAME
    hint_text = "\n".join([
        "管理员初始账号",
        "================",
        "用户名：admin",
        "初始密码：" + initial_pw,
        "（该密码仅生成一次）",
        "",
        "操作：用上面的账号密码登录管理后台，立即修改密码。",
        "修改成功后本文件会被自动删除；也可手动删除。",
        "数据目录：" + str(config.STATE_ROOT),
        "",
    ]) + "\n"
    _log.warning("=" * 60)
    try:
        # STATE_ROOT 在极端时序下可能还没建出来，这里自己兜底而不是假设启动顺序。
        hint_fp.parent.mkdir(parents=True, exist_ok=True)
        hint_fp.write_text(hint_text, encoding="utf-8")
    except OSError as exc:
        _log.warning("写入初始密码指引文件失败: %s", exc)
        # 指引文件写不出来时，日志是唯一还能把密码交出去的路径，只能在此破例。
        _log.warning("管理员初始账号已创建：用户名 admin / 初始密码 %s", initial_pw)
        _log.warning("=" * 60)
        return None
    _log.warning("管理员初始账号已创建：用户名 admin（初始密码见数据目录下的 %s，改密后自动删除）",
                 admin.ADMIN_HINT_FILE_NAME)
    _log.warning("请立即登录管理后台修改密码（该密码仅显示一次）。")
    _log.warning("=" * 60)
    return hint_fp


def _safe_upload_filename(name: str) -> str:
    """上传文件名安全检查：去目录、去非法字符、仅允许正文扩展名。

    2026-11-04：此前硬编码只收 ``.txt``，而导入侧（``text_access.TEXT_SUFFIXES``）
    接受 ``.md``——用户把一个 .md 稿子拖进上传区会被这里拦掉，走「路径导入」却能过，
    同一个文件两种结果。改为复用同一定义，避免第三处口径。

    2026-11-05：补 Windows 非法字符与保留设备名。实测 ``a|b.txt`` /
    ``a?b.txt`` / ``nul.txt`` / ``CON.txt`` 都能过校验，然后落盘时 OSError
    → 500「内部错误，请稍后重试」，用户以为程序坏了，其实是文件名问题。
    """
    base = Path(name).name.strip()
    base = re.sub(r'[\x00-\x1f\x7f/\\]', "_", base)
    if not base or base in (".", ".."):
        raise ServiceError("文件名非法", 400)
    if Path(base).suffix.lower() not in text_access.TEXT_SUFFIXES:
        raise ServiceError(
            f"仅支持 {' / '.join(sorted(text_access.TEXT_SUFFIXES))} 导入", 400)
    # Windows 非法字符：不能静默替换（用户上传 a|b.txt 后得到 ab.txt，
    # 会以为文件内容出错），必须明确拒绝并说明。
    bad = sorted(set(Path(base).stem) & text_access.WIN_ILLEGAL_CHARS)
    if bad:
        raise ServiceError(
            f"文件名含非法字符 {' '.join(bad)}（Windows 不允许），请重命名后重试", 400)
    # Windows 保留设备名：CON / NUL 等无论扩展名是什么都建不出来。
    if Path(base).stem.upper() in text_access.WIN_RESERVED_NAMES:
        raise ServiceError(
            f"文件名「{Path(base).stem}」是 Windows 保留名，请重命名后重试", 400)
    # B8：限制文件名长度（200 字符），超长时 400 拒绝，避免 book_id 过长
    # 导致 gui_state 文件名超限（ext4 255 字节 / Windows MAX_PATH）。
    if len(base) > 200:
        raise ServiceError("文件名过长（最多 200 字符）", 400)
    return base


def _parse_upload_batch_size(value: str | None) -> int | None:
    """上传表单的 batch_size：缺省走服务端默认；非法值 400（不透传成 500）。"""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if not value.isdigit() or int(value) <= 0:
        raise ServiceError("batch_size 必须为正整数", 400)
    return int(value)


class _Handler(BaseHTTPRequestHandler):
    """请求处理器：API 路由 + SSE + 静态文件。"""

    server_version = "novel-lab-gui/1.0"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------------
    def _get_cookie(self, name: str) -> str | None:
        """从 Cookie 请求头解析单个 cookie 值。"""
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == name:
                return unquote(v.strip())
        return None

    def _check_auth(self) -> bool:
        """鉴权总闸。

        /api/admin/* 走管理员会话（Cookie），其中 /api/admin/login 豁免
        （有独立的登录频率限制）；其余 /api/* 走既有的 NOVEL_LAB_TOKEN 机制。
        Electron 模式（handshake_token 非空）额外要求 /api/* 携带正确的
        X-Handshake-Token 头，防止端口被抢占后伪造 /api/overview。
        """
        path = unquote(urlparse(self.path).path)
        if path == "/api/admin/login":
            return True
        # 身份握手（Electron 模式）：/api/* 必须携带正确的握手 token。
        # 静态文件（/）豁免，前端 HTML 加载不需要 token。
        # EventSource（SSE）发不了自定义头，/api/events 允许经 ?handshake_token=
        # 查询参数传递（与 X-Handshake-Token 头等效，hmac 常量时间比对）。
        handshake = getattr(self.server, "handshake_token", None)
        if handshake and (path == "/api" or path.startswith("/api/")):
            supplied = self.headers.get("X-Handshake-Token", "")
            if not supplied and path == "/api/events":
                qs = parse_qs(urlparse(self.path).query)
                supplied = (qs.get("handshake_token") or [""])[0]
            ok = bool(supplied) and hmac.compare_digest(supplied, handshake)
            if not ok:
                # 2026-12-01：Agent 令牌同样放行。
                # 背景：安装版桌面端一律带握手令牌，而「Agent 接入」面板让用户跑
                # `novel ...` CLI；CLI 只发 X-Auth-Token。此前 Agent 在安装版上
                # 永远 403 —— 面板等于假功能。现在服务把持久 Agent 令牌写进
                # service.json，CLI 发现服务时自动带上，这里并列校验。
                agent_token = getattr(self.server, "agent_token", None)
                agent_supplied = self.headers.get("X-Auth-Token", "")
                if not agent_supplied:
                    qs_all = parse_qs(urlparse(self.path).query)
                    agent_supplied = (qs_all.get("auth") or [""])[0]
                ok = bool(agent_token) and bool(agent_supplied) and \
                    hmac.compare_digest(agent_supplied, agent_token)
            if not ok:
                self._send_json(router.err(403, "握手失败：非法客户端"), 403)
                return False
        # 防 DNS Rebinding 与跨站数据窃取（非 Electron 本机监听模式）：
        # 1) 当服务绑定回环地址时，/api/* 的 Host 头必须是本机地址；
        # 2) 携带 Origin 头的 /api/* 请求（含 GET/SSE）必须来自本机源；
        # 3) 写操作额外校验 Origin 或 Referer。
        if not handshake and (path == "/api" or path.startswith("/api/")):
            srv_addr = getattr(getattr(self, "server", None), "server_address", ("127.0.0.1", 0))
            bind_host = str(srv_addr[0] if isinstance(srv_addr, tuple) and srv_addr else "127.0.0.1").lower()
            if bind_host in ("127.0.0.1", "localhost", "::1"):
                host_hdr = (self.headers.get("Host") or "").strip()
                if host_hdr:
                    try:
                        req_host = (urlparse(f"http://{host_hdr}").hostname or "").lower()
                    except Exception:  # noqa: BLE001
                        req_host = ""
                    if req_host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
                        self._send_json(router.err(403, "拒绝非本机 Host 请求（防 DNS Rebinding）"), 403)
                        return False
                origin_hdr = self.headers.get("Origin") or ""
                if origin_hdr and not self._is_same_host_origin(origin_hdr):
                    self._send_json(router.err(403, "跨站请求被拒绝"), 403)
                    return False
            if self.command in ("POST", "PUT", "DELETE"):
                origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
                if origin and not self._is_same_host_origin(origin):
                    self._send_json(router.err(403, "跨站请求被拒绝"), 403)
                    return False
        if path == "/api/admin" or path.startswith("/api/admin/"):
            sid = self._get_cookie(admin.SESSION_COOKIE)
            user = admin.get_session_user(sid)
            if user:
                self._admin_user = user
                self._admin_sid = sid or ""
                self._admin_ip = self.client_address[0]
                # 强制改密网关：处于 must_change_password 状态时，只允许
                # me（查询状态）/ logout（退出）/ change-password（改密），
                # 其余管理接口一律 403，防止绕过改密直接调用管理 API。
                if admin.needs_password_change(user) and path not in (
                    "/api/admin/me",
                    "/api/admin/logout",
                    "/api/admin/change-password",
                ):
                    self._send_json(router.err(403, "请先修改初始密码"), 403)
                    return False
                # CSRF 防护：管理端写操作（POST/PUT/DELETE，登录除外）要求
                # Origin/Referer 来自本机。浏览器 fetch 一定带 Origin；
                # 无 Origin 的视为非浏览器客户端（curl 等），不受 CSRF 影响。
                if self.command in ("POST", "PUT", "DELETE"):
                    origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
                    if origin and not self._is_same_host_origin(origin):
                        self._send_json(router.err(403, "跨站请求被拒绝"), 403)
                        return False
                return True
            self._send_json(router.err(401, "管理员未登录"), 401)
            return False
        token = config.API_TOKEN
        agent_token = getattr(self.server, "agent_token", None)
        if not token:
            auto_backup.daily_backup_if_due()
            return True
        if not (path == "/api" or path.startswith("/api/")):
            return True
        supplied = self.headers.get("X-Auth-Token", "")
        query = parse_qs(urlparse(self.path).query)
        if not supplied and "auth" in query:
            supplied = query["auth"][0]
        if supplied and hmac.compare_digest(supplied, token):
            auto_backup.daily_backup_if_due()
            return True
        # 「Agent 接入」令牌与 NOVEL_LAB_TOKEN 并列有效（2026-12-01）。
        if supplied and agent_token and hmac.compare_digest(supplied, agent_token):
            auto_backup.daily_backup_if_due()
            return True
        self._send_json(router.err(401, "缺少或非法访问令牌（NOVEL_LAB_TOKEN 已启用）"), 401)
        return False

    def do_GET(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self._inject_admin_ctx(path, query)

        # SSE 长连接
        if path == "/api/events":
            self._handle_sse(query)
            return

        try:
            payload, marker = router.dispatch("GET", path, {}, query)
            if marker == "__sse__":
                self._handle_sse(query)
                return
            if payload is not None:
                self._send_json(payload)
                return
        except ServiceError as exc:
            self._send_json(router.err(exc.code, exc.message), exc.code)
            return
        except Exception as exc:  # noqa: BLE001
            # 安全：异常原文只记服务端日志（含堆栈），不返回给前端，
            # 避免路径/SQL 等内部细节泄漏。
            _log.exception("请求处理异常: %s %s", self.command, _mask_sensitive_query(self.path))
            self._send_json(router.err(500, "内部错误，请稍后重试"), 500)
            return

        # 静态文件
        self._serve_static(path)

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/api/import-upload":
            # P0-3：浏览器文件上传导入（multipart），不走 JSON body。
            self._handle_import_upload()
            return
        if path == "/api/admin/login":
            self._handle_admin_login()
            return
        if path == "/api/admin/logout":
            self._handle_admin_logout()
            return
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self._inject_admin_ctx(path, query)

        try:
            body = router.read_body(self)
            payload, marker = router.dispatch("POST", path, body, query)
            if payload is not None:
                self._send_json(payload)
                return
            self._send_json(router.err(404, f"未找到接口: {path}"), 404)
        except ServiceError as exc:
            self._send_json(router.err(exc.code, exc.message), exc.code)
        except Exception as exc:  # noqa: BLE001
            # 安全：异常原文只记服务端日志（含堆栈），不返回给前端，
            # 避免路径/SQL 等内部细节泄漏。
            _log.exception("请求处理异常: %s %s", self.command, _mask_sensitive_query(self.path))
            self._send_json(router.err(500, "内部错误，请稍后重试"), 500)

    def do_PUT(self) -> None:
        """CRITICAL：M4 资产更新需要 PUT 支持。"""
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self._inject_admin_ctx(path, query)
        try:
            body = router.read_body(self)
            payload, _ = router.dispatch("PUT", path, body, query)
            if payload is not None:
                self._send_json(payload)
                return
            self._send_json(router.err(404, f"未找到接口: {path}"), 404)
        except ServiceError as exc:
            self._send_json(router.err(exc.code, exc.message), exc.code)
        except Exception as exc:  # noqa: BLE001
            # 安全：异常原文只记服务端日志（含堆栈），不返回给前端，
            # 避免路径/SQL 等内部细节泄漏。
            _log.exception("请求处理异常: %s %s", self.command, _mask_sensitive_query(self.path))
            self._send_json(router.err(500, "内部错误，请稍后重试"), 500)

    def do_DELETE(self) -> None:
        """CRITICAL：M4 资产删除需要 DELETE 支持。"""
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self._inject_admin_ctx(path, query)
        try:
            payload, _ = router.dispatch("DELETE", path, {}, query)
            if payload is not None:
                self._send_json(payload)
                return
            self._send_json(router.err(404, f"未找到接口: {path}"), 404)
        except ServiceError as exc:
            self._send_json(router.err(exc.code, exc.message), exc.code)
        except Exception as exc:  # noqa: BLE001
            # 安全：异常原文只记服务端日志（含堆栈），不返回给前端，
            # 避免路径/SQL 等内部细节泄漏。
            _log.exception("请求处理异常: %s %s", self.command, _mask_sensitive_query(self.path))
            self._send_json(router.err(500, "内部错误，请稍后重试"), 500)

    def do_OPTIONS(self) -> None:
        """同机预检支持（如 Vite dev / 本地自动化客户端带自定义头请求）。"""
        self.send_response(204)
        self._send_security_headers()
        origin = self.headers.get("Origin") or ""
        if origin and self._is_same_host_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers",
                             "Content-Type, X-Auth-Token, X-Handshake-Token")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------------
    # 管理员登录 / 登出（Cookie 会话，需在 router 分发前处理 Set-Cookie）
    # ------------------------------------------------------------------
    def _session_cookie_header(self, session_id: str | None) -> dict[str, str]:
        if session_id is None:
            value = f"{admin.SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        else:
            value = (f"{admin.SESSION_COOKIE}={session_id}; Path=/; HttpOnly; "
                     f"SameSite=Lax; Max-Age={admin.SESSION_TTL_SECONDS}")
        return {"Set-Cookie": value}

    def _handle_admin_login(self) -> None:
        ip = self.client_address[0]
        try:
            body = router.read_body(self)
            raw_user = (body or {}).get("username", "")
            raw_pw = (body or {}).get("password", "")
            if not isinstance(raw_user, str) or not isinstance(raw_pw, str):
                raise ServiceError("username 与 password 必须为字符串", 400)
            username = raw_user.strip()
            password = raw_pw
            result = admin.authenticate(username, password, ip)
        except ServiceError as exc:
            self._send_json(router.err(exc.code, exc.message), exc.code)
            return
        except Exception as exc:  # noqa: BLE001
            # 安全：异常原文只记服务端日志（含堆栈），不返回给前端，
            # 避免路径/SQL 等内部细节泄漏。
            _log.exception("请求处理异常: %s %s", self.command, _mask_sensitive_query(self.path))
            self._send_json(router.err(500, "内部错误，请稍后重试"), 500)
            return
        self._send_json(
            router.ok({"username": result["username"],
                       "mustChangePassword": result["must_change_password"]}),
            200, self._session_cookie_header(result["session_id"]))

    def _handle_admin_logout(self) -> None:
        admin.logout(self._get_cookie(admin.SESSION_COOKIE), self.client_address[0])
        self._send_json(router.ok({"loggedOut": True}), 200,
                        self._session_cookie_header(None))

    def _inject_admin_ctx(self, path: str, query: dict[str, Any]) -> None:
        """给 /api/admin/* 路由注入管理员上下文（用户名/会话ID/IP），供 handler 审计用。"""
        if path == "/api/admin" or path.startswith("/api/admin/"):
            query["_admin_user"] = getattr(self, "_admin_user", "")
            query["_admin_sid"] = getattr(self, "_admin_sid", "")
            query["_admin_ip"] = getattr(self, "_admin_ip", "")

    # ------------------------------------------------------------------
    def _is_same_host_origin(self, origin: str) -> bool:
        """判断 Origin 是否属于本机（localhost / 127.0.0.1 / [::1]），允许同机不同端口。"""
        try:
            from urllib.parse import urlparse
            host = (urlparse(origin).hostname or "").lower()
        except Exception:  # noqa: BLE001
            return False
        # 安全：空 hostname（Origin: null，如 sandboxed iframe）不放行。
        return host in ("localhost", "127.0.0.1", "::1", "[::1]")

    def _handle_import_upload(self) -> None:
        """POST /api/import-upload：multipart 文件上传导入。

        流程：解析 multipart → 文件名安全检查 → 存入 corpus/ →
        调 services.import_book。全部错误转为统一 JSON 错误体。
        """
        try:
            ctype = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in ctype:
                raise ServiceError("Content-Type 必须为 multipart/form-data", 400)
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ServiceError("Content-Length 非法", 400) from exc
            if length <= 0:
                raise ServiceError("请求体为空", 400)
            if length > router._MAX_UPLOAD_BYTES:
                raise ServiceError("上传文件过大（上限 100MB）", 413)
            raw = self.rfile.read(length)
            filename, file_bytes, fields = router.parse_multipart_upload(raw, ctype)
            safe_name = _safe_upload_filename(filename)
            config.CORPUS_DIR.mkdir(parents=True, exist_ok=True)
            dest = _unique_corpus_path(safe_name)
            dest.write_bytes(file_bytes)
            batch_size = _parse_upload_batch_size(fields.get("batch_size"))
            # 内存：上传缓冲（raw + file_bytes 约 2x 文件大小）已落盘，
            # 先释放再跑导入，避免与导入期（text + chapters 约 2x）的峰值叠加。
            del raw, file_bytes
            try:
                result = services.import_book(str(dest), batch_size)
            except Exception:
                # P2-2：导入失败删掉已落盘的副本，不在 corpus 留垃圾文件。
                try:
                    dest.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            self._send_json(router.ok(result))
        except ServiceError as exc:
            self._send_json(router.err(exc.code, exc.message), exc.code)
        except Exception as exc:  # noqa: BLE001
            # 安全：异常原文只记服务端日志（含堆栈），不返回给前端，
            # 避免路径/SQL 等内部细节泄漏。
            _log.exception("请求处理异常: %s %s", self.command, _mask_sensitive_query(self.path))
            self._send_json(router.err(500, "内部错误，请稍后重试"), 500)

    def _send_security_headers(self) -> None:
        """统一基础安全响应头：防 MIME 嗅探、防恶意内嵌劫持、禁 Referer 外泄。"""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_json(self, payload: dict, status: int = 200,
                   extra_headers: dict[str, str] | None = None) -> None:
        # 序列化必须容错（2026-11-05）：payload 里可能含用户数据（正文、路径、
        # 错误文案）。孤立代理字符（U+D800–U+DFFF）无法编码成 UTF-8——
        # json.dumps 本身能产出一个含代理的 str，但 .encode("utf-8") 会抛
        # UnicodeEncodeError。那一步在 send_response 之前，异常直接冒到
        # do_GET 外层，连接断掉且没有任何响应体——用户看到的是"请求失败"，
        # 而服务端日志只有一行栈。
        #
        # errors="replace" 只影响编码阶段，把不可编码的字符换成 U+FFFD；
        # 正常文本（含 emoji、生僻字）不受影响。
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8", errors="replace")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._send_security_headers()
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        # 【修复 M8】不再无条件返回 `Access-Control-Allow-Origin: *`。
        # 本服务绑定 127.0.0.1 且无任何鉴权；通配 CORS 会让任意网站在用户浏览器里
        # 读取本服务响应（/api/import 会回吐整书正文），构成**本地文件外泄**。
        # 前端由本服务同源托管，dev 模式下 vite 也把 /api 代理到本机，本就不需要 CORS。
        # 仅当请求来自本机时才回显 Origin（保留同机跨端口开发的可用性）。
        origin = self.headers.get("Origin")
        if origin and self._is_same_host_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        body = self._maybe_compress(data)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # 低于该体积不压缩：小响应的 gzip 头（约 20B）+ CPU 成本 > 收益。
    _GZIP_MIN_BYTES = 1024

    def _maybe_compress(self, data: bytes) -> bytes:
        """大 JSON 响应按客户端能力 gzip。

        2026-10-30：/api/tropes 返回 176 条桥段的完整骨架，实测 369KB 明文，
        而前端打开「桥段灵感」面板就要等它。gzip 后约 1/5，且纯 CPU、
        无额外依赖（标准库 gzip）。小响应直接跳过，避免压缩头反而变大。
        """
        if len(data) < self._GZIP_MIN_BYTES:
            return data
        accepts = (self.headers.get("Accept-Encoding") or "").lower()
        if "gzip" not in accepts:
            return data
        try:
            compressed = gzip.compress(data, compresslevel=6)
        except Exception:  # noqa: BLE001 — 压缩失败就发明文，绝不因优化而失败
            return data
        # 只有确实更小才用（极少数高熵内容可能压不动）
        if len(compressed) >= len(data):
            return data
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        return compressed

    def _handle_sse(self, query: dict) -> None:
        """SSE 长连接：订阅 broker，持续推送 progress 事件直到客户端断开。

        W15：支持 task_id / task_type 过滤（写作/质检任务不绑 book_id）。
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self._send_security_headers()
        # HIGH：SSE 也必须走本机 Origin 回显，不能 ACAO: *（与 M8 一致）
        origin = self.headers.get("Origin", "")
        if origin and self._is_same_host_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()

        book_id = query.get("book_id")
        task_id = query.get("task_id")
        task_type = query.get("task_type")
        if hasattr(self, "connection") and hasattr(self.connection, "settimeout"):
            try:
                self.connection.settimeout(30.0)
            except OSError as exc:
                _log.debug("SSE socket settimeout 失败: %s", exc)
        q: queue.Queue = broker.subscribe()
        try:
            self.wfile.write(f"data: {json.dumps({'status': 'connected', 'book_id': book_id, 'task_id': task_id}, ensure_ascii=False)}\n\n".encode("utf-8", errors="replace"))
            self.wfile.flush()
            while True:
                try:
                    event = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                # W15：task_id 优先过滤；否则 book_id；再否则 task_type
                if task_id and event.get("task_id") != task_id:
                    continue
                if not task_id and book_id and event.get("book_id") != book_id:
                    continue
                if not task_id and not book_id and task_type and event.get("task_type") != task_type:
                    continue
                payload_event = dict(event)
                payload_event.setdefault("book_id", book_id)
                payload_event.setdefault("task_id", task_id)
                # encode 必须容错（2026-11-07）：event 里可能带用户数据（书标题、
                # 错误文案）。孤立代理字符无法编码成 UTF-8，而这里在 while 循环内，
                # 一次 UnicodeEncodeError 会被外层 OSError 捕获并静默断开 SSE——
                # 前端表现为「进度突然不动了」，且没有任何错误提示。
                self.wfile.write(
                    f"data: {json.dumps(payload_event, ensure_ascii=False)}\n\n".encode(
                        "utf-8", errors="replace"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            broker.unsubscribe(q)

    def _serve_static(self, path: str) -> None:
        """托管前端 dist 静态文件。"""
        # 【修复 M3】未知 /api/* 路径不得走 SPA 回退返回 index.html(HTTP 200)。
        # 原先 GET /api/nonexistent 会回退成 HTML 200，前端当 JSON 解析即报错；
        # 而 POST 未知接口返回 404 JSON，同一「接口不存在」在 GET/POST 下表现不一致。
        _rel = path.lstrip("/")
        if _rel == "api" or _rel.startswith("api/"):
            self._send_json(router.err(404, "Not Found"), 404)
            return

        if not config.DIST_DIR.is_dir():
            self._send_json(router.err(500, "未找到前端构建产物，请先运行 npm run build"), 500)
            return

        rel = path.lstrip("/")
        if rel in ("", "index.html"):
            target = config.DIST_DIR / "index.html"
        else:
            target = config.DIST_DIR / rel
            # 防止路径穿越
            try:
                target.resolve().relative_to(config.DIST_DIR.resolve())
            except ValueError:
                self._send_json(router.err(404, "Not Found"), 404)
                return

        if not target.is_file():
            # SPA 回退：非文件路径回 index.html
            target = config.DIST_DIR / "index.html"
            if not target.is_file():
                self._send_json(router.err(404, "Not Found"), 404)
                return

        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        # 缓存策略：index.html 不缓存；带哈希的资源文件可长期缓存
        if target.name == "index.html":
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        elif "/assets/" in target.as_posix() and any(c in target.name for c in "-_"):
            # Vite 产出的资源文件名含哈希，内容变更时文件名也会变
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        # HTTP 访问日志落盘（gui_state/logs/gui.log），不刷控制台。
        # 凭据类查询参数（auth / handshake / handshake_token）一律脱敏：桌面版把身份
        # 握手令牌交给前端走 `/?handshake=`，SSE 又只能用 `?handshake_token=`，
        # 原样落进 gui.log 就等于把调用凭据写给任何能读到日志的人。
        #
        # 2026-11-25：级别从 INFO 降为 DEBUG。实测压测 1900 次请求就写了 195KB
        # 访问日志；桌面版用户频繁切页/刷新的量级更大，5MB×3 的轮转很快被
        # 「GET /api/xxx 200」冲掉，真正有价值的告警反而留不住。
        # 需要排查访问链路时用 NOVEL_LAB_ACCESS_LOG=1 打开。
        line = _mask_sensitive_query(format % args)
        if _ACCESS_LOG_ENABLED:
            _log.info("http %s %s", self.address_string(), line)
        else:
            _log.debug("http %s %s", self.address_string(), line)


def install_shutdown_signals() -> None:
    """注册 SIGTERM / SIGBREAK（Windows）优雅停机信号，确保走 finally 刷盘并释放锁。"""
    import signal

    def _on_signal(_signum: int, _frame: Any) -> None:
        raise SystemExit(0)

    for sig_name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    """常驻入口（W09）：``python -m gui.server`` 阻塞运行，重复启动被单实例锁拦截。"""
    import argparse
    from pathlib import Path as _P

    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

    # 确保项目根在 sys.path 上（``python gui/server.py`` 直接执行也可）。
    _root = _P(__file__).resolve().parent.parent
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

    parser = argparse.ArgumentParser(description="novel-lab GUI 常驻服务")
    parser.add_argument("--port", type=int, default=None, help="指定端口（默认 8000，占用自动 +1）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动弹浏览器")
    args = parser.parse_args(argv)
    setup_logging()

    server = GuiServer(preferred_port=args.port)
    try:
        host, port = server.start()
    except RuntimeError as exc:
        print(f"[GUI] 启动失败: {exc}", file=sys.stderr)
        return 1

    install_shutdown_signals()
    url = f"http://{host}:{port}/"
    print(f"[GUI] novel-lab 书籍分析服务已启动: {url}")
    print("[GUI] 按 Ctrl+C 停止。")

    if not args.no_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001
            print(f"[GUI] 自动打开浏览器失败（可手动访问 {url}）: {exc}")

    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        print("\n[GUI] 收到中断，正在停止 ...")
    finally:
        server.shutdown()
    return 0


# 进程/锁探测已收口到内核（novel_core.proc）：migrate 需要它，而 migrate
# 属于内核、server 属于桌面壳——若不提出来，内核会反向依赖外壳（S2 硬约束）。
# 这里保留原私有名，现有调用方与测试零改动。
from novel_core.proc import pid_is_alive as _pid_is_alive  # noqa: E402
from novel_core.proc import read_lock_pid as _read_lock_pid  # noqa: E402


def ensure_curated_seed_once() -> dict[str, Any]:
    """启动时的一次性精选神作灌装保障（2026-10-11 引入；2026-10-12 加"已灌装"标记）。

    为什么需要"一次性标记"而不是「数量不足就补」：
    后者无法区分两种情况——
      a) 从未灌装过（新用户 / 库刚建）→ 应该补
      b) 用户**显式删除**了不想看的精选书 → 不该复活
    实测（审计发现）：用户删掉一本 curated 书后，下次启动被静默恢复，
    用户无法摆脱不想要的书，删除动作看起来"没生效"。

    现行语义：settings.json 记 `curated_seeded` 标记。只在**从未灌装过**
    且库中没有任何 curated 记录时灌装一次；之后即便数量不足也不再自动补。
    需要恢复时，用户可显式调 ``essence_service.ensure_curated_library()``
    或删掉 settings.json 里的该标记。

    失败只记日志，不阻断启动（与 builtin_sync 同口径）。
    """
    try:
        from novel_core import essence_service, system_service

        # 2026-11-23：无论是否已灌装，都先清理历史版本写进 books 表的
        # curated:// 幽灵书（否则老库升级后仍会显示 20 本点开即 404 的书）。
        # 老库的精选元数据也要跟上代码修正（新库灌装时已是最新值）。
        try:
            essence_service.refresh_curated_metadata()
        except Exception as exc:  # noqa: BLE001 — 修正失败不阻断启动
            _log.warning("刷新精选库元数据失败: %s", exc)

        purged_books = 0
        try:
            purged_books = essence_service.purge_curated_book_rows()
            if purged_books:
                # 资产索引缓存里仍保留被删书目的 book 资产，必须同步失效。
                from novel_core import asset_index as _asset_index
                _asset_index.index.invalidate()
        except Exception as exc:  # noqa: BLE001 — 清理失败不阻断启动
            _log.warning("清理精选库幽灵书失败: %s", exc)

        settings = system_service._load_settings_file()
        if settings.get("curated_seeded"):
            return {"action": "skipped", "reason": "already_seeded", "purged_books": purged_books}

        # LIKE 里的 `_` 是通配符，必须 ESCAPE（同 essence_service 的垃圾清理修复）
        conn = db.get_conn()
        n_curated = conn.execute(
            "SELECT count(*) FROM essence_books WHERE book_id LIKE 'curated\\_%' ESCAPE '\\'"
        ).fetchone()[0]

        seeded = False
        if n_curated == 0:
            essence_service.ensure_curated_library(clean_raw_corpus=False)
            seeded = True

        # 无论本次是否真灌装（老库可能已有人工数据），都落标记，
        # 避免把"用户已整理过的库"当成"未初始化"反复补写。
        settings["curated_seeded"] = True
        system_service._save_settings_file(settings)
        return {"action": "seeded" if seeded else "marked", "curated_books": n_curated,
                "purged_books": purged_books}
    except Exception as exc:  # noqa: BLE001 — 不阻断启动
        _log.warning("精选神作档案就绪初始化跳过: %s", exc)
        return {"action": "failed", "error": str(exc)}


class GuiServer:
    """封装 ThreadingHTTPServer 的启动 / 停机。"""

    def __init__(self, preferred_port: int | None = None, handshake_token: str | None = None) -> None:
        self.preferred_port = preferred_port
        self._lock_fd: int | None = None
        # 身份握手 token（Electron 模式）：/api/* 请求必须携带正确的
        # X-Handshake-Token 头，否则 403。浏览器直连模式为 None，不校验。
        self.handshake_token = handshake_token
        self._shutdown_lock = threading.Lock()
        self._stopped = False

    def _acquire_lock(self) -> bool:
        """单实例锁（W09）：``gui_state/.lock`` 用 O_CREAT|O_EXCL 独占创建。

        返回 True 表示成功获得锁；False 表示已有实例在运行。

        增强（stale lock 自动清理）：独占创建因锁已存在而失败时，读取锁内 pid 判断
        其是否存活——硬杀/崩溃导致进程退出但锁文件残留时，视为 stale，原子清理后
        重试获取，避免「一次非正常退出永久阻塞后续启动」。
        """
        lock_path = config.LOCK_PATH
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        # 最多两轮：首轮直接创建；失败则判 stale → 清理 → 次轮重试。
        for _ in range(2):
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
                self._lock_fd = fd
                return True
            except FileExistsError:
                pass  # 锁已存在，进入 stale 判定。

            pid = _read_lock_pid(lock_path)
            if pid is not None and _pid_is_alive(pid):
                # 真正运行中的实例 → 拒绝二次启动（保持原行为）。
                return False

            # stale（pid 已退出 / 内容非法/为空）：原子清理后重试。
            if not self._clear_stale_lock(lock_path, pid):
                # 清理期间与并发启动竞态，锁被他人抢走 → 承认冲突。
                return False

        # 清理后重试仍被抢占（并发启动）→ 承认冲突。
        return False

    def _clear_stale_lock(self, lock_path: Path, observed_pid: int | None) -> bool:
        """原子清理 stale 锁：先 rename 到本进程专属临时名，复核后再删除。

        直接 ``unlink`` 会与并发启动进程产生「双删双获取」竞态。改为：

        1. ``os.replace`` 把 ``.lock`` 重命名为 ``.lock.stale-{本进程 pid}``
           （原子 rename，目标名唯一不冲突）；
        2. 复核临时文件内容是否仍等于我们观察到的 stale pid——若不等且该 pid 存活，
           说明期间有并发进程刚取得锁，把临时文件``os.replace`` 放回原路，承认冲突；
        3. 确认确为 stale 后删除临时文件并打日志，返回 True（调用方可安全重试创建）。

        Args:
            lock_path: 锁文件路径。
            observed_pid: 判定 stale 时读到的 pid（内容非法/为空时为 None）。

        Returns:
            True 表示已清理（调用方应重试获取）；False 表示发生竞态（放弃获取）。
        """
        tmp = lock_path.with_name(f"{lock_path.name}.stale-{os.getpid()}")
        try:
            os.replace(str(lock_path), str(tmp))
        except FileNotFoundError:
            # 期间已被其它进程清理 → 视为可重试。
            return True
        except OSError:
            return False

        # 复核：避免误删并发进程刚创建的新锁。
        actual_pid = _read_lock_pid(tmp)
        if actual_pid is not None and actual_pid != observed_pid and _pid_is_alive(actual_pid):
            try:
                os.replace(str(tmp), str(lock_path))  # 放回，让真正持有者继续。
            except OSError:
                pass
            return False

        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        shown = observed_pid if observed_pid is not None else "非法内容"
        _log.info("检测到 stale lock（pid=%s 已退出），已清理", shown)
        return True

    def _release_lock(self) -> None:
        """释放单实例锁（关 fd + 删除锁文件）。"""
        if self._lock_fd is not None:
            try:
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None
        try:
            config.LOCK_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    def _bind_port(self) -> tuple[str, int]:
        """解析端口，被占用则 +1 递增（A5 决策）。

        绑定地址：默认 127.0.0.1（仅本机）。服务端部署时经
        ``NOVEL_LAB_HOST`` 显式改为 0.0.0.0 / 具体网卡地址。

        安全前提：改为对外监听必须同时设置 ``NOVEL_LAB_TOKEN``，
        否则缺少令牌，任何能访问该端口的人都能读取全部数据。
        这里在启动期硬性拦截，而不是只在文档里提醒。
        """
        host = config.resolve_host()
        if host != "127.0.0.1" and not config.API_TOKEN:
            raise RuntimeError(
                f"拒绝在 {host} 上监听：未设置 NOVEL_LAB_TOKEN。"
                "对外暴露服务必须同时配置访问令牌，否则任何能访问该端口的人都能读取全部数据。"
            )
        port = config.resolve_port(self.preferred_port)
        for _ in range(100):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind((host, port))
                return host, port
            except OSError:
                port += 1
        raise RuntimeError("无法找到可用端口（8000-8099 均被占用）")

    def start(self) -> tuple[str, int]:
        # 单实例锁：已有实例则拒绝二次启动。
        if not self._acquire_lock():
            raise RuntimeError("novel-lab GUI 已在运行中（单实例锁 gui_state/.lock 存在）")
        # P2-4 修复：获锁后任一步抛异常都必须释放锁，否则锁文件残留。
        # （_acquire_lock 有 stale 自愈可覆盖进程退出场景；这里覆盖同进程内重复 start 的测试/嵌入场景。）
        try:
            return self._start_inner()
        except Exception:
            if getattr(self, "_httpd", None) is not None:
                try:
                    self._httpd.server_close()
                except OSError:
                    pass
                self._httpd = None
            clear_service_file()
            self._release_lock()
            raise

    def _start_inner(self) -> tuple[str, int]:
        config.migrate_legacy_state()

        # 初始化持久化层 + 迁移（幂等），保证 analysis_tasks 表就绪。
        try:
            db.init_schema()
            db.apply_migrations()
        except Exception as exc:  # noqa: BLE001 — 库损坏不阻断服务，降级为内存/扫描。
            _log.warning("持久化层初始化失败（降级运行）: %s", exc)

        # 自动备份：启动时一次（每日备份由请求闸点触发，见 auto_backup）
        auto_backup.startup_backup()

        # 内置资产增量同步（2026-09-29）：把随包新增的内置资产卡补进用户数据
        # 目录（只补缺失、永不覆盖）。失败只记日志，不阻断启动。
        from novel_core import builtin_sync
        builtin_sync.sync_at_startup()

        # 小说精华库传世神作就绪保障（2026-10-11；2026-10-12 加"已灌装"标记）
        ensure_curated_seed_once()

        # 管理员系统：首次启动生成随机初始密码（只打印一次）。
        # P1-2 修复（2026-09-29）：桌面端无控制台窗口（windowsHide），只写日志
        # 用户无从得知。首次生成时同步写入数据目录下的明文指引文件，
        # 改密成功后自动删除。
        initial_pw = admin.ensure_initialized()
        if initial_pw:
            announce_initial_password(initial_pw)

        # W15/D3：启动自清理 scratch 残留
        try:
            from novel_core import quality_service
            n = quality_service.clean_stale_scratch()
            if n:
                _log.info("启动清理 scratch 残留 %d 个文件", n)
        except Exception as exc:  # noqa: BLE001
            _log.warning("启动清理 scratch 失败（不影响服务启动）: %s", exc)

        # 2026-11-05：回收上次进程遗留的 running/paused 状态。
        # 批次状态只在当前进程的主循环里被推进，进程被杀/崩溃后落盘的 running
        # 没有任何代码会再改它——前端把该批画成「运行中」直到永远，
        # retry_failed 只收 failed，也重试不到它。实测生产库已有 1 条 running、
        # 1 条 paused 卡在那里。
        # 处理：把 running 批退回 pending（可重跑），任务状态退回 idle。
        try:
            from novel_core import services as _svc
            n = _svc.recover_stale_tasks()
            if n:
                _log.info("启动回收上次遗留的进行中任务 %d 个", n)
        except Exception as exc:  # noqa: BLE001
            _log.warning("启动回收遗留任务失败（不影响服务启动）: %s", exc)

        host, port = self._bind_port()
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        # 身份握手：把 token 挂到 httpd 实例上，Handler 可经 self.server 访问。
        self._httpd.handshake_token = self.handshake_token
        # 2026-11-30（S4）：把**实际监听地址**暴露给路由层，供「Agent 接入」面板
        # 显示真实端口。不能只读 config：端口被占用时会自动 +1，配置值与实际值不同，
        # 用户照着配置值去连就会连到别的进程。
        managed_by = (
            os.environ.get("EXOSCRIBE_MANAGED_BY")
            or os.environ.get("NOVEL_LAB_MANAGED_BY")
            or ("desktop" if self.handshake_token else "server")
        ).strip()
        router.RUNTIME.update({
            "host": host,
            "port": int(self._httpd.server_address[1]),
            "token_required": bool(config.API_TOKEN or self.handshake_token),
            "handshake": bool(self.handshake_token),
            "env_token": bool(config.API_TOKEN),
            "managed_by": managed_by,
        })
        # 2026-12-01（S4 补齐）：给 Agent 一枚持久令牌，并写 service.json。
        # 桌面端此前不写 service.json，`novel` CLI 无从发现；再叠加握手令牌，
        # 安装版上 Agent 100% 连不上——「Agent 接入」面板形同虚设。
        self.agent_token = config.get_or_create_agent_token()
        self._httpd.agent_token = self.agent_token
        try:
            _stop_signal_path().unlink(missing_ok=True)
        except OSError:
            pass
        try:
            svc_path = write_service_file(
                host, int(self._httpd.server_address[1]),
                token=self.agent_token,
                token_required=bool(self.handshake_token or config.API_TOKEN),
                managed_by=managed_by,
            )
            router.RUNTIME["service_file"] = str(svc_path)
            _log.info("服务发现文件已写入：%s", svc_path)
        except OSError as exc:
            _log.warning("写入 service.json 失败（Agent 自动发现不可用）: %s", exc)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return host, port

    def _stop_signal_requested(self) -> bool:
        stop_fp = _stop_signal_path()
        if not stop_fp.is_file():
            return False
        try:
            supplied = stop_fp.read_text(encoding="utf-8").strip()
        except OSError:
            return False
        expected = getattr(self, "agent_token", "") or ""
        matched = hmac.compare_digest(supplied, expected) if expected else True
        if matched:
            try:
                stop_fp.unlink(missing_ok=True)
            except OSError:
                pass
            return True
        return False

    def serve_forever(self) -> None:
        """阻塞主线程直到停机（供 launch.py 调用）。"""
        try:
            while self._thread.is_alive():
                if self._stop_signal_requested():
                    self.shutdown()
                    break
                self._thread.join(timeout=0.5)
        except (KeyboardInterrupt, SystemExit):
            self.shutdown()

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._stopped:
                return
            self._stopped = True
            if getattr(self, "_httpd", None):
                self._httpd.shutdown()
                self._httpd.server_close()
            # 服务发现文件随进程退出清理，避免 CLI 读到陈旧条目
            clear_service_file()
            try:
                _stop_signal_path().unlink(missing_ok=True)
            except OSError:
                pass
            # 优雅关闭：刷盘 SQLite（wal_checkpoint）。
            try:
                db.close()
            except Exception as exc:  # noqa: BLE001
                _log.warning("关闭时 SQLite 刷盘失败: %s", exc)
            self._release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
