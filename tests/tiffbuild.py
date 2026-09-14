"""Build TIFF/DNG byte strings by hand, so the probe tests need no fixture files.

Only the header-and-IFD part of the format is modelled, which is all dngprobe reads.
"""

from __future__ import annotations

import struct

BYTE, ASCII, SHORT, LONG, RATIONAL = 1, 2, 3, 4, 5
UNDEFINED = 7

TYPE_SIZE = {BYTE: 1, ASCII: 1, SHORT: 2, LONG: 4, RATIONAL: 8, UNDEFINED: 1}

NEW_SUBFILE_TYPE = 254
IMAGE_WIDTH = 256
IMAGE_LENGTH = 257
BITS_PER_SAMPLE = 258
COMPRESSION = 259
MAKE = 271
MODEL = 272
SUB_IFDS = 330
DATETIME_ORIGINAL = 36867
DNG_VERSION = 50706
UNIQUE_CAMERA_MODEL = 50708
COLOR_MATRIX_1 = 50721
AS_SHOT_NEUTRAL = 50728

JXL = 52546


class Entry:
    def __init__(self, tag: int, type_: int, values) -> None:
        self.tag = tag
        self.type = type_
        self.values = values

    def payload(self, endian: str) -> bytes:
        if self.type == ASCII:
            return self.values.encode("utf-8") + b"\0"
        if self.type == UNDEFINED or self.type == BYTE:
            return bytes(self.values)
        fmt = {SHORT: "H", LONG: "L"}.get(self.type)
        if fmt:
            return struct.pack(f"{endian}{len(self.values)}{fmt}", *self.values)
        if self.type == RATIONAL:
            out = b""
            for num, den in self.values:
                out += struct.pack(f"{endian}2L", num, den)
            return out
        raise ValueError(f"unhandled type {self.type}")

    def count(self) -> int:
        if self.type == ASCII:
            return len(self.values) + 1
        return len(self.values)


def ascii_(tag, text):
    return Entry(tag, ASCII, text)


def short(tag, *values):
    return Entry(tag, SHORT, list(values))


def long_(tag, *values):
    return Entry(tag, LONG, list(values))


def undefined(tag, data):
    return Entry(tag, UNDEFINED, data)


def rational(tag, *pairs):
    return Entry(tag, RATIONAL, list(pairs))


class Ifd:
    """One IFD; `subs` become a SubIFDs tag pointing at further IFDs."""

    def __init__(self, *entries: Entry, subs: list["Ifd"] | None = None) -> None:
        self.entries = list(entries)
        self.subs = subs or []


def build(ifds: list[Ifd], endian: str = "<", magic: int = 42) -> bytes:
    """Serialise a chain of IFDs. `magic` 43 produces a BigTIFF header the probe must refuse."""
    order = endian
    layout = list(ifds) + [sub for ifd in ifds for sub in ifd.subs]

    offsets: dict[int, int] = {}
    cursor = 8
    for ifd in layout:
        offsets[id(ifd)] = cursor
        cursor += 2 + 12 * (len(ifd.entries) + (1 if ifd.subs else 0)) + 4

    heap = bytearray()
    tables = bytearray()
    for index, ifd in enumerate(layout):
        entries = list(ifd.entries)
        if ifd.subs:
            entries.append(long_(SUB_IFDS, *[offsets[id(s)] for s in ifd.subs]))
        entries.sort(key=lambda e: e.tag)
        nxt = offsets[id(ifds[index + 1])] if index + 1 < len(ifds) else 0
        tables += struct.pack(f"{order}H", len(entries))
        for entry in entries:
            data = entry.payload(order)
            if len(data) <= 4:
                value = data.ljust(4, b"\0")
            else:
                value = struct.pack(f"{order}L", cursor + len(heap))
                heap += data + (b"\0" if len(data) % 2 else b"")
            tables += struct.pack(f"{order}HHL", entry.tag, entry.type, entry.count()) + value
        tables += struct.pack(f"{order}L", nxt)

    head = (b"II" if order == "<" else b"MM") + struct.pack(f"{order}H", magic)
    head += struct.pack(f"{order}L", offsets[id(ifds[0])] if ifds else 0)
    return bytes(head + tables + heap)


def raw_ifd(width=8152, height=6112, compression=JXL, new_subfile_type=0, bits=14):
    return Ifd(
        long_(NEW_SUBFILE_TYPE, new_subfile_type),
        long_(IMAGE_WIDTH, width),
        long_(IMAGE_LENGTH, height),
        short(BITS_PER_SAMPLE, bits),
        short(COMPRESSION, compression),
    )


def preview_ifd(width=1024, height=768):
    return Ifd(
        long_(NEW_SUBFILE_TYPE, 1),
        long_(IMAGE_WIDTH, width),
        long_(IMAGE_LENGTH, height),
        short(BITS_PER_SAMPLE, 8, 8, 8),
        short(COMPRESSION, 7),
    )


def dng(primary: Ifd | None = None, subs: list[Ifd] | None = None, *, endian="<",
        make="samsung", model="Galaxy S24 Ultra", version=(1, 7, 0, 0),
        datetime_original="2025:10:05 14:22:23", full_dng_tags=True) -> bytes:
    """A minimal but well-formed DNG: IFD0 carrying the camera tags, plus whatever images."""
    entries = [
        ascii_(MAKE, make),
        ascii_(MODEL, model),
        ascii_(DATETIME_ORIGINAL, datetime_original),
        undefined(DNG_VERSION, bytes(version)),
    ]
    if full_dng_tags:
        entries += [
            ascii_(UNIQUE_CAMERA_MODEL, f"{make} {model}"),
            rational(COLOR_MATRIX_1, *[(1, 10000)] * 9),
            rational(AS_SHOT_NEUTRAL, (1, 2), (1, 1), (1, 2)),
        ]
    if primary is not None:
        entries += primary.entries
    ifd0 = Ifd(*entries, subs=subs or [])
    return build([ifd0], endian=endian)
