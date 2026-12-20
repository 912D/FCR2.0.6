"""Windows Job Object：父进程被强杀时连带收掉 llama-server，避免留孤儿。

单进程壳里 ``llama-server`` 是 ``python`` 的子进程。正常退出时 ``finally`` 会 stop 它，
但任务管理器结束进程、崩溃、断电式强杀时 ``finally`` 不会执行——实测会留下一个
占着 1-2 GB 内存和端口的孤儿进程，下一次启动还可能撞端口。

这里用 Windows 的 Job Object + ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``：
把子进程绑进 job，句柄随父进程死亡被系统关闭，job 里所有进程随之被终止。

设计约束：
- 只处理 Windows；其它平台 ``assign()`` 直接返回 False。
- 任何一步失败都**只记日志**，绝不影响 llama-server 正常启动（不能为了防孤儿把主功能弄挂）。
- job 句柄是模块级单例，进程存活期间一直持有（句柄一关就会杀掉所有子进程）。
"""
from __future__ import annotations

import ctypes
import logging
import os
from typing import Any

LOG = logging.getLogger("mixai.winjob")

_JOB_HANDLE: int | None = None
_JOB_FAILED = False

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel32() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    return kernel32


def _job() -> int | None:
    global _JOB_HANDLE, _JOB_FAILED
    if os.name != "nt" or _JOB_FAILED:
        return None
    if _JOB_HANDLE is not None:
        return _JOB_HANDLE
    try:
        kernel32 = _kernel32()
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW 失败")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            ctypes.c_void_p(handle),
            _JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject 失败")
        _JOB_HANDLE = int(handle)
        return _JOB_HANDLE
    except Exception as exc:  # noqa: BLE001 - 防御性：绑不上就退化
        _JOB_FAILED = True
        LOG.warning("Job Object 不可用（强杀保护失效，正常退出仍会回收）：%s", exc)
        return None


def assign(process: Any) -> bool:
    """把 ``subprocess.Popen`` 的子进程绑进 kill-on-close 的 job。

    返回 True 表示绑定成功；False 表示平台不支持或失败（调用方不需要处理）。
    """
    job = _job()
    if job is None or process is None:
        return False
    handle = getattr(process, "_handle", None)
    if handle is None:
        return False
    try:
        kernel32 = _kernel32()
        if not kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(handle))):
            err = ctypes.get_last_error()
            # 父进程已在别的 job 里时（老系统）会失败：记录但不影响启动。
            LOG.debug("AssignProcessToJobObject 失败（GetLastError=%s）", err)
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        LOG.debug("Job 绑定异常：%s", exc)
        return False


def available() -> bool:
    """仅用于自检/测试：当前平台能不能建 job。"""
    return _job() is not None
