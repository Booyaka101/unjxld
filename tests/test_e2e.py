"""End to end against real DNGs, real dnglab and real LibRaw.

Skips loudly when the fixtures have not been fetched or the tools are not on PATH, because
a silent skip here would hide the only tests that prove the thing works. Run:

    scripts/fetch-fixtures.sh
    docker build -t unjxld:dev .
    docker run --rm -v "$PWD:/src" -w /src --entrypoint python3 unjxld:dev -m pytest
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from unjxld import JXL_COMPRESSION
from unjxld.__main__ import Daemon, prepare_directories
from unjxld.config import Config
from unjxld.dngprobe import probe
from unjxld.ledger import CONVERTED, Ledger, content_key
from unjxld.log import configure
from unjxld.metrics import LEDGER_FILES
from unjxld.runner import Runner
from unjxld.verify import raw_identify

FIXTURE_DIR = Path(os.environ.get("UNJXLD_FIXTURES", Path(__file__).parent / "fixtures"))
JXL_FIXTURE = "jxl_s24ultra.dng"
SMALL_JXL_FIXTURE = "jxl_s24ultra_small.dng"
PASSTHROUGH_FIXTURE = "cc0_s23ultra.dng"

MISSING_TOOLS = [t for t in ("dnglab", "raw-identify") if shutil.which(t) is None]

pytestmark = [
    pytest.mark.fixtures,
    pytest.mark.tools,
    pytest.mark.skipif(
        bool(MISSING_TOOLS),
        reason=(
            f"SKIPPING THE ONLY REAL TESTS: {', '.join(MISSING_TOOLS)} not on PATH. "
            "Run these inside the image: docker run --rm -v \"$PWD:/src\" -w /src "
            "--entrypoint python3 unjxld:dev -m pytest"
        ),
    ),
]


def fixture(name: str) -> Path:
    path = FIXTURE_DIR / name
    if not path.is_file():
        pytest.skip(
            f"SKIPPING A REAL TEST: {path} is missing. Run scripts/fetch-fixtures.sh first."
        )
    return path


@pytest.fixture(autouse=True)
def quiet_logs():
    configure("json")


@pytest.fixture()
def tree(tmp_path):
    class Tree:
        inbox = tmp_path / "inbox"
        outbox = tmp_path / "outbox"
        quarantine = tmp_path / "quarantine"
        originals = tmp_path / "originals"
        state = tmp_path / "state"

        def config(self, **overrides) -> Config:
            base = dict(
                inbox=self.inbox, outbox=self.outbox, quarantine=self.quarantine,
                originals_dir=self.originals, state=self.state,
                stable_checks=2, stable_interval=0.1, scan_interval=1.0, once=True,
                metrics_port=0,
            )
            base.update(overrides)
            return Config(**base)

        def place(self, name: str, rel: str, *, truncate: float | None = None) -> Path:
            target = self.inbox / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            source = fixture(name)
            if truncate is None:
                shutil.copyfile(source, target)
            else:
                keep = int(source.stat().st_size * truncate)
                with open(source, "rb") as src, open(target, "wb") as dst:
                    dst.write(src.read(keep))
            return target

    Tree.inbox.mkdir(parents=True)
    return Tree()


def run_once(cfg: Config) -> Daemon:
    daemon = Daemon(prepare_directories(cfg))
    try:
        daemon.run()
    finally:
        daemon.ledger.close()
    return daemon


def test_dnglab_is_the_pinned_version():
    out = subprocess.run(["dnglab", "--version"], capture_output=True, text=True, timeout=60)
    assert "0.9.0" in out.stdout + out.stderr, out.stdout + out.stderr


def test_the_fixture_is_what_the_brief_describes():
    """Acceptance check 2: a real DNG that is JPEG-XL and that LibRaw refuses."""
    path = fixture(JXL_FIXTURE)
    info = probe(path)
    assert info.compression == JXL_COMPRESSION
    assert info.dng_version == "1.7.0.0"
    assert info.make == "samsung"
    assert info.model == "Galaxy S24 Ultra"
    assert (info.width, info.height) == (8152, 6112)
    assert info.bits == "14"
    assert info.datetime_original == "2025:10:05 14:22:23"
    identified = raw_identify(Runner(), path)
    assert not identified.readable, "LibRaw already reads this, so it proves nothing"


def test_the_passthrough_fixture_is_already_readable():
    path = fixture(PASSTHROUGH_FIXTURE)
    info = probe(path)
    assert info.compression != JXL_COMPRESSION
    assert raw_identify(Runner(), path).readable


def test_a_jxl_dng_reaches_the_outbox_readable(tree):
    """Acceptance check 3: converted, LibRaw-readable, same dimensions and timestamp."""
    src = tree.place(JXL_FIXTURE, "2025/10/20251005_142222.dng")
    source = probe(src)

    daemon = run_once(tree.config())

    out = tree.outbox / "2025/10/20251005_142222.dng"
    assert out.is_file(), sorted(p.name for p in tree.quarantine.rglob("*"))
    converted = probe(out)
    assert converted.compression in (1, 7)
    assert (converted.width, converted.height) == (source.width, source.height)
    assert converted.datetime_original == source.datetime_original
    assert converted.make == source.make
    identified = raw_identify(Runner(), out)
    assert identified.readable, identified.message
    assert (identified.width, identified.height) == (source.width, source.height)
    assert daemon.metrics.snapshot()["unjxld_converted_total"] == 1
    assert daemon.metrics.rungs()["lossless"] == 1
    assert daemon.metrics.labels(LEDGER_FILES)["converted"] == 1
    assert list(tree.quarantine.rglob("*.dng")) == []


def test_the_original_is_kept_by_default(tree):
    src = tree.place(SMALL_JXL_FIXTURE, "a.dng")
    before = src.read_bytes()
    run_once(tree.config())
    assert src.read_bytes() == before


def test_mtime_comes_from_datetimeoriginal(tree):
    tree.place(SMALL_JXL_FIXTURE, "a.dng")
    run_once(tree.config())
    out = tree.outbox / "a.dng"
    stamped = time.strftime("%Y:%m:%d %H:%M:%S", time.gmtime(out.stat().st_mtime))
    assert stamped == probe(out).datetime_original


def test_a_second_pass_converts_nothing(tree):
    """Acceptance check 4."""
    tree.place(SMALL_JXL_FIXTURE, "a.dng")
    cfg = tree.config()
    first = run_once(cfg)
    assert first.metrics.snapshot()["unjxld_converted_total"] == 1
    out = tree.outbox / "a.dng"
    before = (out.stat().st_mtime_ns, out.stat().st_size)

    second = run_once(cfg)
    assert second.metrics.snapshot()["unjxld_converted_total"] == 0
    assert second.metrics.snapshot()["unjxld_skipped_total"] == 1
    assert (out.stat().st_mtime_ns, out.stat().st_size) == before


def test_a_truncated_file_is_quarantined(tree):
    """Acceptance check 5: nothing in the outbox, the process survives, the counter moves."""
    tree.place(JXL_FIXTURE, "half.dng", truncate=0.5)
    daemon = run_once(tree.config())

    assert daemon.metrics.snapshot()["unjxld_quarantined_total"] == 1
    assert list(tree.outbox.rglob("*.dng")) == []
    assert list(tree.outbox.rglob("*.tif")) == []
    assert (tree.quarantine / "half.dng").is_file()
    note = (tree.quarantine / "half.dng.unjxld.txt").read_text(encoding="utf-8")
    assert "reason:" in note


def test_an_ordinary_dng_passes_through_byte_identical(tree):
    """Acceptance check 6."""
    src = tree.place(PASSTHROUGH_FIXTURE, "2023/08/ordinary.dng")
    daemon = run_once(tree.config())

    out = tree.outbox / "2023/08/ordinary.dng"
    assert out.read_bytes() == src.read_bytes()
    assert daemon.metrics.snapshot()["unjxld_passthrough_total"] == 1
    assert daemon.metrics.snapshot()["unjxld_converted_total"] == 0


def test_only_unreadable_false_converts_an_ordinary_dng(tree):
    src = tree.place(PASSTHROUGH_FIXTURE, "ordinary.dng")
    daemon = run_once(tree.config(only_unreadable=False))
    out = tree.outbox / "ordinary.dng"
    assert daemon.metrics.snapshot()["unjxld_converted_total"] == 1
    assert out.read_bytes() != src.read_bytes()
    assert raw_identify(Runner(), out).readable


def test_the_round_trip_keeps_every_raw_bit(tree):
    """dnglab's own checksum over the decoded raw plane, before and after."""
    src = tree.place(SMALL_JXL_FIXTURE, "a.dng")
    run_once(tree.config())
    assert raw_checksum(src) == raw_checksum(tree.outbox / "a.dng")


