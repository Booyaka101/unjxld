"""Rendering the README compatibility table. Measuring it needs real files, so that part
lives in test_e2e.py; this is the half CI leans on when it asserts the table is generated.
"""

from __future__ import annotations

import pytest

from unjxld import matrix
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


def test_the_row_order_does_not_depend_on_argv_order(tmp_path, monkeypatch):
    """A shell glob and a hand-typed argument list have to produce the same table, or the
    CI diff gate fires on a run that measured exactly the same thing."""
    names = ["b.dng", "a.dng", "c.dng"]
    for name in names:
        (tmp_path / name).write_bytes(b"x" * 16)
    monkeypatch.setattr(matrix, "dnglab_version", lambda runner: "0.8.0")
    monkeypatch.setattr(matrix, "measure", lambda path, runner: FixtureRow(path.name, 16))
    readme = tmp_path / "README.md"
    readme.write_text(f"{START}\n{END}\n", encoding="utf-8")

    assert matrix.main(["run", *[str(tmp_path / n) for n in names], "--readme", str(readme)]) == 0
    rows = [line for line in readme.read_text(encoding="utf-8").splitlines() if line.startswith("| `")]
    assert [line.split("`")[1] for line in rows] == ["a.dng", "b.dng", "c.dng"]


def test_a_fixture_that_is_not_there_is_named_not_measured(tmp_path, capsys):
    assert matrix.main(["run", str(tmp_path / "absent.dng")]) == 1
    assert "absent.dng" in capsys.readouterr().err


def test_measure_computes_source_raw_checksum_once_across_rungs(tmp_path):
    import tiffbuild as tb
    from fakes import DEFAULT_RAW_CHECKSUM, FakeRunner
    from unjxld.runner import Completed

    src = tmp_path / "jxl.dng"
    src.write_bytes(tb.dng(primary=tb.raw_ifd()))
    converted = tb.dng(primary=tb.raw_ifd(compression=7))

    class MatrixRunner(FakeRunner):
        def run(self, argv, timeout=None):
            if argv[0] == "dnglab" and "-v" in argv and "convert" in argv:
                self.calls.append(list(argv))
                from pathlib import Path
                Path(argv[-1]).write_bytes(converted)
                return Completed(list(argv), 0, "", "")
            if argv[0] == "dnglab" and "process-raw" in argv:
                self.calls.append(list(argv))
                return Completed(list(argv), 1, "", "unsupported")
            return super().run(argv, timeout=timeout)

    runner = MatrixRunner(raw_checksums=DEFAULT_RAW_CHECKSUM)
    row = matrix.measure(src, runner)
    assert [r.rung for r in row.rungs] == ["lossless", "uncompressed", "process-raw"]
    assert row.rungs[0].ok and row.rungs[1].ok
    src_cs_calls = [c for c in runner.calls if c == ["dnglab", "analyze", "--raw-checksum", str(src)]]
    assert len(src_cs_calls) == 1
