"""The scan loop, without dnglab. The rungs are exercised for real in test_e2e.py."""

from __future__ import annotations

from dataclasses import replace

import pytest

import tiffbuild as tb
from fakes import FakeRunner
from unjxld import __version__
from unjxld.__main__ import (
    EXIT_CONFIG,
    EXIT_OK,
    EXIT_RUNTIME,
    Daemon,
    acquire_state_lock,
    main,
    prepare_directories,
)
from unjxld.config import Config, ConfigError
from unjxld.log import configure
from unjxld.metrics import LEDGER_FILES
from unjxld.pipeline import TEMP_PREFIX


def distinct_dng(name: str) -> bytes:
    """One file per name, so the ledger sees new content rather than a reused conversion."""
    return tb.dng(primary=tb.raw_ifd(compression=7), model=f"Galaxy {name}")


@pytest.fixture(autouse=True)
def quiet_logs():
    configure("json")


@pytest.fixture()
def cfg(tmp_path):
    base = Config(
        inbox=tmp_path / "inbox",
        outbox=tmp_path / "outbox",
        quarantine=tmp_path / "quarantine",
        originals_dir=tmp_path / "originals",
        state=tmp_path / "state",
        stable_checks=1,
        stable_interval=0.01,
        scan_interval=1,
        metrics_port=0,
        once=True,
    )
    base.inbox.mkdir(parents=True)
    return base


def daemon_for(cfg, **overrides):
    daemon = Daemon(prepare_directories(replace(cfg, **overrides) if overrides else cfg))
    daemon.runner = FakeRunner()
    daemon.pipeline.runner = daemon.runner
    return daemon


def put(cfg, names):
    for name in names:
        (cfg.inbox / name).write_bytes(distinct_dng(name))


def test_a_single_pass_publishes_every_candidate(cfg):
    put(cfg, ["a.dng", "b.dng", "c.dng"])
    daemon = daemon_for(cfg)
    try:
        assert daemon.scan_once() == 3
    finally:
        daemon.ledger.close()
    assert sorted(p.name for p in cfg.outbox.iterdir()) == ["a.dng", "b.dng", "c.dng"]
    assert daemon.metrics.snapshot()["unjxld_passthrough_total"] == 3


def test_concurrency_publishes_the_same_set(cfg):
    put(cfg, [f"{i}.dng" for i in range(8)])
    daemon = daemon_for(cfg, concurrency=4)
    try:
        assert daemon.scan_once() == 8
    finally:
        daemon.ledger.close()
    assert len(list(cfg.outbox.iterdir())) == 8


def test_a_concurrent_pass_stops_dead_on_shutdown(cfg):
    """pool.map cannot cancel what it has already queued, so the work itself must bail."""
    put(cfg, [f"{i}.dng" for i in range(8)])
    daemon = daemon_for(cfg, concurrency=4)
    daemon.stop.set()
    try:
        daemon.scan_once()
    finally:
        daemon.ledger.close()
    assert list(cfg.outbox.iterdir()) == []


def test_a_scan_records_its_own_timing(cfg):
    daemon = daemon_for(cfg)
    try:
        daemon.scan_once()
    finally:
        daemon.ledger.close()
    values = daemon.metrics.snapshot()
    assert values["unjxld_scans_total"] == 1
    assert values["unjxld_last_scan_timestamp_seconds"] > 0
    assert values["unjxld_up"] == 1


def test_an_unreadable_inbox_does_not_kill_the_loop(cfg):
    daemon = daemon_for(cfg)
    cfg.inbox.rmdir()
    try:
        assert daemon.scan_once() == 0
    finally:
        daemon.ledger.close()
    assert daemon.metrics.snapshot()["unjxld_scans_total"] == 1


def test_run_serves_metrics_and_leaves_up_at_zero(cfg):
    put(cfg, ["a.dng"])
    daemon = daemon_for(cfg)
    assert daemon.run() == EXIT_OK
    assert daemon.metrics.snapshot()["unjxld_up"] == 0


def test_a_taken_metrics_port_does_not_stop_the_scan(cfg, monkeypatch):
    import unjxld.__main__ as entry

    monkeypatch.setattr(entry, "serve", lambda *a, **k: (_ for _ in ()).throw(OSError("in use")))
    put(cfg, ["a.dng"])
    daemon = daemon_for(cfg)
    assert daemon.run() == EXIT_OK
    assert (cfg.outbox / "a.dng").exists()


def test_prepare_rejects_a_missing_inbox(cfg):
    cfg.inbox.rmdir()
    with pytest.raises(ConfigError, match="does not exist"):
        prepare_directories(cfg)


def test_prepare_makes_the_originals_dir_only_when_moving(cfg):
    prepare_directories(cfg)
    assert not cfg.originals_dir.exists()
    prepare_directories(replace(cfg, originals="move"))
    assert cfg.originals_dir.is_dir()


def test_version_and_help_take_no_further_action(capsys):
    assert main(["--version"]) == EXIT_OK
    assert __version__ in capsys.readouterr().out
    assert main(["--help"]) == EXIT_OK
    assert "environment" in capsys.readouterr().out


def test_a_bad_config_exits_one_without_a_traceback(monkeypatch, tmp_path):
    monkeypatch.setenv("UNJXLD_COMPRESSION", "jpegxl")
    monkeypatch.setenv("UNJXLD_CONFIG", str(tmp_path / "absent.toml"))
    assert main([]) == EXIT_CONFIG


def test_a_second_daemon_will_not_share_a_state_directory(cfg):
    pytest.importorskip("fcntl")
    prepare_directories(cfg)
    held = acquire_state_lock(cfg.state)
    assert held is not None
    try:
        with pytest.raises(ConfigError, match="already holds"):
            acquire_state_lock(cfg.state)
    finally:
        held.close()
    second = acquire_state_lock(cfg.state)
    assert second is not None
    second.close()


def test_the_ledger_gauge_survives_a_restart_the_counters_do_not(cfg):
    put(cfg, ["a.dng", "b.dng"])
    first = daemon_for(cfg)
    try:
        first.scan_once()
    finally:
        first.ledger.close()
    assert first.metrics.labels(LEDGER_FILES) == {
        "converted": 0, "passthrough": 2, "quarantined": 0, "failed": 0,
    }
    second = daemon_for(cfg)
    try:
        second.scan_once()
    finally:
        second.ledger.close()
    assert second.metrics.snapshot()["unjxld_passthrough_total"] == 0
    assert second.metrics.labels(LEDGER_FILES)["passthrough"] == 2


def test_a_scan_that_raises_is_logged_and_reported_not_crashed(cfg, monkeypatch):
    daemon = daemon_for(cfg)
    monkeypatch.setattr(daemon, "scan_once", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert daemon.run() == EXIT_RUNTIME
    assert daemon.metrics.snapshot()["unjxld_up"] == 0


def test_startup_sweeps_temp_directories_a_killed_run_left_behind(cfg, capsys):
    prepare_directories(cfg)
    stale = cfg.outbox / TEMP_PREFIX / (TEMP_PREFIX + "dead")
    stale.mkdir(parents=True)
    (stale / "half.dng").write_bytes(b"x" * 1234)
    assert daemon_for(cfg).run() == EXIT_OK
    assert not stale.exists()
    assert '"swept"' in capsys.readouterr().out
