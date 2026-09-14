"""Decide whether a file has finished being written.

Polling, not inotify: the inbox is usually SMB, NFS or virtiofs, where change events are
unreliable or absent, and a size that stopped growing can only be observed by looking twice.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from enum import Enum

# Windows/SMB timestamps have 2 s granularity, so a sampling window shorter than that can
# see an unchanged mtime on a file that is still being written. Size carries most of the
# signal, but the window is widened to cover the gap.
SMB_MTIME_GRANULARITY = 2.0


class Stability(Enum):
    STABLE = "stable"
    CHANGING = "changing"
    EMPTY = "empty"
    GONE = "gone"


@dataclass(frozen=True)
class Sample:
    size: int
    mtime: float


def sample(path: str | os.PathLike[str]) -> Sample | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return Sample(size=st.st_size, mtime=st.st_mtime)


def effective_interval(stable_checks: int, stable_interval: float) -> float:
    """Stretch the interval so the whole window outlives SMB's 2 s mtime granularity."""
    gaps = max(1, stable_checks - 1)
    if stable_interval * gaps >= SMB_MTIME_GRANULARITY:
        return stable_interval
    return SMB_MTIME_GRANULARITY / gaps


def check(
    path: str | os.PathLike[str],
    stable_checks: int,
    stable_interval: float,
    stop: threading.Event | None = None,
) -> Stability:
    """Sample (size, mtime) `stable_checks` times and report what the file is doing.

    Blocks for roughly (stable_checks - 1) * interval. `stop` cuts the wait short and the
    result is CHANGING, which simply means "not this pass".
    """
    stop = stop or threading.Event()
    interval = effective_interval(stable_checks, stable_interval)
    first = sample(path)
    if first is None:
        return Stability.GONE
    if first.size == 0:
        return Stability.EMPTY
    for _ in range(max(0, stable_checks - 1)):
        if stop.wait(interval):
            return Stability.CHANGING
        nxt = sample(path)
        if nxt is None:
            return Stability.GONE
        if nxt.size == 0:
            return Stability.EMPTY
        if nxt != first:
            return Stability.CHANGING
        first = nxt
    return Stability.STABLE
