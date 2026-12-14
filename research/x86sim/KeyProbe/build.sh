#!/bin/sh
# Reproducible build of KeyProbe.app (iOS Simulator, arm64, ad hoc signed)
# and of KeyProbe.tar.gz with its SHA-256 checksum.
#
# Usage: ./build.sh [OUT_DIR]      default OUT_DIR is ./out next to this script
#
# Needs only Xcode command-line tools. No simulator or device is touched.
# Same inputs and same toolchain give byte-identical KeyProbe.tar.gz.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${1:-$HERE/out}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)

MIN_IOS=15.0
BUNDLE_ID=org.ashnazg.x86probe
FIXED_MTIME=202601010000.00   # every packaged file gets this mtime

export COPYFILE_DISABLE=1 LC_ALL=C TZ=UTC

SDK_PATH=$(xcrun --sdk iphonesimulator --show-sdk-path)
STAGE=$OUT/stage

rm -rf "$STAGE" "$OUT/KeyProbe.app" "$OUT/KeyProbe.tar.gz" \
       "$OUT/KeyProbe.tar.gz.sha256" "$OUT/BUILD-FACTS.txt"
mkdir -p "$STAGE/KeyProbe/src"
cp "$HERE/src/main.m" "$HERE/src/Info.plist" "$STAGE/KeyProbe/src/"
cp "$HERE/build.sh" "$STAGE/KeyProbe/"

# 1. Compile for the arm64 iOS Simulator.
APP=$STAGE/KeyProbe/KeyProbe.app
mkdir -p "$APP"
xcrun --sdk iphonesimulator clang \
    -target "arm64-apple-ios${MIN_IOS}-simulator" \
    -isysroot "$SDK_PATH" \
    -fobjc-arc -O2 -Wall -Werror \
    -framework Foundation -framework UIKit -framework Security \
    -o "$APP/KeyProbe" "$HERE/src/main.m"

# 2. Bundle files.
cp "$HERE/src/Info.plist" "$APP/Info.plist"
plutil -lint "$APP/Info.plist" >/dev/null
printf 'APPL????' > "$APP/PkgInfo"

# 3. Ad hoc signature for the simulator (no team, no provisioning profile).
xcrun codesign --force --sign - --identifier "$BUNDLE_ID" --timestamp=none "$APP"

# 4. Package: fixed mtimes, sorted members, root owner, no xattrs, gzip without name/time.
find "$STAGE/KeyProbe" -exec touch -h -t "$FIXED_MTIME" {} +
(cd "$STAGE" && find KeyProbe ! -type d | LC_ALL=C sort) > "$STAGE/members.txt"
(cd "$STAGE" && tar --no-xattrs --no-mac-metadata --uid 0 --gid 0 \
    --uname root --gname wheel -cf - -T members.txt) \
    | gzip -n -9 > "$OUT/KeyProbe.tar.gz"

cp -pR "$APP" "$OUT/KeyProbe.app"
rm -rf "$STAGE"

# 5. Checksum (relative file name, so `shasum -c` works from OUT_DIR).
(cd "$OUT" && shasum -a 256 KeyProbe.tar.gz > KeyProbe.tar.gz.sha256)

# 6. Verify. Any failure stops the build here.
BIN=$OUT/KeyProbe.app/KeyProbe
xcrun codesign --verify --strict --verbose=2 "$OUT/KeyProbe.app"

# 7. Facts report (absolute OUT path replaced with <out>).
{
    echo "== toolchain"
    xcrun --sdk iphonesimulator clang --version | head -1
    echo "sdk $(xcrun --sdk iphonesimulator --show-sdk-version)"
    echo "== lipo"
    xcrun lipo -info "$BIN"
    echo "== vtool"
    xcrun vtool -show-build "$BIN"
    echo "== codesign"
    xcrun codesign -dvvv "$OUT/KeyProbe.app" 2>&1
    echo "entitlements:"
    xcrun codesign -d --entitlements - "$OUT/KeyProbe.app" 2>&1 || true
    echo "== verify"
    xcrun codesign --verify --strict --verbose=2 "$OUT/KeyProbe.app" 2>&1
    echo "verify exit 0"
    echo "== binary sha256"
    (cd "$OUT/KeyProbe.app" && shasum -a 256 KeyProbe)
    echo "== tarball members"
    tar -tzf "$OUT/KeyProbe.tar.gz"
    echo "== tarball sha256"
    cat "$OUT/KeyProbe.tar.gz.sha256"
} 2>&1 | sed "s#$OUT#<out>#g" > "$OUT/BUILD-FACTS.txt"

cat "$OUT/BUILD-FACTS.txt"
