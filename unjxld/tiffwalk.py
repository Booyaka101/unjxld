"""Header-only TIFF/DNG reader.

Shared by dngprobe (input and DNG output) and verify (the rung-3 TIFF). Reads the
IFD chain and tag values only; pixel offsets are noted but their bytes are never read.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import BinaryIO

# Tag values are only ever fetched for tags we name, and a single tag's payload is
# capped, so a corrupt count field cannot make us allocate the whole disk.
MAX_IFDS = 64
MAX_ENTRIES = 512
MAX_VALUE_BYTES = 64 * 1024

_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_INT_TYPES = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I"}


class TiffError(Exception):
    """A TIFF we will not or cannot walk. `reason` is a short stable slug."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass
class Ifd:
    offset: int
    tags: dict[int, object] = field(default_factory=dict)
    children: list[int] = field(default_factory=list)

    def int_tag(self, tag: int) -> int | None:
        v = self.tags.get(tag)
        if isinstance(v, tuple):
            v = v[0] if v else None
        return v if isinstance(v, int) else None


class TiffReader:
    def __init__(self, fh: BinaryIO, size: int) -> None:
        self._fh = fh
        self._size = size
        header = fh.read(8)
        if len(header) < 8:
            raise TiffError("truncated", "file shorter than a TIFF header")
        if header[:2] == b"II":
            self.byte_order = "II"
            self._e = "<"
        elif header[:2] == b"MM":
            self.byte_order = "MM"
            self._e = ">"
        else:
            raise TiffError("not-a-tiff", f"bad byte order {header[:2]!r}")
        version = struct.unpack(self._e + "H", header[2:4])[0]
        if version == 43:
            raise TiffError("bigtiff", "BigTIFF (version 43) is not supported")
        if version != 42:
            raise TiffError("not-a-tiff", f"bad version {version}")
        self.first_ifd = struct.unpack(self._e + "I", header[4:8])[0]

    def read_ifd(self, offset: int, want: frozenset[int]) -> tuple[Ifd, int]:
        """Read one IFD, keeping only tags in `want`. Returns (ifd, next_ifd_offset)."""
        if offset <= 0 or offset + 2 > self._size:
            raise TiffError("bad-offset", f"IFD offset {offset} outside file")
        self._fh.seek(offset)
        raw = self._fh.read(2)
        if len(raw) < 2:
            raise TiffError("truncated", "IFD entry count")
        count = struct.unpack(self._e + "H", raw)[0]
        if count > MAX_ENTRIES:
            raise TiffError("bad-ifd", f"{count} entries in one IFD")
        body = self._fh.read(12 * count)
        if len(body) < 12 * count:
            raise TiffError("truncated", "IFD entries")
        nxt_raw = self._fh.read(4)
        nxt = struct.unpack(self._e + "I", nxt_raw)[0] if len(nxt_raw) == 4 else 0

        ifd = Ifd(offset=offset)
        for i in range(count):
            tag, typ, n = struct.unpack(self._e + "HHI", body[i * 12 : i * 12 + 8])
            if tag not in want:
                continue
            payload = body[i * 12 + 8 : i * 12 + 12]
            value = self._read_value(typ, n, payload)
            if value is not None:
                ifd.tags[tag] = value
        return ifd, nxt

    def _read_value(self, typ: int, n: int, payload: bytes) -> object | None:
        size = _TYPE_SIZES.get(typ)
        if size is None or n == 0:
            return None
        total = size * n
        if total > MAX_VALUE_BYTES:
            return None
        if total <= 4:
            data = payload[:total]
        else:
            (off,) = struct.unpack(self._e + "I", payload)
            if off <= 0 or off + total > self._size:
                return None
            self._fh.seek(off)
            data = self._fh.read(total)
            if len(data) < total:
                return None
        if typ == 2:
            return data.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        if typ in _INT_TYPES:
            vals = struct.unpack(f"{self._e}{n}{_INT_TYPES[typ]}", data)
            return vals if n > 1 else vals[0]
        if typ == 7:
            return data
        if typ in (5, 10):
            code = "I" if typ == 5 else "i"
            nums = struct.unpack(f"{self._e}{n * 2}{code}", data)
            return tuple(
                (nums[i] / nums[i + 1]) if nums[i + 1] else 0.0 for i in range(0, len(nums), 2)
            )
        if typ in (11, 12):
            code = "f" if typ == 11 else "d"
            vals = struct.unpack(f"{self._e}{n}{code}", data)
            return vals if n > 1 else vals[0]
        return None


def walk(fh: BinaryIO, size: int, want: frozenset[int], subifd_tags: frozenset[int]) -> tuple[TiffReader, list[Ifd]]:
    """Read the IFD0 chain plus every IFD reachable through `subifd_tags`.

    Returned in discovery order, IFD0 first. Cycles and re-visits are dropped.
    """
    reader = TiffReader(fh, size)
    ifds: list[Ifd] = []
    seen: set[int] = set()
    queue: list[int] = [reader.first_ifd]
    while queue and len(ifds) < MAX_IFDS:
        offset = queue.pop(0)
        if offset <= 0 or offset in seen:
            continue
        seen.add(offset)
        try:
            ifd, nxt = reader.read_ifd(offset, want)
        except TiffError:
            if not ifds:
                raise
            continue
        ifds.append(ifd)
        for tag in subifd_tags:
            v = ifd.tags.get(tag)
            if isinstance(v, int):
                v = (v,)
            if isinstance(v, tuple):
                for child in v:
                    if isinstance(child, int):
                        ifd.children.append(child)
                        queue.append(child)
        queue.append(nxt)
    return reader, ifds
