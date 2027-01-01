"""Identify a DNG from its headers alone.

Answers the one question the scan loop needs, what compression the primary raw image uses,
plus the metadata the verify gate compares before and after. Pixel data is never read: the
walker fetches only the tags named below.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .tiffwalk import Ifd, TiffError, walk

if TYPE_CHECKING:
    from .runner import Runner

LIBRAW_CAPS_DNGSDK = 1 << 1
LIBRAW_JXL_MIN_VERSION = (0, 22)
RAW_IDENTIFY = "raw-identify"

_LIBRAW_NAMED_VERSION_RE = re.compile(r"\blibraw[^\d\n]{0,12}(\d+)\.(\d+)(?:\.(\d+))?", re.IGNORECASE)
_LIBRAW_BANNER_VERSION_RE = re.compile(
    r"^\s*(\d+)\.(\d+)\.(\d+)(?:-[A-Za-z0-9._-]+)?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_CAPS_HEX_RE = re.compile(r"\b(?:capabilities|caps)\s*[:=]\s*0x([0-9a-fA-F]+)\b", re.IGNORECASE)
_DNGSDK_TOKEN = r"(?:USE_|LIBRAW_CAPS_)?DNGSDK"
_DNGSDK_DISABLED_RE = re.compile(
    rf"(?:\bNO_DNGSDK\b"
    rf"|\b(?:without|no)\s+{_DNGSDK_TOKEN}\b"
    rf"|\b{_DNGSDK_TOKEN}\s*[:=]\s*(?:0|false|off|no|disabled)\b"
    rf"|\b{_DNGSDK_TOKEN}\s+(?:is\s+)?(?:disabled|off|missing|unavailable|not\s+(?:enabled|available|supported|compiled|built))\b"
    rf"|-U\s*USE_DNGSDK\b)",
    re.IGNORECASE,
)
_DNGSDK_ENABLED_RE = re.compile(
    rf"(?:\b{_DNGSDK_TOKEN}\s*[:=]\s*(?:1|true|on|yes|enabled)\b"
    rf"|\b(?:USE_DNGSDK|LIBRAW_CAPS_DNGSDK)\b(?!\s*[:=]))",
    re.IGNORECASE,
)
_LIBRAW_SONAMES = ("libraw.so.23", "libraw_r.so.23", "libraw.so.20", "libraw_r.so.20", "libraw.so")

NEW_SUBFILE_TYPE = 254
IMAGE_WIDTH = 256
IMAGE_LENGTH = 257
BITS_PER_SAMPLE = 258
COMPRESSION = 259
PHOTOMETRIC = 262
MAKE = 271
MODEL = 272
SAMPLES_PER_PIXEL = 277
STRIP_BYTE_COUNTS = 279
SUBIFDS = 330
TILE_BYTE_COUNTS = 325
EXIF_IFD = 34665
DATETIME_ORIGINAL = 36867
DNG_VERSION = 50706
UNIQUE_CAMERA_MODEL = 50708
COLOR_MATRIX_1 = 50721
AS_SHOT_NEUTRAL = 50728

_WANT = frozenset(
    {
        NEW_SUBFILE_TYPE, IMAGE_WIDTH, IMAGE_LENGTH, BITS_PER_SAMPLE, COMPRESSION,
        PHOTOMETRIC, MAKE, MODEL, SAMPLES_PER_PIXEL, STRIP_BYTE_COUNTS, TILE_BYTE_COUNTS,
        SUBIFDS, EXIF_IFD, DATETIME_ORIGINAL, DNG_VERSION, UNIQUE_CAMERA_MODEL,
        COLOR_MATRIX_1, AS_SHOT_NEUTRAL,
    }
)
_SUBIFD_TAGS = frozenset({SUBIFDS, EXIF_IFD})

ProbeError = TiffError


@dataclass(frozen=True)
class ImageIfd:
    offset: int
    new_subfile_type: int | None
    compression: int | None
    width: int | None
    height: int | None
    bits_per_sample: tuple[int, ...]
    photometric: int | None
    samples_per_pixel: int | None
    byte_counts: int

    @property
    def pixels(self) -> int:
        return (self.width or 0) * (self.height or 0)


@dataclass(frozen=True)
class DngInfo:
    path: Path
    size: int
    byte_order: str
    dng_version: str | None
    make: str | None
    model: str | None
    datetime_original: str | None
    images: tuple[ImageIfd, ...]
    primary: ImageIfd | None
    tags_present: frozenset[int]

    @property
    def is_dng(self) -> bool:
        return self.dng_version is not None

    @property
    def compression(self) -> int | None:
        return self.primary.compression if self.primary else None

    @property
    def width(self) -> int | None:
        return self.primary.width if self.primary else None

    @property
    def height(self) -> int | None:
        return self.primary.height if self.primary else None

    @property
    def bits(self) -> str:
        if not self.primary or not self.primary.bits_per_sample:
            return "?"
        return str(self.primary.bits_per_sample[0])

    def summary(self) -> str:
        return (
            f"compression={self.compression} dngversion={self.dng_version} "
            f"make={self.make} model={self.model!r} "
            f"{self.width}x{self.height} bits={self.bits}"
        )


def _as_tuple(value: object) -> tuple[int, ...]:
    if isinstance(value, int):
        return (value,)
    if isinstance(value, bytes):
        return tuple(value)
    if isinstance(value, tuple):
        return tuple(v for v in value if isinstance(v, int))
    return ()


def _byte_count_total(ifd: Ifd) -> int:
    for tag in (STRIP_BYTE_COUNTS, TILE_BYTE_COUNTS):
        counts = _as_tuple(ifd.tags.get(tag))
        if counts:
            return sum(counts)
    return 0


def _image_ifd(ifd: Ifd) -> ImageIfd:
    return ImageIfd(
        offset=ifd.offset,
        new_subfile_type=ifd.int_tag(NEW_SUBFILE_TYPE),
        compression=ifd.int_tag(COMPRESSION),
        width=ifd.int_tag(IMAGE_WIDTH),
        height=ifd.int_tag(IMAGE_LENGTH),
        bits_per_sample=_as_tuple(ifd.tags.get(BITS_PER_SAMPLE)),
        photometric=ifd.int_tag(PHOTOMETRIC),
        samples_per_pixel=ifd.int_tag(SAMPLES_PER_PIXEL),
        byte_counts=_byte_count_total(ifd),
    )


def pick_primary(images: tuple[ImageIfd, ...]) -> ImageIfd | None:
    """The full-resolution raw image.

    Samsung Expert RAW puts it in IFD0 with the full-size JPEG preview in a SubIFD;
    dnglab's own output does the reverse. So both are candidates and the tiebreak is
    NewSubfileType 0, then pixel count.
    """
    sized = [i for i in images if i.pixels > 0]
    if not sized:
        return None
    full = [i for i in sized if i.new_subfile_type == 0]
    return max(full or sized, key=lambda i: i.pixels)


def probe(path: str | os.PathLike[str]) -> DngInfo:
    """Read a DNG's structure. Raises ProbeError with a short `.reason` on anything unreadable."""
    path = Path(path)
    size = path.stat().st_size
    if size == 0:
        raise ProbeError("empty", "zero-byte file")
    with open(path, "rb") as fh:
        reader, ifds = walk(fh, size, _WANT, _SUBIFD_TAGS)

    exif_offsets = {
        off
        for ifd in ifds
        for off in _as_tuple(ifd.tags.get(EXIF_IFD))
    }
    image_ifds = tuple(_image_ifd(i) for i in ifds if i.offset not in exif_offsets)
    images = tuple(i for i in image_ifds if i.pixels > 0)

    def first(tag: int) -> object | None:
        for ifd in ifds:
            if tag in ifd.tags:
                return ifd.tags[tag]
        return None

    dng_version = ".".join(str(b) for b in _as_tuple(first(DNG_VERSION))) or None

    make = first(MAKE)
    model = first(MODEL)
    dto = first(DATETIME_ORIGINAL)
    return DngInfo(
        path=path,
        size=size,
        byte_order=reader.byte_order,
        dng_version=dng_version or None,
        make=make if isinstance(make, str) else None,
        model=model if isinstance(model, str) else None,
        datetime_original=dto if isinstance(dto, str) else None,
        images=images,
        primary=pick_primary(images),
        tags_present=frozenset(t for ifd in ifds for t in ifd.tags),
    )


