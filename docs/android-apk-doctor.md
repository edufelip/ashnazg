# Offline Android APK doctor

`apk-doctor` inspects a local APK without ADB, a device, a runtime backend, a
repository request, or `ANDROID_SERIAL`. It opens one regular descriptor with
`O_NOFOLLOW`, bounds ZIP metadata and compiled-manifest decoding, streams the
SHA-256, and checks the descriptor identity before returning.

The inspection bound is 512 MiB. This is deliberately separate from the
legacy native installer limit of 128 MiB: an APK above 128 MiB is diagnosed and
explained, but `within_native_limit` is `false` and no installation is implied.
Malformed ZIPs, duplicate members, directories, symlinks, encrypted members,
unsafe paths, replacement during inspection, and malformed AXML are rejected.

The JSON report uses `execution: "offline"` and includes package identity,
version and SDK facts when resolvable, launcher candidates, required features,
native library paths/sizes, ABI coverage, SHA-256, byte count, warnings, and
the independent native-limit result. A successful report is structural
diagnostic evidence only; it does not prove signing, installation, native
loading, or an app journey.
