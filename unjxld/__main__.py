"""The daemon: load config, serve metrics, scan on an interval, shut down cleanly."""

from __future__ import annotations

import contextlib
import errno
import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, load
from .convert import dnglab_version
from .dngprobe import probe_libraw_capabilities
from .ledger import Ledger
from .log import configure, emit
from .metrics import LEDGER_FILES, Metrics, serve
from .pipeline import DEFERRED, Pipeline, iter_candidates, sweep_temp
from .runner import Runner

EXIT_OK = 0
EXIT_CONFIG = 1
EXIT_RUNTIME = 2


def prepare_directories(cfg: Config) -> Config:
    """Create what we own, check what we do not, and degrade gracefully if the inbox is read-only."""
    for path in (cfg.outbox, cfg.quarantine, cfg.state):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(f"cannot create {path}: {exc}") from exc
    if cfg.originals == "move":
        try:
            cfg.originals_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(f"cannot create {cfg.originals_dir}: {exc}") from exc

    if not cfg.inbox.is_dir():
        raise ConfigError(f"UNJXLD_INBOX {cfg.inbox} does not exist or is not a directory")
    for path in (cfg.outbox, cfg.quarantine, cfg.state):
        if not os.access(path, os.W_OK):
            raise ConfigError(f"{path} is not writable")

    if cfg.originals != "keep" and not os.access(cfg.inbox, os.W_OK):
        emit("config-degraded", setting="UNJXLD_ORIGINALS", was=cfg.originals, now="keep",
             reason=f"{cfg.inbox} is read-only, originals cannot be moved or deleted")
        return replace(cfg, originals="keep")
    return cfg


def acquire_state_lock(state: Path):
    """Refuse to be the second daemon on a state directory; two of them race on the same
    ledger rows and the same outbox paths. Returns the open handle, which has to stay open
    for the lock to hold. None means locking was unavailable, not that nobody else is here.
    """
    try:
        import fcntl
    except ImportError:
        return None
    path = state / "unjxld.lock"
    try:
        handle = open(path, "w")
    except OSError as exc:
        emit("lock-unavailable", path=str(path), detail=str(exc))
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            raise ConfigError(
                f"another unjxld already holds {path}; give this one its own UNJXLD_STATE"
            ) from exc
        # Some network filesystems have no working flock. Running unlocked beats not running.
        emit("lock-unavailable", path=str(path), detail=str(exc))
        return None
    return handle