@dataclass(frozen=True)
class LibRawCapabilities:
    """Version and USE_DNGSDK build capability reported by the host LibRaw."""

    version: tuple[int, ...] | None
    version_str: str | None
    use_dngsdk: bool
    capabilities_mask: int | None = None
    source: str = "unknown"
    detail: str = ""

    @property
    def supports_jxl_dng(self) -> bool:
        """True when LibRaw >= 0.22 is compiled with USE_DNGSDK for native DNG 1.7 JXL."""
        return (
            self.version is not None
            and self.version >= LIBRAW_JXL_MIN_VERSION
            and self.use_dngsdk
        )


def parse_libraw_version(text: str) -> tuple[tuple[int, ...] | None, str | None]:
    """Extract a (major, minor[, patch]) tuple and display string from LibRaw output."""
    if not text:
        return None, None
    match = _LIBRAW_NAMED_VERSION_RE.search(text) or _LIBRAW_BANNER_VERSION_RE.search(text)
    if match is None:
        return None, None
    parts = tuple(int(g) for g in match.groups() if g is not None)
    return parts, ".".join(str(p) for p in parts)


def parse_libraw_capabilities(
    text: str,
    *,
    caps_mask: int | None = None,
    source: str = "cli",
) -> LibRawCapabilities:
    """Parse LibRaw version and USE_DNGSDK support from text output and/or C bitmask."""
    version, version_str = parse_libraw_version(text)
    mask = caps_mask
    if mask is None and text:
        hex_match = _CAPS_HEX_RE.search(text)
        if hex_match:
            mask = int(hex_match.group(1), 16)

    if mask is not None:
        use_dngsdk = bool(mask & LIBRAW_CAPS_DNGSDK)
    elif text and _DNGSDK_DISABLED_RE.search(text):
        use_dngsdk = False
    elif text and _DNGSDK_ENABLED_RE.search(text):
        use_dngsdk = True
    else:
        use_dngsdk = False

    ver_label = version_str or "unknown"
    dngsdk_label = "yes" if use_dngsdk else "no"
    detail = f"LibRaw {ver_label} (USE_DNGSDK={dngsdk_label})"
    return LibRawCapabilities(
        version=version,
        version_str=version_str,
        use_dngsdk=use_dngsdk,
        capabilities_mask=mask,
        source=source,
        detail=detail,
    )


