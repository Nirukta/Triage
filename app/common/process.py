"""Process-level facts the app exports itself (no scraping on Render): memory and CPU time."""

from __future__ import annotations

import os
import time
from pathlib import Path


def memory_bytes() -> int | None:
    """Resident set size from /proc (Linux, i.e. Render); None elsewhere."""
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
    except OSError:
        return None
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return None


def memory_mb() -> float | None:
    value = memory_bytes()
    return None if value is None else round(value / (1024 * 1024), 1)


def cpu_seconds() -> float:
    times = os.times()
    return times.user + times.system


START_MONOTONIC = time.monotonic()
