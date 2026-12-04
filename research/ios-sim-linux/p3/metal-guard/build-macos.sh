#!/bin/sh
# Build SimMetalGuard.dylib for the iOS Simulator: x86_64, deployment target 13.0.
#
#   ./build-macos.sh
#
# Links Foundation + libobjc + libSystem only. Metal, MetalKit and QuartzCore are
# resolved by name at runtime (dlsym / objc_getClass), so DYLD_INSERT_LIBRARIES
# is safe in a daemon that never links them.
#
# macOS uses xcrun + the platform ld64. Linux uses the cross toolchain in
# ~/.local/opt/ios-cross (clang 21 + Rust's ld64.lld + an iPhoneSimulator.sdk),
# the same recipe as p3/inspector/build-macos.sh. Override with IOS_SDK, IOS_CC
# and LD64_LLD.
set -eu
cd "$(dirname "$0")"

target=x86_64-apple-ios13.0-simulator
output=build/SimMetalGuard.dylib
mkdir -p build

if command -v xcrun >/dev/null 2>&1; then
  sdk=$(xcrun --sdk iphonesimulator --show-sdk-path)
  xcrun --sdk iphonesimulator clang -target "$target" -isysroot "$sdk" \
    -fobjc-arc -Wall -Wextra -Werror -dynamiclib \
    -framework Foundation -lobjc -lSystem \
    -install_name @rpath/SimMetalGuard.dylib \
    SimMetalGuard.m -o "$output"
  codesign --force --sign - --timestamp=none "$output"
else
  : "${IOS_SDK:=$HOME/.local/opt/ios-cross/sdk/iPhoneSimulator.sdk}"
  : "${IOS_CC:=$HOME/.local/opt/ios-cross/swift-6.4.2-RELEASE-ubuntu26.04/usr/bin/clang}"
  : "${LD64_LLD:=$HOME/.rustup/toolchains/1.100.0-x86_64-unknown-linux-gnu/lib/rustlib/x86_64-unknown-linux-gnu/bin/gcc-ld/ld64.lld}"
  # -nostdlib: the Linux toolchain ships no Darwin compiler-rt; libSystem.tbd
  # from the SDK supplies the C runtime.
  "$IOS_CC" -target "$target" -isysroot "$IOS_SDK" \
    -fobjc-arc -Wall -Wextra -Werror -dynamiclib -nostdlib -fuse-ld=lld --ld-path="$LD64_LLD" \
    -lSystem -framework Foundation -lobjc \
    -install_name @rpath/SimMetalGuard.dylib \
    SimMetalGuard.m -o "$output"
fi

if command -v rcodesign >/dev/null 2>&1; then
  rcodesign sign "$output"
elif [ -x "$HOME/.local/opt/ios-cross/apple-codesign-0.29.0-x86_64-unknown-linux-musl/rcodesign" ]; then
  "$HOME/.local/opt/ios-cross/apple-codesign-0.29.0-x86_64-unknown-linux-musl/rcodesign" sign "$output"
fi

cp "$output" ./SimMetalGuard.dylib
file "$output"
shasum -a 256 "$output"
