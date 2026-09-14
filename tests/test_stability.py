"""The stability gate: never touch a file that is still arriving."""

from __future__ import annotations

import threading
import time

import pytest

from unjxld import stability
from unjxld.stability import (
    SMB_MTIME_GRANULARITY,
    Stability,
    check,
    effective_interval,
    sample,
)

FAST = 0.01


def test_sample_reports_size_and_mtime(tmp_path):
    path = tmp_path / "a.dng"
    path.write_bytes(b"12345")
    got = sample(path)
    assert got.size == 5
    assert got.mtime == pytest.approx(path.stat().st_mtime)


def test_sample_of_a_missing_file_is_none(tmp_path):
    assert sample(tmp_path / "gone.dng") is None


def test_settled_file_is_stable(tmp_path):
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 1024)
    assert check(path, 3, FAST) is Stability.STABLE


def test_zero_byte_file_is_empty(tmp_path):
    path = tmp_path / "a.dng"
    path.touch()
    assert check(path, 3, FAST) is Stability.EMPTY


def test_missing_file_is_gone(tmp_path):
    assert check(tmp_path / "nope.dng", 3, FAST) is Stability.GONE


def test_file_deleted_mid_window_is_gone(tmp_path, monkeypatch):
    """Deleted between two samples. Driven off the first sample rather than a sleeping
    thread, because a thread racing a 0.4 s window loses that race on a loaded box."""
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 1024)

    def sample_then_delete(target):
        got = sample(target)  # the module-level import, not the patched attribute
        path.unlink(missing_ok=True)
        return got

    monkeypatch.setattr(stability, "sample", sample_then_delete)
    assert check(path, 6, 0.05) is Stability.GONE


def test_growing_file_is_changing(tmp_path):
    """A file still being uploaded: size moves between two samples."""
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 1024)
    done = threading.Event()

    def grow():
        while not done.wait(0.02):
            with path.open("ab") as fh:
                fh.write(b"y" * 4096)

    worker = threading.Thread(target=grow, daemon=True)
    worker.start()
    try:
        assert check(path, 4, 0.05) is Stability.CHANGING
    finally:
        done.set()
        worker.join(5)


def test_one_check_never_waits(tmp_path):
    path = tmp_path / "a.dng"
    path.write_bytes(b"x")
    started = time.monotonic()
    assert check(path, 1, 10.0) is Stability.STABLE
    assert time.monotonic() - started < 1.0


def test_stop_event_cuts_the_wait_short(tmp_path):
    """SIGTERM during a long stability window must not block shutdown."""
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 1024)
    stop = threading.Event()
    stop.set()
    started = time.monotonic()
    assert check(path, 5, 30.0, stop) is Stability.CHANGING
    assert time.monotonic() - started < 1.0


def test_interval_stretches_past_smb_granularity():
    """3 checks 0.1 s apart would see an unchanged mtime on a file still being written."""
    assert effective_interval(3, 0.1) == pytest.approx(SMB_MTIME_GRANULARITY / 2)
    assert effective_interval(2, 0.5) == pytest.approx(SMB_MTIME_GRANULARITY)


def test_generous_interval_is_left_alone():
    assert effective_interval(3, 5.0) == 5.0
    assert effective_interval(2, 2.0) == 2.0


def test_single_check_still_covers_the_granularity_gap():
    assert effective_interval(1, 0.1) == pytest.approx(SMB_MTIME_GRANULARITY)


def test_whole_window_outlives_granularity():
    for checks in range(1, 8):
        for interval in (0.0, 0.1, 1.0, 5.0):
            gaps = max(1, checks - 1)
            assert effective_interval(checks, interval) * gaps >= SMB_MTIME_GRANULARITY - 1e-9
