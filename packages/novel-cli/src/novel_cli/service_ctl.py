"""novel-cli 后台服务生命周期管理（纯标准库，供 CLI / MCP / Shell 复用）。"""
from __future__ import annotations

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
    now_iso,
    pid_alive,
    read_service,
    stale_cleanup,
    write_service,
)
from .io_utils import CommandError, resolve_service_info

READY_TIMEOUT = 40.0


def _is_repo_root(path: Path) -> bool:
    """项目根标志：三个包 + scripts 都在（双产品线拆分后的真实布局）。"""
    return (
        (path / "packages" / "novel-desktop" / "src" / "novel_desktop").is_dir()
        and (path / "scripts").is_dir()
    ) or (path / "gui" / "launch.py").is_file()


def find_repo_root(start: Path | None = None) -> Path | None:
    """向上找项目根。开发态用；安装成独立包时可设 EXOSCRIBE_HOME / NOVEL_LAB_HOME。"""
    for env_key in ("EXOSCRIBE_HOME", "NOVEL_LAB_HOME"):
        env = os.environ.get(env_key)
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
    """优先用桌面壳自己的入口（novel_desktop），退回 gui 包。"""
    if repo is not None and (
            repo / "packages" / "novel-desktop" / "src" / "novel_desktop" / "launch.py").is_file():
        return [sys.executable, "-m", "novel_desktop.launch"]
    if repo is not None and (repo / "gui" / "launch.py").is_file():
        return [sys.executable, "-m", "gui.launch"]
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


def _is_spawned_service(info: ServiceInfo | None, proc_pid: int) -> bool:
    """判断 service.json 是否由刚拉起的后端写入（兼容 Windows venv 嵌套子进程）。"""
    return bool(
        info is not None
        and info.port > 0
        and info.pid
        and (info.pid == proc_pid or pid_alive(info.pid))
    )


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


def _clear_service_if_not_live(root: Path, *, expected_pid: int | None = None) -> None:
    """仅当记录不在案、已退出或匹配 expected_pid 时清理 service.json，防止误删并发胜出者。"""
    cur = read_service(root)
    if cur is None:
        return
    if cur.pid and pid_alive(cur.pid) and (
        expected_pid is None or int(cur.pid) != int(expected_pid)
    ):
        return
    clear_service(root)


def start_detached_service(
    root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str = "",
    managed_by: str = "novel-cli",
) -> tuple[dict[str, Any], subprocess.Popen[bytes], Any, ServiceInfo]:
    """拉起常驻后端进程并等待 /api/system/status 与 service.json 就绪。"""
    repo = find_repo_root()
    launcher = _desktop_launch_args(repo)
    if launcher is None:
        raise CommandError(
            "找不到项目根目录（packages/novel-desktop 或 gui/launch.py）",
            kind="runtime", exit_code=1,
            hint="用 NOVEL_LAB_HOME 指向 novel-lab 源码目录，或安装 novel-desktop 包。",
        )

    stale_cleanup(root)
    existing = read_service(root)
    if existing and existing.pid and pid_alive(existing.pid):
        raise CommandError(
            f"服务已在运行（pid={existing.pid}, {existing.base_url}）",
            kind="runtime", exit_code=1,
            hint="如需重启，先执行 `novel stop` 或删除 service.json。",
        )
    _clear_service_if_not_live(root)

    actual_port = int(port or 0) or _free_port()
    actual_host = host or "127.0.0.1"
    actual_token = (
        token
        or os.environ.get("EXOSCRIBE_TOKEN")
        or os.environ.get("NOVEL_LAB_TOKEN")
        or ""
    )

    env = dict(os.environ)
    env["XUAN_DATA_DIR"] = str(root)
    env["NOVEL_LAB_DATA_DIR"] = str(root)
    env["EXOSCRIBE_DATA_DIR"] = str(root)
    env["EXOSCRIBE_HOST"] = actual_host
    env["NOVEL_LAB_HOST"] = actual_host
    env["EXOSCRIBE_MANAGED_BY"] = managed_by
    env["NOVEL_LAB_MANAGED_BY"] = managed_by
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if repo is not None:
        env["EXOSCRIBE_HOME"] = str(repo)
        env["NOVEL_LAB_HOME"] = str(repo)
        extra_paths = [
            repo / "packages" / "novel-core" / "src",
            repo / "packages" / "novel-desktop" / "src",
        ]
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [str(p) for p in extra_paths if p.is_dir()]
            + ([existing_pp] if existing_pp else [])
        )

    cmd = [*launcher, "--server", "--no-browser", "--port", str(actual_port)]
    if actual_token:
        env["EXOSCRIBE_TOKEN"] = actual_token
        env["NOVEL_LAB_TOKEN"] = actual_token

    log_path = root / "service.log"
    root.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")  # noqa: SIM115 - 生命周期由调用方或进程托管
    popen_kw: dict[str, Any] = {
        "cwd": str(repo or root),
        "env": env,
        "stdout": log,
        "stderr": log,
    }
    if sys.platform == "win32":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(cmd, **popen_kw)
    except OSError as exc:
        log.close()
        raise CommandError(
            f"启动后端进程失败：{exc}",
            kind="runtime", exit_code=1,
        ) from exc

    fallback_info = ServiceInfo(
        host=actual_host,
        port=actual_port,
        pid=proc.pid,
        token_required=bool(actual_token),
        started_at=now_iso(),
        version=__version__,
        token=actual_token,
        managed_by=managed_by,
    )

    deadline = time.monotonic() + READY_TIMEOUT
    last_error = ""
    probe_info = fallback_info
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log.close()
            _clear_service_if_not_live(root, expected_pid=proc.pid)
            raise CommandError(
                f"服务进程启动即退出（返回码 {proc.returncode}）",
                kind="runtime", exit_code=1,
                hint=f"查看日志 {log_path}",
            )
        srv_info = read_service(root)
        if srv_info is not None and _is_spawned_service(srv_info, proc.pid):
            probe_info = srv_info
            probe_token = actual_token or srv_info.token or None
        else:
            probe_info = fallback_info
            probe_token = actual_token or None
        try:
            Client(probe_info, token=probe_token, timeout=3).health(timeout=3)
            break
        except (ServiceUnavailable, ServiceError) as exc:
            last_error = str(exc)
            time.sleep(0.4)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        _clear_service_if_not_live(root, expected_pid=proc.pid)
        raise CommandError(
            f"服务在 {READY_TIMEOUT:.0f}s 内未就绪：{last_error}",
            kind="runtime", exit_code=1,
            hint=f"查看日志 {log_path}",
        )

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
        "managed_by": final_info.managed_by or managed_by,
        "log": str(log_path),
        "service_file": str(root / "service.json"),
    }
    return ready, proc, log, final_info


