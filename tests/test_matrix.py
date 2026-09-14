"""Rendering the README compatibility table. Measuring it needs real files, so that part
lives in test_e2e.py; this is the half CI leans on when it asserts the table is generated.
"""

from __future__ import annotations

import pytest

from unjxld.matrix import END, START, FixtureRow, RungRow, render_table, splice_readme

JXL_ROW = FixtureRow(
    name="jxl_s24ultra.dng",
    in_bytes=66671237,
    make="samsung",
    model="Galaxy S24 Ultra",
    dng_version="1.7.0.0",
    compression=52546,
    width=8152,
    height=6112,
    libraw_reads_input=False,
    libraw_input_message="Unsupported file format or not RAW file",
    needs_unjxld=True,
    rungs=[RungRow("lossless", True, 7.57, out_bytes=72542994, ratio=1.09)],
)


def test_a_jxl_row_names_the_compression_and_the_winning_rung():
    table = render_table([JXL_ROW], "0.8.0")
    row = next(line for line in table.splitlines() if line.startswith("| `jxl"))
    assert "52546 (JPEG XL)" in row
    assert "8152x6112" in row
    assert "no (Unsupported file format or not RAW file)" in row
    assert "lossless (1.09x)" in row


def test_the_table_carries_no_timings_so_a_rerun_is_byte_identical():
    """CI runs `git diff --exit-code -- README.md` after remeasuring. A seconds column
    would fail that on every run and the check would get switched off."""
    slower = FixtureRow(**{**JXL_ROW.__dict__,
                           "rungs": [RungRow("lossless", True, 41.3, out_bytes=72542994, ratio=1.09)]})
    assert render_table([JXL_ROW], "0.8.0") == render_table([slower], "0.8.0")


def test_a_file_no_rung_could_convert_says_so():
    row = FixtureRow(**{**JXL_ROW.__dict__,
                        "rungs": [RungRow("lossless", False, 1.2, detail="Decoder failed")]})
    assert "| quarantined |" in render_table([row], "0.8.0")


def test_a_file_the_probe_rejected_says_why():
    row = FixtureRow(name="junk.dng", in_bytes=4096, error="not a TIFF")
    assert "probe failed: not a TIFF" in render_table([row], "0.8.0")


def test_splice_replaces_only_the_marked_block(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(f"before\n\n{START}\nold table\n{END}\n\nafter\n", encoding="utf-8")
    assert splice_readme(readme, "new table") is True
    text = readme.read_text(encoding="utf-8")
    assert text == f"before\n\n{START}\nnew table\n{END}\n\nafter\n"


def test_splice_reports_no_change_when_the_table_is_already_current(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(f"{START}\nsame\n{END}\n", encoding="utf-8")
    assert splice_readme(readme, "same") is False


def test_splice_refuses_a_readme_with_no_markers(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("no markers here\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="compat-matrix:start"):
        splice_readme(readme, "table")
