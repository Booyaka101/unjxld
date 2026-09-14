# Phase 0: external resource verification

Run 2026-09-14. Verdict: **NOT BLOCKED**. Every resource the brief depends on exists and
says what the brief claims. Four things the brief got wrong are recorded below; all were
found by running the real tools against the real fixture, and all are handled in the build.

## Verified

| Resource | Checked | Result |
|---|---|---|
| `github.com/dnglab/dnglab` releases/tags/v0.8.0 | GitHub API | HTTP 200, published 2026-08-30, not a draft/prerelease. Assets `dnglab_0.8.0-1_amd64.deb` (3265572 B) and `dnglab_0.8.0-1_arm64.deb` (3202708 B) present. |
| .deb sha256 | downloaded both, `sha256sum` | amd64 `8d21eebd…d1c1`, arm64 `5cf649d5…c57f6`. Sizes match the API byte counts exactly. Pinned in the Dockerfile. |
| .deb dependencies | `dpkg-deb -I` | `Depends: libc6 (>= 2.34)` only. bookworm ships 2.36. No runtime deps to chase. |
| `rawler/src/decoders/mod.rs` @ v0.8.0 | raw.githubusercontent | `"DNG"` is in `SUPPORTED_FILES_EXT` (29 entries) and the probe does `if tiff.has_entry(DngTag::DNGVersion) { DngDecoder::new(…) }`. DNG is a first-class input. |
| `bin/dnglab/dnglab-lib/src/convert.rs` @ v0.8.0 | raw.githubusercontent | `-r` recursive; output derived via `output.with_file_name(format!("{}.dng", stem))`; the `_1` suffix comes from a `claimed` set that is **per-run only** and never consults the filesystem, so one input + one explicit output path can never produce a suffix. |
| `rawler/Cargo.toml` @ v0.8.0 | raw.githubusercontent | `jxl-oxide = "0.12.2"` (caret range). Release notes record "Bump jxl-oxide from 0.12.2 to 0.12.6", so the shipped minor is 0.12.x. Pure Rust, no libjxl C linkage, no Adobe DNG SDK. |
| `-c` values | `bin/dnglab/dnglab-lib/src/app.rs` + `rawler/src/dng/mod.rs` | `DngCompression` ValueEnum is exactly `lossless` and `uncompressed`. `--embed-raw` takes a bool **value** (`--embed-raw false`), default true. `-f` is `--override`. |
| darktable 5.4.1 release note | darktable.org | "Missing Compression Mode Support … **DNG 1.7 using JPEG XL (Adobe enhanced, Samsung Expert RAW)**". The gap is real and upstream-stated. |
| LibRaw 0.22.0 news | libraw.org | "DNG 1.7 (including JPEG-XL compression) support **via Adobe DNG SDK 1.7.x integration**" and `get_decoder_info()` returns `LIBRAW_DECODER_UNSUPPORTED_FORMAT` without the SDK. |
| Immich external libraries | docs.immich.app | Libraries scan a filesystem path recursively. No API, no token, no DB write needed to publish into one. |
| ExpertRAW mirror | mirrors.tnonline.net | Index HTTP 200, no login. `20251005_142222.dng` Content-Length **66671237**. Sidecar exif confirms `Compression : JPEG XL`, `DNG Version : 1.7.0.0`, `Galaxy S24 Ultra`, `8152 x 6112`, `Bits Per Sample : 14 14 14`, `Date/Time Original : 2025:10:05 14:22:23`. |
| raw.pixls.us Samsung | raw.pixls.us | Index HTTP 200. Newest Samsung phone dir is `Galaxy S23 Ultra/` holding `20230817_120455.dng` (31311854 B) and `20231214_130645.dng`. No S24/S25. Confirms it is the passthrough fixture, not a JXL source. Serves a 301 first, so fetches need `-L`. |

## Cost model

Nothing here costs money and nothing needs an account. dnglab is a public GitHub release,
LibRaw is in Debian main, both fixture hosts are open HTTP. Publishing to GHCR is the
owner's step and uses the repo's own `GITHUB_TOKEN`. No paid API, no trial, no card.

## Four corrections to the brief, each measured

1. **`raw-identify` always exits 0.** Debian bookworm ships `libraw-bin` **0.20.2-2.1+deb12u2**
   (not 0.22). Its `raw-identify` prints `Cannot decode <file>: Unsupported file format or
   not RAW file` and still returns 0. Same for a file that does not exist (`Input/output
   error`) and for 1 kB of `/dev/urandom`. The brief's "raw-identify exits 0 / exits
   non-zero" gate is therefore not implementable as written. `verify.py` parses the output
   instead: a success is the single `-u -f` line carrying `RS=<w>x<h>`, and any `Cannot
   decode` is a failure.

2. **`process-raw` writes TIFF, not JPEG.** `process_raw.rs` does `output.set_extension("tif")`
   unconditionally. Rung 3 is a 16-bit RGB LZW TIFF. Shipped as such and documented.

3. **Rung 3 is blown out for this camera.** `process-raw` on the S24 Ultra fixture warns
   `Blacklevel (12) and Whitelevel (3) count mismatch, skipping correction` and produces a
   237 kB LZW TIFF for an 8152x6112x3x16-bit image. Sampling `dnglab analyze --full-pixel`
   gives min 13904, **max 65535, mean 65534.3**. The image is essentially solid white.
   Rung 3 therefore carries a blank-output guard so a white rectangle is never published as
   a salvage.

4. **The primary raw IFD is IFD0, not a SubIFD.** In the Samsung Expert RAW file, IFD0 is
   `NewSubfileType 0` / `Compression 52546` / 8152x6112 / Linear Raw, and the SubIFD holds a
   full-size **YCbCr JPEG preview** at `NewSubfileType 1`. That is inverted from the classic
   layout (which dnglab's own output uses: IFD0 a 160x120 thumbnail, SubIFD the raw). So
   `dngprobe` scores IFD0 and every SubIFD together, prefers `NewSubfileType == 0`, and falls
   back to the largest by pixel count.

## The headline measurement

dnglab's round trip is **bit-exact**, proven with dnglab's own raw checksum:

    input       8dc36b7ad5a7599cd35d2132b709f660
    lossless    8dc36b7ad5a7599cd35d2132b709f660
    uncompressed 8dc36b7ad5a7599cd35d2132b709f660

66671237 B in, 72542994 B out, 2.34 s, and LibRaw 0.20.2 reads the result as
`lossless_dng_load_raw() RS=8152x6112 Samsung/Galaxy S24 Ultra`.
