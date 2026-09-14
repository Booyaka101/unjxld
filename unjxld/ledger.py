"""Durable memory of every file the sidecar has seen.

Keyed by content, not by path, so a photo that reappears somewhere else in the inbox is
recognised as work already done and gets copied rather than reconverted.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

CHUNK = 1024 * 1024
SCHEMA_VERSION = 1

CONVERTED = "converted"
PASSTHROUGH = "passthrough"
QUARANTINED = "quarantined"
FAILED = "failed"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  key             TEXT PRIMARY KEY,
  src_path        TEXT NOT NULL,
  rel_path        TEXT NOT NULL,
  outcome         TEXT NOT NULL,
  rung            TEXT,
  in_bytes        INTEGER NOT NULL,
  out_bytes       INTEGER,
  secs            REAL,
  dnglab_version  TEXT,
  out_path        TEXT,
  detail          TEXT,
  ts              REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS files_outcome ON files(outcome);

CREATE TABLE IF NOT EXISTS stat_cache (
  src_path  TEXT PRIMARY KEY,
  size      INTEGER NOT NULL,
  mtime_ns  INTEGER NOT NULL,
  key       TEXT NOT NULL
);
"""


def content_key(path: str | os.PathLike[str]) -> str:
    """size + sha256 of the first and last MiB.

    Specific enough that two distinct raws never collide, and bounded so a 70 MB file costs
    the same as a 20 MB one. Files under 2 MiB simply hash overlapping windows. Repeat scans
    take the key from stat_cache rather than reading the file again.
    """
    size = os.path.getsize(path)
    head = hashlib.sha256()
    tail = hashlib.sha256()
    with open(path, "rb") as fh:
        head.update(fh.read(CHUNK))
        fh.seek(max(0, size - CHUNK))
        tail.update(fh.read(CHUNK))
    return f"{size}:{head.hexdigest()}:{tail.hexdigest()}"


@dataclass(frozen=True)
class Record:
    key: str
    src_path: str
    rel_path: str
    outcome: str
    rung: str | None
    in_bytes: int
    out_bytes: int | None
    secs: float | None
    dnglab_version: str | None
    out_path: str | None
    detail: str | None
    ts: float


class Ledger:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        with self._db:
            self._db.executescript(_SCHEMA)
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def get(self, key: str) -> Record | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM files WHERE key = ?", (key,)).fetchone()
        return Record(**dict(row)) if row else None

    def cached_key(self, path: str | os.PathLike[str], st: os.stat_result) -> str | None:
        """The content key this path produced last time, if nothing about it has moved."""
        with self._lock:
            row = self._db.execute(
                "SELECT key FROM stat_cache WHERE src_path = ? AND size = ? AND mtime_ns = ?",
                (str(path), st.st_size, st.st_mtime_ns),
            ).fetchone()
        return row["key"] if row else None

    def remember_key(self, path: str | os.PathLike[str], st: os.stat_result, key: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO stat_cache (src_path, size, mtime_ns, key)"
                " VALUES (?,?,?,?)",
                (str(path), st.st_size, st.st_mtime_ns, key),
            )

    def prune_stat_cache(self, seen: Iterable[str | os.PathLike[str]]) -> int:
        """Drop cache rows for paths no longer in the inbox.

        Without this the table grows for the life of the volume, one dead row per photo that
        was ever moved or deleted. Only safe to call after a scan that walked the whole inbox.
        """
        with self._lock, self._db:
            self._db.execute("CREATE TEMP TABLE IF NOT EXISTS seen_paths (src_path TEXT PRIMARY KEY)")
            self._db.execute("DELETE FROM seen_paths")
            self._db.executemany(
                "INSERT OR IGNORE INTO seen_paths VALUES (?)", ((str(p),) for p in seen))
            cur = self._db.execute(
                "DELETE FROM stat_cache WHERE src_path NOT IN (SELECT src_path FROM seen_paths)")
        return cur.rowcount

    def record(
        self,
        key: str,
        *,
        src_path: str,
        rel_path: str,
        outcome: str,
        in_bytes: int,
        rung: str | None = None,
        out_bytes: int | None = None,
        secs: float | None = None,
        dnglab_version: str | None = None,
        out_path: str | None = None,
        detail: str | None = None,
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO files"
                " (key, src_path, rel_path, outcome, rung, in_bytes, out_bytes, secs,"
                "  dnglab_version, out_path, detail, ts)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, src_path, rel_path, outcome, rung, in_bytes, out_bytes, secs,
                 dnglab_version, out_path, detail, time.time()),
            )

    def forget(self, key: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM files WHERE key = ?", (key,))

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT outcome, COUNT(*) AS n FROM files GROUP BY outcome").fetchall()
        return {r["outcome"]: r["n"] for r in rows}
