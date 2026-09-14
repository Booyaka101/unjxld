# Build log

unjxld 0.1.0, built 2026-09-14. Status: complete and publish-ready. Nothing is stubbed,
nothing is mocked in the shipped image, and every number below was measured on this machine
against the real fixtures.

## Phase 0

Every external resource in the brief was fetched and checked before any code was written.
Verdict: not blocked, no cost barrier. See `PHASE0.md` for the table and for the four
places where the brief turned out to be wrong about the tools. The short version:

1. Debian bookworm's `raw-identify` always exits 0, so the verify gate parses its output.
2. `dnglab process-raw` writes TIFF, not JPEG. Rung 3 is a 16-bit TIFF.
3. Rung 3 is blown out for this camera, so it carries a blank-frame guard.
4. The primary raw IFD in a Samsung Expert RAW file is IFD0, not a SubIFD.

DNGLab does decode JPEG XL, so the primary path is rung 1 as the brief hoped. The fallback
plan in the brief ("if dnglab refuses DNG input, ship rung 3 as the primary path") was not
needed.

## The eight acceptance checks

All eight pass. Evidence is in the session transcript; the reproducible commands are below.

1. **Multi-arch build.** `docker buildx build --platform linux/amd64,linux/arm64` exits 0.
   `docker run --rm --entrypoint dnglab unjxld:0.1.0 --version` prints `dnglab 0.8.0`.
   arm64 was also run for real under QEMU: it converted `jxl_s24ultra_small.dng` to
   25125022 bytes, byte-for-byte the same output as amd64, and `raw-identify` on aarch64
   read it back as `RS=4000x3000`.
2. **Fixtures.** `scripts/fetch-fixtures.sh` pulls three real DNGs. `jxl_s24ultra.dng`
   (66671237 bytes) probes as Compression 52546 and `raw-identify` rejects it with
   `Unsupported file format or not RAW file`.
3. **It converts.** The fixture at `inbox/2025/10/20251005_142222.dng` reached the outbox
   inside the first scan. Probe before and after: compression 52546 to 7, 8152x6112 both
   sides, DateTimeOriginal and Make unchanged. `raw-identify` on the output gives
   `lossless_dng_load_raw() RS=8152x6112 Samsung/Galaxy S24 Ultra`.
4. **A second pass converts nothing.** Scan 2 reported `files: 3, deferred: 0` in 0.03 s
   with `unjxld_converted_total` still 2.
5. **A truncated file is quarantined.** Cut to 50%, it failed all three rungs with DNGLab's
   real EOF error, landed in `/quarantine` with a `.unjxld.txt` note, nothing reached the
   outbox, the daemon kept running and `unjxld_quarantined_total` was 1.
6. **Passthrough is byte-identical.** `ordinary.dng`, a DNG 1.6 file LibRaw already reads,
   copied through with sha256 `4f9d1b08...5ef3da4` on both sides.
7. **Metrics and health.** `/healthz` returns 200 `ok`, an unknown path returns 404, and
   `/metrics` exposes all five required metrics plus twelve more.
8. **Tests and the compat table.** The full suite passes in the image. The README
   compatibility table is written by `python -m unjxld.matrix`, and rerunning the
   measurement leaves the file byte-identical, which is what CI's
   `git diff --exit-code -- README.md` gate checks.

## Reproducing it

```bash
scripts/fetch-fixtures.sh
docker buildx build --load --target test -t unjxld:test .
docker run --rm -v "$PWD:/src" -w /src unjxld:test python3 -m pytest
```

Unit tests alone, no Docker and no fixtures:

```bash
python -m pytest --ignore=tests/test_e2e.py
```

## What we missed

Written as part of the final review pass. These are real limits, not hypotheticals.

- **We verify with LibRaw 0.20.2, the user's server may not.** `UNJXLD_ONLY_UNREADABLE`
  decides whether to convert by asking our bundled `raw-identify`. Immich ships LibRaw
  0.21.x. A file our LibRaw rejects but theirs accepts gets converted unnecessarily, which
  is harmless, and the reverse case cannot happen because 0.21 reads a strict superset.
  Documented rather than solved; solving it properly means asking the photo server, which
  the brief puts out of scope.
- **Only Samsung Expert RAW was measured.** Adobe's "Enhanced" DNGs use JPEG XL too, and
  the code path is identical because the probe keys on Compression 52546 rather than on the
  camera. We have no Adobe fixture and no paid Adobe product to make one, so that row of
  the compat table is genuinely absent rather than quietly assumed.
- **The quarantine folder is not rescanned on its own.** Quarantining moves the original
  out of the inbox, so the retry-after-upgrade logic only fires if the file is put back, or
  if the inbox was read-only and the file never left. Found during the review pass, where
  the README had claimed the retry without that condition. Now stated honestly in both
  places rather than papered over with a folder walk nobody asked for.
- **The content key could collide.** Size plus sha256 of the first and last MiB. Two
  distinct raws that share all three are not something we can construct, but it is not a
  full-file hash and the README says so.
- **`--crop best` tolerance.** DNGLab may crop a few pixels. The verify gate allows up to
  10% and asserts the dimensions otherwise. A converter that silently cropped 5% would pass.
- **Nothing removes an outbox file when its original is deleted.** Deliberate: the outbox is
  what the photo server indexes, and deleting from under it would lose the photo.
- **No webhook or notification on quarantine.** `unjxld_quarantined_total` is the hook, and
  the README says to alert on it.

## What is missing, and what we built because of it

Also part of the final review pass. Three of these were cheap and clearly right, so they
are in 0.1.0:

- **One daemon per state directory.** Two containers on the same volume used to race on the
  ledger and the outbox. Now the second one takes an `flock` on `state/unjxld.lock`, fails
  to get it, and exits 1 naming the file. Built.
- **The stat cache grew forever.** One dead row per photo that ever passed through. Now
  pruned at the end of every complete scan. Built.
- **No way to see which rung is winning.** The flat counters cannot distinguish a healthy
  inbox from one quietly falling through to the salvage rung. Added
  `unjxld_rung_total{rung=...}`. Built.

Deliberately not built for 0.1.0:

- **Include and exclude globs for the scan.** Real want, but the right shape is unclear
  (camera model? path? size?) and guessing it wrong is worse than not having it.
- **A histogram of convert durations.** `unjxld_convert_seconds_total` over
  `unjxld_converted_total` gives the mean, which is enough to notice a regression. A proper
  histogram needs bucket support in the exposition layer for one metric.
- **Parallel rungs.** The ladder is sequential on purpose. Rung 2 only runs when rung 1
  failed, and rung 1 almost always wins, so speculative work would be wasted almost always.
- **Anything that writes to a photo server.** Out of scope in the brief and the right call.
  A sidecar that only writes files cannot corrupt someone's library.
