#!/usr/bin/env bash
# Build the Rust host and the Android APKs at the same time for a CI job that drives an x86_64 guest.
# Usage: ci_build_all.sh <agent-android Gradle task>...
set -euo pipefail

(( $# > 0 )) || { echo 'usage: ci_build_all.sh <agent-android Gradle task>...' >&2; exit 2; }

cargo_log=$(mktemp "${TMPDIR:-/tmp}/ashnazg-cargo-build.XXXXXXXX")
cargo build --release --locked > "$cargo_log" 2>&1 &
cargo_pid=$!

android_status=0
{
  python3 scripts/ci_gradle.py --workdir agent-android -- "$@" &&
    # The guest is x86_64. Quality's Android job still compiles the arm64 libraries.
    python3 scripts/ci_gradle.py --workdir fixtures -- \
      :compose:assembleDebug :reactnative:assembleDebug -PreactNativeArchitectures=x86_64
} || android_status=$?

# Always wait, so a failure on one side never hides the other side's result.
cargo_status=0
wait "$cargo_pid" || cargo_status=$?
echo '--- cargo build --release --locked ---'
cat "$cargo_log"
rm -f -- "$cargo_log"

printf 'android build exit=%s, cargo build exit=%s\n' "$android_status" "$cargo_status"
(( android_status == 0 && cargo_status == 0 ))