def _load_libraw_cdll() -> object | None:
    candidates: list[str] = []
    for name in ("raw", "raw_r"):
        found = ctypes.util.find_library(name)
        if found:
            candidates.append(found)
    if os.name == "posix":
        candidates.extend(_LIBRAW_SONAMES)
    for candidate in candidates:
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            continue
    return None


def _probe_libraw_ctypes(lib: object | None = None) -> LibRawCapabilities | None:
    handle = lib if lib is not None else _load_libraw_cdll()
    if handle is None:
        return None
    try:
        version_fn = getattr(handle, "libraw_version")
        caps_fn = getattr(handle, "libraw_capabilities")
        if hasattr(version_fn, "restype"):
            version_fn.restype = ctypes.c_char_p
        if hasattr(caps_fn, "restype"):
            caps_fn.restype = ctypes.c_uint
        raw_ver = version_fn()
        if raw_ver is None:
            return None
        ver_text = raw_ver.decode("utf-8", errors="replace") if isinstance(raw_ver, bytes) else str(raw_ver)
        mask = int(caps_fn())
    except (OSError, AttributeError, TypeError, ValueError):
        return None
    return parse_libraw_capabilities(ver_text, caps_mask=mask, source="libraw-ctypes")


def probe_libraw_capabilities(
    runner: Runner | None = None,
    *,
    lib: object | None = None,
    use_ctypes: bool = True,
    timeout: float = 15.0,
) -> LibRawCapabilities:
    """Detect whether the runtime LibRaw is >= 0.22 compiled with USE_DNGSDK.

    Checks an injected library handle first, then the host `libraw` shared library via
    ctypes (`libraw_version` / `libraw_capabilities`), then falls back to `raw-identify -v`
    via `runner`. Fails closed (supports_jxl_dng=False) when LibRaw version or build
    capabilities cannot be verified.
    """
    if lib is not None:
        detected = _probe_libraw_ctypes(lib)
        if detected is not None:
            return detected

    if use_ctypes:
        detected = _probe_libraw_ctypes()
        if detected is not None:
            return detected

    if runner is not None:
        from .runner import ToolMissing

        try:
            result = runner.run([RAW_IDENTIFY, "-v"], timeout=timeout)
        except ToolMissing:
            result = None
        if result is not None and result.output.strip():
            parsed = parse_libraw_capabilities(result.output, source="raw-identify")
            if parsed.capabilities_mask is not None or parsed.version is not None or parsed.use_dngsdk:
                return parsed

    return LibRawCapabilities(
        version=None,
        version_str=None,
        use_dngsdk=False,
        capabilities_mask=None,
        source="unavailable",
        detail="LibRaw version and USE_DNGSDK capability unavailable",
    )
