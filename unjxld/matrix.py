"""Measure what actually happens to a set of real files and publish the result.

Every number in the README compatibility table comes from here. Nothing is hand-typed and
nothing is assumed: each fixture is probed, offered to LibRaw as-is, then run through every
rung of the ladder with the same verify gate the daemon uses.

    python -m unjxld.matrix run FIXTURE... --json compat-matrix.json --readme README.md
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import JXL_COMPRESSION, __version__
from .convert import PROCESS_RAW, cache_source_checksum, dnglab_version, ladder_for, run_rung
from .dngprobe import ProbeError, probe
from .runner import Runner
from .verify import raw_identify

START = "<!-- compat-matrix:start -->"
END = "<!-- compat-matrix:end -->"

MAX_RATIO = 1e9  # the matrix reports ratios rather than enforcing a limit
RUNG_TIMEOUT = 1800.0


@dataclass
class RungRow:
    rung: str
    ok: bool
    secs: float
    out_bytes: int | None = None
    ratio: float | None = None
    detail: str = ""
    checks: dict[str, str] = field(default_factory=dict)


@dataclass
class FixtureRow:
    name: str
    in_bytes: int
    make: str | None = None
    model: str | None = None
    dng_version: str | None = None
    compression: int | None = None
    width: int | None = None
    height: int | None = None
    bits: str | None = None
    libraw_reads_input: bool = False
    libraw_input_message: str = ""
    needs_unjxld: bool = False
    rungs: list[RungRow] = field(default_factory=list)
    error: str = ""

    @property
    def first_working_rung(self) -> RungRow | None:
        return next((r for r in self.rungs if r.ok), None)


def measure(path: Path, runner: Runner) -> FixtureRow:
    row = FixtureRow(name=path.name, in_bytes=path.stat().st_size)
    try:
        info = probe(path)
    except (ProbeError, OSError) as exc:
        row.error = str(exc)
        return row

    row.make = info.make
    row.model = info.model
    row.dng_version = info.dng_version
    row.compression = info.compression
    row.width = info.width
    row.height = info.height
    row.bits = info.bits

    identified = raw_identify(runner, path)
    row.libraw_reads_input = identified.readable
    row.libraw_input_message = identified.message
    row.needs_unjxld = info.compression == JXL_COMPRESSION or not identified.readable

    workroot = Path(tempfile.mkdtemp(prefix="unjxld-matrix-"))
    get_source_checksum = cache_source_checksum(runner, path)
    try:
        for rung in ladder_for("auto"):
            workdir = workroot / rung
            workdir.mkdir()
            result = run_rung(runner, rung, path, info, workdir, embed_raw=False,
                              max_ratio=MAX_RATIO, timeout=RUNG_TIMEOUT,
                              source_checksum_getter=get_source_checksum)
            out_bytes = result.output.stat().st_size if result.output else None
            row.rungs.append(RungRow(
                rung=rung,
                ok=result.ok,
                secs=round(result.secs, 2),
                out_bytes=out_bytes,
                ratio=round(out_bytes / row.in_bytes, 2) if out_bytes and row.in_bytes else None,
                detail=result.detail,
                checks=dict(result.verdict.checks) if result.verdict else {},
            ))
            shutil.rmtree(workdir, ignore_errors=True)
    finally:
        shutil.rmtree(workroot, ignore_errors=True)
    return row


def _verdict_cell(row: FixtureRow) -> str:
    if row.error:
        return f"probe failed: {row.error}"
    working = row.first_working_rung
    if working is None:
        return "quarantined"
    label = "TIFF sidecar" if working.rung == PROCESS_RAW else working.rung
    # No seconds here on purpose. CI asserts this table is byte-identical to a fresh
    # measurement, which only works if every cell is a property of the file. Timings live
    # in compat-matrix.json.
    return f"{label} ({working.ratio:g}x)" if working.ratio else label


def render_table(rows: list[FixtureRow], dnglab: str) -> str:
    header = (
        "| Fixture | Camera | DNG | Compression | Pixels | LibRaw reads it as-is | Ladder result |\n"
        "|---|---|---|---|---|---|---|"
    )
    lines = [header]
    for row in rows:
        camera = " ".join(p for p in (row.make, row.model) if p) or "?"
        compression = (
            f"{row.compression} (JPEG XL)" if row.compression == JXL_COMPRESSION
            else str(row.compression)
        )
        pixels = f"{row.width}x{row.height}" if row.width else "?"
        reads = "yes" if row.libraw_reads_input else f"no ({row.libraw_input_message})"
        lines.append(
            f"| `{row.name}` | {camera} | {row.dng_version or '?'} | {compression} | "
            f"{pixels} | {reads} | {_verdict_cell(row)} |"
        )
    lines.append("")
    lines.append(
        "The ladder column is what conversion produces. With the default "
        "`UNJXLD_ONLY_UNREADABLE=true` the rows LibRaw already reads are copied through "
        "untouched instead, so that column is what you get if you turn it off."
    )
    lines.append("")
    lines.append(
        f"Measured by `python -m unjxld.matrix` with dnglab {dnglab} and "
        f"Debian libraw-bin, unjxld {__version__}."
    )
    return "\n".join(lines)


def splice_readme(readme: Path, table: str) -> bool:
    text = readme.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise SystemExit(f"{readme} has no {START} / {END} block to fill")
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    updated = f"{head}{START}\n{table}\n{END}{tail}"
    if updated == text:
        return False
    readme.write_text(updated, encoding="utf-8", newline="\n")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m unjxld.matrix", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="measure fixtures and emit the matrix")
    run.add_argument("fixtures", nargs="+", type=Path)
    run.add_argument("--json", type=Path, help="write the full measurement here")
    run.add_argument("--readme", type=Path, help="splice the table into this README")

    show = sub.add_parser("probe", help="print what one file looks like, without converting")
    show.add_argument("files", nargs="+", type=Path)

    args = parser.parse_args(argv)
    runner = Runner()

    if args.command == "probe":
        for path in args.files:
            try:
                info = probe(path)
            except (ProbeError, OSError) as exc:
                print(f"{path}: {exc}")
                continue
            identified = raw_identify(runner, path)
            print(f"{path}: {info.summary()} libraw={identified.message}")
        return 0

    missing = [str(p) for p in args.fixtures if not p.is_file()]
    if missing:
        print("no such fixture: " + ", ".join(missing), file=sys.stderr)
        return 1

    dnglab = dnglab_version(runner)
    # Sorted, not in argv order: CI gates on the table being byte-identical to a fresh
    # measurement, and a shell glob and a hand-typed list must not disagree.
    rows = [measure(path, runner) for path in sorted(args.fixtures)]
    table = render_table(rows, dnglab)
    print(table)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "unjxld": __version__,
                    "dnglab": dnglab,
                    "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "fixtures": [asdict(r) for r in rows],
                },
                indent=2,
            ) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    if args.readme:
        changed = splice_readme(args.readme, table)
        print(f"{args.readme}: {'updated' if changed else 'already current'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
