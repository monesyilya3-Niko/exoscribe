"""命令实现。每个命令返回 (data, error) ，由 __main__ 统一输出与定退出码。"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .client import Client, ServiceError, ServiceUnavailable
from .discovery import (
    ServiceInfo,
    clear_service,
    data_dir,
    now_iso,
    pid_alive,
    read_service,
    stale_cleanup,
    write_service,
)
from .domain_commands import DOMAIN_COMMANDS
from .io_utils import CommandError, load_json_value, resolve_service_info

READY_TIMEOUT = 40.0


def _is_repo_root(path: Path) -> bool:
    """项目根标志：三个包 + scripts 都在（双产品线拆分后的真实布局）。"""
    return (
        (path / "packages" / "novel-desktop" / "src" / "novel_desktop").is_dir()
        and (path / "scripts").is_dir()
    ) or (path / "gui" / "launch.py").is_file()


def find_repo_root(start: Path | None = None) -> Path | None:
    """向上找项目根。开发态用；安装成独立包时应设 NOVEL_LAB_HOME。"""
    env = os.environ.get("NOVEL_LAB_HOME")
    if env and _is_repo_root(Path(env)):
        return Path(env).resolve()
    here = (start or Path(__file__)).resolve()
    for parent in [here, *here.parents]:
        if _is_repo_root(parent):
            return parent
    cwd = Path.cwd()
    for parent in [cwd, *cwd.parents]:
        if _is_repo_root(parent):
            return parent
    return None


def _desktop_launch_args(repo: Path | None) -> list[str] | None:
    """优先用桌面壳自己的入口（novel_desktop），退回家文件包（gui）。

    2026-11-30（S3a 后）：``gui.launch`` 只是兼容层；Agent 端不该依赖桥接层，
    否则「三包」形同虚设。但保留回退——老部署目录里可能没有 packages/。

    判定基于**磁盘布局**而非本进程可导入性：子进程有独立 PYTHONPATH，
    父进程能不能 import 不代表子进程能。
    """
    if repo is not None and (
            repo / "packages" / "novel-desktop" / "src" / "novel_desktop" / "launch.py").is_file():
        return [sys.executable, "-m", "novel_desktop.launch"]
    if repo is not None and (repo / "gui" / "launch.py").is_file():
        return [sys.executable, "-m", "gui.launch"]
    # 已安装场景：包在 site-packages 里，直接按模块名调用
    try:
        import importlib.util

        if importlib.util.find_spec("novel_desktop") is not None:
            return [sys.executable, "-m", "novel_desktop.launch"]
        if importlib.util.find_spec("gui") is not None:
            return [sys.executable, "-m", "gui.launch"]
    except (ImportError, ModuleNotFoundError, ValueError):
        pass
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _client(args, root: Path) -> Client:
    info, reason = _resolve_info(args, root)
    return Client(info, token=getattr(args, "token", None),
                  timeout=float(getattr(args, "timeout", 60) or 60))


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
    return {"reachable": True, "base_url": client.info.base_url,
            "service": service_info,
            "system": {
                "python": (data or {}).get("python"),
                "db_bytes": ((data or {}).get("disk") or {}).get("db_bytes"),
                "model_configured": ((data or {}).get("model") or {}).get("configured"),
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
    add("data_dir", root.is_dir(), str(root))
    add("index_db", (root / "index.db").is_file(), str(root / "index.db"))
    info = read_service(root)
    add("service_file", info is not None, str(root / "service.json"))
    if info:
        add("service_pid", pid_alive(info.pid), f"pid={info.pid}")
        try:
            Client(info, token=getattr(args, "token", None)).health(timeout=5)
            add("service_reachable", True, info.base_url)
        except (ServiceUnavailable, ServiceError) as exc:
            add("service_reachable", False, f"{info.base_url}: {exc}")
    else:
        add("service_reachable", False, "无 service.json")
    ok = all(c["ok"] for c in checks if c["check"] not in ("service_reachable", "service_file"))
    return {"ok": ok, "version": __version__, "checks": checks}, {}


def _is_spawned_service(info: ServiceInfo | None, proc_pid: int) -> bool:
    """判断 service.json 是否由刚拉起的后端写入（兼容 Windows venv 嵌套子进程）。"""
    return bool(
        info is not None
        and info.port > 0
        and info.pid
        and (info.pid == proc_pid or pid_alive(info.pid))
    )


def cmd_serve(args, root: Path) -> tuple[Any, dict[str, Any]]:
    """启动常驻服务（复用桌面端的 HTTP 服务，共用内核）。"""
    repo = find_repo_root()
    if repo is None:
        raise CommandError(
            "找不到项目根目录（packages/novel-desktop 或 gui/launch.py）",
            kind="runtime", exit_code=1,
            hint="用 NOVEL_LAB_HOME 指向 novel-lab 源码目录。")

    stale_cleanup(root)
    existing = read_service(root)
    if existing and existing.pid and pid_alive(existing.pid):
        raise CommandError(
            f"服务已在运行（pid={existing.pid}, {existing.base_url}）",
            kind="runtime", exit_code=1,
            hint="如需重启，先执行 `novel stop` 或删除 service.json。")
    clear_service(root)

    port = int(getattr(args, "port", 0) or 0) or _free_port()
    host = getattr(args, "host", None) or "127.0.0.1"
    token = getattr(args, "token", None) or os.environ.get("NOVEL_LAB_TOKEN") or ""

    env = dict(os.environ)
    env["XUAN_DATA_DIR"] = str(root)
    env["NOVEL_LAB_DATA_DIR"] = str(root)
    env["NOVEL_LAB_HOST"] = host
    env["NOVEL_LAB_MANAGED_BY"] = "novel-cli"
    env["PYTHONIOENCODING"] = "utf-8"
    # 三包路径：以源码运行时桌面壳与内核都不在默认 sys.path 上
    extra_paths = [
        repo / "packages" / "novel-core" / "src",
        repo / "packages" / "novel-desktop" / "src",
    ]
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(p) for p in extra_paths if p.is_dir()] + ([existing_pp] if existing_pp else []))
    launcher = _desktop_launch_args(repo)
    if launcher is None:
        raise CommandError(
            "找不到可用的服务入口（novel_desktop / gui）",
            kind="runtime", exit_code=1,
            hint="用 NOVEL_LAB_HOME 指向 novel-lab 源码目录，或安装 novel-desktop 包。")
    cmd = [*launcher, "--server", "--no-browser", "--port", str(port)]
    if token:
        env["NOVEL_LAB_TOKEN"] = token

    log_path = root / "service.log"
    root.mkdir(parents=True, exist_ok=True)  # 数据目录可能尚未创建（首次 serve）
    log = open(log_path, "ab")  # noqa: SIM115 - 生命周期跟随子进程
    popen_kw: dict[str, Any] = {
        "cwd": str(repo),
        "env": env,
        "stdout": log,
        "stderr": log,
    }
    if sys.platform == "win32":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, **popen_kw)

    fallback_info = ServiceInfo(
        host=host, port=port, pid=proc.pid,
        token_required=bool(token), started_at=now_iso(),
        version=__version__, token=token, managed_by="novel-cli",
    )

    # 等服务真正可用再宣告就绪；优先采用子进程自己写入的 service.json
    # （含真实监听端口与持久 Agent 令牌），绝不以空令牌覆盖它。
    deadline = time.monotonic() + READY_TIMEOUT
    last_error = ""
    probe_info = fallback_info
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log.close()
            clear_service(root)
            raise CommandError(
                f"服务进程启动即退出（返回码 {proc.returncode}）",
                kind="runtime", exit_code=1,
                hint=f"查看日志 {log_path}")
        srv_info = read_service(root)
        if srv_info is not None and _is_spawned_service(srv_info, proc.pid):
            probe_info = srv_info
            probe_token = token or srv_info.token or None
        else:
            probe_info = fallback_info
            probe_token = token or None
        try:
            Client(probe_info, token=probe_token, timeout=3).health(timeout=3)
            break
        except (ServiceUnavailable, ServiceError) as exc:
            last_error = str(exc)
            time.sleep(0.4)
    else:
        proc.terminate()
        log.close()
        clear_service(root)
        raise CommandError(
            f"服务在 {READY_TIMEOUT:.0f}s 内未就绪：{last_error}",
            kind="runtime", exit_code=1,
            hint=f"查看日志 {log_path}")

    final_info = read_service(root)
    if final_info is None or not _is_spawned_service(final_info, proc.pid):
        write_service(root, fallback_info)
        final_info = fallback_info
    ready = {
        "ready": True,
        "base_url": final_info.base_url,
        "host": final_info.host,
        "port": final_info.port,
        "pid": final_info.pid or proc.pid,
        "token_required": final_info.token_required,
        "managed_by": final_info.managed_by or "novel-cli",
        "log": str(log_path),
        "service_file": str(root / "service.json"),
    }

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
        clear_service(root)
    return {"stopped": True, "pid": final_info.pid}, {}


def _write_stop_signal(root: Path, pid: int, token: str) -> Path:
    """写凭据校验停机信号文件（避免 Windows GenerateConsoleCtrlEvent 波及宿主控制台）。"""
    root.mkdir(parents=True, exist_ok=True)
    path = root / f".stop.{int(pid)}"
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(token or "", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _clear_stop_signal(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _wait_pid_exit(pid: int, timeout_sec: float) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def cmd_stop(args, root: Path) -> tuple[Any, dict[str, Any]]:
    info = read_service(root)
    if not info:
        raise CommandError("没有记录在案的服务", kind="runtime", exit_code=1)
    force = bool(getattr(args, "force", False))
    if info.managed_by == "desktop" and not force:
        raise CommandError(
            "当前运行的是桌面版服务（managed_by=desktop），默认拒绝停止以免中断桌面窗口",
            kind="runtime", exit_code=1,
            hint="如确需强制停止桌面版，请加 --force。",
        )
    stopped = False
    graceful = False
    if info.pid and pid_alive(info.pid):
        stop_fp: Path | None = None
        try:
            if sys.platform == "win32":
                if info.pid > 0 and info.pid != os.getpid():
                    stop_fp = _write_stop_signal(root, info.pid, info.token or "")
                    graceful = _wait_pid_exit(info.pid, 3.0)
                if not graceful:
                    subprocess.run(["taskkill", "/PID", str(info.pid)],
                                   capture_output=True, check=False)
                    graceful = _wait_pid_exit(info.pid, 1.5)
                if not graceful:
                    subprocess.run(["taskkill", "/PID", str(info.pid), "/F"],
                                   capture_output=True, check=False)
                    _wait_pid_exit(info.pid, 2.0)
                stopped = not pid_alive(info.pid)
            else:
                os.kill(info.pid, signal.SIGTERM)
                graceful = _wait_pid_exit(info.pid, 3.0)
                if not graceful:
                    os.kill(info.pid, signal.SIGKILL)
                    _wait_pid_exit(info.pid, 2.0)
                stopped = not pid_alive(info.pid)
        except OSError as exc:
            raise CommandError(f"停止服务失败：{exc}", kind="runtime", exit_code=1) from exc
        finally:
            if stop_fp is not None:
                _clear_stop_signal(stop_fp)
    clear_service(root)
    return {
        "stopped": stopped,
        "pid": info.pid,
        "managed_by": info.managed_by,
        "graceful": graceful,
    }, {}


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
                           hint="执行 `novel serve` 启动服务。") from exc
    except ServiceError as exc:
        raise CommandError(str(exc), kind="http", exit_code=1,
                           hint=f"HTTP {exc.http_status}" if exc.http_status else "") from exc


def resolve_root(args) -> Path:
    return data_dir(getattr(args, "data_dir", None))
