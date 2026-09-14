"""Writing a file at a path that may not have any parents yet."""

from __future__ import annotations

from pathlib import Path


def put_bytes(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
