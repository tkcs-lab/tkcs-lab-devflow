"""How many pytest-xdist workers `-n auto` starts: the CPUs this process may really use (tests/conftest.py)."""
from __future__ import annotations

import os
from pathlib import Path

CPU_MAX = Path("/sys/fs/cgroup/cpu.max")
MAX_WORKERS = 8  # more gain little here and cost memory


def worker_count(affinity: int, cpu_max: str | None, override: str | None) -> int:
    """`affinity`: usable CPUs. `cpu_max`: text of the cgroup v2 file cpu.max, None when there is none. `override`: the
    value of PYTEST_XDIST_AUTO_NUM_WORKERS. 0 means no workers: the tests run in the pytest process itself."""
    if override and override.strip().isdecimal():
        return int(override)
    cpus = affinity
    fields = (cpu_max or "").split()
    if len(fields) == 2 and fields[0].isdecimal() and fields[1].isdecimal() and int(fields[1]) > 0:
        cpus = min(cpus, int(fields[0]) // int(fields[1]))
    return 0 if cpus <= 1 else min(cpus, MAX_WORKERS)


def detect() -> int:
    try:
        cpu_max = CPU_MAX.read_text()
    except OSError:
        cpu_max = None
    affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return worker_count(affinity, cpu_max, os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"))
