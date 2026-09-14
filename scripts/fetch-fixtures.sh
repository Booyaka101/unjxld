#!/usr/bin/env bash
# Download the real DNGs the end-to-end tests need.
#
# Nothing here is committed or baked into the image. The pixls.us file is CC0 and may be
# redistributed; the ExpertRAW mirror samples may not, so they stay a download.
#
#   scripts/fetch-fixtures.sh [destination]     default: tests/fixtures
#
# Set UNJXLD_FIXTURES to point the test suite somewhere else.

set -euo pipefail

DEST="${1:-${UNJXLD_FIXTURES:-tests/fixtures}}"
CONNECT_TIMEOUT="${CONNECT_TIMEOUT:-30}"
# The tnonline mirror is slow and these are 20-70 MB files, so the cap is generous.
MAX_TIME="${MAX_TIME:-1800}"

# name|expected bytes|url
FIXTURES=(
  "jxl_s24ultra.dng|66671237|https://mirrors.tnonline.net/misc/ExpertRAW/20251005_142222.dng"
  "jxl_s24ultra_small.dng|22467374|https://mirrors.tnonline.net/misc/ExpertRAW/20251005_142149.dng"
  "cc0_s23ultra.dng|31311854|https://raw.pixls.us/data/Samsung/Galaxy%20S23%20Ultra/20230817_120455.dng"
)

if ! command -v curl >/dev/null 2>&1; then
  echo "fetch-fixtures: curl is required" >&2
  exit 1
fi

mkdir -p "$DEST"
failed=0
got=0

for entry in "${FIXTURES[@]}"; do
  IFS='|' read -r name want url <<<"$entry"
  target="$DEST/$name"

  if [ -f "$target" ]; then
    have=$(wc -c <"$target" | tr -d ' ')
    if [ "$have" = "$want" ]; then
      echo "have    $name ($have bytes)"
      got=$((got + 1))
      continue
    fi
    echo "resize  $name: $have bytes on disk, expected $want, refetching"
    rm -f "$target"
  fi

  echo "fetch   $name <- $url"
  # curl's progress meter is a page of noise in a CI log.
  quiet=""
  [ -t 2 ] || quiet="--no-progress-meter"
  # -L because raw.pixls.us answers with a 301 first.
  if ! curl -fSL $quiet --connect-timeout "$CONNECT_TIMEOUT" --max-time "$MAX_TIME" \
       --retry 3 --retry-delay 5 --retry-connrefused \
       -o "$target.part" "$url"; then
    echo "FAILED  $name: download error" >&2
    rm -f "$target.part"
    failed=$((failed + 1))
    continue
  fi

  have=$(wc -c <"$target.part" | tr -d ' ')
  if [ "$have" != "$want" ]; then
    echo "FAILED  $name: got $have bytes, expected $want" >&2
    rm -f "$target.part"
    failed=$((failed + 1))
    continue
  fi

  mv "$target.part" "$target"
  echo "ok      $name ($have bytes)"
  got=$((got + 1))
done

echo
echo "$got/${#FIXTURES[@]} fixtures in $DEST"

if [ "$got" -eq 0 ]; then
  echo "no fixtures available; the end-to-end tests will skip" >&2
  exit 1
fi
if [ "$failed" -gt 0 ]; then
  echo "$failed fixture(s) could not be fetched; some end-to-end tests will skip" >&2
fi
exit 0
