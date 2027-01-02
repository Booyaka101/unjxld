# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versioning is
[semantic](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2027-01-02

### Added

- Opt-in `UNJXLD_APPLY_DNG_OPCODES` (`auto | list1 | list2 | list3`, default `auto`)
  in `unjxld/config.py`, `unjxld/convert.py`, and `unjxld/pipeline.py`, matching
  `dnglab v0.9.0`'s `ApplyDngOpcodes` enum. Non-`auto` modes pass
  `--apply-dng-opcodes <mode>` to `dnglab convert` (for example, `list2` for linear
  JXL DNGs whose remaining opcodes LibRaw ignores) and fail closed with `ConfigError`
  unless `UNJXLD_VERIFY_RAW_CHECKSUM=false`, because applying opcodes modifies raw
  pixel data.
- Unit tests for config validation and argv/pipeline forwarding plus an end-to-end
  test exercising `apply_dng_opcodes="list2"` with `verify_raw_checksum=False` on
  `jxl_s24ultra_small.dng`.

### Changed

- Bumped the pinned DNGLab `.deb` in `Dockerfile` from `0.8.0` to `0.9.0` (verified
  official `amd64` and `arm64` SHA-256 digests) and updated the license metadata to
  `LGPL-2.1-only` (matching `dnglab/dnglab#1025`).
- Regenerated the `README.md` compatibility table from CI's real `dnglab 0.9.0`
  measurement (`cc0_s23ultra.dng` `lossless` ratio moved `0.68x -> 0.91x`, while
  both S24 Ultra JXL fixtures kept identical raw checksums and ratios at `1.09x` and
  `1.12x`; rung-3 `process-raw` now passes on all three fixtures instead of producing
  flat frames).
- Updated `docker-compose.example.yml` and `README.md` to pin `0.3.0` and document
  `UNJXLD_APPLY_DNG_OPCODES`.

## [0.2.1] - 2027-01-01

### Fixed

- Fail-closed LibRaw 0.22+ capability probe in `unjxld/dngprobe.py`:
  `probe_libraw_capabilities()` now trusts the injected handle or host `libraw` C ABI
  (`libraw_version()` / `libraw_capabilities()` and `LIBRAW_CAPS_DNGSDK`) before falling
  back to `raw-identify -v`, tightens `_DNGSDK_DISABLED_RE` and `_DNGSDK_ENABLED_RE` so
  negative phrasings (`without DNGSDK`, `no DNGSDK`, `DNGSDK: disabled`, `DNGSDK=0`,
  `-U USE_DNGSDK`) and bare `DNGSDK` mentions cannot report `use_dngsdk=True`, and
  requires a `libraw` context or version banner line in `parse_libraw_version()`.
- Sidecar copying and rung-3 replay in `unjxld/pipeline.py`: copies both `.dng.xmp` and
  `.xmp` sidecars when present instead of stopping at the first match, keeps `.dng.xmp`
  attached to the companion `.dng` on rung-3 `process-raw` outputs and replays rather
  than renaming it to `.tif.xmp`, copies the sibling companion `.dng` during `_replay()`
  when present, retries quarantined JPEG-XL DNGs when LibRaw gains `USE_DNGSDK` and
  decodes them directly, and avoids forgetting ledger entries during `dry_run`.
- Directory overlap checks in `unjxld/config.py`: `_norm()` now resolves symlinks with
  `os.path.realpath()` so symlinked aliases cannot bypass distinct-directory or
  inside-inbox guards.

### Changed

- Precomputes and caches `dnglab analyze --raw-checksum` for the source file at most once
  across ladder rungs in `unjxld/convert.py` and `unjxld/matrix.py`.
- Updates `unjxld_passthrough_total` help text in `unjxld/metrics.py` and `README.md` to
  include auto-skipped JPEG-XL DNGs.
- Updates `docker-compose.example.yml` to pin `0.2.1` and document
  `UNJXLD_VERIFY_RAW_CHECKSUM` and `UNJXLD_AUTO_SKIP_JXL`. (`compat-matrix.json` is
  gitignored and regenerated as a CI artifact.)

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

[0.2.1]: https://github.com/booyaka101/unjxld/releases/tag/v0.2.1
[0.2.0]: https://github.com/booyaka101/unjxld/releases/tag/v0.2.0
[0.1.0]: https://github.com/booyaka101/unjxld/releases/tag/v0.1.0
