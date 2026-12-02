"""命令实现。每个命令返回 (data, error) ，由 __main__ 统一输出与定退出码。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .client import Client, ServiceError, ServiceUnavailable
from .discovery import (
    ServiceInfo,
    data_dir,
    pid_alive,
    read_service,
)
from .domain_commands import DOMAIN_COMMANDS
from .io_utils import (
    CommandError,
    client_from_args,
    load_json_value,
    resolve_service_info,
)
from .service_ctl import (
    READY_TIMEOUT,
    _clear_service_if_not_live,
    _clear_stop_signal,
    _desktop_launch_args,
    _is_spawned_service,
    _wait_pid_exit,
    _write_stop_signal,
    ensure_service_running,
    find_repo_root,
    start_detached_service,
    stop_service_by_root,
)

__all__ = [
    "COMMANDS",
    "READY_TIMEOUT",
    "_desktop_launch_args",
    "_is_spawned_service",
    "cmd_api",
    "cmd_assets",
    "cmd_books",
    "cmd_doctor",
    "cmd_health",
    "cmd_overview",
    "cmd_serve",
    "cmd_status",
    "cmd_stop",
    "dispatch",
    "ensure_service_running",
    "find_repo_root",
    "resolve_root",
    "stop_service_by_root",
]


def _client(args, root: Path) -> Client:
    return client_from_args(args, root)


def _resolve_info(args, root: Path) -> tuple[ServiceInfo, str]:
    return resolve_service_info(args, root), ""


# ---------------------------------------------------------------------------
# 命令
# ---------------------------------------------------------------------------

def cmd_health(args, root: Path) -> tuple[Any, dict[str, Any]]:
    client = _client(args, root)
    try:
        data = client.health(timeout=8)
    except ServiceUnavailable as exc:
        raise CommandError(str(exc), kind="service_unavailable", exit_code=3,
                           hint="服务描述文件存在但端口不通，可能正在启动或已崩溃。") from exc
    local_info = read_service(root)
    base_url_arg = getattr(args, "base_url", None)
    if (
        base_url_arg
        and local_info
        and local_info.base_url.rstrip("/") != client.info.base_url.rstrip("/")
    ):
        service_info = None
    else:
        service_info = local_info.to_dict() if local_info else None
    if service_info and service_info.get("token"):
        # 凭据脱敏（2026-12-01）：health 的输出经常被贴进 issue/日志，
        # 原样打印 Agent 令牌等于把访问凭据公开。只保留「有令牌」这个事实。
        service_info["token"] = "***"
    model_data = (data or {}).get("model") or {}
    return {"reachable": True, "base_url": client.info.base_url,
            "service": service_info,
            "system": {
                "python": (data or {}).get("python"),
                "db_bytes": ((data or {}).get("disk") or {}).get("db_bytes"),
                "model_configured": model_data.get("configured"),
                "model_ready": model_data.get("ready"),
                "execution_mode": model_data.get("execution_mode"),
            }}, {}


def cmd_status(args, root: Path) -> tuple[Any, dict[str, Any]]:
    return _client(args, root).get("/api/system/status"), {}


def cmd_overview(args, root: Path) -> tuple[Any, dict[str, Any]]:
    return _client(args, root).get("/api/overview"), {}


def cmd_books(args, root: Path) -> tuple[Any, dict[str, Any]]:
    data = _client(args, root).get("/api/books")
    books = (data or {}).get("books") if isinstance(data, dict) else data
    return {"count": len(books or []), "books": books or []}, {}


def cmd_assets(args, root: Path) -> tuple[Any, dict[str, Any]]:
    params: dict[str, Any] = {}
    if getattr(args, "kind", None):
        params["kind"] = args.kind
    params["limit"] = int(getattr(args, "limit", 50) or 50)
    data = _client(args, root).get("/api/assets", params=params)
    return data, {}


def cmd_api(args, root: Path) -> tuple[Any, dict[str, Any]]:
    """通用逃生口：任何 HTTP 接口都能直接打到（支持 --body @file 与 --body -）。"""
    method = (args.method or "GET").upper()
    body: dict[str, Any] | None = None
    if getattr(args, "body", None) is not None:
        body = load_json_value(str(args.body), flag="--body", expected_types=(dict,))
    params = None
    if getattr(args, "query", None):
        params = {}
        for item in args.query:
            if "=" not in item:
                raise CommandError(f"--query 需要 k=v 形式：{item}", kind="usage",
                                   exit_code=2)
            key, value = item.split("=", 1)
            params[key] = value
    return _client(args, root).request(method, args.path, params=params, body=body), {}


def cmd_doctor(args, root: Path) -> tuple[Any, dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    add("python", sys.version_info >= (3, 10), f"{sys.version.split()[0]}")
    repo = find_repo_root()
    add("repo_root", repo is not None, str(repo) if repo else "未找到项目根")
    seen_bins: set[str] = set()
    found_bins: list[str] = []
    for alias in ("exoscribe", "novel"):
        which_path = shutil.which(alias)
        if which_path:
            norm = os.path.normcase(str(Path(which_path).resolve()))
            if norm not in seen_bins:
                seen_bins.add(norm)
                found_bins.append(which_path)
    bin_dir = Path(sys.executable).resolve().parent
    for alias in ("exoscribe", "novel"):
        exe_name = f"{alias}.exe" if sys.platform == "win32" else alias
        venv_exe = bin_dir / exe_name
        if venv_exe.is_file():
            norm = os.path.normcase(str(venv_exe.resolve()))
            if norm not in seen_bins:
                seen_bins.add(norm)
                found_bins.append(str(venv_exe))
    add(
        "cli_executables",
        bool(found_bins),
        " | ".join(found_bins) if found_bins else "仅可通过 python -m novel_cli 调用",
    )
    add("data_dir", root.is_dir(), str(root))
    add("index_db", (root / "index.db").is_file(), str(root / "index.db"))
    info = read_service(root)
    add("service_file", info is not None, str(root / "service.json"))
    if info:
        add("service_pid", pid_alive(info.pid), f"pid={info.pid}")
        try:
            health = Client(info, token=getattr(args, "token", None)).health(timeout=5)
            add("service_reachable", True, info.base_url)
            model_info = (health or {}).get("model") if isinstance(health, dict) else None
            if isinstance(model_info, dict):
                mode = str(
                    model_info.get("execution_mode")
                    or ("api_key" if model_info.get("ready") else "agent_direct")
                )
                ready = bool(model_info.get("ready"))
                add("llm_mode", True, f"{mode} (api_key_ready={ready})")
        except (ServiceUnavailable, ServiceError) as exc:
            add("service_reachable", False, f"{info.base_url}: {exc}")
    else:
        add("service_reachable", False, "无 service.json")
    ok = all(
        c["ok"]
        for c in checks
        if c["check"] not in ("service_reachable", "service_file", "cli_executables", "llm_mode")
    )
    return {"ok": ok, "version": __version__, "checks": checks}, {}


def cmd_serve(args, root: Path) -> tuple[Any, dict[str, Any]]:
    """启动常驻服务（复用桌面端的 HTTP 服务，共用内核）。"""
    port = int(getattr(args, "port", 0) or 0)
    host = getattr(args, "host", None) or "127.0.0.1"
    token = (
        getattr(args, "token", None)
        or os.environ.get("EXOSCRIBE_TOKEN")
        or os.environ.get("NOVEL_LAB_TOKEN")
        or ""
    )
    ready, proc, log, final_info = start_detached_service(
        root, host=host, port=port, token=token, managed_by="novel-cli",
    )

    if getattr(args, "detach", False):
        log.close()
        return ready, {}

    # 前台模式：跟随子进程，退出时清 service.json
    try:
        print(json.dumps({"ok": True, "data": ready, "error": None}, ensure_ascii=False))
        sys.stdout.flush()
        proc.wait()
    except KeyboardInterrupt:
        stop_fp: Path | None = None
        try:
            if sys.platform == "win32":
                target_pid = int(final_info.pid or proc.pid or 0)
                if target_pid > 0:
                    stop_fp = _write_stop_signal(root, target_pid, final_info.token or token or "")
                if not (target_pid > 0 and _wait_pid_exit(target_pid, 3.0)):
                    proc.terminate()
                    if target_pid > 0 and target_pid != proc.pid and pid_alive(target_pid):
                        subprocess.run(["taskkill", "/PID", str(target_pid), "/F"],
                                       capture_output=True, check=False)
            else:
                proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        finally:
            if stop_fp is not None:
                _clear_stop_signal(stop_fp)
    finally:
        log.close()
        _clear_service_if_not_live(root, expected_pid=final_info.pid or proc.pid)
    return {"stopped": True, "pid": final_info.pid}, {}


def cmd_stop(args, root: Path) -> tuple[Any, dict[str, Any]]:
    force = bool(getattr(args, "force", False))
    return stop_service_by_root(root, force=force), {}


COMMANDS = {
    "health": cmd_health,
    "status": cmd_status,
    "overview": cmd_overview,
    "books": cmd_books,
    "assets": cmd_assets,
    "api": cmd_api,
    "doctor": cmd_doctor,
    "serve": cmd_serve,
    "stop": cmd_stop,
    **DOMAIN_COMMANDS,
}


def dispatch(name: str, args, root: Path) -> tuple[Any, dict[str, Any]]:
    handler = COMMANDS.get(name)
    if handler is None:
        raise CommandError(f"未知命令 {name}", kind="usage", exit_code=2)
    try:
        return handler(args, root)
    except ServiceUnavailable as exc:
        raise CommandError(str(exc), kind="service_unavailable", exit_code=3,
                           hint="执行 `novel serve` 启动服务，或附加 `--auto-serve` 自动拉起。") from exc
    except ServiceError as exc:
        raise CommandError(str(exc), kind="http", exit_code=1,
                           hint=f"HTTP {exc.http_status}" if exc.http_status else "") from exc


def resolve_root(args) -> Path:
    return data_dir(getattr(args, "data_dir", None))