def test_apply_dng_opcodes_list2_produces_readable_dng(tree):
    """Evaluate --apply-dng-opcodes list2 with checksum verification explicitly relaxed."""
    src = tree.place(SMALL_JXL_FIXTURE, "a.dng")
    daemon = run_once(tree.config(apply_dng_opcodes="list2", verify_raw_checksum=False))
    out = tree.outbox / "a.dng"
    assert out.is_file(), sorted(p.name for p in tree.quarantine.rglob("*"))
    identified = raw_identify(Runner(), out)
    assert identified.readable, identified.message
    assert daemon.metrics.snapshot()["unjxld_converted_total"] == 1
    same = raw_checksum(src) == raw_checksum(out)
    print(f"list2 {SMALL_JXL_FIXTURE}: readable={identified.readable} raw_checksum_unchanged={same} bytes={out.stat().st_size}")


def raw_checksum(path: Path) -> str:
    out = subprocess.run(["dnglab", "analyze", "--raw-checksum", str(path)],
                         capture_output=True, text=True, timeout=600)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_a_file_still_being_written_is_left_alone(tree):
    """Acceptance check for the upload case: the daemon must not touch a growing file."""
    source = fixture(SMALL_JXL_FIXTURE)
    target = tree.inbox / "uploading.dng"
    body = source.read_bytes()
    with open(target, "wb") as fh:
        fh.write(body[: len(body) // 2])
        fh.flush()
        stop = threading.Event()

        def keep_writing():
            offset = len(body) // 2
            while not stop.wait(0.05) and offset < len(body):
                fh.write(body[offset:offset + 65536])
                fh.flush()
                offset += 65536

        writer = threading.Thread(target=keep_writing, daemon=True)
        writer.start()
        try:
            daemon = run_once(tree.config(stable_checks=3, stable_interval=0.2))
        finally:
            stop.set()
            writer.join(10)

    assert list(tree.outbox.rglob("*.dng")) == []
    assert list(tree.quarantine.rglob("*.dng")) == []
    assert daemon.metrics.snapshot()["unjxld_pending_files"] == 1


def test_originals_move(tree):
    src = tree.place(SMALL_JXL_FIXTURE, "2025/a.dng")
    run_once(tree.config(originals="move"))
    assert not src.exists()
    assert (tree.originals / "2025/a.dng").is_file()
    assert (tree.outbox / "2025/a.dng").is_file()


def test_cjk_and_emoji_filename_survives(tree):
    rel = "2025/10/家族写真 \U0001f4f7.dng"
    tree.place(SMALL_JXL_FIXTURE, rel)
    run_once(tree.config())
    out = tree.outbox / rel
    assert out.is_file(), [str(p) for p in tree.outbox.rglob("*")]
    assert raw_identify(Runner(), out).readable


def test_the_ledger_records_the_conversion(tree):
    src = tree.place(SMALL_JXL_FIXTURE, "a.dng")
    cfg = tree.config()
    run_once(cfg)
    reopened = Ledger(cfg.ledger_path)
    try:
        assert reopened.counts() == {CONVERTED: 1}
        row = reopened.get(content_key(src))
        assert row.rung == "lossless"
        assert row.dnglab_version == "0.9.0"
        assert row.in_bytes == src.stat().st_size
        assert row.out_bytes == (tree.outbox / "a.dng").stat().st_size
        assert row.secs > 0
    finally:
        reopened.close()


def test_no_temp_files_are_left_behind(tree):
    tree.place(SMALL_JXL_FIXTURE, "a.dng")
    tree.place(JXL_FIXTURE, "half.dng", truncate=0.5)
    run_once(tree.config())
    leftovers = [p for p in tree.outbox.rglob("*") if ".unjxld-tmp" in p.parts and p.is_file()]
    assert leftovers == []


def test_dry_run_touches_nothing(tree):
    src = tree.place(SMALL_JXL_FIXTURE, "a.dng")
    run_once(tree.config(dry_run=True))
    assert src.exists()
    assert list(tree.outbox.rglob("*.dng")) == []


@pytest.fixture()
def daemon_process(tmp_path):
    """The real container entrypoint, in its own process, with a live metrics port."""
    env = dict(os.environ)
    env.update(
        UNJXLD_INBOX=str(tmp_path / "inbox"),
        UNJXLD_OUTBOX=str(tmp_path / "outbox"),
        UNJXLD_QUARANTINE=str(tmp_path / "quarantine"),
        UNJXLD_STATE=str(tmp_path / "state"),
        UNJXLD_CONFIG=str(tmp_path / "absent.toml"),
        UNJXLD_SCAN_INTERVAL="1",
        UNJXLD_STABLE_CHECKS="2",
        UNJXLD_STABLE_INTERVAL="0.2",
        UNJXLD_METRICS_PORT="9209",
        PYTHONPATH=str(Path(__file__).resolve().parent.parent),
    )
    (tmp_path / "inbox").mkdir()
    proc = subprocess.Popen([sys.executable, "-m", "unjxld"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        wait_for("http://127.0.0.1:9209/healthz")
        yield proc, tmp_path
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM if os.name != "nt" else signal.SIGINT)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()


def wait_for(url: str, timeout: float = 30.0) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return response.read().decode()
        except (urllib.error.URLError, OSError) as exc:
            last = str(exc)
        time.sleep(0.2)
    raise AssertionError(f"{url} never came up: {last}")


def test_metrics_and_healthz(daemon_process):
    """Acceptance check 7."""
    assert wait_for("http://127.0.0.1:9209/healthz").strip() == "ok"
    body = wait_for("http://127.0.0.1:9209/metrics")
    for name in (
        "unjxld_scanned_total",
        "unjxld_converted_total",
        "unjxld_passthrough_total",
        "unjxld_quarantined_total",
        "unjxld_last_scan_timestamp_seconds",
    ):
        assert f"\n{name} " in "\n" + body, f"{name} missing from /metrics"
        assert f"# TYPE {name} " in body
    assert 'unjxld_build_info{' in body
    assert 'unjxld_rung_total{rung="lossless"}' in body
    # Pre-seeded at zero: a dashboard query for an outcome that has not happened yet
    # should come back with a number rather than with nothing.
    assert 'unjxld_ledger_files{outcome="quarantined"} 0' in body


def test_unknown_path_is_404(daemon_process):
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen("http://127.0.0.1:9209/nope", timeout=5)
    assert caught.value.code == 404


def test_the_daemon_converts_and_shuts_down_cleanly(daemon_process):
    proc, tmp_path = daemon_process
    shutil.copyfile(fixture(SMALL_JXL_FIXTURE), tmp_path / "inbox" / "live.dng")

    deadline = time.monotonic() + 180
    out = tmp_path / "outbox" / "live.dng"
    while time.monotonic() < deadline and not out.is_file():
        time.sleep(0.5)
    assert out.is_file(), "the file never reached the outbox"
    assert raw_identify(Runner(), out).readable

    proc.send_signal(signal.SIGTERM if os.name != "nt" else signal.SIGINT)
    assert proc.wait(timeout=60) == 0
    log = proc.stdout.read()
    assert "Traceback" not in log, log
    events = [json.loads(line)["event"] for line in log.splitlines() if line.startswith("{")]
    assert "converted" in events
    assert "stopped" in events
