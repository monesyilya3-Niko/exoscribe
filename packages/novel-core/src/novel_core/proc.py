"""进程/锁文件工具（内核级，桌面端与终端端共用）。

为什么单独成模块（2026-11-30 S2）
---------------------------------
``migrate`` 需要判断「GUI 服务是否在跑」以拒绝脑裂式回滚，原先从
``gui.server`` 借 ``_pid_is_alive`` / ``_read_lock_pid``。但 ``migrate`` 属于内核、
``server`` 属于桌面壳——这构成「内核反向依赖外壳」，违反
``docs/ARCHITECTURE_dual_product.md`` 的依赖方向硬约束。

把探测逻辑提到内核后：内核不再认识 ``server``，桌面壳改为从这里 import。
函数语义与原实现**逐字一致**（含 Windows 的 ``OpenProcess`` 精确判定），
因为这套逻辑踩过两个真实坑：
- ``os.kill(pid, 0)`` 在 Windows 上对存活进程误报 ``OSError[87]``
- 对残留句柄的僵尸进程误报「存活」，会永久阻塞启动
"""
from __future__ import annotations

import os
from pathlib import Path


def win_pid_is_alive(pid: int) -> bool | None:
    """Windows 专用存活探测（``OpenProcess`` + ``GetExitCodeProcess``）。

    Returns:
        True/False 为判定结果；``None`` 表示 ctypes 探测不可用（调用方回退 os.kill）。
    """
    try:
        import ctypes
        from ctypes import wintypes
    except (ImportError, AttributeError):
        return None

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        return None

    # 显式声明签名：Win64 下 HANDLE 为指针宽度，默认 c_int 会截断句柄。
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    ctypes.set_last_error(0)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        err = ctypes.get_last_error()
        return True if err == ERROR_ACCESS_DENIED else False
    try:
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None  # 查询失败 → 交回调用方回退。
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_is_alive(pid: int) -> bool:
    """判断 pid 对应进程是否存活（跨平台，仅标准库）。"""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        probed = win_pid_is_alive(pid)
        if probed is not None:
            return probed
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def read_lock_pid(path: Path) -> int | None:
    """读取锁文件内容并解析为 pid；缺失/为空/非数字/非正数一律返回 None。"""
    try:
        raw = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw:
        return None
    try:
        pid = int(raw)
    except ValueError:
        return None
    return pid if pid > 0 else None
