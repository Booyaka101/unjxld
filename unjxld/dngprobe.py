"""Identify a DNG from its headers alone.

Answers the one question the scan loop needs, what compression the primary raw image uses,
plus the metadata the verify gate compares before and after. Pixel data is never read: the
walker fetches only the tags named below.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .tiffwalk import Ifd, TiffError, walk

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
