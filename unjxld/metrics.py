"""Prometheus text endpoint on /metrics and a liveness probe on /healthz."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__

_COUNTERS = {
    "unjxld_scanned_total": "Files examined by the scan loop.",
    "unjxld_converted_total": "Files converted and published to the outbox.",
    "unjxld_passthrough_total": "Readable non-JPEG-XL files copied through unchanged.",
    "unjxld_reused_total": "Files published by copying an earlier conversion of the same content.",
    "unjxld_skipped_total": "Files the ledger had already settled.",
    "unjxld_quarantined_total": "Files moved to quarantine after every rung failed.",
    "unjxld_failed_total": "Files that errored without reaching quarantine.",
    "unjxld_bytes_in_total": "Total input bytes converted.",
    "unjxld_bytes_out_total": "Total output bytes written.",
    "unjxld_convert_seconds_total": "Total wall-clock seconds spent in dnglab.",
    "unjxld_scans_total": "Completed scan passes.",
}

# Which rung a conversion landed on is the one operational question the flat counters
# cannot answer: an inbox drifting from lossless to process-raw is degrading quietly.
_RUNGS = ("lossless", "uncompressed", "process-raw")

_GAUGES = {
    "unjxld_last_scan_timestamp_seconds": "Unix time the last scan pass finished.",
    "unjxld_scan_duration_seconds": "Wall-clock seconds of the last scan pass.",
    "unjxld_pending_files": "Candidate files the last scan left unfinished.",
    "unjxld_up": "Always 1 while the scan loop is running.",
}


class Metrics:
    def __init__(self, dnglab_version: str = "unknown") -> None:
        self._lock = threading.Lock()
        self._counters = dict.fromkeys(_COUNTERS, 0.0)
        self._gauges = dict.fromkeys(_GAUGES, 0.0)
        self._rungs = dict.fromkeys(_RUNGS, 0.0)
        self._gauges["unjxld_up"] = 1.0
        self.dnglab_version = dnglab_version

    def inc(self, name: str, amount: float = 1.0) -> None:
        with self._lock:
            self._counters[name] += amount

    def set(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def inc_rung(self, rung: str) -> None:
        with self._lock:
            self._rungs[rung] = self._rungs.get(rung, 0.0) + 1.0

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            return {**self._counters, **self._gauges}

    def rungs(self) -> dict[str, float]:
        with self._lock:
            return dict(self._rungs)

    def render(self) -> str:
        values = self.snapshot()
        lines = [
            "# HELP unjxld_build_info Version of unjxld and the bundled dnglab.",
            "# TYPE unjxld_build_info gauge",
            f'unjxld_build_info{{version="{__version__}",dnglab_version="{_esc(self.dnglab_version)}"}} 1',
        ]
        for name, help_text in _COUNTERS.items():
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} counter", f"{name} {_num(values[name])}"]
        lines += ["# HELP unjxld_rung_total Conversions that succeeded on each ladder rung.",
                  "# TYPE unjxld_rung_total counter"]
        for rung, count in self.rungs().items():
            lines.append(f'unjxld_rung_total{{rung="{_esc(rung)}"}} {_num(count)}')
        for name, help_text in _GAUGES.items():
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} gauge", f"{name} {_num(values[name])}"]
        return "\n".join(lines) + "\n"


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(value)


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    metrics: Metrics

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
        path = self.path.split("?", 1)[0]
        if path == "/metrics":
            self._respond(200, "text/plain; version=0.0.4; charset=utf-8", self.metrics.render())
        elif path == "/healthz":
            self._respond(200, "text/plain; charset=utf-8", "ok\n")
        elif path == "/":
            self._respond(200, "text/plain; charset=utf-8", "unjxld\n/metrics\n/healthz\n")
        else:
            self._respond(404, "text/plain; charset=utf-8", "not found\n")

    def _respond(self, status: int, content_type: str, body: str) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence the per-request stderr line; Prometheus scrapes every 15 s."""


def serve(metrics: Metrics, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    handler = type("UnjxldHandler", (_Handler,), {"metrics": metrics})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="unjxld-metrics", daemon=True).start()
    return server
