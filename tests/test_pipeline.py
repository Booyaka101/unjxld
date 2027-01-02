"""Pipeline decisions that do not need dnglab: scanning, passthrough, quarantine, replay.

The rungs themselves are exercised for real in test_e2e.py.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

import tiffbuild as tb
from fakes import UNSUPPORTED, FakeRunner
from files import put_bytes
from unjxld import pipeline as pipeline_module
from unjxld.config import Config
from unjxld.convert import AUTO_SKIP, PROCESS_RAW, RungResult, convert, should_auto_skip
from unjxld.dngprobe import LIBRAW_CAPS_DNGSDK, LibRawCapabilities, probe
from unjxld.ledger import FAILED, PASSTHROUGH, QUARANTINED, Ledger, content_key
from unjxld.log import configure
from unjxld.metrics import Metrics
from unjxld.pipeline import (
    DEFERRED,
    REUSED,
    SKIPPED,
    TEMP_PREFIX,
    Pipeline,
    exif_timestamp,
    iter_candidates,
    sweep_temp,
)


@pytest.fixture(autouse=True)
def quiet_logs():
    configure("json")


@pytest.fixture()
def bench(tmp_path):
    class Bench:
        def __init__(self):
            self.cfg = Config(
                inbox=tmp_path / "inbox",
                outbox=tmp_path / "outbox",
                quarantine=tmp_path / "quarantine",
                originals_dir=tmp_path / "originals",
                state=tmp_path / "state",
                stable_checks=1,
                stable_interval=0.01,
            )
            for d in (self.cfg.inbox, self.cfg.outbox, self.cfg.quarantine, self.cfg.state):
                d.mkdir(parents=True, exist_ok=True)
            self.ledger = Ledger(self.cfg.ledger_path)
            self.metrics = Metrics("0.8.0")
            self.runner = FakeRunner()
            self.stop = threading.Event()

        def pipeline(self, **overrides) -> Pipeline:
            cfg = replace(self.cfg, **overrides) if overrides else self.cfg
            return Pipeline(cfg, self.ledger, self.metrics, self.runner, "0.8.0", self.stop)

        def put(self, rel: str, data: bytes) -> Path:
            return put_bytes(self.cfg.inbox / rel, data)

    b = Bench()
    yield b
    b.ledger.close()


NON_JXL = tb.dng(primary=tb.raw_ifd(compression=7))
JXL_DNG = tb.dng(primary=tb.raw_ifd())
# A JPEG that someone renamed to .dng: SOI then APP0/JFIF.
JPEG_NAMED_DNG = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"JFIF" + bytes(4096)


@pytest.fixture()
def hash_calls(monkeypatch):
    """Every content_key call the pipeline makes, so a needless rehash is visible."""
    real = pipeline_module.content_key
    calls = []
    monkeypatch.setattr(pipeline_module, "content_key", lambda p: calls.append(p) or real(p))
    return calls


def test_exif_timestamp_is_utc():
    assert exif_timestamp("2025:10:05 14:22:23") == 1759674143.0


@pytest.mark.parametrize("value", [None, "", "not a date", "2025-10-05T14:22:23"])
def test_exif_timestamp_rejects_junk(value):
    assert exif_timestamp(value) is None


def test_exif_timestamp_ignores_a_subsecond_suffix():
    assert exif_timestamp("2025:10:05 14:22:23.51") == 1759674143.0


def test_scan_is_recursive_and_case_insensitive(tmp_path):
    root = tmp_path / "inbox"
    for rel in ("a.dng", "SHOUT.DNG", "2025/10/b.Dng", "nested/deep/c.dng", "d.jpg", "e.dngx"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    found = {p.name for p in iter_candidates(root)}
    assert found == {"a.dng", "SHOUT.DNG", "b.Dng", "c.dng"}


def test_scan_skips_dot_directories(tmp_path):
    root = tmp_path / "inbox"
    (root / ".unjxld-tmp").mkdir(parents=True)
    (root / ".unjxld-tmp" / "half.dng").write_bytes(b"x")
    (root / "real.dng").write_bytes(b"x")
    assert [p.name for p in iter_candidates(root)] == ["real.dng"]


def test_scan_skips_appledouble_stubs(tmp_path):
    """macOS on an SMB share writes a 4 KB ._name.dng beside every real one."""
    root = tmp_path / "inbox"
    root.mkdir(parents=True)
    (root / "real.dng").write_bytes(b"x")
    (root / "._real.dng").write_bytes(b"x")
    assert [p.name for p in iter_candidates(root)] == ["real.dng"]


def test_scan_of_a_missing_root_yields_nothing(tmp_path):
    assert list(iter_candidates(tmp_path / "nope")) == []


@pytest.mark.skipif(os.name == "nt", reason="symlinks need elevation on Windows")
def test_scan_does_not_follow_symlinks(tmp_path):
    root = tmp_path / "inbox"
    other = tmp_path / "other"
    other.mkdir(parents=True)
    (other / "linked.dng").write_bytes(b"x")
    root.mkdir()
    (root / "real.dng").write_bytes(b"x")
    (root / "into").symlink_to(other, target_is_directory=True)
    (root / "alias.dng").symlink_to(other / "linked.dng")
    assert [p.name for p in iter_candidates(root)] == ["real.dng"]


def test_passthrough_is_byte_identical(bench):
    src = bench.put("2023/08/ordinary.dng", NON_JXL)
    outcome = bench.pipeline().process(src)
    assert outcome.action == PASSTHROUGH
    out = bench.cfg.outbox / "2023/08/ordinary.dng"
    assert out.read_bytes() == NON_JXL
    assert bench.metrics.snapshot()["unjxld_passthrough_total"] == 1


def test_passthrough_is_off_when_only_unreadable_is_false(bench):
    """With ONLY_UNREADABLE=false even a readable DNG goes to the ladder, which has no
    dnglab here, so it quarantines rather than silently copying."""
    src = bench.put("ordinary.dng", NON_JXL)
    outcome = bench.pipeline(only_unreadable=False).process(src)
    assert outcome.action == QUARANTINED
    assert not (bench.cfg.outbox / "ordinary.dng").exists()


def test_unreadable_non_jxl_is_still_converted(bench):
    bench.runner.text = UNSUPPORTED
    src = bench.put("odd.dng", NON_JXL)
    assert bench.pipeline().process(src).action == QUARANTINED
    assert (bench.cfg.quarantine / "odd.dng").exists()


def test_zero_byte_file_is_deferred_not_quarantined(bench):
    src = bench.put("empty.dng", b"")
    outcome = bench.pipeline().process(src)
    assert outcome.action == DEFERRED
    assert outcome.detail == "empty"
    assert bench.metrics.snapshot()["unjxld_quarantined_total"] == 0


def test_non_dng_with_a_dng_extension_is_quarantined(bench):
    src = bench.put("photo.dng", JPEG_NAMED_DNG)
    outcome = bench.pipeline().process(src)
    assert outcome.action == QUARANTINED
    assert (bench.cfg.quarantine / "photo.dng").exists()
    note = bench.cfg.quarantine / "photo.dng.unjxld.txt"
    assert "reason:" in note.read_text(encoding="utf-8")
    assert bench.metrics.snapshot()["unjxld_quarantined_total"] == 1


def test_plain_tiff_is_quarantined_as_not_a_dng(bench):
    src = bench.put("scan.dng", tb.build([tb.raw_ifd(compression=1)]))
    outcome = bench.pipeline().process(src)
    assert outcome.action == QUARANTINED
    assert "not a DNG" in outcome.detail


def test_a_quarantined_file_is_not_retried(bench):
    src = bench.put("photo.dng", JPEG_NAMED_DNG)
    pipe = bench.pipeline()
    pipe.process(src)
    # The original was moved out, so put the same bytes back and expect a ledger hit.
    again = bench.put("photo.dng", JPEG_NAMED_DNG)
    outcome = pipe.process(again)
    assert outcome.action == SKIPPED
    assert bench.metrics.snapshot()["unjxld_quarantined_total"] == 1


def test_a_newer_dnglab_gets_another_go_at_a_quarantined_file(bench):
    """Quarantine is a verdict about one dnglab build, not about the file forever."""
    src = bench.put("photo.dng", JPEG_NAMED_DNG)
    bench.pipeline().process(src)
    upgraded = Pipeline(bench.cfg, bench.ledger, bench.metrics, bench.runner, "0.9.0", bench.stop)
    again = bench.put("photo.dng", JPEG_NAMED_DNG)
    assert upgraded.process(again).action == QUARANTINED
    assert bench.metrics.snapshot()["unjxld_quarantined_total"] == 2


def test_retry_quarantined_forces_the_retry_on_the_same_dnglab(bench):
    src = bench.put("photo.dng", JPEG_NAMED_DNG)
    bench.pipeline().process(src)
    again = bench.put("photo.dng", JPEG_NAMED_DNG)
    assert bench.pipeline(retry_quarantined=True).process(again).action == QUARANTINED


def test_a_second_pass_does_nothing(bench):
    src = bench.put("ordinary.dng", NON_JXL)
    pipe = bench.pipeline()
    assert pipe.process(src).action == PASSTHROUGH
    before = (bench.cfg.outbox / "ordinary.dng").stat().st_mtime_ns
    assert pipe.process(src).action == SKIPPED
    assert (bench.cfg.outbox / "ordinary.dng").stat().st_mtime_ns == before
    assert bench.metrics.snapshot()["unjxld_passthrough_total"] == 1


def test_the_same_content_at_a_new_path_is_copied_not_reconverted(bench):
    pipe = bench.pipeline()
    first = bench.put("2023/08/a.dng", NON_JXL)
    pipe.process(first)
    second = bench.put("albums/holiday/a.dng", NON_JXL)
    outcome = pipe.process(second)
    assert outcome.action == REUSED
    assert (bench.cfg.outbox / "albums/holiday/a.dng").read_bytes() == NON_JXL
    assert bench.metrics.snapshot()["unjxld_reused_total"] == 1
    assert bench.metrics.snapshot()["unjxld_passthrough_total"] == 1


def test_a_ledger_hit_whose_output_was_deleted_reconverts(bench):
    pipe = bench.pipeline()
    src = bench.put("a.dng", NON_JXL)
    pipe.process(src)
    (bench.cfg.outbox / "a.dng").unlink()
    assert pipe.process(src).action == PASSTHROUGH
    assert (bench.cfg.outbox / "a.dng").exists()


def test_sidecar_xmp_follows_the_photo(bench):
    src = bench.put("a.dng", NON_JXL)
    (bench.cfg.inbox / "a.xmp").write_text("<x:xmpmeta/>", encoding="utf-8")
    bench.pipeline().process(src)
    assert (bench.cfg.outbox / "a.xmp").read_text(encoding="utf-8") == "<x:xmpmeta/>"


def test_double_suffix_sidecar_keeps_its_name(bench):
    """darktable only looks for photo.dng.xmp, so renaming it to photo.xmp loses the edits."""
    src = bench.put("a.dng", NON_JXL)
    (bench.cfg.inbox / "a.dng.xmp").write_text("<x:xmpmeta/>", encoding="utf-8")
    bench.pipeline().process(src)
    assert (bench.cfg.outbox / "a.dng.xmp").exists()
    assert not (bench.cfg.outbox / "a.xmp").exists()


def test_both_sidecar_forms_are_copied(bench):
    src = bench.put("IMG_001.dng", NON_JXL)
    (bench.cfg.inbox / "IMG_001.dng.xmp").write_text("<darktable/>", encoding="utf-8")
    (bench.cfg.inbox / "IMG_001.xmp").write_text("<lightroom/>", encoding="utf-8")
    bench.pipeline().process(src)
    assert (bench.cfg.outbox / "IMG_001.dng.xmp").read_text(encoding="utf-8") == "<darktable/>"
    assert (bench.cfg.outbox / "IMG_001.xmp").read_text(encoding="utf-8") == "<lightroom/>"


def test_process_raw_sidecars_and_replay_preserve_companion_dng(bench, monkeypatch):
    def fake_convert(runner, source, info, workdir, **kwargs):
        tif = workdir / (source.stem + ".tif")
        tif.write_bytes(b"TIFF-DATA")
        return RungResult(PROCESS_RAW, True, tif, None, 0.2, "tiff ok")

    monkeypatch.setattr(pipeline_module, "convert", fake_convert)
    src = bench.put("2025/photo.dng", JXL_DNG)
    (bench.cfg.inbox / "2025/photo.dng.xmp").write_text("<darktable/>", encoding="utf-8")
    (bench.cfg.inbox / "2025/photo.xmp").write_text("<lightroom/>", encoding="utf-8")
    pipe = bench.pipeline(auto_skip_jxl=False)
    outcome = pipe.process(src)
    assert outcome.rung == PROCESS_RAW
    assert (bench.cfg.outbox / "2025/photo.tif").read_bytes() == b"TIFF-DATA"
    assert (bench.cfg.outbox / "2025/photo.dng").read_bytes() == JXL_DNG
    assert (bench.cfg.outbox / "2025/photo.dng.xmp").read_text(encoding="utf-8") == "<darktable/>"
    assert (bench.cfg.outbox / "2025/photo.xmp").read_text(encoding="utf-8") == "<lightroom/>"
    assert not (bench.cfg.outbox / "2025/photo.tif.xmp").exists()

    dup = bench.put("albums/dup.dng", JXL_DNG)
    (bench.cfg.inbox / "albums/dup.dng.xmp").write_text("<dt-dup/>", encoding="utf-8")
    (bench.cfg.inbox / "albums/dup.xmp").write_text("<lr-dup/>", encoding="utf-8")
    replayed = pipe.process(dup)
    assert replayed.action == REUSED
    assert (bench.cfg.outbox / "albums/dup.tif").read_bytes() == b"TIFF-DATA"
    assert (bench.cfg.outbox / "albums/dup.dng").read_bytes() == JXL_DNG
    assert (bench.cfg.outbox / "albums/dup.dng.xmp").read_text(encoding="utf-8") == "<dt-dup/>"
    assert (bench.cfg.outbox / "albums/dup.xmp").read_text(encoding="utf-8") == "<lr-dup/>"
    assert not (bench.cfg.outbox / "albums/dup.tif.xmp").exists()

    (bench.cfg.outbox / "2025/photo.dng").unlink()
    (bench.cfg.outbox / "albums/dup.dng").unlink()
    missing = bench.put("missing/copy.dng", JXL_DNG)
    (bench.cfg.inbox / "missing/copy.dng.xmp").write_text("<dt-missing/>", encoding="utf-8")
    replayed_missing = pipe.process(missing)
    assert replayed_missing.action == REUSED
    assert (bench.cfg.outbox / "missing/copy.tif").read_bytes() == b"TIFF-DATA"
    assert not (bench.cfg.outbox / "missing/copy.dng").exists()
    assert (bench.cfg.outbox / "missing/copy.dng.xmp").read_text(encoding="utf-8") == "<dt-missing/>"
    assert not (bench.cfg.outbox / "missing/copy.tif.xmp").exists()


def test_dry_run_writes_nothing(bench):
    src = bench.put("a.dng", NON_JXL)
    outcome = bench.pipeline(dry_run=True).process(src)
    assert outcome.action == PASSTHROUGH
    assert list(bench.cfg.outbox.iterdir()) == []
    assert bench.ledger.get(content_key(src)) is None


def test_dry_run_does_not_quarantine(bench):
    src = bench.put("junk.dng", b"nope" * 100)
    assert bench.pipeline(dry_run=True).process(src).action == QUARANTINED
    assert src.exists()
    assert list(bench.cfg.quarantine.iterdir()) == []


def test_originals_keep_leaves_the_input_alone(bench):
    src = bench.put("a.dng", NON_JXL)
    bench.pipeline().process(src)
    assert src.exists()


def test_originals_move(bench):
    src = bench.put("2023/a.dng", NON_JXL)
    bench.pipeline(originals="move").process(src)
    assert not src.exists()
    assert (bench.cfg.originals_dir / "2023/a.dng").read_bytes() == NON_JXL


def test_originals_delete(bench):
    src = bench.put("a.dng", NON_JXL)
    bench.pipeline(originals="delete").process(src)
    assert not src.exists()
    assert (bench.cfg.outbox / "a.dng").exists()


def test_mtime_comes_from_datetimeoriginal(bench):
    src = bench.put("a.dng", NON_JXL)
    os.utime(src, (0, 0))
    bench.pipeline().process(src)
    # Passthrough copies stat from the source; conversions are stamped. Both are covered in
    # e2e, so here we only assert the source mtime survived.
    assert (bench.cfg.outbox / "a.dng").stat().st_mtime == pytest.approx(0, abs=2)


def test_cjk_and_emoji_filenames(bench):
    rel = "2025/10/家族写真 \U0001f4f7.dng"
    src = bench.put(rel, NON_JXL)
    outcome = bench.pipeline().process(src)
    assert outcome.action == PASSTHROUGH
    assert (bench.cfg.outbox / rel).read_bytes() == NON_JXL
    assert bench.ledger.get(content_key(src)).rel_path == rel


def test_a_file_that_vanishes_mid_process_is_skipped(bench):
    src = bench.put("a.dng", NON_JXL)
    pipe = bench.pipeline()
    src.unlink()
    assert pipe.process(src).action == SKIPPED


def test_relative_subpath_is_preserved(bench):
    src = bench.put("2025/10/05/a.dng", NON_JXL)
    bench.pipeline().process(src)
    assert (bench.cfg.outbox / "2025/10/05/a.dng").exists()


def test_quarantine_preserves_the_subpath(bench):
    src = bench.put("2025/10/junk.dng", b"nope" * 100)
    bench.pipeline().process(src)
    assert (bench.cfg.quarantine / "2025/10/junk.dng").exists()


def test_ledger_records_the_passthrough_details(bench):
    src = bench.put("a.dng", NON_JXL)
    key = content_key(src)
    bench.pipeline().process(src)
    row = bench.ledger.get(key)
    assert row.outcome == PASSTHROUGH
    assert row.in_bytes == len(NON_JXL)
    assert row.out_bytes == len(NON_JXL)
    assert row.rel_path == "a.dng"


def test_shutdown_during_the_stability_wait_defers(bench):
    src = bench.put("a.dng", NON_JXL)
    bench.stop.set()
    outcome = bench.pipeline(stable_checks=5, stable_interval=30).process(src)
    assert outcome.action == DEFERRED


def test_shutdown_halts_the_ladder_after_the_rung_that_lost_its_child(bench):
    """Climbing on would spawn two more children just to have them killed too."""
    bench.runner.text = UNSUPPORTED
    src = bench.put("a.dng", NON_JXL)
    bench.runner.terminate_all()
    bench.stop.set()
    outcome = bench.pipeline().process(src)
    assert outcome.action == DEFERRED
    assert [c[0] for c in bench.runner.calls].count("dnglab") == 1


def test_metrics_count_every_scanned_file(bench):
    pipe = bench.pipeline()
    pipe.process(bench.put("a.dng", NON_JXL))
    pipe.process(bench.put("b.dng", b"junk" * 100))
    assert bench.metrics.snapshot()["unjxld_scanned_total"] == 2


@pytest.mark.parametrize(("rewrite", "hashes"), [(False, 1), (True, 2)],
                         ids=["untouched", "rewritten"])
def test_rehashing_follows_size_and_mtime(bench, hash_calls, rewrite, hashes):
    """Two MiB per file per pass is the difference between a 30 s interval working and not."""
    src = bench.put("a.dng", NON_JXL)
    pipe = bench.pipeline()
    pipe.process(src)
    if rewrite:
        src.write_bytes(NON_JXL + bytes(8192))
        os.utime(src, (0, 0))
    pipe.process(src)
    assert len(hash_calls) == hashes


def test_a_ledger_that_blows_up_fails_one_file_not_the_daemon(bench, monkeypatch):
    """A full state volume arrives as sqlite3.OperationalError, which is not an OSError."""
    bench.put("a.dng", NON_JXL)
    monkeypatch.setattr(
        bench.ledger, "record",
        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database or disk is full")),
    )
    outcome = bench.pipeline().process(bench.cfg.inbox / "a.dng")
    assert outcome.action == FAILED
    assert bench.metrics.snapshot()["unjxld_failed_total"] == 1


def test_sweeping_reclaims_temp_directories_a_killed_run_left_behind(bench):
    stale = bench.cfg.outbox / TEMP_PREFIX / (TEMP_PREFIX + "abc123")
    stale.mkdir(parents=True)
    (stale / "half.dng").write_bytes(b"x" * 5000)
    assert sweep_temp(bench.cfg.outbox) == 5000
    assert not stale.exists()
    assert (bench.cfg.outbox / TEMP_PREFIX).is_dir()


def test_sweeping_an_outbox_that_never_converted_anything_is_a_no_op(bench):
    assert sweep_temp(bench.cfg.outbox) == 0
    assert sweep_temp(bench.cfg.outbox / "not-here") == 0


def test_jxl_auto_skips_when_libraw_022_has_dngsdk(bench):
    caps = LibRawCapabilities(
        version=(0, 22, 0),
        version_str="0.22.0",
        use_dngsdk=True,
        capabilities_mask=LIBRAW_CAPS_DNGSDK,
        source="libraw-ctypes",
        detail="LibRaw 0.22.0 (USE_DNGSDK=yes)",
    )
    src = bench.put("2025/jxl.dng", JXL_DNG)
    pipe = Pipeline(bench.cfg, bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=caps)
    outcome = pipe.process(src)
    assert outcome.action == PASSTHROUGH
    assert "auto-skip" in outcome.detail
    assert (bench.cfg.outbox / "2025/jxl.dng").read_bytes() == JXL_DNG
    assert not any(c[0] == "dnglab" for c in bench.runner.calls)


def test_jxl_auto_skip_falls_back_when_raw_identify_refuses_file(bench):
    caps = LibRawCapabilities(
        version=(0, 22, 0),
        version_str="0.22.0",
        use_dngsdk=True,
        capabilities_mask=LIBRAW_CAPS_DNGSDK,
        source="libraw-ctypes",
        detail="LibRaw 0.22.0 (USE_DNGSDK=yes)",
    )
    bench.runner.text = UNSUPPORTED
    src = bench.put("2025/bad_jxl.dng", JXL_DNG)
    pipe = Pipeline(bench.cfg, bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=caps)
    outcome = pipe.process(src)
    # Without a real dnglab binary in FakeRunner, attempting conversion quarantines instead of passing through.
    assert outcome.action == QUARANTINED
    assert any(c[0] == "dnglab" for c in bench.runner.calls)


def test_jxl_auto_skip_can_be_disabled_via_config(bench):
    caps = LibRawCapabilities(
        version=(0, 22, 0),
        version_str="0.22.0",
        use_dngsdk=True,
        capabilities_mask=LIBRAW_CAPS_DNGSDK,
        source="libraw-ctypes",
        detail="LibRaw 0.22.0 (USE_DNGSDK=yes)",
    )
    src = bench.put("jxl.dng", JXL_DNG)
    cfg = replace(bench.cfg, auto_skip_jxl=False)
    pipe = Pipeline(cfg, bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=caps)
    outcome = pipe.process(src)
    assert outcome.action == QUARANTINED
    assert any(c[0] == "dnglab" for c in bench.runner.calls)


def test_convert_auto_skip_returns_auto_skip_rung(tmp_path):
    src = put_bytes(tmp_path / "jxl.dng", JXL_DNG)
    info = probe(src)
    caps = LibRawCapabilities((0, 22, 1), "0.22.1", True, LIBRAW_CAPS_DNGSDK, "libraw-ctypes", "LibRaw 0.22.1 (USE_DNGSDK=yes)")
    runner = FakeRunner()
    skip, detail = should_auto_skip(runner, src, info, capabilities=caps)
    assert skip is True
    assert "auto-skip" in detail

    result = convert(
        runner, src, info, tmp_path / "work",
        compression="auto", embed_raw=False, max_ratio=6.0, timeout=30.0,
        capabilities=caps, auto_skip_jxl=True,
    )
    assert result.ok
    assert result.rung == AUTO_SKIP
    assert result.is_auto_skipped
    assert not any(c[0] == "dnglab" for c in runner.calls)


def test_quarantined_jxl_retries_when_libraw_gains_dngsdk(bench):
    old_caps = LibRawCapabilities((0, 20, 2), "0.20.2", False, 0, "libraw-ctypes", "LibRaw 0.20.2 (USE_DNGSDK=no)")
    new_caps = LibRawCapabilities((0, 22, 0), "0.22.0", True, LIBRAW_CAPS_DNGSDK, "libraw-ctypes", "LibRaw 0.22.0 (USE_DNGSDK=yes)")
    src = bench.put("jxl.dng", JXL_DNG)
    old_pipe = Pipeline(bench.cfg, bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=old_caps)
    assert old_pipe.process(src).action == QUARANTINED

    again = bench.put("jxl.dng", JXL_DNG)
    disabled_pipe = Pipeline(
        replace(bench.cfg, auto_skip_jxl=False),
        bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=new_caps,
    )
    assert disabled_pipe.process(again).action == SKIPPED

    bench.runner.text = UNSUPPORTED
    upgraded_pipe = Pipeline(bench.cfg, bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=new_caps)
    assert upgraded_pipe.process(again).action == SKIPPED

    from fakes import READABLE
    bench.runner.text = READABLE
    dry_pipe = Pipeline(
        replace(bench.cfg, dry_run=True),
        bench.ledger, bench.metrics, bench.runner, "0.8.0", bench.stop, libraw_caps=new_caps,
    )
    assert dry_pipe.process(again).action == PASSTHROUGH
    assert bench.ledger.get(content_key(again)).outcome == QUARANTINED

    outcome = upgraded_pipe.process(again)
    assert outcome.action == PASSTHROUGH
    assert "auto-skip" in outcome.detail
    assert (bench.cfg.outbox / "jxl.dng").read_bytes() == JXL_DNG


def test_convert_caches_source_raw_checksum_across_rungs(tmp_path):
    from fakes import DEFAULT_RAW_CHECKSUM
    from unjxld.runner import Completed

    src = put_bytes(tmp_path / "src.dng", JXL_DNG)
    info = probe(src)
    bad_dng = tb.dng(primary=tb.raw_ifd(compression=7))
    good_dng = tb.dng(primary=tb.raw_ifd(compression=1))

    class LadderRunner(FakeRunner):
        def run(self, argv, timeout=None):
            if argv[0] == "dnglab" and "-v" in argv and "convert" in argv:
                self.calls.append(list(argv))
                out = Path(argv[-1])
                out.write_bytes(bad_dng if "lossless" in argv else good_dng)
                return Completed(list(argv), 0, "", "")
            return super().run(argv, timeout=timeout)

    runner = LadderRunner(raw_checksums={
        "src.dng": DEFAULT_RAW_CHECKSUM,
    })
    # Force rung 1 to fail raw-checksum against output so rung 2 also verifies.
    attempts = {"n": 0}
    orig_run = runner.run

    def run_with_mismatch(argv, timeout=None):
        if len(argv) >= 4 and argv[:3] == ["dnglab", "analyze", "--raw-checksum"] and argv[3] != str(src):
            runner.calls.append(list(argv))
            attempts["n"] += 1
            digest = "0" * 32 if attempts["n"] == 1 else DEFAULT_RAW_CHECKSUM
            return Completed(list(argv), 0, digest + "\n", "")
        return orig_run(argv, timeout=timeout)

    workdir = tmp_path / "work"
    workdir.mkdir()
    runner.run = run_with_mismatch
    result = convert(
        runner, src, info, workdir,
        compression="auto", embed_raw=False, max_ratio=6.0, timeout=30.0,
        auto_skip_jxl=False,
    )
    assert result.ok
    assert result.rung == "uncompressed"
    src_cs_calls = [c for c in runner.calls if c == ["dnglab", "analyze", "--raw-checksum", str(src)]]
    assert len(src_cs_calls) == 1


def test_convert_argv_passes_apply_dng_opcodes_only_when_not_auto(tmp_path):
    from unjxld.convert import _convert_argv

    src = tmp_path / "in.dng"
    dst = tmp_path / "out.dng"
    assert "--apply-dng-opcodes" not in _convert_argv("lossless", src, dst, False)
    assert "--apply-dng-opcodes" not in _convert_argv("lossless", src, dst, False, apply_dng_opcodes="auto")
    argv = _convert_argv("lossless", src, dst, False, apply_dng_opcodes="list2")
    assert argv == [
        "dnglab", "-v", "convert",
        "-c", "lossless",
        "--embed-raw", "false",
        "--apply-dng-opcodes", "list2",
        "-f", str(src), str(dst),
    ]
    assert "--apply-dng-opcodes" not in _convert_argv(PROCESS_RAW, src, dst, False, apply_dng_opcodes="list2")


def test_pipeline_forwards_apply_dng_opcodes_with_relaxed_checksum(bench):
    from unjxld.runner import Completed

    orig_run = bench.runner.run

    def run_convert(argv, timeout=None):
        if argv[:3] == ["dnglab", "-v", "convert"]:
            bench.runner.calls.append(list(argv))
            Path(argv[-1]).write_bytes(NON_JXL)
            return Completed(list(argv), 0, "", "")
        return orig_run(argv, timeout=timeout)

    bench.runner.run = run_convert
    src = bench.put("a.dng", JXL_DNG)
    outcome = bench.pipeline(apply_dng_opcodes="list2", verify_raw_checksum=False).process(src)
    assert outcome.action == "converted"
    convert_calls = [c for c in bench.runner.calls if c[:3] == ["dnglab", "-v", "convert"]]
    assert convert_calls
    assert "--apply-dng-opcodes" in convert_calls[0]
    assert "list2" in convert_calls[0]
