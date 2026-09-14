"""One-line structured logging, json or text, on stdout."""

from __future__ import annotations

import json
import sys
import threading
import time

_lock = threading.Lock()
_mode = "json"


def configure(mode: str) -> None:
    global _mode
    _mode = "text" if mode == "text" else "json"
    # Filenames from an SMB share are routinely CJK or emoji; the container has no locale
    # of its own, so stdout has to be pinned to UTF-8 or the first such name kills the loop.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def emit(event: str, **fields: object) -> None:
    record = {"event": event, **{k: v for k, v in fields.items() if v is not None}}
    if _mode == "json":
        line = json.dumps(record, ensure_ascii=False, default=str)
    else:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        rest = " ".join(f"{k}={v}" for k, v in record.items() if k != "event")
        line = f"{ts} {event} {rest}".rstrip()
    with _lock:
        print(line, flush=True)
