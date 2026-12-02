"""novel-cli 输入解析、编码解码与服务连接辅助（纯标准库）。"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from .client import Client
from .discovery import ServiceInfo, pid_alive, read_service, stale_cleanup


class CommandError(Exception):
    def __init__(self, message: str, *, kind: str = "runtime", exit_code: int = 1,
                 hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.exit_code = exit_code
        self.hint = hint


def quote_seg(value: str) -> str:
    """URL 路径段安全编码（支持中文书名、项目名与特殊字符）。"""
    return urllib.parse.quote(str(value), safe="")


def decode_text_bytes(data: bytes, source_label: str = "input") -> str:
    """按项目统一口径解码正文字节：UTF-16(BOM) -> UTF-8-SIG -> GB18030 -> GBK。"""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeError:
            pass
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        pass
    for enc in ("gb18030", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    raise CommandError(
        f"无法解码文本内容（{source_label}），请确认文件为 UTF-8/GBK/UTF-16 编码",
        kind="usage", exit_code=2,
    )


def read_text_file(path: Path) -> str:
    """读取文本文件并解码；不可读/不存在时抛 usage 错误。"""
    resolved = path.expanduser()
    if not resolved.is_file():
        raise CommandError(f"文件不存在：{resolved}", kind="usage", exit_code=2)
    try:
        data = resolved.read_bytes()
    except OSError as exc:
        raise CommandError(f"读取文件失败 {resolved}：{exc}", kind="usage", exit_code=2) from exc
    return decode_text_bytes(data, str(resolved))


def load_json_value(raw: str, *, flag: str = "--body",
                    expected_types: tuple[type, ...] = (dict,)) -> Any:
    """解析 JSON 参数，支持内联字符串、`@path/to/file.json` 与 `-`（stdin）。"""
    if raw == "-":
        text = sys.stdin.read()
    elif raw.startswith("@"):
        fpath = raw[1:].strip()
        if not fpath:
            raise CommandError(f"{flag} @ 后缺少文件路径", kind="usage", exit_code=2)
        text = read_text_file(Path(fpath))
    else:
        text = raw
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise CommandError(f"{flag} 不是合法 JSON：{exc}", kind="usage", exit_code=2) from exc
    if not isinstance(parsed, expected_types):
        names = "/".join(t.__name__ for t in expected_types)
        raise CommandError(f"{flag} 必须是 JSON {names}", kind="usage", exit_code=2)
    return parsed


def load_text_arg(args, *, required: bool = True) -> str | None:
    """统一读取正文参数（--text / --file / --stdin 三选一）。"""
    inline = getattr(args, "input_text", None)
    if inline is None:
        inline = getattr(args, "text", None)
    fpath = getattr(args, "file", None)
    use_stdin = bool(getattr(args, "stdin", False))
    chosen = int(inline is not None) + int(fpath is not None) + int(use_stdin)
    if chosen > 1:
        raise CommandError("--text、--file 与 --stdin 只能选其一", kind="usage", exit_code=2)
    if chosen == 0:
        if required:
            raise CommandError("必须提供 --text、--file 或 --stdin 之一", kind="usage", exit_code=2)
        return None
    if inline is not None:
        return str(inline)
    if fpath is not None:
        return read_text_file(Path(str(fpath)))
    return sys.stdin.read()


def resolve_service_info(args, root: Path) -> ServiceInfo:
    base_url = getattr(args, "base_url", None)
    if base_url:
        parsed = urllib.parse.urlparse(base_url if "://" in base_url else f"http://{base_url}")
        return ServiceInfo(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or (443 if parsed.scheme == "https" else 80),
            scheme=parsed.scheme or "http",
        )
    stale_cleanup(root)
    info = read_service(root)
    if info is None:
        raise CommandError(
            f"未找到运行中的服务（数据目录 {root}）",
            kind="service_unavailable", exit_code=3,
            hint="先执行 `novel serve --detach` 启动服务，或确认桌面版正在运行；"
                 "也可用 --base-url 直接指定地址。",
        )
    if info.pid and not pid_alive(info.pid):
        raise CommandError(
            f"服务进程 {info.pid} 已退出",
            kind="service_unavailable", exit_code=3,
            hint="重新执行 `novel serve --detach`。",
        )
    return info


def client_from_args(args, root: Path) -> Client:
    auto_serve_env = (
        os.environ.get("EXOSCRIBE_AUTO_SERVE") == "1"
        or os.environ.get("NOVEL_LAB_AUTO_SERVE") == "1"
    )
    if not getattr(args, "base_url", None) and (
        bool(getattr(args, "auto_serve", False)) or auto_serve_env
    ):
        from .service_ctl import ensure_service_running

        info, _ = ensure_service_running(args, root, managed_by="novel-cli")
    else:
        info = resolve_service_info(args, root)
    return Client(
        info,
        token=getattr(args, "token", None),
        timeout=float(getattr(args, "timeout", 60.0) or 60.0),
    )
