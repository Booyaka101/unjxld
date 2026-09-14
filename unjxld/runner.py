"""Run external tools so a SIGTERM mid-convert kills the child instead of orphaning it."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from dataclasses import dataclass

DEFAULT_TIMEOUT = 1800.0


@dataclass(frozen=True)
class Completed:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def output(self) -> str:
        return self.stdout + self.stderr

    def error_line(self) -> str:
        if self.timed_out:
            return f"{self.argv[0]} timed out"
        for line in reversed(self.output.splitlines()):
            if line.strip():
                return line.strip()
        return f"{self.argv[0]} exited {self.returncode}"


class ToolMissing(Exception):
    """A tool the sidecar needs is not on PATH. Only happens outside the image."""


class Runner:
    """Tracks live children so shutdown can terminate them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._children: set[subprocess.Popen[str]] = set()
        self._shutting_down = False

    def run(self, argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> Completed:
        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                # Its own process group, so terminate() reaches anything it spawned.
                start_new_session=os.name == "posix",
            )
        except FileNotFoundError as exc:
            raise ToolMissing(f"{argv[0]} is not installed") from exc
        with self._lock:
            if self._shutting_down:
                _kill(proc)
            self._children.add(proc)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return Completed(argv, proc.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            _kill(proc)
            stdout, stderr = proc.communicate()
            return Completed(argv, proc.returncode or -1, stdout, stderr, timed_out=True)
        finally:
            with self._lock:
                self._children.discard(proc)

    @property
    def shutting_down(self) -> bool:
        return self._shutting_down

    def terminate_all(self) -> None:
        with self._lock:
            self._shutting_down = True
            children = list(self._children)
        for proc in children:
            _kill(proc)


def _kill(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        proc.kill()
