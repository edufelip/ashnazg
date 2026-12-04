#!/usr/bin/env bash
set -euo pipefail

here="$(cd -- "$(dirname -- "$0")" && pwd)"
out="${1:-$here/build}"
target="${SFB_TARGET:-iphonesimulator}"
mkdir -p "$out"

case "$target" in
  iphonesimulator)
    sdk_name=iphonesimulator
    sdk="$(xcrun --sdk "$sdk_name" --show-sdk-path)"
    triple="x86_64-apple-ios13.0-simulator"
    ;;
  macos)
    sdk_name=macosx
    sdk="$(xcrun --sdk "$sdk_name" --show-sdk-path)"
    triple="x86_64-apple-macos10.15"
    ;;
  *) echo "SFB_TARGET must be iphonesimulator or macos" >&2; exit 64 ;;
esac

xcrun --sdk "$sdk_name" clang \
  -target "$triple" -isysroot "$sdk" -O2 -fblocks -std=c11 \
  -dynamiclib -Wl,-undefined,dynamic_lookup \
  -framework CoreFoundation -framework IOSurface \
  "$here/sfb-live.c" -o "$out/SimFramebuffer"
file "$out/SimFramebuffer"
shasum -a 256 "$out/SimFramebuffer"
