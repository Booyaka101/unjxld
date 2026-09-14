"""The ledger is what stops the sidecar reconverting the library every 30 seconds."""

from __future__ import annotations

import os
import threading

import pytest

from files import put_bytes
from unjxld.ledger import CONVERTED, PASSTHROUGH, QUARANTINED, Ledger, content_key


@pytest.fixture()
def ledger(tmp_path):
    db = Ledger(tmp_path / "state" / "unjxld.sqlite3")
    yield db
    db.close()


def test_key_is_content_not_path(tmp_path):
    body = os.urandom(4096)
    a = put_bytes(tmp_path / "2025" / "10" / "a.dng", body)
    b = put_bytes(tmp_path / "elsewhere" / "renamed.dng", body)
    assert content_key(a) == content_key(b)


def test_key_changes_with_content(tmp_path):
    a = put_bytes(tmp_path / "a.dng", b"x" * 4096)
    b = put_bytes(tmp_path / "b.dng", b"x" * 4095 + b"y")
    assert content_key(a) != content_key(b)


def test_key_notices_a_middle_edit_via_size(tmp_path):
    """Head and tail hashes can collide on a middle-only edit, so size carries that case."""
    a = put_bytes(tmp_path / "a.dng", b"head" + b"\0" * 100 + b"tail")
    b = put_bytes(tmp_path / "b.dng", b"head" + b"\0" * 101 + b"tail")
    assert content_key(a) != content_key(b)


def test_key_survives_a_file_smaller_than_the_window(tmp_path):
    tiny = put_bytes(tmp_path / "tiny.dng", b"1234")
    key = content_key(tiny)
    assert key.startswith("4:")
    assert len(key.split(":")) == 3


def test_key_on_a_file_larger_than_two_windows(tmp_path):
    body = bytearray(os.urandom(3 * 1024 * 1024))
    a = put_bytes(tmp_path / "a.dng", bytes(body))
    body[len(body) // 2] ^= 0xFF
    b = put_bytes(tmp_path / "b.dng", bytes(body))
    # Only the untouched middle differs, so this pair is expected to collide. Documented,
    # not accidental: the daemon also stats and probes before trusting a ledger hit.
    assert content_key(a) == content_key(b)


def test_zero_byte_file_has_a_key(tmp_path):
    assert content_key(put_bytes(tmp_path / "z.dng", b"")).startswith("0:")


def test_missing_file_raises(tmp_path):
    with pytest.raises(OSError):
        content_key(tmp_path / "nope.dng")


def test_roundtrip(ledger):
    ledger.record("k1", src_path="/inbox/a.dng", rel_path="a.dng", outcome=CONVERTED,
                  rung="lossless", in_bytes=100, out_bytes=220, secs=1.5,
                  dnglab_version="0.8.0", out_path="/outbox/a.dng", detail="ok")
    row = ledger.get("k1")
    assert row.outcome == CONVERTED
    assert row.rung == "lossless"
    assert row.in_bytes == 100
    assert row.out_bytes == 220
    assert row.secs == pytest.approx(1.5)
    assert row.dnglab_version == "0.8.0"
    assert row.ts > 0


def test_unknown_key_is_none(ledger):
    assert ledger.get("nothing") is None


def test_record_replaces(ledger):
    ledger.record("k", src_path="a", rel_path="a", outcome=QUARANTINED, in_bytes=1)
    ledger.record("k", src_path="a", rel_path="a", outcome=CONVERTED, in_bytes=1, out_bytes=2)
    assert ledger.get("k").outcome == CONVERTED
    assert ledger.counts() == {CONVERTED: 1}


def test_forget(ledger):
    ledger.record("k", src_path="a", rel_path="a", outcome=CONVERTED, in_bytes=1)
    ledger.forget("k")
    assert ledger.get("k") is None
    ledger.forget("k")  # forgetting twice is not an error


def test_counts_group_by_outcome(ledger):
    for i in range(3):
        ledger.record(f"c{i}", src_path="a", rel_path="a", outcome=CONVERTED, in_bytes=1)
    ledger.record("p", src_path="b", rel_path="b", outcome=PASSTHROUGH, in_bytes=1)
    assert ledger.counts() == {CONVERTED: 3, PASSTHROUGH: 1}


def test_survives_reopen(tmp_path):
    path = tmp_path / "state" / "unjxld.sqlite3"
    first = Ledger(path)
    first.record("k", src_path="a", rel_path="a", outcome=CONVERTED, in_bytes=7)
    first.close()
    second = Ledger(path)
    try:
        assert second.get("k").in_bytes == 7
    finally:
        second.close()


def test_creates_its_parent_directory(tmp_path):
    nested = tmp_path / "deep" / "deeper" / "unjxld.sqlite3"
    db = Ledger(nested)
    db.close()
    assert nested.exists()


def test_concurrent_writers(ledger):
    """UNJXLD_CONCURRENCY > 1 means several threads hit one connection."""
    errors: list[BaseException] = []

    def worker(start: int) -> None:
        try:
            for i in range(start, start + 50):
                ledger.record(f"k{i}", src_path="a", rel_path="a", outcome=CONVERTED, in_bytes=i)
                ledger.get(f"k{i}")
                ledger.counts()
        except BaseException as exc:  # noqa: BLE001 - the point is to see any thread failure
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n * 50,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    assert ledger.counts() == {CONVERTED: 200}


def test_unicode_paths_round_trip(ledger):
    rel = "2025/10/家族写真 \U0001f4f7.dng"
    ledger.record("u", src_path=f"/inbox/{rel}", rel_path=rel, outcome=CONVERTED, in_bytes=1)
    assert ledger.get("u").rel_path == rel


def test_the_stat_cache_returns_the_key_for_an_untouched_file(tmp_path, ledger):
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 4096)
    st = path.stat()
    ledger.remember_key(path, st, "k1")
    assert ledger.cached_key(path, st) == "k1"


def test_the_stat_cache_misses_when_the_file_moved(tmp_path, ledger):
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 4096)
    ledger.remember_key(path, path.stat(), "k1")
    path.write_bytes(b"x" * 8192)
    assert ledger.cached_key(path, path.stat()) is None


def test_the_stat_cache_is_per_path(tmp_path, ledger):
    first = tmp_path / "a.dng"
    first.write_bytes(b"x" * 4096)
    ledger.remember_key(first, first.stat(), "k1")
    second = tmp_path / "b.dng"
    second.write_bytes(b"x" * 4096)
    assert ledger.cached_key(second, second.stat()) is None


def test_pruning_drops_cache_rows_for_files_that_left_the_inbox(tmp_path, ledger):
    gone, stays = tmp_path / "gone.dng", tmp_path / "stays.dng"
    for path in (gone, stays):
        path.write_bytes(b"x" * 4096)
        ledger.remember_key(path, path.stat(), path.name)
    assert ledger.prune_stat_cache([stays]) == 1
    assert ledger.cached_key(stays, stays.stat()) == "stays.dng"
    assert ledger.cached_key(gone, gone.stat()) is None


def test_pruning_an_empty_inbox_clears_the_cache_without_touching_the_ledger(tmp_path, ledger):
    path = tmp_path / "a.dng"
    path.write_bytes(b"x" * 4096)
    ledger.remember_key(path, path.stat(), "k1")
    ledger.record("k1", src_path=str(path), rel_path="a.dng", outcome=CONVERTED, in_bytes=4096)
    assert ledger.prune_stat_cache([]) == 1
    assert ledger.cached_key(path, path.stat()) is None
    assert ledger.get("k1") is not None