def start_background_service(
    root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str = "",
    managed_by: str = "novel-cli",
) -> ServiceInfo:
    """后台启动后端服务并关闭父进程日志文件句柄，仅返回 ServiceInfo。"""
    _ready, _proc, log, final_info = start_detached_service(
        root, host=host, port=port, token=token, managed_by=managed_by,
    )
    try:
        log.close()
    except OSError:
        pass
    return final_info


def stop_service_by_root(
    root: Path,
    *,
    force: bool = False,
    expected_pid: int | None = None,
) -> dict[str, Any]:
    """停止指定数据目录下的后台服务（默认保护 desktop 管理的服务）。"""
    info = read_service(root)
    if not info:
        raise CommandError("没有记录在案的服务", kind="runtime", exit_code=1)
    if expected_pid is not None and info.pid and int(info.pid) != int(expected_pid):
        return {
            "stopped": False,
            "skipped": True,
            "reason": "pid_mismatch",
            "pid": info.pid,
            "expected_pid": int(expected_pid),
            "managed_by": info.managed_by,
            "graceful": False,
        }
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
    }


def ensure_service_running(
    args: Any,
    root: Path,
    *,
    managed_by: str = "novel-cli",
) -> tuple[ServiceInfo, bool]:
    """确保目标数据目录存在可达服务；若尚未运行则按需自动拉起并返回 started_by_us。"""
    if getattr(args, "base_url", None):
        return resolve_service_info(args, root), False

    stale_cleanup(root)
    existing = read_service(root)
    token = getattr(args, "token", None)
    if existing and (not existing.pid or pid_alive(existing.pid)):
        try:
            Client(existing, token=token, timeout=3.0).health(timeout=3.0)
            return existing, False
        except (ServiceUnavailable, ServiceError):
            time.sleep(0.3)
            try:
                Client(existing, token=token, timeout=3.0).health(timeout=3.0)
                return existing, False
            except (ServiceUnavailable, ServiceError):
                pass

    raw_token = str(
        token
        or os.environ.get("EXOSCRIBE_TOKEN")
        or os.environ.get("NOVEL_LAB_TOKEN")
        or ""
    )
    try:
        info = start_background_service(
            root,
            token=raw_token,
            managed_by=managed_by,
        )
        return info, True
    except CommandError:
        for _ in range(3):
            time.sleep(0.3)
            cur = read_service(root)
            if cur and (not cur.pid or pid_alive(cur.pid)):
                try:
                    Client(cur, token=token, timeout=3.0).health(timeout=3.0)
                    return cur, False
                except (ServiceUnavailable, ServiceError):
                    continue
        raise
