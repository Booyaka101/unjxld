"""What happens to one file, start to finish.

Kept out of the scan loop so the decisions are testable without a running daemon.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import JXL_COMPRESSION
from .config import Config
from .convert import PROCESS_RAW, convert, copy_with_metadata, should_auto_skip
from .dngprobe import DngInfo, LibRawCapabilities, ProbeError, probe, probe_libraw_capabilities
from .ledger import CONVERTED, FAILED, PASSTHROUGH, QUARANTINED, Ledger, content_key
from .log import emit
from .metrics import Metrics
from .runner import Runner
from .stability import Stability, check
from .verify import raw_identify

TEMP_PREFIX = ".unjxld-tmp"
SIDECAR_SUFFIXES = (".xmp", ".XMP")
EXIF_DATETIME = "%Y:%m:%d %H:%M:%S"

SKIPPED = "skipped"
REUSED = "reused"
DEFERRED = "deferred"


@dataclass(frozen=True)
class Outcome:
    action: str
    src: str
    detail: str = ""
    rung: str | None = None
    in_bytes: int = 0
    out_bytes: int = 0
    secs: float = 0.0


def exif_timestamp(value: str | None) -> float | None:
    """EXIF DateTimeOriginal has no timezone, so it is read as UTC for a repeatable mtime."""
    if not value:
        return None
    try:
        naive = datetime.strptime(value.strip()[:19], EXIF_DATETIME)
    except ValueError:
        return None
    return naive.replace(tzinfo=timezone.utc).timestamp()


def sweep_temp(outbox: Path) -> int:
    """Remove temp directories a previous run left behind. Returns the bytes reclaimed.

    A convert that dies to SIGKILL, an OOM or a power cut skips the pipeline's own cleanup
    and strands a part-written DNG on the outbox filesystem where nothing would ever look
    at it again. Safe only because the state lock means we are the one daemon here.
    """
    root = outbox / TEMP_PREFIX
    reclaimed = 0
    for leftover in sorted(root.glob(TEMP_PREFIX + "*")):
        for dirpath, _, filenames in os.walk(leftover):
            reclaimed += sum(_size_of(Path(dirpath) / name) for name in filenames)
        shutil.rmtree(leftover, ignore_errors=True)
    return reclaimed


def iter_candidates(root: Path):
    """Every *.dng under root, case-insensitively, without following symlinks.

    Dotted names are skipped in both directions. macOS writing to an SMB share leaves a
    4 KB AppleDouble `._photo.dng` beside every real one, and those are not DNGs.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith(".") or not name.lower().endswith(".dng"):
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            yield path


