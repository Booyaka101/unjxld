"""The verify gate, including the raw-identify output shapes captured from libraw-bin 0.20.2."""

from __future__ import annotations

import pytest

import tiffbuild as tb
from fakes import DEFAULT_RAW_CHECKSUM, MISSING, READABLE, UNSUPPORTED, FakeRunner, completed
from unjxld.dngprobe import probe
from unjxld.verify import (
    MIN_TIFF_DENSITY,
    RawChecksum,
    RawIdentify,
    raw_checksum,
    raw_identify,
    verify_dng,
    verify_tiff,
)


PHOTOMETRIC, SAMPLES_PER_PIXEL, STRIP_BYTE_COUNTS = 262, 277, 279


def test_parses_a_readable_file():
    got = RawIdentify.parse(completed(READABLE))
    assert got.readable
    assert (got.width, got.height) == (3648, 2736)
    assert got.unpacker == "lossless_dng_load_raw()"
    assert got.camera == "Samsung/Galaxy S23 Ultra"
    assert got.message == "raw-identify ok 3648x2736"


def test_a_warning_line_does_not_hide_the_data_line():
    """LibRaw prints EXIF complaints on stdout above the -u -f line for some cameras."""
    got = RawIdentify.parse(completed("Unexpected end of file\n" + READABLE))
    assert got.readable
    assert got.unpacker == "lossless_dng_load_raw()"
    assert got.camera == "Samsung/Galaxy S23 Ultra"


def test_parses_an_unsupported_file():
    got = RawIdentify.parse(completed(UNSUPPORTED))
    assert not got.readable
    assert got.message == "Unsupported file format or not RAW file"


def test_parses_a_missing_file():
    got = RawIdentify.parse(completed(MISSING))
    assert not got.readable
    assert got.message == "Input/output error"


def test_exit_zero_does_not_mean_readable():
    """libraw-bin 0.20.2 exits 0 on failure, so the gate must never trust the code."""
    assert completed(UNSUPPORTED).ok
    assert not RawIdentify.parse(completed(UNSUPPORTED)).readable


def test_empty_output_is_not_readable():
    got = RawIdentify.parse(completed(""))
    assert not got.readable
    assert got.message


def test_missing_tool_is_reported_not_raised(tmp_path):
    got = raw_identify(FakeRunner("", missing=True), tmp_path / "a.dng")
    assert not got.readable
    assert "not installed" in got.message


def source_info(tmp_path):
    path = tmp_path / "in.dng"
    path.write_bytes(tb.dng(primary=tb.raw_ifd()))
    return probe(path)


def write_output(tmp_path, name, data: bytes, pad: int = 0):
    path = tmp_path / name
    path.write_bytes(data + bytes(pad))
    return path


def test_a_good_conversion_passes(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(compression=7)))
    verdict = verify_dng(FakeRunner(READABLE), out, source, max_ratio=6)
    assert verdict.ok, verdict.failures
    assert verdict.checks["compression"] == "7"
    assert verdict.checks["dimensions"] == "8152x6112"


@pytest.mark.parametrize("compression", [1, 7], ids=["uncompressed", "lossless-jpeg"])
def test_both_readable_compressions_pass(tmp_path, compression):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(compression=compression)))
    assert verify_dng(FakeRunner(READABLE), out, source, max_ratio=6).ok


def test_still_jxl_fails(tmp_path):
    """dnglab copying the input through unchanged must not be published as a success."""
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd()))
    verdict = verify_dng(FakeRunner(READABLE), out, source, max_ratio=6)
    assert not verdict.ok
    assert any("52546" in f for f in verdict.failures)


def test_lost_metadata_fails(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng",
                       tb.dng(primary=tb.raw_ifd(compression=7), full_dng_tags=False))
    verdict = verify_dng(FakeRunner(READABLE), out, source, max_ratio=6)
    assert not verdict.ok
    assert any("ColorMatrix1" in f for f in verdict.failures)
    assert any("AsShotNeutral" in f for f in verdict.failures)


def test_thumbnail_sized_output_fails(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng",
                       tb.dng(primary=tb.raw_ifd(width=1024, height=768, compression=7)))
    verdict = verify_dng(FakeRunner(READABLE), out, source, max_ratio=6)
    assert not verdict.ok
    assert any("1024x768" in f for f in verdict.failures)


def test_a_few_per_cent_of_crop_is_allowed(tmp_path):
    """dnglab's default --crop best trims to the active area. That is not a failure."""
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng",
                       tb.dng(primary=tb.raw_ifd(width=8144, height=6104, compression=7)))
    assert verify_dng(FakeRunner(READABLE), out, source, max_ratio=6).ok


def test_raw_identify_refusal_fails_the_gate(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(compression=7)))
    verdict = verify_dng(FakeRunner(UNSUPPORTED), out, source, max_ratio=6)
    assert not verdict.ok
    assert any("raw-identify" in f for f in verdict.failures)


def test_runaway_size_fails(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(compression=1)),
                       pad=source.size * 8)
    verdict = verify_dng(FakeRunner(READABLE), out, source, max_ratio=6)
    assert not verdict.ok
    assert any("over the 6x limit" in f for f in verdict.failures)


