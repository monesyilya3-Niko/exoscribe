"""数据目录与服务发现。

Agent 调 CLI 时不该关心端口从哪来，所以服务启动时把定位信息写进
``<数据根>/service.json``；CLI 读它即可。

失败情形必须**可区分**：文件不存在（从没启动过）、文件陈旧（进程已退出）、
端口不通（进程活着但没监听）——三者给 Agent 的建议完全不同。
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SERVICE_FILE = "service.json"
#: 服务目录名（与桌面端一致）
APP_DIR_NAME = "暮冬念春"


def data_dir(explicit: str | None = None) -> Path:
    """数据根目录。

    优先级：显式参数 > ``EXOSCRIBE_DATA_DIR`` > ``NOVEL_LAB_DATA_DIR`` > ``XUAN_DATA_DIR`` > 平台默认。
    """
    if explicit:
        return Path(explicit).expanduser().resolve()
    for env in ("EXOSCRIBE_DATA_DIR", "NOVEL_LAB_DATA_DIR", "XUAN_DATA_DIR"):
        val = os.environ.get(env)
        if val:
            return Path(val).expanduser().resolve()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    return Path.home() / ".local" / "share" / APP_DIR_NAME


@dataclass
class ServiceInfo:
    host: str
    port: int
    pid: int | None = None
    token_required: bool = False
    started_at: str = ""
    version: str = ""
    #: Agent 访问令牌（2026-12-01）：桌面端写入，CLI 自动带上，无需用户手工配置。
    token: str = ""
    auth_header: str = "X-Auth-Token"
    managed_by: str = ""
    scheme: str = "http"

    @property
    def base_url(self) -> str:
        host = self.host
        if host in ("0.0.0.0", "::", ""):
            host = "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        scheme = (self.scheme or "http").lower()
        return f"{scheme}://{host}:{self.port}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "host": self.host,
            "port": self.port,
            "token_required": self.token_required,
            "started_at": self.started_at,
            "version": self.version,
            "token": self.token,
            "auth_header": self.auth_header,
            "managed_by": self.managed_by,
        }


def service_path(root: Path) -> Path:
    return root / SERVICE_FILE


def pid_alive(pid: int | None) -> bool:
    """判断进程是否存活（跨平台，不依赖 psutil）。"""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        # Windows 下 os.kill(pid, 0) 会直接杀进程，必须用 OpenProcess + GetExitCodeProcess 探测
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            ERROR_ACCESS_DENIED = 5
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

            ctypes.set_last_error(0)
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == ERROR_ACCESS_DENIED
            try:
                code = wintypes.DWORD(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - 探测失败按"不存活"处理更安全
            return False
    try:
        os.kill(int(pid), 0)
    except (OSError, ProcessLookupError):
        return False
    if sys.platform.startswith("linux"):
        try:
            stat_text = Path(f"/proc/{int(pid)}/stat").read_text(encoding="ascii", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                after = stat_text[rparen + 1:].lstrip()
                state = after.split(" ", 1)[0]
                if state in ("Z", "X"):
                    return False
        except OSError:
            pass
    return True


def write_service(root: Path, info: ServiceInfo) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = service_path(root)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(info.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)  # 原子替换：避免 CLI 读到半个文件
    return path


def clear_service(root: Path) -> None:
    try:
        service_path(root).unlink()
    except OSError:
        pass


def read_service(root: Path) -> ServiceInfo | None:
    """读取服务信息；文件不存在或损坏都返回 None（不抛）。"""
    path = service_path(root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return ServiceInfo(
            host=str(raw.get("host") or "127.0.0.1"),
            port=int(raw.get("port") or 0),
            pid=int(raw["pid"]) if raw.get("pid") is not None else None,
            token_required=bool(raw.get("token_required")),
            started_at=str(raw.get("started_at") or ""),
            version=str(raw.get("version") or ""),
            token=str(raw.get("token") or ""),
            auth_header=str(raw.get("auth_header") or "X-Auth-Token"),
            managed_by=str(raw.get("managed_by") or ""),
        )
    except (TypeError, ValueError):
        return None


def discover(
    root: Path,
    base_url: str | None = None,
) -> tuple[ServiceInfo | None, str]:
    """定位服务。

    Returns:
        (info, reason)：info 为 None 时 reason 说明原因，供 CLI 给出可执行建议。
    """
    if base_url:
        # 显式 base_url：解析出 host/port，不走发现
        from urllib.parse import urlparse

        parsed = urlparse(base_url if "://" in base_url else f"http://{base_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return ServiceInfo(host=host, port=port, scheme=parsed.scheme or "http"), ""

    info = read_service(root)
    if info is None:
        return None, f"未找到服务描述文件 {service_path(root)}"
    if info.port <= 0:
        return None, "服务描述文件里没有有效端口"
    if info.pid and not pid_alive(info.pid):
        return None, f"服务进程 {info.pid} 已退出（service.json 陈旧）"
    return info, ""


def stale_cleanup(root: Path) -> bool:
    """清掉指向已退出进程的 service.json，返回是否清理了。"""
    info = read_service(root)
    if info and info.pid and not pid_alive(info.pid):
        clear_service(root)
        return True
    return False


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
