<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/banner-light.svg" />
  <img alt="unjxld: Sidecar container turning JPEG-XL DNG 1.7 files into lossless DNGs for LibRaw, Immich, and PhotoPrism." src=".github/assets/banner-light.svg" width="100%" />
</picture>

<p align="center">
  <a href="#quick-start"><picture><source media="(prefers-color-scheme: dark)" srcset=".github/assets/btn-1-dark.svg" /><source media="(prefers-color-scheme: light)" srcset=".github/assets/btn-1-light.svg" /><img alt="Quick start" src=".github/assets/btn-1-light.svg" height="34" /></picture></a>&nbsp;&nbsp;
  <a href="#compatibility"><picture><source media="(prefers-color-scheme: dark)" srcset=".github/assets/btn-2-dark.svg" /><source media="(prefers-color-scheme: light)" srcset=".github/assets/btn-2-light.svg" /><img alt="Compatibility matrix" src=".github/assets/btn-2-light.svg" height="34" /></picture></a>&nbsp;&nbsp;
  <a href="https://github.com/Booyaka101/unjxld/releases/tag/v0.2.1"><picture><source media="(prefers-color-scheme: dark)" srcset=".github/assets/btn-3-dark.svg" /><source media="(prefers-color-scheme: light)" srcset=".github/assets/btn-3-light.svg" /><img alt="Release v0.2.1" src=".github/assets/btn-3-light.svg" height="34" /></picture></a>
</p>

<p align="center">
  <a href="https://github.com/Booyaka101/unjxld/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Booyaka101/unjxld/ci.yml?branch=main&amp;style=flat-square&amp;label=ci&amp;labelColor=181816&amp;color=1f6f4a" /></a>
  <a href="https://github.com/Booyaka101/unjxld/actions/workflows/matrix.yml"><img alt="Compat Matrix" src="https://img.shields.io/github/actions/workflow/status/Booyaka101/unjxld/matrix.yml?branch=main&amp;style=flat-square&amp;label=matrix&amp;labelColor=181816&amp;color=1f6f4a" /></a>
  <a href="https://github.com/Booyaka101/unjxld/releases/tag/v0.2.1"><img alt="Release" src="https://img.shields.io/github/v/release/Booyaka101/unjxld?style=flat-square&amp;labelColor=181816&amp;color=c24d2c" /></a>
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-5c5a54?style=flat-square&amp;labelColor=181816" /></a>
  <img alt="Platforms amd64 and arm64" src="https://img.shields.io/badge/platform-amd64%20%7C%20arm64-5c5a54?style=flat-square&amp;labelColor=181816" />
</p>

<p align="center">
  <a href="#quick-start">Quick start</a>&nbsp;&middot;&nbsp;<a href="#pipeline">Pipeline</a>&nbsp;&middot;&nbsp;<a href="#telemetry">Telemetry</a>&nbsp;&middot;&nbsp;<a href="#compatibility">Compatibility</a>&nbsp;&middot;&nbsp;<a href="#reference">Reference</a>
</p>

Samsung's Expert RAW app, and Adobe's "enhanced" DNGs, write DNG 1.7 with the raw plane compressed as JPEG XL. Immich, PhotoPrism, darktable and anything else built on LibRaw cannot open those files. They show up as broken thumbnails or get skipped entirely.

unjxld is a sidecar container that watches a folder, finds the DNGs nobody can read, rewrites the raw plane as lossless JPEG-92 or uncompressed, checks the result with LibRaw before publishing it, and leaves your originals alone. It does not touch your photo server. No API token, no database, no plugin: it writes ordinary files into an ordinary folder and your photo server indexes them the way it indexes everything else.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/demo-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/demo-light.svg" />
  <img alt="unjxld probe and raw-checksum verification replay" src=".github/assets/demo-light.svg" width="100%" />
</picture>

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg" />
  <img alt="" src=".github/assets/divider-light.svg" width="100%" />
</picture>

## Quick start

```bash
docker run -d --name unjxld \
  -v /srv/photos/incoming:/inbox:ro \
  -v /srv/photos/library/unjxld:/outbox \
  -v /srv/photos/quarantine:/quarantine \
  -v unjxld-state:/state \
  -p 9109:9109 \
  ghcr.io/booyaka101/unjxld:0.3.0
```

Drop a DNG into `/srv/photos/incoming`. Within a scan interval it appears in `/srv/photos/library/unjxld`, readable. Point your photo server at that second folder.

`docker-compose.example.yml` has the same thing with every setting spelled out, plus the exact steps for an Immich external library.

### The conversion is lossless

