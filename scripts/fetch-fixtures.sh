#!/usr/bin/env bash
# Download the real DNGs the end-to-end tests need.
#
# Nothing here is committed or baked into the image. The pixls.us file is CC0 and may be
# redistributed (and has a fallback asset in the fixtures-cc0-v1 prerelease); the ExpertRAW
# mirror samples may not, so they stay a download from their upstream mirror.
#
#   scripts/fetch-fixtures.sh [destination]     default: tests/fixtures
#
# Set UNJXLD_FIXTURES to point the test suite somewhere else.

set -euo pipefail

DEST="${1:-${UNJXLD_FIXTURES:-tests/fixtures}}"
CONNECT_TIMEOUT="${CONNECT_TIMEOUT:-30}"
# The tnonline mirror is slow and these are 20-70 MB files, so the cap is generous.
MAX_TIME="${MAX_TIME:-1800}"

# name|expected bytes|expected sha256|url|fallback url
FIXTURES=(
  "jxl_s24ultra.dng|66671237||https://mirrors.tnonline.net/misc/ExpertRAW/20251005_142222.dng|"
  "jxl_s24ultra_small.dng|22467374||https://mirrors.tnonline.net/misc/ExpertRAW/20251005_142149.dng|"
  "cc0_s23ultra.dng|31311854|4f9d1b085b328b6c7ae21437c4106889cb38d52fab604a786091bf5fe5ef3da4|https://raw.pixls.us/data/Samsung/Galaxy%20S23%20Ultra/20230817_120455.dng|https://github.com/Booyaka101/unjxld/releases/download/fixtures-cc0-v1/cc0_s23ultra.dng"
)

if ! command -v curl >/dev/null 2>&1; then
  echo "fetch-fixtures: curl is required" >&2
  exit 1
fi

if command -v sha256sum >/dev/null 2>&1; then
  sha256_of() { sha256sum "$1" | awk '{print $1}'; }
elif command -v shasum >/dev/null 2>&1; then
  sha256_of() { shasum -a 256 "$1" | awk '{print $1}'; }
else
  echo "fetch-fixtures: sha256sum or shasum is required" >&2
  exit 1
fi

verify_file() {
  local path="$1" name="$2" want="$3" want_sha="$4"
  local have have_sha
  have=$(wc -c <"$path" | tr -d ' ')
  if [ "$have" != "$want" ]; then
    echo "FAILED  $name: got $have bytes, expected $want" >&2
    return 1
  fi
  if [ -n "$want_sha" ]; then
    have_sha=$(sha256_of "$path")
    if [ "$have_sha" != "$want_sha" ]; then
      echo "FAILED  $name: got sha256 $have_sha, expected $want_sha" >&2
      return 1
    fi
  fi
  return 0
}

mkdir -p "$DEST"
failed=0
got=0

for entry in "${FIXTURES[@]}"; do
  IFS='|' read -r name want want_sha url fallback <<<"$entry"
  target="$DEST/$name"

  if [ -f "$target" ]; then
    if verify_file "$target" "$name" "$want" "$want_sha"; then
      echo "have    $name ($want bytes)"
      got=$((got + 1))
      continue
    fi
    echo "refetch $name: cached copy failed verification"
    rm -f "$target"
  fi

  candidates=("$url")
  [ -n "$fallback" ] && candidates+=("$fallback")

  # curl's progress meter is a page of noise in a CI log.
  quiet=""
  [ -t 2 ] || quiet="--no-progress-meter"

  fetched=0
  for candidate in "${candidates[@]}"; do
    echo "fetch   $name <- $candidate"
    # -L because raw.pixls.us answers with a 301 first and GitHub releases redirect to CDN.
    if ! curl -fSL $quiet --connect-timeout "$CONNECT_TIMEOUT" --max-time "$MAX_TIME" \
         --retry 3 --retry-delay 5 --retry-connrefused \
         -o "$target.part" "$candidate"; then
      echo "FAILED  $name: download error from $candidate" >&2
      rm -f "$target.part"
      continue
    fi

    if ! verify_file "$target.part" "$name" "$want" "$want_sha"; then
      rm -f "$target.part"
      continue
    fi

    mv "$target.part" "$target"
    echo "ok      $name ($want bytes)"
    got=$((got + 1))
    fetched=1
    break
  done

  if [ "$fetched" -eq 0 ]; then
    failed=$((failed + 1))
  fi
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
