"""The fallback ladder.

Each rung writes into a temp directory on the outbox filesystem with an explicit output
path, so dnglab never picks a name of its own and a half-written file is never visible in
the library. A rung that fails, or whose output fails the verify gate, is torn down before
the next one starts.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import JXL_COMPRESSION
from .dngprobe import DngInfo, LibRawCapabilities, probe_libraw_capabilities
from .runner import Runner, ToolMissing
from .verify import RawChecksum, Verdict, raw_checksum, raw_identify, verify_dng, verify_tiff

DNGLAB = "dnglab"

LOSSLESS = "lossless"
UNCOMPRESSED = "uncompressed"
PROCESS_RAW = "process-raw"
AUTO_SKIP = "auto-skip"

# How compression settings map onto the DNG rungs that get tried, in order.
LADDERS = {
    "auto": (LOSSLESS, UNCOMPRESSED),
    "lossless": (LOSSLESS,),
    "uncompressed": (UNCOMPRESSED,),
}


@dataclass(frozen=True)
class RungResult:
    rung: str
    ok: bool
    output: Path | None
    verdict: Verdict | None
    secs: float
    detail: str

    @property
    def is_sidecar(self) -> bool:
        """Rung 3 publishes a TIFF next to the original rather than replacing it."""
        return self.rung == PROCESS_RAW

    @property
    def is_auto_skipped(self) -> bool:
        """True when LibRaw >= 0.22 with USE_DNGSDK already decodes the JPEG-XL DNG."""
        return self.rung == AUTO_SKIP


def should_auto_skip(
    runner: Runner,
    source: Path,
    info: DngInfo,
    capabilities: LibRawCapabilities | None = None,
    *,
    verify_readable: bool = True,
) -> tuple[bool, str]:
    """Decide whether a JPEG-XL DNG can skip conversion because LibRaw natively decodes it."""
    if info.compression != JXL_COMPRESSION:
        return False, "not JPEG-XL"
    caps = capabilities if capabilities is not None else probe_libraw_capabilities(runner)
    if not caps.supports_jxl_dng:
        return False, caps.detail or "LibRaw lacks 0.22+ USE_DNGSDK support"
    if not verify_readable:
        return True, f"auto-skip: {caps.detail}"
    identified = raw_identify(runner, source)
    if not identified.readable:
        return False, f"{caps.detail}, but raw-identify refused input: {identified.message}"
    return True, f"auto-skip: {caps.detail}; {identified.message}"


def dnglab_version(runner: Runner) -> str:
    try:
        result = runner.run([DNGLAB, "--version"], timeout=30)
    except ToolMissing:
        return "missing"
    return result.output.strip().split()[-1] if result.ok and result.output.strip() else "unknown"


def _convert_argv(
    rung: str,
    source: Path,
    target: Path,
    embed_raw: bool,
    apply_dng_opcodes: str = "auto",
) -> list[str]:
    if rung == PROCESS_RAW:
        return [DNGLAB, "-v", "process-raw", "-f", str(source), str(target)]
    argv = [
        DNGLAB, "-v", "convert",
        "-c", rung,
        "--embed-raw", "true" if embed_raw else "false",
    ]
    if apply_dng_opcodes != "auto":
        argv += ["--apply-dng-opcodes", apply_dng_opcodes]
    argv += ["-f", str(source), str(target)]
    return argv


def cache_source_checksum(
    runner: Runner,
    source: Path,
    initial: RawChecksum | None = None,
) -> Callable[[], RawChecksum]:
    """Compute the source raw-checksum at most once across ladder rungs."""
    cached = initial

    def get() -> RawChecksum:
        nonlocal cached
        if cached is None:
            cached = raw_checksum(runner, source)
        return cached

    return get


def run_rung(
    runner: Runner,
    rung: str,
    source: Path,
    info: DngInfo,
    workdir: Path,
    *,
    embed_raw: bool,
    max_ratio: float,
    timeout: float,
    verify_raw_checksum: bool = True,
    apply_dng_opcodes: str = "auto",
    source_checksum: RawChecksum | None = None,
    source_checksum_getter: Callable[[], RawChecksum] | None = None,
) -> RungResult:
    """Convert into `workdir` and put the result through the gate. Never touches the outbox."""
    suffix = ".tif" if rung == PROCESS_RAW else ".dng"
    target = workdir / (source.stem + suffix)
    started = time.monotonic()
    try:
        result = runner.run(
            _convert_argv(rung, source, target, embed_raw, apply_dng_opcodes=apply_dng_opcodes),
            timeout=timeout,
        )
    except ToolMissing as exc:
        return RungResult(rung, False, None, None, time.monotonic() - started, str(exc))
    secs = time.monotonic() - started

    if not result.ok:
        _unlink(target)
        return RungResult(rung, False, None, None, secs, result.error_line())
    if not target.exists() or target.stat().st_size == 0:
        _unlink(target)
        return RungResult(rung, False, None, None, secs, "dnglab reported success but wrote nothing")

    cs = source_checksum
    if rung != PROCESS_RAW and verify_raw_checksum and cs is None and source_checksum_getter is not None:
        cs = source_checksum_getter()

    verdict = (
        verify_tiff(target, info, max_ratio)
        if rung == PROCESS_RAW
        else verify_dng(
            runner,
            target,
            info,
            max_ratio,
            verify_raw_checksum=verify_raw_checksum,
            source_checksum=cs,
        )
    )
    if not verdict.ok:
        _unlink(target)
        return RungResult(rung, False, None, verdict, secs, "; ".join(verdict.failures))
    return RungResult(rung, True, target, verdict, secs, verdict.summary)


def ladder_for(compression: str) -> tuple[str, ...]:
    return LADDERS.get(compression, LADDERS["auto"]) + (PROCESS_RAW,)


def convert(
    runner: Runner,
    source: Path,
    info: DngInfo,
    workdir: Path,
    *,
    compression: str,
    embed_raw: bool,
    max_ratio: float,
    timeout: float,
    on_rung_failed=None,
    verify_raw_checksum: bool = True,
    apply_dng_opcodes: str = "auto",
    auto_skip_jxl: bool = True,
    capabilities: LibRawCapabilities | None = None,
    source_checksum: RawChecksum | None = None,
) -> RungResult:
    """Walk the ladder until a rung passes the gate. The last failure is what gets returned."""
    if auto_skip_jxl:
        started = time.monotonic()
        skip, detail = should_auto_skip(runner, source, info, capabilities=capabilities)
        if skip:
            return RungResult(AUTO_SKIP, True, None, None, time.monotonic() - started, detail)

    get_source_checksum = cache_source_checksum(runner, source, initial=source_checksum)
    last: RungResult | None = None
    for rung in ladder_for(compression):
        last = run_rung(
            runner, rung, source, info, workdir,
            embed_raw=embed_raw, max_ratio=max_ratio, timeout=timeout,
            verify_raw_checksum=verify_raw_checksum,
            apply_dng_opcodes=apply_dng_opcodes,
            source_checksum_getter=get_source_checksum,
        )
        # A rung that lost its child to shutdown has not told us anything about the file, so
        # climbing on would only log two more meaningless failures.
        if last.ok or runner.shutting_down:
            return last
        if on_rung_failed:
            on_rung_failed(last)
    return last


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def copy_with_metadata(source: Path, target: Path) -> None:
    """shutil.copy2 into place, tolerating a destination filesystem with no xattr support."""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    try:
        shutil.copystat(source, target)
    except OSError:
        pass
