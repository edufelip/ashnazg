# Android ABI size estimate

`scripts/android_abi_estimate.py` reads ZIP central-directory metadata without
extracting or executing an APK. For each `lib/<abi>/*.so` group it sums the
compressed payloads and estimates a single-ABI output as:

```
estimated = universal APK bytes - all native compressed payloads
            + selected ABI compressed payloads
```

The retained portion includes resources, Java/Kotlin bytecode, assets,
alignment and signing effects. Consequently every result is marked
`comparison_status: "estimate_only"` and `native_cap_is_proof: false`. A
missing ABI has a `null` estimate; that is unknown, not zero.

The plan records a separate local Meer DEV observation: a 301.97 MiB universal
APK (SHA-256 prefix `124bea55f2e4`) with four ABIs and 30 native libraries per
ABI yielded an ARM64 estimate of 112.93 MiB and an x86_64 estimate of 115.48
MiB. The source artifact must be re-hashed before using those numbers; they do
not establish installation or runtime compatibility.

## Signed output check

The [x86_64 receipt](evidence/2026-12-21-waves/signed-abi.json) compares the
pinned universal DEV APK with an offline `:app:assembleDevDebug` build using
`-PreactNativeArchitectures=x86_64`. The source was an isolated export of
`apps/mobile` at Meer revision `a02995896f4b411d6b4f19b16fea9dbfcdec77d4`,
using the installed dependency tree. The first packaging attempt failed and
the same command succeeded on retry with `--stacktrace`. The cause of that
first failure is unknown. No source changes were needed.

```sh
python3 -B -m scripts.android_signed_abi "$UNIVERSAL_APK" "$SIGNED_APK" \
  --abi x86_64 --original-sha256 "$PINNED_UNIVERSAL_SHA256" \
  --ashnazg target/release/ashnazg --apksigner "$APKSIGNER"
```

The signed APK was 120,320,666 bytes, 769,259 below the estimate. The tool
compares signing certificates, application identity, ABI and native library
names and rechecks the files before returning. The candidate fits the
134,217,728-byte cap. There is no size-based reason to add a streaming
installer for this build. An emulator installation via ADB and an Ashnazg
native installation remain separate acceptance tests.
