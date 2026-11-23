"""How much memory this process (or another one) holds, without a third-party package.

* ``rss_mb``: resident memory (Windows: the working set), what is in RAM right now. On a machine short
  of memory Windows trims it, so a server holding 700 MB can show 50 MB here while the rest sits in the
  page file.
* ``private_mb``: memory that is the process's alone (Windows "private bytes"; Linux anonymous pages
  plus swap).
  It does not shrink when pages are swapped out, so it is the figure to watch for growth.
* ``peak_mb``: the highest ``private_mb`` so far (Windows), or the highest ``rss_mb`` (Linux, macOS).

A figure the platform cannot give is left out; :func:`usage` returns ``{}`` when nothing can be measured.
``/healthz`` reports this, and the live server's supervisor restarts the app when it passes a limit
(``scripts/live_server.py``, docs/perf/memory.md).
"""

from __future__ import annotations

import os
import sys

MB = 1024 * 1024


def _windows(pid: int) -> dict[str, float]:
    import ctypes
    import ctypes.wintypes as wt

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("PageFaultCount", wt.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    psapi = ctypes.WinDLL("psapi", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD]
    # PROCESS_QUERY_LIMITED_INFORMATION is enough and works for other users' processes too
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return {}
    try:
        c = Counters()
        c.cb = ctypes.sizeof(c)
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(c), c.cb):
            return {}
    finally:
        kernel32.CloseHandle(handle)
    return {
        "rss_mb": c.WorkingSetSize / MB,
        "private_mb": c.PrivateUsage / MB,
        "peak_mb": c.PeakPagefileUsage / MB,
    }


def _linux(pid: int) -> dict[str, float]:
    out: dict[str, float] = {}
    with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as fh:
        for line in fh:
            key, _, rest = line.partition(":")
            if key in ("VmRSS", "RssAnon", "VmSwap", "VmHWM"):
                out[key] = float(rest.split()[0]) / 1024  # kB -> MB
    if "VmRSS" not in out:
        return {}
    # anonymous pages in RAM plus what was swapped out: the process's own memory, wherever it sits
    usage = {"rss_mb": out["VmRSS"], "private_mb": out.get("RssAnon", 0.0) + out.get("VmSwap", 0.0)}
    if "VmHWM" in out:
        usage["peak_mb"] = out["VmHWM"]
    return usage


def _mac(pid: int) -> dict[str, float]:
    import subprocess

    done = subprocess.run(  # noqa: S603 - a fixed system tool
        ["/bin/ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=10
    )
    text = done.stdout.strip()
    if done.returncode != 0 or not text.isdigit():
        return {}
    usage = {"rss_mb": int(text) / 1024}
    if pid == os.getpid():
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # type: ignore[attr-defined,unused-ignore]
        usage["peak_mb"] = peak / MB  # bytes on macOS
    return usage


def usage(pid: int | None = None) -> dict[str, float]:
    """``{"rss_mb", "private_mb", "peak_mb"}`` (those that can be measured) for ``pid`` or this process,
    rounded to 0.1 MB. ``{}`` when the process is gone or the platform gives nothing."""
    pid = os.getpid() if pid is None else pid
    try:
        if sys.platform == "win32":
            raw = _windows(pid)
        elif sys.platform.startswith("linux"):
            raw = _linux(pid)
        elif sys.platform == "darwin":
            raw = _mac(pid)
        else:
            raw = {}
    except Exception:  # noqa: BLE001 - a measurement must never break the caller
        return {}
    return {k: round(v, 1) for k, v in raw.items()}


def held_mb(figures: dict[str, float] | None = None) -> float | None:
    """One number for "how much does it hold": the larger of resident and private memory (private does
    not fall when Windows swaps the process out, resident is all some platforms give). None if unknown."""
    figures = usage() if figures is None else figures
    values = [float(figures[k]) for k in ("rss_mb", "private_mb") if isinstance(figures.get(k), int | float)]
    return max(values) if values else None
