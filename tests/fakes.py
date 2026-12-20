"""A Runner that answers from a string, shared by every test that must not fork a tool.

The raw-identify lines here are verbatim output from Debian bookworm's libraw-bin 0.20.2.
"""

from __future__ import annotations

from pathlib import Path

from unjxld.runner import Completed, Runner, ToolMissing
from unjxld.verify import DNGLAB, RAW_IDENTIFY

READABLE = (
    "/fx/cc0_20230817_120455.dng\tlossless_dng_load_raw()\tF=0x0x0x0 RS=3648x2736"
    "\tSamsung/Galaxy S23 Ultra\n"
)
UNSUPPORTED = "Cannot decode /fx/20251005_142222.dng: Unsupported file format or not RAW file\n"
MISSING = "Cannot decode /tmp/nope.dng: Input/output error\n"
DEFAULT_RAW_CHECKSUM = "8dc36b7ad5a7599cd35d2132b709f660"


def completed(text: str, returncode: int = 0, argv: list[str] | None = None) -> Completed:
    return Completed(argv or [RAW_IDENTIFY, "-u", "-f", "x.dng"], returncode, text, "")


class FakeRunner(Runner):
    """Answers raw-identify and `dnglab analyze --raw-checksum` from test fixtures.

    Reaching any conversion command fails the call loudly, because a unit test that shells
    out to dnglab convert belongs in test_e2e.py instead.
    """

    def __init__(
        self,
        text: str = READABLE,
        *,
        missing: bool = False,
        raw_checksums: str | dict[str, str] | None = DEFAULT_RAW_CHECKSUM,
        libraw_version_text: str = "",
    ) -> None:
        super().__init__()
        self.text = text
        self.missing = missing
        self.raw_checksums = raw_checksums
        self.libraw_version_text = libraw_version_text
        self.calls: list[list[str]] = []

    def run(self, argv, timeout=None):
        self.calls.append(list(argv))
        if self.missing:
            raise ToolMissing(f"{argv[0]} is not installed")
        if argv[0] == RAW_IDENTIFY:
            if len(argv) >= 2 and argv[1] == "-v":
                return completed(self.libraw_version_text, argv=list(argv))
            return completed(self.text, argv=list(argv))
        if len(argv) >= 4 and argv[:3] == [DNGLAB, "analyze", "--raw-checksum"]:
            if self.raw_checksums is None:
                return Completed(list(argv), 1, "", "dnglab analyze failed")
            if isinstance(self.raw_checksums, dict):
                target = argv[3]
                digest = self.raw_checksums.get(target, self.raw_checksums.get(Path(target).name))
                if digest is None:
                    return Completed(list(argv), 1, "", f"no checksum configured for {target}")
                return Completed(list(argv), 0, digest + "\n", "")
            return Completed(list(argv), 0, self.raw_checksums + "\n", "")
        return Completed(list(argv), 1, "", f"{argv[0]} is not available in this test")
