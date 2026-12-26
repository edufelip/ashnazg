# Maestro report fixture

Two flows for the [Android fixture](../../agent-android/fixture): one passes and
one fails on purpose. The saved reports are in
[`examples/external/real`](../../examples/external/real), with versions, commands
and removed values in [`provenance.json`](../../examples/external/provenance.json).

Ran on 2026-12-24 with Maestro CLI 2.14.0 and an API 35 x86_64 emulator, with the
fixture APK already installed. iOS was not tried.

```sh
export MAESTRO_CLI_NO_ANALYTICS=1
maestro --device emulator-5590 test --no-ansi --format junit --output report.xml fixtures/maestro
```

This exits 1, because `counter-wrong-total` fails.

**Check which devices are attached first.** Maestro 2.14.0 always talks to the adb
server on port 5037. It ignores `ANDROID_ADB_SERVER_PORT`, so it can see every
device on that server, including a phone on USB. Always pass `--device`. The saved
run also kept Maestro in a network sandbox that could reach only a separate adb
server.
