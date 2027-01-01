"""Probe unit tests. Every input is built byte by byte in tiffbuild, no fixtures needed."""

from __future__ import annotations

import io
import struct

import pytest

import tiffbuild as tb
from unjxld import JXL_COMPRESSION
from unjxld.dngprobe import (
    LIBRAW_CAPS_DNGSDK,
    ImageIfd,
    ProbeError,
    parse_libraw_capabilities,
    parse_libraw_version,
    pick_primary,
    probe,
    probe_libraw_capabilities,
)
from unjxld.tiffwalk import MAX_IFDS


def write(tmp_path, data: bytes, name: str = "sample.dng"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


@pytest.mark.parametrize(("endian", "marker"), [("<", "II"), (">", "MM")], ids=["little", "big"])
def test_reads_both_endians(tmp_path, endian, marker):
    path = write(tmp_path, tb.dng(subs=[tb.raw_ifd(), tb.preview_ifd()], endian=endian))
    info = probe(path)
    assert info.byte_order == marker
    assert info.is_dng
    assert info.compression == JXL_COMPRESSION
    assert (info.width, info.height) == (8152, 6112)
    assert info.make == "samsung"
    assert info.model == "Galaxy S24 Ultra"
    assert info.dng_version == "1.7.0.0"
    assert info.datetime_original == "2025:10:05 14:22:23"
    assert info.bits == "14"


def test_bigtiff_bails_cleanly(tmp_path):
    path = write(tmp_path, tb.build([tb.raw_ifd()], magic=43))
    with pytest.raises(ProbeError) as caught:
        probe(path)
    assert caught.value.reason == "bigtiff"
    assert "43" in str(caught.value)


@pytest.mark.parametrize(("header", "why"), [
    (b"XX" + struct.pack("<HL", 42, 8), "byte order"),
    (b"II" + struct.pack("<HL", 41, 8), "version"),
], ids=["byte-order", "version"])
def test_rejects_a_bad_header(tmp_path, header, why):
    path = write(tmp_path, header + bytes(16))
    with pytest.raises(ProbeError) as caught:
        probe(path)
    assert caught.value.reason == "not-a-tiff"
    assert why in str(caught.value)


def test_zero_byte_file(tmp_path):
    with pytest.raises(ProbeError) as caught:
        probe(write(tmp_path, b""))
    assert caught.value.reason == "empty"


def test_truncated_header(tmp_path):
    with pytest.raises(ProbeError) as caught:
        probe(write(tmp_path, b"II*\0"))
    assert caught.value.reason == "truncated"


def test_truncated_inside_the_ifd_table(tmp_path):
    """Cut off before IFD0's entries are complete. Half a real DNG still has a whole header,
    so truncation is caught by the convert step, not here."""
    whole = tb.dng(subs=[tb.raw_ifd()])
    with pytest.raises(ProbeError):
        probe(write(tmp_path, whole[:14]))


def test_jpeg_named_dng(tmp_path):
    """A non-DNG that happens to end in .dng must be refused, not guessed at."""
    path = write(tmp_path, b"\xff\xd8\xff\xe0\x00\x10JFIF\0\x01\x01\0\0\x01\0\x01\0\0" + b"\x00" * 256)
    with pytest.raises(ProbeError):
        probe(path)


def test_plain_tiff_is_not_a_dng(tmp_path):
    """Valid TIFF, no DNGVersion: parses fine but is_dng is False."""
    body = tb.build([tb.Ifd(*tb.raw_ifd(compression=1).entries)])
    info = probe(write(tmp_path, body))
    assert not info.is_dng
    assert info.dng_version is None
    assert info.compression == 1


def test_offset_past_end_of_file(tmp_path):
    data = bytearray(tb.dng(subs=[tb.raw_ifd()]))
    data[4:8] = struct.pack("<L", 0xFFFFFF)
    with pytest.raises(ProbeError):
        probe(write(tmp_path, bytes(data)))


def test_primary_is_the_subifd_when_ifd0_holds_the_preview(tmp_path):
    """dnglab's own layout: a small preview in IFD0, the full raw in a SubIFD."""
    path = write(tmp_path, tb.dng(
        primary=tb.preview_ifd(256, 192),
        subs=[tb.raw_ifd(compression=1)],
    ))
    info = probe(path)
    assert (info.width, info.height) == (8152, 6112)
    assert info.compression == 1


def test_primary_is_ifd0_when_the_subifd_holds_the_preview(tmp_path):
    """Samsung Expert RAW's layout: full raw in IFD0, full-size JPEG preview in a SubIFD."""
    path = write(tmp_path, tb.dng(
        primary=tb.raw_ifd(),
        subs=[tb.preview_ifd(8152, 6112)],
    ))
    info = probe(path)
    assert info.compression == JXL_COMPRESSION
    assert (info.width, info.height) == (8152, 6112)


def image(**kwargs) -> ImageIfd:
    defaults = dict(offset=8, new_subfile_type=1, compression=7, width=64, height=64,
                    bits_per_sample=(8,), photometric=6, samples_per_pixel=3, byte_counts=1024)
    return ImageIfd(**{**defaults, **kwargs})


def test_largest_wins_when_nothing_claims_newsubfiletype_zero():
    small = image(width=100, height=100)
    large = image(offset=99, compression=JXL_COMPRESSION, width=8152, height=6112)
    assert pick_primary((small, large)) is large


def test_zero_sized_images_are_never_primary():
    empty = image(new_subfile_type=0, width=None, height=None, bits_per_sample=())
    real = image(offset=40)
    assert pick_primary((empty,)) is None
    assert pick_primary((empty, real)) is real


def test_ifd_loop_terminates(tmp_path):
    """An IFD whose next pointer points at itself must not hang the scanner."""
    data = bytearray(tb.build([tb.raw_ifd()]))
    first = struct.unpack_from("<L", data, 4)[0]
    count = struct.unpack_from("<H", data, first)[0]
    struct.pack_into("<L", data, first + 2 + 12 * count, first)
    info = probe(write(tmp_path, bytes(data)))
    assert len(info.images) <= MAX_IFDS


class CountingFile:
    """Wraps a real file handle and remembers how much was pulled off the disk."""

    def __init__(self, fh):
        self._fh = fh
        self.total = 0

    def read(self, size=-1):
        chunk = self._fh.read(size)
        self.total += len(chunk)
        return chunk

    def seek(self, *args):
        return self._fh.seek(*args)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._fh.close()
        return False


def test_never_reads_pixel_data(tmp_path, monkeypatch):
    """StripOffsets can point at gigabytes. The probe must stay in the header."""
    header = tb.dng(subs=[tb.raw_ifd()])
    path = write(tmp_path, header + bytes([0xA5]) * (4 << 20))
    opened = []

    def counting_open(*args, **kwargs):
        wrapper = CountingFile(io.open(*args, **kwargs))
        opened.append(wrapper)
        return wrapper

    monkeypatch.setattr("unjxld.dngprobe.open", counting_open, raising=False)
    info = probe(path)
    total = sum(f.total for f in opened)
    assert info.compression == JXL_COMPRESSION
    assert total < 64 * 1024, f"read {total} bytes of a {path.stat().st_size} byte file"


def test_directory_is_not_a_file(tmp_path):
    with pytest.raises((ProbeError, OSError)):
        probe(tmp_path)


def test_utf8_filename(tmp_path):
    path = write(tmp_path, tb.dng(subs=[tb.raw_ifd()]), name="家族写真 \U0001f4f7.dng")
    assert probe(path).compression == JXL_COMPRESSION


def test_parse_libraw_version_extracts_tuple():
    assert parse_libraw_version("0.22.0-Release") == ((0, 22, 0), "0.22.0")
    assert parse_libraw_version("0.22.0") == ((0, 22, 0), "0.22.0")
    assert parse_libraw_version("LibRaw 0.20.2") == ((0, 20, 2), "0.20.2")
    assert parse_libraw_version("raw-identify - LibRaw 0.22.1") == ((0, 22, 1), "0.22.1")
    assert parse_libraw_version("no version here") == (None, None)
    assert parse_libraw_version("usage: raw-identify 1.2") == (None, None)
    assert parse_libraw_version("Error 0.25 occurred") == (None, None)
    assert parse_libraw_version("see section 22.1 for details") == (None, None)


@pytest.mark.parametrize(
    "text",
    [
        "LibRaw 0.22.0 built without DNGSDK",
        "LibRaw 0.22.0 no DNGSDK",
        "LibRaw 0.22.0 DNGSDK: disabled",
        "LibRaw 0.22.0 DNGSDK=0",
        "LibRaw 0.22.0 DNGSDK: no",
        "LibRaw 0.22.0 DNGSDK=off",
        "LibRaw 0.22.0 DNGSDK: false",
        "LibRaw 0.22.0 -UUSE_DNGSDK",
        "LibRaw 0.22.0 -U USE_DNGSDK",
        "LibRaw 0.22.0 without USE_DNGSDK",
        "LibRaw 0.22.0 USE_DNGSDK=maybe",
        "LibRaw 0.22.0 USE_DNGSDK is not enabled",
        "LibRaw 0.22.0 see DNGSDK docs",
    ],
)
def test_parse_libraw_capabilities_fails_closed_on_negative_or_bare_mentions(text):
    caps = parse_libraw_capabilities(text)
    assert caps.use_dngsdk is False
    assert caps.supports_jxl_dng is False


@pytest.mark.parametrize(
    "text",
    [
        "LibRaw 0.22.0 (DNGSDK: enabled)",
        "LibRaw 0.22.0 DNGSDK=1",
        "LibRaw 0.22.0 DNGSDK: yes",
        "LibRaw 0.22.0 DNGSDK=true",
        "LibRaw 0.22.0 DNGSDK: on",
        "LibRaw 0.22.0 LIBRAW_CAPS_DNGSDK",
        "LibRaw 0.22.0 (USE_DNGSDK)",
    ],
)
def test_parse_libraw_capabilities_accepts_explicit_positive_flags(text):
    caps = parse_libraw_capabilities(text)
    assert caps.use_dngsdk is True
    assert caps.supports_jxl_dng is True


def test_parse_libraw_capabilities_requires_022_and_dngsdk():
    old_with_sdk = parse_libraw_capabilities("LibRaw 0.21.2 USE_DNGSDK")
    assert old_with_sdk.use_dngsdk is True
    assert old_with_sdk.supports_jxl_dng is False

    new_no_sdk = parse_libraw_capabilities("LibRaw 0.22.0 capabilities=0x01")
    assert new_no_sdk.use_dngsdk is False
    assert new_no_sdk.supports_jxl_dng is False

    disabled_sdk = parse_libraw_capabilities("LibRaw 0.22.0 USE_DNGSDK=0")
    assert disabled_sdk.use_dngsdk is False
    assert disabled_sdk.supports_jxl_dng is False

    supported_text = parse_libraw_capabilities("LibRaw 0.22.0 USE_DNGSDK")
    assert supported_text.use_dngsdk is True
    assert supported_text.supports_jxl_dng is True

    supported_mask = parse_libraw_capabilities("0.22.1-Release", caps_mask=LIBRAW_CAPS_DNGSDK | 1)
    assert supported_mask.use_dngsdk is True
    assert supported_mask.supports_jxl_dng is True


def test_probe_libraw_capabilities_via_ctypes_handle():
    class FakeLib:
        def libraw_version(self):
            return b"0.22.0-Release"

        def libraw_capabilities(self):
            return LIBRAW_CAPS_DNGSDK | 0x80

    caps = probe_libraw_capabilities(lib=FakeLib(), use_ctypes=False)
    assert caps.source == "libraw-ctypes"
    assert caps.version == (0, 22, 0)
    assert caps.use_dngsdk is True
    assert caps.supports_jxl_dng is True


def test_probe_libraw_capabilities_prefers_ctypes_over_cli(monkeypatch):
    from fakes import FakeRunner
    from unjxld import dngprobe

    enabled = parse_libraw_capabilities("0.22.0-Release", caps_mask=LIBRAW_CAPS_DNGSDK, source="libraw-ctypes")
    monkeypatch.setattr(dngprobe, "_probe_libraw_ctypes", lambda lib=None: enabled)
    version_only_cli = FakeRunner(libraw_version_text="LibRaw 0.22.0")
    caps = probe_libraw_capabilities(version_only_cli, use_ctypes=True)
    assert caps.source == "libraw-ctypes"
    assert caps.use_dngsdk is True
    assert caps.supports_jxl_dng is True
    assert version_only_cli.calls == []

    disabled = parse_libraw_capabilities("0.22.0-Release", caps_mask=0, source="libraw-ctypes")
    monkeypatch.setattr(dngprobe, "_probe_libraw_ctypes", lambda lib=None: disabled)
    misleading_cli = FakeRunner(libraw_version_text="LibRaw 0.22.0 (USE_DNGSDK)")
    caps_disabled = probe_libraw_capabilities(misleading_cli, use_ctypes=True)
    assert caps_disabled.source == "libraw-ctypes"
    assert caps_disabled.use_dngsdk is False
    assert caps_disabled.supports_jxl_dng is False


def test_probe_libraw_capabilities_via_runner_and_fail_closed():
    from fakes import FakeRunner

    supported = probe_libraw_capabilities(
        FakeRunner(libraw_version_text="LibRaw 0.22.0 (USE_DNGSDK)"),
        use_ctypes=False,
    )
    assert supported.source == "raw-identify"
    assert supported.supports_jxl_dng is True

    version_only = probe_libraw_capabilities(
        FakeRunner(libraw_version_text="LibRaw 0.22.0"),
        use_ctypes=False,
    )
    assert version_only.source == "raw-identify"
    assert version_only.version == (0, 22, 0)
    assert version_only.use_dngsdk is False
    assert version_only.supports_jxl_dng is False

    usage_only = probe_libraw_capabilities(
        FakeRunner(libraw_version_text="Usage: raw-identify [-v] file"),
        use_ctypes=False,
    )
    assert usage_only.source == "unavailable"
    assert usage_only.supports_jxl_dng is False

    unavailable = probe_libraw_capabilities(FakeRunner(missing=True), use_ctypes=False)
    assert unavailable.source == "unavailable"
    assert unavailable.supports_jxl_dng is False