class Daemon:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.stop = threading.Event()
        self.runner = Runner()
        self.dnglab = dnglab_version(self.runner)
        self.libraw_caps = probe_libraw_capabilities(self.runner)
        self.metrics = Metrics(self.dnglab)
        self.ledger = Ledger(cfg.ledger_path)
        self.pipeline = Pipeline(
            cfg, self.ledger, self.metrics, self.runner, self.dnglab, self.stop,
            libraw_caps=self.libraw_caps,
        )

    def scan_once(self) -> int:
        started = time.monotonic()
        deferred = 0
        candidates = []
        walked = True
        try:
            candidates = list(iter_candidates(self.cfg.inbox))
        except OSError as exc:
            walked = False
            emit("scan-failed", detail=f"cannot walk {self.cfg.inbox}: {exc}")

        if self.cfg.concurrency > 1 and len(candidates) > 1:
            with ThreadPoolExecutor(max_workers=self.cfg.concurrency, thread_name_prefix="unjxld") as pool:
                for outcome in pool.map(self._process_unless_stopping, candidates):
                    deferred += outcome is not None and outcome.action == DEFERRED
        else:
            for path in candidates:
                if self.stop.is_set():
                    break
                deferred += self.pipeline.process(path).action == DEFERRED

        if walked and not self.stop.is_set():
            self.ledger.prune_stat_cache(candidates)
        self.metrics.set_labels(LEDGER_FILES, self.ledger.counts())

        elapsed = time.monotonic() - started
        self.metrics.inc("unjxld_scans_total")
        self.metrics.set("unjxld_last_scan_timestamp_seconds", time.time())
        self.metrics.set("unjxld_scan_duration_seconds", round(elapsed, 3))
        self.metrics.set("unjxld_pending_files", deferred)
        emit("scan", files=len(candidates), deferred=deferred, secs=round(elapsed, 2))
        return len(candidates)

    def _process_unless_stopping(self, path):
        """ThreadPoolExecutor.map cannot cancel queued work, so shutdown drains it here."""
        return None if self.stop.is_set() else self.pipeline.process(path)

    def run(self) -> int:
        server = None
        try:
            server = serve(self.metrics, self.cfg.metrics_port)
        except OSError as exc:
            emit("metrics-unavailable", port=self.cfg.metrics_port, detail=str(exc))

        emit("started", version=__version__, dnglab=self.dnglab,
             libraw=self.libraw_caps.version_str, libraw_dngsdk=self.libraw_caps.use_dngsdk,
             inbox=str(self.cfg.inbox),
             outbox=str(self.cfg.outbox), quarantine=str(self.cfg.quarantine),
             compression=self.cfg.compression, originals=self.cfg.originals,
             only_unreadable=self.cfg.only_unreadable,
             verify_raw_checksum=self.cfg.verify_raw_checksum,
             auto_skip_jxl=self.cfg.auto_skip_jxl,
             dry_run=self.cfg.dry_run,
             scan_interval=self.cfg.scan_interval, concurrency=self.cfg.concurrency)
        if self.dnglab in ("missing", "unknown"):
            emit("dnglab-missing", detail="dnglab is not on PATH; every conversion will fail")
        reclaimed = sweep_temp(self.cfg.outbox)
        if reclaimed:
            emit("swept", bytes=reclaimed,
                 detail="temp files from a run that was killed mid-convert")

        failed = False
        try:
            while not self.stop.is_set():
                try:
                    self.scan_once()
                except Exception as exc:  # a bad pass is not a reason to stop scanning
                    failed = True
                    emit("scan-failed", detail=f"{type(exc).__name__}: {exc}")
                if self.cfg.once:
                    break
                self.stop.wait(self.cfg.scan_interval)
        finally:
            self.metrics.set("unjxld_up", 0)
            if server is not None:
                server.shutdown()
            self.ledger.close()
            totals = self.metrics.snapshot()
            emit("stopped", scans=int(totals["unjxld_scans_total"]),
                 converted=int(totals["unjxld_converted_total"]),
                 passthrough=int(totals["unjxld_passthrough_total"]),
                 quarantined=int(totals["unjxld_quarantined_total"]))
        # A daemon that is asked to stop has done its job; a --once run reports its pass.
        return EXIT_RUNTIME if failed and self.cfg.once else EXIT_OK

    def shutdown(self, signum: int, _frame: object) -> None:
        """SIGTERM during a convert kills the child; the temp directory is cleaned by the pipeline."""
        if self.stop.is_set():
            return
        emit("shutdown", signal=signal.Signals(signum).name)
        self.stop.set()
        self.runner.terminate_all()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        print("\nunjxld takes no arguments; it is configured through the environment or "
              "/config/unjxld.toml. See the README.")
        return EXIT_OK
    if argv and argv[0] == "--version":
        print(f"unjxld {__version__}")
        return EXIT_OK

    lock = None
    try:
        cfg = load()
        configure(cfg.log)
        cfg = prepare_directories(cfg)
        lock = acquire_state_lock(cfg.state)
    except ConfigError as exc:
        configure(os.environ.get("UNJXLD_LOG", "json"))
        emit("config-error", detail=str(exc))
        return EXIT_CONFIG

    try:
        daemon = Daemon(cfg)
        # Not in the main thread means no signal handlers, which is fine for an embedded run.
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(ValueError):
                signal.signal(sig, daemon.shutdown)
    except Exception as exc:  # opening the ledger is the realistic failure here
        emit("startup-failed", detail=f"{type(exc).__name__}: {exc}")
        if lock is not None:
            lock.close()
        return EXIT_RUNTIME

    try:
        return daemon.run()
    except Exception as exc:  # last resort: a crash should still say why
        emit("crashed", detail=f"{type(exc).__name__}: {exc}")
        return EXIT_RUNTIME
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
