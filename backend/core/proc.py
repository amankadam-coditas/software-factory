"""Process-tree ownership for every subprocess the factory starts.

POSIX: the child leads a new session, so `killpg` reaches every descendant even after
the leader exits. Windows: the child is placed in a Job Object; terminating the job
kills every process in it, including orphans whose parent already exited (which
`taskkill /T` cannot find)."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from typing import Any

IS_WINDOWS = sys.platform == "win32"


def spawn_kwargs() -> dict[str, Any]:
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


class ProcessTree:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self._job = None
        if IS_WINDOWS:
            self._job = _win_job_for(proc.pid)

    async def kill(self, grace_s: float = 0.0) -> None:
        """Kill the process and all descendants. Safe to call more than once and after
        the main process has already exited."""
        if IS_WINDOWS:
            if self._job is not None:
                _win_terminate_job(self._job)
            elif self.proc.returncode is None:
                p = await asyncio.create_subprocess_exec(
                    "taskkill", "/PID", str(self.proc.pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await p.wait()
        else:
            if grace_s > 0 and self.proc.returncode is None:
                _killpg(self.proc.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(self.proc.wait(), grace_s)
                except asyncio.TimeoutError:
                    pass
            _killpg(self.proc.pid, signal.SIGKILL)
        if self.proc.returncode is None:
            try:
                await asyncio.wait_for(self.proc.wait(), 10)
            except asyncio.TimeoutError:
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass

    def close(self) -> None:
        if IS_WINDOWS and self._job is not None:
            _win_close(self._job)
            self._job = None


def _killpg(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


# ---- Windows Job Objects via ctypes -------------------------------------------------
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _JobObjectExtendedLimitInformation = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC_LIMIT(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _EXTENDED_LIMIT(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _win_job_for(pid: int):
        job = _k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _k32.SetInformationJobObject(job, _JobObjectExtendedLimitInformation,
                                     ctypes.byref(info), ctypes.sizeof(info))
        h = _k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        ok = bool(h) and bool(_k32.AssignProcessToJobObject(job, h))
        if h:
            _k32.CloseHandle(h)
        if not ok:
            _k32.CloseHandle(job)
            return None
        return job

    def _win_terminate_job(job) -> None:
        _k32.TerminateJobObject(job, 1)

    def _win_close(job) -> None:
        _k32.CloseHandle(job)
else:  # pragma: no cover - POSIX stubs
    def _win_job_for(pid: int):
        return None

    def _win_terminate_job(job) -> None:
        return None

    def _win_close(job) -> None:
        return None
