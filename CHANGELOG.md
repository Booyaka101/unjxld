# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versioning is
[semantic](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-20

### Added

- Hard `dnglab analyze --raw-checksum` verification invariant in `verify_dng`: closes the
  10% `DIMENSION_TOLERANCE` loophole by proving source and output share the exact decoded
  raw-plane checksum, failing closed on checksum mismatch or verification error unless
  explicitly relaxed via `UNJXLD_VERIFY_RAW_CHECKSUM=false`.
- LibRaw 0.22+ `USE_DNGSDK` capability probe (`dngprobe.probe_libraw_capabilities`) and
  JPEG-XL auto-skip (`convert.should_auto_skip`, `UNJXLD_AUTO_SKIP_JXL=true`): detects
  native DNG 1.7 JPEG-XL support via `raw-identify -v` or the `libraw` C ABI
  (`LIBRAW_CAPS_DNGSDK`) and copies readable JPEG-XL DNGs through unchanged without
  running `dnglab`.

## [0.1.0] - 2026-09-14

First release. Multi-arch image at `ghcr.io/booyaka101/unjxld:0.1.0`.

### Added

- Polling watcher over an inbox folder, recursive, case-insensitive `*.dng`, symlinks not
  followed. Polling rather than inotify because the inbox is usually SMB, NFS or virtiofs.
- Header-only DNG probe: both endians, clean refusal of BigTIFF, reads NewSubfileType,
  Compression, dimensions, SubIFDs, DNGVersion, Make, Model and DateTimeOriginal without
  ever touching pixel data. Picks the primary raw IFD by NewSubfileType 0, falling back to
  the largest image, which handles Samsung Expert RAW putting the raw in IFD0 and a
  full-size JPEG preview in the SubIFD.
- Stability gate that samples size and mtime, stretched automatically past SMB's 2 s mtime
  granularity, so a file that is still uploading is deferred rather than converted.
- Conversion ladder with per-rung verification: `dnglab convert -c lossless`, then
  `-c uncompressed`, then `dnglab process-raw` as a TIFF salvage, then quarantine. Each
  rung converts into a temp directory on the outbox filesystem with an explicit output
  path and publishes with a single `os.replace`.
- Verify gate: structural re-probe (Compression now 1 or 7, ColorMatrix1, AsShotNeutral,
  UniqueCameraModel and DateTimeOriginal still present, dimensions within 10% of the
  input), LibRaw `raw-identify` output, and an output/input size ratio limit.
- Passthrough for DNGs LibRaw already reads, byte for byte, under
  `UNJXLD_ONLY_UNREADABLE=true`.
- sqlite ledger keyed by content (size plus sha256 of the first and last MiB), so a second
  pass converts nothing and the same photo at a new path is a copy rather than a reconvert.
- Prometheus metrics on `:9109/metrics` and a `/healthz` endpoint, plus a Docker
  HEALTHCHECK that uses it.
- Quarantine verdicts are stored with the DNGLab version that produced them, so upgrading
  DNGLab retries what the old one could not read. `UNJXLD_RETRY_QUARANTINED` forces it.
- `UNJXLD_ORIGINALS` of keep, move or delete, degrading to keep with a logged warning when
  the inbox is read-only.
- XMP sidecars follow the photo into the outbox, keeping the naming convention they
  arrived with: `photo.dng.xmp` for darktable, `photo.xmp` for Lightroom.
- One daemon per state directory, enforced with an `flock` on `state/unjxld.lock`. A second
  instance on the same volume exits 1 instead of racing the first over the ledger.
- The stat cache is pruned at the end of every complete scan, so a library that churns does
  not leave a dead row behind for every photo it ever held.
- `unjxld_rung_total{rung=...}`, so a fleet that starts falling off the lossless rung is
  visible in Prometheus rather than only in the logs.
- `unjxld_ledger_files{outcome=...}`, read back from the ledger on every scan. The flat
  counters restart at zero with the process, so this is the series to alert on for
  quarantined files.
- Temp directories from a run that was killed without warning, by SIGKILL, the OOM killer
  or a power cut, are swept on the next start and the reclaimed bytes logged.
- An unexpected error on one file is counted and logged and the scan carries on. That now
  covers a state volume that has filled up, which surfaces as a sqlite error rather than
  an OSError and used to end the process.
- Dotted filenames are skipped the way dotted directories already were, so the AppleDouble
  stubs macOS leaves on an SMB share do not fill the quarantine folder.
- `UNJXLD_STATE` joins the startup check that every directory unjxld is given is its own.
- Structured JSON or plain text logging, `UNJXLD_DRY_RUN`, `UNJXLD_CONCURRENCY`, and
  optional TOML configuration at `/config/unjxld.toml`.
- `python -m unjxld.matrix`, which measures every fixture through the whole ladder and
  regenerates the README compatibility table. The table is never hand-typed and CI fails
  if it drifts.
- `scripts/fetch-fixtures.sh` to download the real test DNGs. Fixtures are never committed
  and never baked into the image.

### Known limits

- `dnglab process-raw` writes a 16-bit RGB TIFF, not a JPEG. On the Samsung Expert RAW
  fixture it also produces a blown-out frame, so rung 3 carries a blank-frame guard and
  in practice never fires. The lossless rung handles every file measured so far.
- Verification uses Debian bookworm's `libraw-bin` 0.20.2, whose `raw-identify` exits 0
  unconditionally. unjxld parses its output rather than trusting the exit code.
- The content key hashes the first and last MiB plus the size. Two files differing only in
  the middle and identical in length would collide. Not reachable with real camera output,
  but worth knowing.
- There is no notification or webhook when a file is quarantined. Alert on
  `unjxld_ledger_files{outcome="quarantined"}`, which survives a restart.
- Quarantine moves the original out of the inbox, so an automatic retry after a DNGLab
  upgrade only happens if that file is put back. Nothing rescans the quarantine folder.

[0.1.0]: https://github.com/booyaka101/unjxld/releases/tag/v0.1.0