def test_garbage_output_fails_without_raising(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", b"not a tiff at all")
    verdict = verify_dng(FakeRunner(READABLE), out, source, max_ratio=6)
    assert not verdict.ok
    assert "not a readable DNG" in verdict.summary


def tiff_out(tmp_path, *, width=8152, height=6112, byte_counts=90_000_000):
    ifd = tb.Ifd(
        tb.long_(tb.NEW_SUBFILE_TYPE, 0),
        tb.long_(tb.IMAGE_WIDTH, width),
        tb.long_(tb.IMAGE_LENGTH, height),
        tb.short(tb.BITS_PER_SAMPLE, 16, 16, 16),
        tb.short(tb.COMPRESSION, 5),
        tb.short(PHOTOMETRIC, 2),
        tb.short(SAMPLES_PER_PIXEL, 3),
        tb.long_(STRIP_BYTE_COUNTS, byte_counts),
    )
    path = tmp_path / "out.tif"
    path.write_bytes(tb.build([ifd]))
    return path


def test_a_real_looking_tiff_passes(tmp_path):
    source = source_info(tmp_path)
    assert verify_tiff(tiff_out(tmp_path), source, max_ratio=1e9).ok


def test_a_blank_tiff_fails(tmp_path):
    """The measured failure: dnglab process-raw wrote 237038 bytes for 8152x6112x3x16."""
    source = source_info(tmp_path)
    verdict = verify_tiff(tiff_out(tmp_path, byte_counts=237_038), source, max_ratio=1e9)
    assert not verdict.ok
    assert any("flat" in f for f in verdict.failures)
    assert float(verdict.checks["density"]) < MIN_TIFF_DENSITY


def test_a_thumbnail_tiff_fails(tmp_path):
    source = source_info(tmp_path)
    verdict = verify_tiff(tiff_out(tmp_path, width=800, height=600, byte_counts=2_000_000),
                          source, max_ratio=1e9)
    assert not verdict.ok
    assert any("800x600" in f for f in verdict.failures)


def test_a_non_tiff_fails_without_raising(tmp_path):
    source = source_info(tmp_path)
    (tmp_path / "out.tif").write_bytes(b"nope")
    verdict = verify_tiff(tmp_path / "out.tif", source, max_ratio=1e9)
    assert not verdict.ok
    assert "not a readable TIFF" in verdict.summary


def test_raw_checksum_parses_hex_digest():
    got = RawChecksum.parse(completed(f"  {DEFAULT_RAW_CHECKSUM.upper()}  \n", argv=["dnglab", "analyze"]))
    assert got.ok
    assert got.digest == DEFAULT_RAW_CHECKSUM


def test_raw_checksum_rejects_non_hex_or_error():
    assert not RawChecksum.parse(completed("not a digest\n", argv=["dnglab", "analyze"])).ok
    assert not RawChecksum.parse(completed(DEFAULT_RAW_CHECKSUM, returncode=1, argv=["dnglab", "analyze"])).ok


def test_raw_checksum_missing_tool_is_reported_not_raised(tmp_path):
    got = raw_checksum(FakeRunner("", missing=True), tmp_path / "a.dng")
    assert not got.ok
    assert "not installed" in got.message


def test_raw_checksum_mismatch_closes_dimension_tolerance_loophole(tmp_path):
    """Even within the 10% dimension window, any raw-plane mismatch must fail the gate."""
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(width=8144, height=6104, compression=7)))
    runner = FakeRunner(
        READABLE,
        raw_checksums={
            "in.dng": DEFAULT_RAW_CHECKSUM,
            "out.dng": "00000000000000000000000000000000",
        },
    )
    verdict = verify_dng(runner, out, source, max_ratio=6)
    assert not verdict.ok
    assert any("raw-checksum: mismatch" in f for f in verdict.failures)
    assert verdict.checks["raw-checksum"].startswith("mismatch")


def test_raw_checksum_unverifiable_source_or_output_fails_closed(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(compression=7)))

    verdict_src = verify_dng(FakeRunner(READABLE, raw_checksums=None), out, source, max_ratio=6)
    assert not verdict_src.ok
    assert any("cannot verify source" in f for f in verdict_src.failures)

    verdict_out = verify_dng(
        FakeRunner(READABLE, raw_checksums={"in.dng": DEFAULT_RAW_CHECKSUM}),
        out, source, max_ratio=6,
    )
    assert not verdict_out.ok
    assert any("cannot verify output" in f for f in verdict_out.failures)


def test_raw_checksum_can_be_explicitly_relaxed(tmp_path):
    source = source_info(tmp_path)
    out = write_output(tmp_path, "out.dng", tb.dng(primary=tb.raw_ifd(compression=7)))
    runner = FakeRunner(READABLE, raw_checksums=None)
    verdict = verify_dng(runner, out, source, max_ratio=6, verify_raw_checksum=False)
    assert verdict.ok, verdict.failures
    assert verdict.checks["raw-checksum"] == "relaxed"
    assert not any(c[0] == "dnglab" for c in runner.calls)
