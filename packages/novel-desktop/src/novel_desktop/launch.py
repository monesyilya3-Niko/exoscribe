#!/usr/bin/env python3
"""GUI 启动脚本：``python gui/launch.py``。

职责：解析端口 → 起 ThreadingHTTPServer → 自动弹浏览器 → 阻塞运行 → 优雅停机。

支持 ``--check`` 自检模式：只做 import 与路径校验，不起服务、不弹浏览器，
供 CI / 交付前冒烟测试使用。
"""
from __future__ import annotations

import argparse
import sys
import webbrowser


def _ensure_sys_path() -> None:
    """确保项目根目录在 sys.path 上，使内核与桌面端模块可解析。

    必须最先调用（在任何 ``from novel_core import`` 之前），否则直接执行本文件时
    直接执行时 sys.path 里只有 ``gui/`` 而没有项目根目录。
    """

    from . import REPO_ROOT

    root = REPO_ROOT
    if root is not None and str(root) not in sys.path:
        sys.path.insert(0, str(root))


_ensure_sys_path()

from novel_core import config  # noqa: E402


def run_check() -> int:
    """自检：import 全部后端模块，校验路径，不弹浏览器。"""
    from novel_core import engine_adapter, services, sse, state_store

    from . import router, server

    # 名字直接从模块对象派生。原先另抄一份 names 字符串列表与模块列表 zip：
    # 加模块时漏改 names 就会静默少打一行自检结果，让自检报告看起来是绿的。
    for mod in (engine_adapter, router, server, services, sse, state_store):
        print(f"[check] import {mod.__name__} ... OK")

    if config.DIST_DIR.is_dir():
        print(f"[check] 静态目录存在: {config.DIST_DIR}")
    else:
        print(f"[check] 警告: 未找到前端构建产物 {config.DIST_DIR}（先 npm run build）")

    # 校验 scripts/ 原子函数可被 adapter 直接调用。
    ok = engine_adapter.adapter_self_check()
    print(f"[check] engine_adapter 自检: {'OK' if ok else 'FAIL'}")
    return 0 if ok else 1


def _start_parent_watchdog(server) -> None:
    """Electron 模式下看护父进程，父死则自行退出（2026-10-13 审计修复 ELE-03）。

    为什么需要：桌面版主进程被**强杀**（任务管理器结束进程、崩溃、断电）时，
    Electron 的 ``before-quit`` / ``window-all-closed`` 都不会触发——
    ``stopBackend()`` 没机会执行，后端变成**孤儿进程**。它仍持有单实例锁
    （gui_state/.lock）与端口，于是此后每次启动都报"后端服务未能启动"，
    用户既不知道原因也无从恢复（后端 pid 是活的，stale 锁清理不会介入）。

    修法：后端自己盯着父进程 pid，**定期探活**；父进程消失就主动
    ``server.shutdown()``，让进程正常退出并释放锁与端口。

    为什么由后端做而不是 Electron 做：Electron 侧无法覆盖"自己被强杀"
    这种场景——钩子根本没机会跑。只有被监护方能可靠感知监护者消失。

    ⚠️ 必须用**探活**而不是比较 ``os.getppid()``（实测发现）：
    Windows 上父进程退出后 ``getppid()`` **仍返回原 pid**（不像 Linux 会
    变成 1 或 0）——实测子进程在父死后连续 12 次采样都读到同一个已死 pid。
    故只能主动探活那个 pid，用 ``server._pid_is_alive``（它内部走
    ctypes OpenProcess，对僵尸进程与权限受限都有正确处理）。

    仅在 ``--no-browser``（Electron 模式）下启用：浏览器直连模式没有
    "父进程"概念（用户直接跑 python gui/launch.py），误判会杀掉正常服务。
    """
    import os
    import threading
    import time

    parent_pid = os.getppid()
    if parent_pid <= 1:
        print("[GUI] 父进程 pid 异常，跳过看护")
        return

    from novel_core.logging_setup import get_logger as _get_logger

    from . import server as _server_mod
    is_alive = _server_mod._pid_is_alive
    _wlog = _get_logger("watchdog")

    def _watch() -> None:
        while True:
            time.sleep(2.0)
            try:
                if not is_alive(parent_pid):
                    print("[GUI] 父进程已退出，后端自动停止（释放锁与端口）")
                    server.shutdown()
                    return
            except Exception as exc:  # noqa: BLE001 — 瞬时异常只记日志，不终止看护循环
                _wlog.warning("父进程探活瞬时异常（继续看护）: %s", exc)

    threading.Thread(target=_watch, daemon=True, name="parent-watchdog").start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="novel-lab GUI 启动脚本")
    parser.add_argument("--port", type=int, default=None, help="指定端口（默认 8000，占用自动 +1）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动弹浏览器")
    parser.add_argument(
        "--server",
        action="store_true",
        help="服务端部署模式：不弹浏览器、不生成握手令牌（无 Electron 消费端），"
             "必须配合 NOVEL_LAB_TOKEN 使用；对外监听时由 NOVEL_LAB_HOST 指定地址",
    )
    parser.add_argument("--check", action="store_true", help="只做自检，不起服务")
    args = parser.parse_args(argv)

    if args.check:
        return run_check()

    _ensure_sys_path()

    import secrets

    from novel_core.logging_setup import setup_logging

    from .server import GuiServer, install_shutdown_signals

    setup_logging()

    # Electron 模式（--no-browser）：生成身份握手 token，防止端口被抢占伪造。
    # 服务端部署（--server）不生成：没有 Electron 消费端去取 stdout 里的令牌，
    # 生成了只会让所有请求 403。服务端靠 NOVEL_LAB_TOKEN 鉴权。
    handshake_token = secrets.token_urlsafe(32) if (args.no_browser and not args.server) else None

    server = GuiServer(preferred_port=args.port, handshake_token=handshake_token)
    host, port = server.start()
    install_shutdown_signals()
    url = f"http://{host}:{port}/"
    print(f"[GUI] 暮冬念春 服务已启动: {url}")
    if handshake_token:
        print(f"[GUI] 握手令牌: {handshake_token}")
    if args.server:
        # 服务端模式：把访问方式直接打出来，免得部署者去翻文档猜 ?auth= 怎么拼。
        from novel_core import config as _cfg

        if _cfg.API_TOKEN:
            print(f"[GUI] 服务端模式：请用 {url}?auth=<NOVEL_LAB_TOKEN> 访问")
        else:
            print("[GUI] 警告：未设置 NOVEL_LAB_TOKEN，本服务无鉴权，仅限本机使用。")
    print("[GUI] 按 Ctrl+C 停止。")

    # Electron 模式：看护父进程，避免主进程被强杀后成为孤儿占锁（ELE-03）。
    # 服务端模式不做看护（父进程通常就是服务管理器，看护反而会误杀）。
    if args.no_browser and not args.server:
        _start_parent_watchdog(server)

    if not args.no_browser and not args.server:
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001 — 弹窗失败不阻断服务。
            print(f"[GUI] 自动打开浏览器失败（可手动访问 {url}）: {exc}")

    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        print("\n[GUI] 收到中断，正在停止 ...")
    finally:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
