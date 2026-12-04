#!/usr/bin/env bash
# build.sh: compile netprobe.m as an x86_64 iOS-simulator binary with clang-21 and link it with
# Darling's ld64 against the iOS 26.5 RuntimeRoot. Same pipeline as p2/mk-timer-probe/probe-ios
# and a5/*/tools/build-probe.sh. Output: build/netprobe-ios
set -eu
R="${R:-$(cd "$(dirname "$0")/../.." && pwd)}"
W=$R/p3/net-probe
SDK=$R/a3/upstream/darling-09c2b834dd69a5a7faedfe7da2bcb2e1648ec89b/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk/usr/include
RT=$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot
STUB=$R/a5/sfb-null/pc/stubs/libSystem.B.dylib
LAUNCHER=$R/a3/local-darling/bin/darling
LD=$R/a3/local-darling/libexec/darling/Library/Developer/DarlingCLT/usr/bin/ld
mkdir -p "$W/build" "$W/tmp" /mnt/nvme-work/ios-sim-linux-tmp/p3
cd "$W"
clang-21 -x objective-c -target x86_64-apple-ios26.5-simulator -fblocks -O1 -g -Wall \
  -Wno-undef-prefix -Wno-unused-function -isystem "$SDK" -c netprobe.m -o build/netprobe.o
echo "compile ok: build/netprobe.o"
P=$(mktemp -d /mnt/nvme-work/ios-sim-linux-tmp/p3/netprobe-ld-XXXXXX)
set +e
timeout --kill-after=3s 120s env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$P" DARLING_ROOTLESS=1 \
  TMPDIR="$W/tmp" "$LAUNCHER" exec "$LD" -arch x86_64 -platform_version ios-simulator 26.5 26.5 \
  -syslibroot "$RT" -undefined dynamic_lookup -e _main -headerpad 0x4000 \
  -o "$W/build/netprobe-ios" "$W/build/netprobe.o" "$STUB" \
  </dev/null > build/netprobe-ios.link.log 2>&1
lk=$?
timeout --kill-after=3s 20s env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$P" DARLING_ROOTLESS=1 \
  "$LAUNCHER" shutdown </dev/null >/dev/null 2>&1
rm -rf "$P" "$P.workdir"
set -e
echo "link exit=$lk"
cat build/netprobe-ios.link.log
[ "$lk" -eq 0 ] || exit 1
sha256sum build/netprobe-ios | tee build/netprobe-ios.sha256