The pixel work is done by [DNGLab](https://github.com/dnglab/dnglab), a pure-Rust raw converter by Daniel Vogelbacher. unjxld is scheduling, verification and bookkeeping around it. DNGLab does the hard part.

Proven with DNGLab's own checksum over the decoded raw plane:

```text
$ dnglab analyze --raw-checksum 20251005_142222.dng      # JPEG-XL input
8dc36b7ad5a7599cd35d2132b709f660
$ dnglab analyze --raw-checksum converted.dng            # lossless output
8dc36b7ad5a7599cd35d2132b709f660
```

Same bits. The file gets bigger because JPEG XL compresses better than JPEG-92, not because anything was thrown away.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg" />
  <img alt="" src=".github/assets/divider-light.svg" width="100%" />
</picture>

## Pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/pipeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/pipeline-light.svg" />
  <img alt="unjxld 5-stage conversion pipeline" src=".github/assets/pipeline-light.svg" width="100%" />
</picture>

```text
scan  ->  seen before?  ->  yes: skip, or copy the earlier result to the new path
             |
             no
             v
          probe the header (never the pixels)
             |
             +-- not a DNG, or truncated ------------------> quarantine
             |
             +-- readable already, ONLY_UNREADABLE=true ---> copy through, byte for byte
             |
             v
          wait until the file stops changing
             |
             v
          convert, into a temp dir on the outbox filesystem
             |
             v
          verify: structure, metadata, LibRaw, size ratio
             |
             +-- failed -> next rung -> ... -> quarantine
             |
             v
          stamp mtime, atomic rename into the outbox, record in the ledger
```

The ladder is tried in order and the first rung whose output passes verification wins:

1. `dnglab convert -c lossless`. JPEG-92 lossless, the normal outcome.
2. `dnglab convert -c uncompressed`. Bigger, but decodes with no entropy coder at all.
3. `dnglab process-raw`. A demosaiced 16-bit TIFF beside a copy of the original. A salvage path, not a raw file. Rarely used and it has to pass a blank-frame check first.
4. Quarantine, with a `.unjxld.txt` note saying what failed.

Nothing is ever published half-written: every rung converts into a temp directory on the outbox filesystem and the publish step is a single `os.replace`.

### Verification

A converted file only reaches the outbox if all five of these hold.

- The primary raw IFD's Compression is now 1 or 7, so a LibRaw build can decode it.
- ColorMatrix1, AsShotNeutral, UniqueCameraModel and DateTimeOriginal are still there.
- Dimensions match the input, allowing up to 10% for DNGLab's default `--crop best`.
- `dnglab analyze --raw-checksum` produces the exact same decoded raw-plane checksum on source and output (closing the 10% dimension window against silent raw-pixel loss unless explicitly relaxed via `UNJXLD_VERIFY_RAW_CHECKSUM=false`).
- `raw-identify` reports an unpacker and a raw size, and the output is no more than `UNJXLD_MAX_OUTPUT_RATIO` times the input.

When the runtime LibRaw is 0.22 or newer compiled with `USE_DNGSDK` and `raw-identify` decodes a JPEG-XL DNG directly, `UNJXLD_AUTO_SKIP_JXL=true` (with `UNJXLD_ONLY_UNREADABLE=true`) copies the file through unchanged instead of converting it.

Debian bookworm's `raw-identify` (libraw-bin 0.20.2) exits 0 no matter what. It exits 0 on a decode failure, on a file of random bytes, and on a path that does not exist. unjxld parses its output instead of trusting the exit code.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg" />
  <img alt="" src=".github/assets/divider-light.svg" width="100%" />
</picture>

## Telemetry

Measured output-to-input size ratios and conversion times from `compat-matrix.json` using DNGLab 0.8.0:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/metrics-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/metrics-light.svg" />
  <img alt="Measured size ratios and timings for DNGLab 0.8.0" src=".github/assets/metrics-light.svg" width="100%" />
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg" />
  <img alt="" src=".github/assets/divider-light.svg" width="100%" />
</picture>

## Compatibility

Measured, not asserted. `python -m unjxld.matrix run` runs every fetched fixture through the whole ladder and rewrites the table below from what it actually observed.

<!-- compat-matrix:start -->
| Fixture | Camera | DNG | Compression | Pixels | LibRaw reads it as-is | Ladder result |
|---|---|---|---|---|---|---|
| `cc0_s23ultra.dng` | samsung Galaxy S23 Ultra | 1.6.0.0 | 7 | 3648x2736 | yes | lossless (0.91x) |
| `jxl_s24ultra.dng` | samsung Galaxy S24 Ultra | 1.7.0.0 | 52546 (JPEG XL) | 8152x6112 | no (Unsupported file format or not RAW file) | lossless (1.09x) |
| `jxl_s24ultra_small.dng` | samsung Galaxy S24 Ultra | 1.7.0.0 | 52546 (JPEG XL) | 4000x3000 | no (Unsupported file format or not RAW file) | lossless (1.12x) |

The ladder column is what conversion produces. With the default `UNJXLD_ONLY_UNREADABLE=true` the rows LibRaw already reads are copied through untouched instead, so that column is what you get if you turn it off.

Measured by `python -m unjxld.matrix` with dnglab 0.9.0 and Debian libraw-bin, unjxld 0.3.0.
<!-- compat-matrix:end -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/divider-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/divider-light.svg" />
  <img alt="" src=".github/assets/divider-light.svg" width="100%" />
</picture>

## Reference

<details>
<summary><strong>Configuration (environment variables and TOML)</strong></summary>

Everything is an environment variable. There are no command-line flags. A TOML file at `/config/unjxld.toml` (override with `UNJXLD_CONFIG`) can set the same keys in lower case; the environment wins over the file.

| Variable | Default | What it does |
|---|---|---|
| `UNJXLD_INBOX` | `/inbox` | Scanned recursively for `*.dng`, case-insensitively. Symlinks are not followed. |
| `UNJXLD_OUTBOX` | `/outbox` | Where converted files are published, keeping the inbox's subpaths. |
| `UNJXLD_QUARANTINE` | `/quarantine` | Where files that failed every rung go, with a note. |
| `UNJXLD_STATE` | `/state` | The sqlite ledger. Put it on a real volume or every restart rescans everything. |
| `UNJXLD_ORIGINALS_DIR` | `/originals` | Only used when `UNJXLD_ORIGINALS=move`. |
| `UNJXLD_SCAN_INTERVAL` | `30` | Seconds between scans. |
| `UNJXLD_STABLE_CHECKS` | `3` | How many times size and mtime must agree before a file is considered finished. |
| `UNJXLD_STABLE_INTERVAL` | `5` | Seconds between those checks. Stretched automatically to clear SMB's 2 s mtime granularity. |
| `UNJXLD_COMPRESSION` | `auto` | `auto`, `lossless` or `uncompressed`. `auto` tries lossless then uncompressed. |
| `UNJXLD_EMBED_RAW` | `false` | Passed to DNGLab. `true` keeps the original raw inside the output, roughly doubling its size. |
| `UNJXLD_ONLY_UNREADABLE` | `true` | Copy DNGs LibRaw already reads through untouched. Set `false` to convert everything. |
| `UNJXLD_VERIFY_RAW_CHECKSUM` | `true` | Require `dnglab analyze --raw-checksum` to match between source and converted DNG. Set `false` to relax explicitly. |
| `UNJXLD_APPLY_DNG_OPCODES` | `auto` | `auto`, `list1`, `list2` or `list3`. Passed to DNGLab when not `auto`. Non-`auto` modes transform raw pixels (such as linear DNGs whose opcodes LibRaw ignores) and require `UNJXLD_VERIFY_RAW_CHECKSUM=false`. |
| `UNJXLD_AUTO_SKIP_JXL` | `true` | Skip JPEG-XL conversion when LibRaw >= 0.22 with `USE_DNGSDK` natively decodes the input (requires `UNJXLD_ONLY_UNREADABLE=true`). |
| `UNJXLD_ORIGINALS` | `keep` | `keep`, `move` or `delete`. Degrades to `keep` with a warning on a read-only inbox. |
| `UNJXLD_MAX_OUTPUT_RATIO` | `6` | Reject an output more than this many times the input's size. |
| `UNJXLD_CONCURRENCY` | `1` | Files converted in parallel. DNGLab is already multi-threaded. |
| `UNJXLD_PRESERVE_MTIME` | `true` | Set the output's mtime from DateTimeOriginal, falling back to the source mtime. |
| `UNJXLD_DRY_RUN` | `false` | Log every decision, write nothing. |
| `UNJXLD_METRICS_PORT` | `9109` | Prometheus and health endpoints. |
| `UNJXLD_LOG` | `json` | `json` or `text`. |
| `UNJXLD_CONVERT_TIMEOUT` | `1800` | Seconds a single ladder rung may take before the child is killed. |
| `UNJXLD_RETRY_QUARANTINED` | `false` | Give every quarantined file another go, ignoring the ledger's verdict. |
| `UNJXLD_ONCE` | `false` | Run one scan and exit. Useful for a cron-driven setup or a one-off backfill. |
| `UNJXLD_CONFIG` | `/config/unjxld.toml` | Where to look for the optional TOML file. |

</details>

<details>
<summary><strong>Prometheus metrics and health endpoint</strong></summary>

`http://host:9109/metrics` in Prometheus text format, `http://host:9109/healthz` returning `ok`.

| Metric | Type | What it counts |
|---|---|---|
| `unjxld_scanned_total` | counter | Files examined by the scan loop. Counts a file again on every pass, so it grows even when nothing happens. |
| `unjxld_converted_total` | counter | Files converted and published to the outbox. |
| `unjxld_passthrough_total` | counter | Readable files (including auto-skipped JPEG-XL DNGs) copied through unchanged. |
| `unjxld_reused_total` | counter | Files published by copying an earlier conversion of the same content. |
| `unjxld_skipped_total` | counter | Files the ledger had already settled. |
| `unjxld_quarantined_total` | counter | Files moved to quarantine after every rung failed. |
| `unjxld_failed_total` | counter | Files that errored without reaching quarantine. |
| `unjxld_bytes_in_total` | counter | Total input bytes converted. |
| `unjxld_bytes_out_total` | counter | Total output bytes written. |
| `unjxld_convert_seconds_total` | counter | Total wall-clock seconds spent in DNGLab. |
| `unjxld_scans_total` | counter | Completed scan passes. |
| `unjxld_rung_total{rung}` | counter | Conversions that succeeded on each ladder rung. A rising `rung="process-raw"` means DNGLab has stopped producing usable DNGs for something you own. |
| `unjxld_last_scan_timestamp_seconds` | gauge | Unix time the last scan pass finished. Alert if it stops moving. |
| `unjxld_scan_duration_seconds` | gauge | Wall-clock seconds of the last scan pass. |
| `unjxld_pending_files` | gauge | Candidate files the last scan left unfinished, usually still uploading. |
| `unjxld_ledger_files{outcome}` | gauge | Files the ledger is holding, by outcome, read back from disk on every scan. **This is the one to alert on**, on `outcome="quarantined"`: unlike the counters it survives a restart. |
| `unjxld_up` | gauge | 1 while the scan loop is running, 0 after a clean shutdown. |
| `unjxld_build_info{version,dnglab_version}` | gauge | Always 1. The labels are the point. |

</details>

<details>
<summary><strong>Behaviour you will run into</strong></summary>

**A file is still uploading.** The stability gate samples size and mtime and refuses to touch anything that is still moving. It gets retried next scan.

**The same photo appears at a second path.** The ledger is keyed by content (size plus a sha256 of the first and last MiB), so the second copy is a cheap file copy rather than another conversion.

**A photo is deleted from the inbox.** Its ledger row stays, so the same content reappearing anywhere is still recognised as done, but the path lookup row is dropped at the end of the next complete scan rather than accumulating for the life of the volume.

**A zero-byte file.** Treated as still arriving, not as a failure. It is never quarantined for being empty.

**A JPEG named `.dng`.** Quarantined, with the reason in the note beside it.

**A file that was quarantined by an older DNGLab.** The quarantine verdict is stored with the DNGLab version that produced it, so the same content gets another go after an upgrade rather than being skipped forever. `UNJXLD_RETRY_QUARANTINED=true` forces that without an upgrade. Both only apply to files that are in the inbox: quarantining moves the original out, so unless the inbox is read-only you have to put it back. Nothing walks the quarantine folder on its own.

**Inbox and outbox are the same directory.** Refused at startup with exit code 1. So is any two of inbox, outbox, quarantine, state and the originals directory pointing at the same place, and so is any of them nested inside the inbox.

**A read-only inbox with `UNJXLD_ORIGINALS=move`.** Logged as `config-degraded` and downgraded to `keep` rather than failing every file.

**The disk fills mid-convert.** The temp file is removed, the file is quarantined and the daemon keeps running.

**SIGTERM mid-convert.** The DNGLab child is killed (its whole process group, on Linux), the temp directory is removed, and the process exits 0. Nothing half-written is left in the outbox.

**SIGKILL, an OOM kill or a power cut mid-convert.** There is no chance to clean up, so a part-written file is left in `outbox/.unjxld-tmp/`. The next start sweeps that folder and logs a `swept` event with the bytes reclaimed. Nothing outside `.unjxld-tmp` is touched, and the leading dot keeps photo servers from indexing it in the meantime.

**Something unexpected goes wrong on one file.** It is counted in `unjxld_failed_total`, logged as an `error` event with the exception type, and the scan moves on to the next file. A single bad file cannot take the sidecar down, and neither can a state volume that has filled up: the ledger write fails, the file is retried on the next pass.

**CJK and emoji filenames.** Handled. The image sets `LANG=C.UTF-8` so Python's filesystem encoding is UTF-8.

**An XMP sidecar next to the DNG.** Copied along with the photo, keeping its own naming convention: `photo.dng.xmp` stays `photo.dng.xmp` and `photo.xmp` stays `photo.xmp`, because darktable and Lightroom each only look for their own form.

**Two copies of the daemon on one state volume.** The second one exits 1 saying which lock file is held. Give each instance its own `UNJXLD_STATE` if you want to run several. On a filesystem with no working `flock`, typically an old NFS mount, it logs `lock-unavailable` and runs anyway.

**Symlinks.** Not followed, in either direction.

**Dotted filenames.** Skipped, files as well as directories. macOS writing to an SMB share leaves a 4 KB AppleDouble `._photo.dng` beside every real one, and quarantining those would bury the failures that matter.

</details>

<details>
<summary><strong>Working out why a file did not convert</strong></summary>

Ask the probe what unjxld sees. It reads headers only, so it is safe on a file that is still uploading:

```text
$ docker exec unjxld python3 -m unjxld.matrix probe /inbox/2025/10/photo.dng /inbox/ordinary.dng
/inbox/2025/10/photo.dng: compression=52546 dngversion=1.7.0.0 make=samsung model='Galaxy S24 Ultra' 8152x6112 bits=14 libraw=Unsupported file format or not RAW file
/inbox/ordinary.dng: compression=7 dngversion=1.6.0.0 make=samsung model='Galaxy S23 Ultra' 3648x2736 bits=12 libraw=raw-identify ok 3648x2736
```

`compression=52546` is a JPEG-XL DNG and is what unjxld converts. Compression 7 or 1 with a `libraw=` line that names an unpacker is a file LibRaw already reads, so with the default `UNJXLD_ONLY_UNREADABLE=true` it is copied through rather than converted.

A file that reached quarantine has a `.unjxld.txt` note beside it with the failure from the last rung. `UNJXLD_LOG=text` makes the running log easier to read than the JSON default.

The image has no `USER`, so a plain `docker run` is root and can write into a bind mount owned by anyone. `docker-compose.example.yml` pins `user: "1000:1000"` instead; change that to whichever uid owns your library, and make sure it can write the outbox, quarantine and state volumes or unjxld refuses to start and says which path it could not write.

</details>

<details>
<summary><strong>Running the tests and building</strong></summary>

The unit tests need nothing but Python 3.11:

```bash
python -m pytest --ignore=tests/test_e2e.py
```

The end-to-end tests need real DNGs and the real tools, so they run inside the image:

```bash
scripts/fetch-fixtures.sh
docker build --target test -t unjxld:test .
docker run --rm -v "$PWD:/src" -w /src unjxld:test python3 -m pytest
```

Fixtures are downloaded, never committed and never baked into the image. The pixls.us file is CC0. The ExpertRAW mirror samples are not redistributable, which is why they stay a download.

Building the multi-arch image:

```bash
docker buildx build --platform linux/amd64,linux/arm64 -t unjxld:0.3.0 .
```

The DNGLab .deb is pulled from its GitHub release and checked against a sha256 pinned in the Dockerfile, one per architecture. A changed upstream artifact fails the build rather than shipping quietly.

</details>

## Support

If unjxld saves you time, you can support ongoing maintenance on [GitHub Sponsors](https://github.com/sponsors/Booyaka101).

## Credits and licence

Dual-licensed under GNU AGPL-3.0-or-later ([LICENSE](LICENSE)) and a Commercial License.

Copyright (c) 2026 Christo Bosch (Booyaka101).

Previously published MIT releases remain available under MIT. Changes on `main` and future releases are licensed under AGPL-3.0-or-later unless covered by a commercial license.

For commercial licensing inquiries, contact `cbosch101@gmail.com`.

The conversion is [DNGLab](https://github.com/dnglab/dnglab) by Daniel Vogelbacher, LGPL-2.1-only, redistributed unmodified as its official `.deb`; its copyright file is at `/usr/share/doc/dnglab/copyright` in the image. JPEG XL decoding inside DNGLab is [jxl-oxide](https://github.com/tirr-c/jxl-oxide). Verification uses [LibRaw](https://www.libraw.org/) via Debian's `libraw-bin`.

If unjxld is useful to you, the project that deserves the star is DNGLab.
