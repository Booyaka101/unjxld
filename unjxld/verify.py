"""The gate a converted file must pass before it is allowed into the outbox.

Four independent checks for DNG output, because each catches a different failure. The
structural re-probe catches a DNG that is well-formed but no longer a raw. LibRaw catches
a DNG that parses but no decoder will touch, which is the whole point of the exercise.
The `dnglab analyze --raw-checksum` invariant closes the 10% dimension tolerance loophole
by proving the decoded raw pixel plane is bit-for-bit identical before and after
conversion unless explicitly relaxed. The size ratio catches a runaway uncompressed write
filling the disk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import dngprobe
from .dngprobe import DngInfo, ProbeError
from .runner import Completed, Runner, ToolMissing

RAW_IDENTIFY = "raw-identify"
DNGLAB = "dnglab"
RAW_CHECKSUM_TIMEOUT = 600.0

# Compression values a photo server's LibRaw can actually decode: 1 uncompressed,
# 7 lossless JPEG-92. Anything else means the conversion did not do its job.
READABLE_COMPRESSION = (1, 7)

# dnglab's default crop is `best`, which trims to the active area on cameras that declare
# one. Dimension tolerance alone cannot distinguish an active-area trim from silent pixel
# truncation, so verify_dng pairs it with a hard raw-checksum invariant unless relaxed.
DIMENSION_TOLERANCE = 0.10

# process-raw applies black and white levels from tags that not every camera writes
# consistently. When they disagree the demosaic saturates and the TIFF is a solid white
# rectangle that LZW squashes to nothing. Real photographic data never compresses that far.
MIN_TIFF_DENSITY = 0.01

REQUIRED_DNG_TAGS = {
    dngprobe.COLOR_MATRIX_1: "ColorMatrix1",
    dngprobe.AS_SHOT_NEUTRAL: "AsShotNeutral",
    dngprobe.UNIQUE_CAMERA_MODEL: "UniqueCameraModel",
    dngprobe.DATETIME_ORIGINAL: "DateTimeOriginal",
}

_RS = re.compile(r"\bRS=(\d+)x(\d+)\b")
_HEX_DIGEST = re.compile(r"^[0-9a-fA-F]{16,128}$")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    summary: str
    failures: tuple[str, ...] = ()
    width: int | None = None
    height: int | None = None
    checks: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RawIdentify:
    """What LibRaw made of a file.

    raw-identify in Debian libraw-bin returns 0 unconditionally: for a decode failure, for
    a garbage file, even for a path that does not exist. The exit code carries no
    information, so the verdict has to come from the output.
    """

    readable: bool
    width: int | None
    height: int | None
    unpacker: str | None
    camera: str | None
    message: str

    @classmethod
    def parse(cls, result: Completed) -> "RawIdentify":
        text = result.output
        for line in text.splitlines():
            if "Cannot decode" in line:
                reason = line.split(":", 2)[-1].strip()
                return cls(False, None, None, None, None, reason or "cannot decode")
        line = next((ln for ln in text.splitlines() if _RS.search(ln)), None)
        if line is None:
            return cls(False, None, None, None, None, result.error_line() or "no raw image reported")
        match = _RS.search(line)
        columns = [c for c in line.split("\t") if c]
        unpacker = columns[1] if len(columns) > 1 else None
        camera = columns[-1] if len(columns) > 3 else None
        width, height = int(match.group(1)), int(match.group(2))
        return cls(True, width, height, unpacker, camera, f"raw-identify ok {width}x{height}")


def raw_identify(runner: Runner, path: str | Path, timeout: float = 120.0) -> RawIdentify:
    """-u -f prints one tab-separated line per readable file, carrying RS=<w>x<h>."""
    try:
        result = runner.run([RAW_IDENTIFY, "-u", "-f", str(path)], timeout=timeout)
    except ToolMissing as exc:
        return RawIdentify(False, None, None, None, None, str(exc))
    return RawIdentify.parse(result)


@dataclass(frozen=True)
class RawChecksum:
    """Decoded raw-plane checksum reported by `dnglab analyze --raw-checksum`."""

    ok: bool
    digest: str | None
    message: str

    @classmethod
    def parse(cls, result: Completed) -> "RawChecksum":
        if not result.ok:
            return cls(False, None, result.error_line())
        for line in reversed(result.stdout.splitlines()):
            token = line.strip()
            if _HEX_DIGEST.fullmatch(token):
                digest = token.lower()
                return cls(True, digest, f"raw-checksum {digest}")
        return cls(False, None, result.error_line() or "no raw checksum reported")


def raw_checksum(
    runner: Runner,
    path: str | Path,
    timeout: float = RAW_CHECKSUM_TIMEOUT,
) -> RawChecksum:
    """Compute the decoded raw-plane checksum using `dnglab analyze --raw-checksum`."""
    try:
        result = runner.run([DNGLAB, "analyze", "--raw-checksum", str(path)], timeout=timeout)
    except ToolMissing as exc:
        return RawChecksum(False, None, str(exc))
    return RawChecksum.parse(result)


def _check_raw_checksum(
    runner: Runner,
    out_path: Path,
    source: DngInfo,
    checks: dict[str, str],
    *,
    relax: bool = False,
    source_checksum: RawChecksum | None = None,
    timeout: float = RAW_CHECKSUM_TIMEOUT,
) -> str | None:
    if relax:
        checks["raw-checksum"] = "relaxed"
        return None
    src_cs = source_checksum if source_checksum is not None else raw_checksum(
        runner, source.path, timeout=timeout,
    )
    if not src_cs.ok or not src_cs.digest:
        checks["raw-checksum"] = f"source error: {src_cs.message}"
        return f"raw-checksum: cannot verify source ({src_cs.message})"
    out_cs = raw_checksum(runner, out_path, timeout=timeout)
    if not out_cs.ok or not out_cs.digest:
        checks["raw-checksum"] = f"output error: {out_cs.message}"
        return f"raw-checksum: cannot verify output ({out_cs.message})"
    if src_cs.digest != out_cs.digest:
        checks["raw-checksum"] = f"mismatch {src_cs.digest}!={out_cs.digest}"
        return f"raw-checksum: mismatch (source={src_cs.digest}, output={out_cs.digest})"
    checks["raw-checksum"] = out_cs.digest
    return None


def _dimensions_agree(out: int | None, src: int | None) -> bool:
    if not out or not src:
        return False
    return src * (1 - DIMENSION_TOLERANCE) <= out <= src


def _check_dimensions(primary: dngprobe.ImageIfd, source: DngInfo, checks: dict[str, str]) -> str | None:
    checks["dimensions"] = f"{primary.width}x{primary.height}"
    if _dimensions_agree(primary.width, source.width) and _dimensions_agree(primary.height, source.height):
        return None
    return f"structure: output is {primary.width}x{primary.height}, source was {source.width}x{source.height}"


def _check_ratio(out_path: Path, in_bytes: int, max_ratio: float, checks: dict[str, str]) -> str | None:
    ratio = out_path.stat().st_size / in_bytes if in_bytes else 0.0
    checks["ratio"] = f"{ratio:.2f}"
    if ratio > max_ratio:
        return f"size: output is {ratio:.2f}x the input, over the {max_ratio:g}x limit"
    return None


def verify_dng(
    runner: Runner,
    out_path: Path,
    source: DngInfo,
    max_ratio: float,
    *,
    verify_raw_checksum: bool = True,
    source_checksum: RawChecksum | None = None,
    checksum_timeout: float = RAW_CHECKSUM_TIMEOUT,
) -> Verdict:
    checks: dict[str, str] = {}
    try:
        info = dngprobe.probe(out_path)
    except (ProbeError, OSError) as exc:
        return Verdict(False, f"output is not a readable DNG ({exc})", ("structure",))

    failures: list[str] = []
    primary = info.primary
    if primary is None:
        failures.append("structure: no full-resolution image in the output")
    else:
        checks["compression"] = str(primary.compression)
        if primary.compression not in READABLE_COMPRESSION:
            failures.append(
                f"structure: primary compression is {primary.compression}, wanted one of {READABLE_COMPRESSION}"
            )
        failures += [f for f in (_check_dimensions(primary, source, checks),) if f]

    missing = [name for tag, name in REQUIRED_DNG_TAGS.items() if tag not in info.tags_present]
    checks["metadata"] = "complete" if not missing else "missing " + ",".join(missing)
    if missing:
        failures.append("metadata: lost " + ", ".join(missing))

    identified = raw_identify(runner, out_path)
    checks["raw-identify"] = identified.message
    if not identified.readable:
        failures.append(f"raw-identify: {identified.message}")

    failures += [
        f
        for f in (
            _check_raw_checksum(
                runner,
                out_path,
                source,
                checks,
                relax=not verify_raw_checksum,
                source_checksum=source_checksum,
                timeout=checksum_timeout,
            ),
        )
        if f
    ]

    failures += [f for f in (_check_ratio(out_path, source.size, max_ratio, checks),) if f]

    return Verdict(
        ok=not failures,
        summary=identified.message if identified.readable else (failures[0] if failures else "failed"),
        failures=tuple(failures),
        width=identified.width or (primary.width if primary else None),
        height=identified.height or (primary.height if primary else None),
        checks=checks,
    )


def verify_tiff(out_path: Path, source: DngInfo, max_ratio: float) -> Verdict:
    """Rung 3 writes a 16-bit RGB TIFF, which LibRaw will not open. Check it directly."""
    checks: dict[str, str] = {}
    try:
        info = dngprobe.probe(out_path)
    except (ProbeError, OSError) as exc:
        return Verdict(False, f"output is not a readable TIFF ({exc})", ("structure",))

    primary = info.primary
    if primary is None:
        return Verdict(False, "structure: no image in the TIFF", ("structure",))

    failures = [f for f in (_check_dimensions(primary, source, checks),) if f]

    density = _tiff_density(primary)
    checks["density"] = f"{density:.4f}"
    if density < MIN_TIFF_DENSITY:
        failures.append(f"blank: image data is {density:.4%} of its uncompressed size, so the frame is flat")

    failures += [f for f in (_check_ratio(out_path, source.size, max_ratio, checks),) if f]

    return Verdict(
        ok=not failures,
        summary=f"tiff ok {primary.width}x{primary.height}" if not failures else failures[0],
        failures=tuple(failures),
        width=primary.width,
        height=primary.height,
        checks=checks,
    )


def _tiff_density(primary: dngprobe.ImageIfd) -> float:
    bits = sum(primary.bits_per_sample) or (primary.samples_per_pixel or 1) * 8
    uncompressed = primary.pixels * bits / 8
    return primary.byte_counts / uncompressed if uncompressed > 0 else 1.0
