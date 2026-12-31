"""One Windows ingestion process. No output reuse, RSS sampling, or job limits."""
from __future__ import annotations

import ctypes as c
import json
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter_ns as clock

from .download import ROOT


class _JobCounts(c.Structure):
    # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    _fields_ = [(k, c.c_int64) for k in ("user", "kernel", "period_user", "period_kernel")] + [
        (k, c.c_uint32) for k in ("faults", "total", "active", "terminated")
    ]


class _Memory(c.Structure):
    # PROCESS_MEMORY_COUNTERS
    _fields_ = [("size", c.c_uint32), ("faults", c.c_uint32)] + [
        (k, c.c_size_t) for k in ("peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                                 "nonpaged", "pagefile", "peak_pagefile")
    ]


@contextmanager
def solo_job():
    """Use only in a disposable worker. Count children even if they exit before the read."""
    kernel = c.WinDLL("kernel32", use_last_error=True)
    handle, dword = c.c_void_p, c.c_uint32
    create = kernel.CreateJobObjectW
    create.argtypes, create.restype = (handle, c.c_wchar_p), handle
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = (handle, handle)
    query = kernel.QueryInformationJobObject
    query.argtypes = (handle, dword, c.POINTER(_JobCounts), dword, handle)
    memory = kernel.K32GetProcessMemoryInfo
    memory.argtypes = (handle, c.POINTER(_Memory), dword)
    kernel.CloseHandle.argtypes = (handle,)
    kernel.GetCurrentProcess.restype = handle
    current = kernel.GetCurrentProcess()
    job = create(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        if not assign(job, current):
            raise c.WinError(c.get_last_error())

        def peak():
            counters = _Memory()
            counters.size = c.sizeof(counters)
            if not memory(current, c.byref(counters), counters.size):
                raise c.WinError(c.get_last_error())
            counts = _JobCounts()
            # 1 = JobObjectBasicAccountingInformation. Job commit peak is not RSS.
            if not query(job, 1, c.byref(counts), c.sizeof(counts), None):
                raise c.WinError(c.get_last_error())
            if counts.total != 1 or counts.active != 1:
                raise RuntimeError("Unexpected descendant, cannot report a single-process peak")
            if not counters.peak_ws:
                raise RuntimeError("Missing working set peak")
            return counters.peak_ws

        yield peak
    finally:
        kernel.CloseHandle(job)


def measure(folder, index, pins, peak, *, raw=None):
    from . import scheduler

    if type(index) is not int or not 0 <= index < 6:
        raise ValueError("Unexpected trial number")
    names = {f"{s}_operational_readouts.csv" for s in scheduler.PARTS}
    if (set(pins) != names or len(set(pins.values())) != 2
            or not all(re.fullmatch("[0-9a-f]{64}", v) for v in pins.values())):
        raise ValueError("Two different input digests required")
    target = folder / f"trial-{index}"
    target.mkdir()  # Refuse even an old empty directory.
    raw = folder / "raw" if raw is None else raw
    if any((raw / name).resolve() != raw / name for name in names):
        raise ValueError("Input redirection")
    start = clock()
    parts = scheduler.run_once(raw, target, pins)
    elapsed = clock() - start
    return dict(index=index, wall_ns=elapsed, peak_rss_bytes=peak(), parts=parts)


def main():
    folder, index, pins = json.load(sys.stdin)
    folder = Path(folder)
    if (folder.resolve() != folder or not folder.is_relative_to(ROOT)
            or not folder.name.startswith(("synthetic-", "development-"))):
        raise ValueError("Expected a project-local benchmark directory")
    with solo_job() as peak:
        raw = None
        if folder.name.startswith("development-"):
            from .bench_dev import worker_source

            raw = worker_source(folder, pins)
        print(json.dumps(measure(folder, index, pins, peak, raw=raw), allow_nan=False))


if __name__ == "__main__":
    main()
