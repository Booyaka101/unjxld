"""A Runner that answers from a string, shared by every test that must not fork a tool.

The raw-identify lines here are verbatim output from Debian bookworm's libraw-bin 0.20.2.
"""

from __future__ import annotations

from unjxld.runner import Completed, Runner, ToolMissing
from unjxld.verify import RAW_IDENTIFY

READABLE = (
    "/fx/cc0_20230817_120455.dng\tlossless_dng_load_raw()\tF=0x0x0x0 RS=3648x2736"
    "\tSamsung/Galaxy S23 Ultra\n"
)
UNSUPPORTED = "Cannot decode /fx/20251005_142222.dng: Unsupported file format or not RAW file\n"
MISSING = "Cannot decode /tmp/nope.dng: Input/output error\n"


def completed(text: str, returncode: int = 0, argv: list[str] | None = None) -> Completed:
    return Completed(argv or [RAW_IDENTIFY, "-u", "-f", "x.dng"], returncode, text, "")


class FakeRunner(Runner):
    """Answers raw-identify from `text`. Reaching any other tool fails the call loudly,
    because a unit test that shells out to dnglab belongs in test_e2e.py instead."""

    def __init__(self, text: str = READABLE, *, missing: bool = False) -> None:
        super().__init__()
        self.text = text
        self.missing = missing
        self.calls: list[list[str]] = []

    def run(self, argv, timeout=None):
        self.calls.append(list(argv))
        if self.missing:
            raise ToolMissing(f"{argv[0]} is not installed")
        if argv[0] == RAW_IDENTIFY:
            return completed(self.text, argv=list(argv))
        return Completed(list(argv), 1, "", f"{argv[0]} is not available in this test")