class Pipeline:
    def __init__(self, cfg: Config, ledger: Ledger, metrics: Metrics, runner: Runner,
                 dnglab_version: str, stop: threading.Event,
                 libraw_caps: LibRawCapabilities | None = None) -> None:
        self.cfg = cfg
        self.ledger = ledger
        self.metrics = metrics
        self.runner = runner
        self.dnglab_version = dnglab_version
        self.stop = stop
        self._libraw_caps = libraw_caps

    def _get_libraw_caps(self) -> LibRawCapabilities:
        if self._libraw_caps is None:
            self._libraw_caps = probe_libraw_capabilities(self.runner)
        return self._libraw_caps

    def process(self, src: Path) -> Outcome:
        rel = self._relative(src)
        try:
            return self._process(src, rel)
        except FileNotFoundError:
            return Outcome(SKIPPED, rel, "disappeared before it could be read")
        # Anything at all, because one unreadable file must not be able to end the daemon.
        # A full state volume surfaces here as sqlite3.OperationalError, not as OSError.
        except Exception as exc:
            self.metrics.inc("unjxld_failed_total")
            emit("error", src=rel, detail=f"{type(exc).__name__}: {exc}")
            return Outcome(FAILED, rel, str(exc))

    def _process(self, src: Path, rel: str) -> Outcome:
        self.metrics.inc("unjxld_scanned_total")
        key = self._content_key(src)
        settled = self._replay(key, src, rel)
        if settled:
            return settled

        stability = check(src, self.cfg.stable_checks, self.cfg.stable_interval, self.stop)
        if stability is Stability.GONE:
            return Outcome(SKIPPED, rel, "disappeared before it could be read")
        if stability is not Stability.STABLE:
            emit("waiting", src=rel, reason=stability.value)
            return Outcome(DEFERRED, rel, stability.value)

        try:
            info = probe(src)
        except ProbeError as exc:
            return self._quarantine(key, src, rel, f"unreadable: {exc}")
        if not info.is_dng or info.primary is None:
            return self._quarantine(key, src, rel, "not a DNG: no DNGVersion tag or no image")

        emit("probed", src=rel, summary=info.summary())

        if self.cfg.only_unreadable:
            if info.compression != JXL_COMPRESSION:
                identified = raw_identify(self.runner, src)
                if identified.readable:
                    return self._passthrough(key, src, rel, info, identified.message)
                emit("unreadable", src=rel, compression=info.compression,
                     detail="not JPEG-XL but LibRaw refuses it, converting anyway")
            elif self.cfg.auto_skip_jxl:
                skip, detail = should_auto_skip(self.runner, src, info, self._get_libraw_caps())
                if skip:
                    emit("auto-skip", src=rel, compression=info.compression, detail=detail)
                    return self._passthrough(key, src, rel, info, detail)
        return self._convert(key, src, rel, info)

    def _content_key(self, src: Path) -> str:
        """Re-hashing 2 MiB of every file on every pass is what makes a 30 s interval
        unworkable on a real library, so an unchanged (size, mtime) reuses its last key."""
        st = src.stat()
        key = self.ledger.cached_key(src, st)
        if key is None:
            key = content_key(src)
            self.ledger.remember_key(src, st, key)
        return key

    def _replay(self, key: str, src: Path, rel: str) -> Outcome | None:
        """A ledger hit means this exact content has been settled before."""
        record = self.ledger.get(key)
        if record is None:
            return None
        if record.outcome in (QUARANTINED, FAILED):
            if self._worth_retrying(record, src):
                if not self.cfg.dry_run:
                    self.ledger.forget(key)
                return None
            self.metrics.inc("unjxld_skipped_total")
            return Outcome(SKIPPED, rel, f"already {record.outcome}")
        published = Path(record.out_path) if record.out_path else None
        if published is None or not published.exists():
            self.ledger.forget(key)
            return None
        target = self._target_for(rel, published.suffix)
        if record.rel_path == rel or target.exists():
            self.metrics.inc("unjxld_skipped_total")
            return Outcome(SKIPPED, rel, "already published")
        if self.cfg.dry_run:
            emit("dry-run", src=rel, action=REUSED, would_copy=str(target))
            return Outcome(REUSED, rel, "dry run")
        copy_with_metadata(published, target)
        companion: Path | None = None
        if record.rung == PROCESS_RAW:
            companion = self._target_for(rel, src.suffix)
            companion_src = _find_companion_dng(published, src, record.src_path)
            if companion_src is not None:
                copy_with_metadata(companion_src, companion)
        self._copy_sidecars(src, target, companion=companion)
        self.ledger.record(
            key, src_path=str(src), rel_path=rel, outcome=record.outcome, rung=record.rung,
            in_bytes=record.in_bytes, out_bytes=record.out_bytes, secs=0.0,
            dnglab_version=record.dnglab_version, out_path=str(target),
            detail="copied from an earlier conversion of the same content",
        )
        self.metrics.inc("unjxld_reused_total")
        emit("reused", src=rel, out=str(target), origin=str(published))
        self._apply_originals(src, rel)
        return Outcome(REUSED, rel, "copied from an earlier conversion", record.rung,
                       record.in_bytes, record.out_bytes or 0)

    def _worth_retrying(self, record, src: Path | None = None) -> bool:
        """A quarantine is only final for the dnglab build (or LibRaw without USE_DNGSDK)
        that produced it."""
        if self.cfg.retry_quarantined:
            return True
        was = record.dnglab_version
        if bool(was) and was != self.dnglab_version:
            return True
        if (
            src is not None
            and record.outcome == QUARANTINED
            and self.cfg.only_unreadable
            and self.cfg.auto_skip_jxl
        ):
            caps = self._get_libraw_caps()
            if caps.supports_jxl_dng:
                try:
                    info = probe(src)
                except (ProbeError, OSError):
                    return False
                if info.compression == JXL_COMPRESSION:
                    skip, _ = should_auto_skip(self.runner, src, info, caps)
                    return skip
        return False

    def _passthrough(self, key: str, src: Path, rel: str, info: DngInfo, detail: str) -> Outcome:
        target = self._target_for(rel, src.suffix)
        if self.cfg.dry_run:
            emit("dry-run", src=rel, action=PASSTHROUGH, detail=detail, would_write=str(target))
            return Outcome(PASSTHROUGH, rel, "dry run")
        copy_with_metadata(src, target)
        self._copy_sidecars(src, target)
        self.ledger.record(
            key, src_path=str(src), rel_path=rel, outcome=PASSTHROUGH, in_bytes=info.size,
            out_bytes=info.size, secs=0.0, out_path=str(target), detail=detail,
        )
        self.metrics.inc("unjxld_passthrough_total")
        emit("passthrough", src=rel, compression=info.compression, verify=detail, bytes=info.size)
        self._apply_originals(src, rel)
        return Outcome(PASSTHROUGH, rel, detail, in_bytes=info.size, out_bytes=info.size)

    def _convert(self, key: str, src: Path, rel: str, info: DngInfo) -> Outcome:
        if self.cfg.dry_run:
            emit("dry-run", src=rel, action=CONVERTED, compression=info.compression,
                 would_write=str(self._target_for(rel, ".dng")))
            return Outcome(CONVERTED, rel, "dry run")

        workdir = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=self._temp_root()))
        try:
            result = convert(
                self.runner, src, info, workdir,
                compression=self.cfg.compression,
                embed_raw=self.cfg.embed_raw,
                max_ratio=self.cfg.max_output_ratio,
                timeout=self.cfg.convert_timeout,
                verify_raw_checksum=self.cfg.verify_raw_checksum,
                apply_dng_opcodes=self.cfg.apply_dng_opcodes,
                auto_skip_jxl=False,
                on_rung_failed=lambda r: emit("rung-failed", src=rel, rung=r.rung,
                                              detail=r.detail, secs=round(r.secs, 2)),
            )
            if self.stop.is_set():
                return Outcome(DEFERRED, rel, "shutting down")
            if result is None or not result.ok:
                return self._quarantine(key, src, rel, result.detail if result else "no rung ran")

            target = self._target_for(rel, result.output.suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            self._stamp(result.output, src, info)
            os.replace(result.output, target)
            companion = self._target_for(rel, src.suffix) if result.is_sidecar else None
            if companion is not None:
                copy_with_metadata(src, companion)
            self._copy_sidecars(src, target, companion=companion)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

        out_bytes = target.stat().st_size
        self.ledger.record(
            key, src_path=str(src), rel_path=rel, outcome=CONVERTED, rung=result.rung,
            in_bytes=info.size, out_bytes=out_bytes, secs=round(result.secs, 2),
            dnglab_version=self.dnglab_version, out_path=str(target), detail=result.detail,
        )
        self.metrics.inc("unjxld_converted_total")
        self.metrics.inc_rung(result.rung)
        self.metrics.inc("unjxld_bytes_in_total", info.size)
        self.metrics.inc("unjxld_bytes_out_total", out_bytes)
        self.metrics.inc("unjxld_convert_seconds_total", result.secs)
        emit("converted", src=rel, rung=result.rung, in_bytes=info.size, out_bytes=out_bytes,
             ratio=round(out_bytes / info.size, 2) if info.size else None,
             verify=result.verdict.summary if result.verdict else None,
             secs=round(result.secs, 2))
        self._apply_originals(src, rel)
        return Outcome(CONVERTED, rel, result.detail, result.rung, info.size, out_bytes, result.secs)

    def _quarantine(self, key: str, src: Path, rel: str, reason: str) -> Outcome:
        in_bytes = _size_of(src)
        if self.cfg.dry_run:
            emit("dry-run", src=rel, action=QUARANTINED, reason=reason)
            return Outcome(QUARANTINED, rel, reason)
        target = self.cfg.quarantine / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        moved = _move_or_copy(src, target)
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        target.with_name(target.name + ".unjxld.txt").write_text(
            "unjxld could not publish this file.\n\n"
            f"reason: {reason}\n"
            f"original: {src}\n"
            f"when: {stamp}\n",
            encoding="utf-8",
        )
        self.ledger.record(
            key, src_path=str(src), rel_path=rel, outcome=QUARANTINED, in_bytes=in_bytes,
            dnglab_version=self.dnglab_version, out_path=str(target), detail=reason,
        )
        self.metrics.inc("unjxld_quarantined_total")
        emit("quarantined", src=rel, reason=reason, to=str(target),
             detail=None if moved else "inbox is read-only, the original was copied not moved")
        return Outcome(QUARANTINED, rel, reason, in_bytes=in_bytes)

    def _relative(self, src: Path) -> str:
        try:
            return src.relative_to(self.cfg.inbox).as_posix()
        except ValueError:
            return src.name

    def _target_for(self, rel: str, suffix: str) -> Path:
        target = self.cfg.outbox / rel
        return target if target.suffix == suffix else target.with_suffix(suffix)

    def _temp_root(self) -> Path:
        """Temp lives on the outbox filesystem so the publish step is an atomic rename."""
        root = self.cfg.outbox / TEMP_PREFIX
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _stamp(self, output: Path, src: Path, info: DngInfo) -> None:
        if not self.cfg.preserve_mtime:
            return
        when = exif_timestamp(info.datetime_original)
        if when is None:
            when = src.stat().st_mtime
        os.utime(output, (when, when))

    def _copy_sidecars(self, src: Path, target: Path, *, companion: Path | None = None) -> None:
        """Copy all XMP sidecar variants present (darktable photo.dng.xmp and Lightroom photo.xmp).

        For rung-3 process-raw outputs, attach the double-suffix sidecar to the companion .dng
        instead of renaming it to .tif.xmp.
        """
        double_base = companion if companion is not None else target
        forms = (
            (lambda sfx: src.with_name(src.name + sfx), double_base.name + ".xmp"),
            (lambda sfx: src.with_suffix(sfx), target.stem + ".xmp"),
        )
        for make_candidate, out_name in forms:
            for suffix in SIDECAR_SUFFIXES:
                candidate = make_candidate(suffix)
                if candidate.is_file():
                    copy_with_metadata(candidate, target.with_name(out_name))
                    break

    def _apply_originals(self, src: Path, rel: str) -> None:
        action = self.cfg.originals
        if action == "keep":
            return
        try:
            if action == "delete":
                src.unlink()
            else:
                target = self.cfg.originals_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                _move_or_copy(src, target)
        except OSError as exc:
            emit("originals-failed", src=rel, action=action, detail=str(exc))
            return
        emit("originals", src=rel, action=action)


def _find_companion_dng(published: Path, src: Path, record_src_path: str) -> Path | None:
    """Locate the companion source DNG stored beside a rung-3 process-raw TIFF."""
    for suffix in (Path(record_src_path).suffix, src.suffix, ".dng", ".DNG"):
        if not suffix:
            continue
        candidate = published.with_name(published.stem + suffix)
        if candidate.is_file():
            return candidate
    return None


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _move_or_copy(src: Path, target: Path) -> bool:
    """Move if the source filesystem allows it, else copy. Returns True if it was a move."""
    try:
        shutil.move(str(src), str(target))
        return True
    except (OSError, shutil.Error):
        copy_with_metadata(src, target)
        return False
