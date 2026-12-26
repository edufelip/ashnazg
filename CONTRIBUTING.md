# Contributing to Ashnazg

Thanks for helping improve Ashnazg. Keep changes small enough to review, open a
pull request for code or documentation changes, and include the checks that you
ran. The current checkout is the `0.4.0` source line. Check [the release guide](docs/releases.md) for published versions.

## Scope and platform status

Ashnazg's primary control path is an authenticated Android UiAutomation agent.

- External Android devices and emulators on Linux or macOS are supported for
  Android 14/API 34 and newer. The caller owns the device, ADB setup, selected
  `ANDROID_SERIAL`, and the agent token.
- The experimental native VM requires the packaged Apple Silicon macOS
  release. Its binaries are ad-hoc signed and lack Developer ID signatures
  and notarization.
- The macOS iOS fixture and external-app bridge are separate experimental
  macOS-only paths that require Xcode and an installed simulator runtime.
- `linux-sim`/`x86sim` on Linux x86_64, the ReDroid pool, and HWC image work are
  opt-in experimental or host-dependent paths. They require their own runtime,
  host admission, and evidence. They do not establish general iOS, Android, or
  app compatibility.

Do not turn a fixture result, offline check, hosted CI run, or benchmark into a
claim about every app, device, operating-system version, or host architecture.
In particular, this project does not promise zero-copy capture, universal
Compose/React Native compatibility, a custom VSync governor, or a performance
target that is not present in a retained measurement.

## Before opening a pull request

1. Read the relevant component guide and the protocol/API documentation.
2. Work from a branch based on the current `main` and keep unrelated changes
   out of the pull request.
3. Use synthetic fixtures and disposable devices. Never use a personal app,
   production account, customer data, or a real credential in a test.
4. Add a focused regression test for behavior changes, including failure and
   cleanup paths. Update documentation when a command, support boundary, or
   evidence limitation changes.
5. Describe the exact host/device setup, source revision, and commands in the
   pull request. Keep raw evidence private unless it has been reviewed and
   redacted.

## Development prerequisites

The checked-in toolchain and CI currently use the following.

- Rust `1.100.0` with `rustfmt` and `clippy` (see `rust-toolchain.toml`).
- Java 17 and Android SDK/platform-tools with SDK platform 35.
- Python 3.10 or newer.
- Node `24.15.0`/npm for the React Native framework fixture.

Use `Cargo.lock` and the fixture lockfiles. Do not update a dependency or a
third-party action pin just to make an unrelated check pass.

## Validation

Run the narrowest relevant checks locally, then run the complete checks for a
release-facing change.

```sh
make harness-unit
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
(cd agent-android && ./gradlew test lint assembleDebug)
(cd fixtures/reactnative && npm ci --no-audit --no-fund)
(cd fixtures && ./gradlew :compose:assembleDebug :reactnative:assembleDebug)
```

`make quality` covers the local unit, Rust, Android, and framework build
targets. It does not replace real-device integration or benchmark evidence.
Those checks need an explicitly owned disposable Android target.

```sh
export ASHNAZG_BIN="$PWD/target/release/ashnazg"
python3 scripts/integration.py --framework-fixtures \
  --output artifacts/integration.json --artifacts artifacts/integration
python3 scripts/benchmark.py --iterations 10 --output artifacts/benchmark.json
```

Set `ANDROID_SERIAL` when more than one device is online. A build or unit test
does not prove that an Android integration flow works. A fixture pass does not
prove compatibility with another app or platform. Keep failed benchmark
samples as failures, report setup separately from operation timing, and retain
the host/device metadata needed to interpret the result.

For platform-specific changes, also use the documented checks.

- `swift test --package-path platform/macos` for the Apple Silicon helper.
- the `xcodebuild` commands in `platform/ios/README.md` for the macOS iOS
  fixture.
- the explicitly authorized, private setup in `research/x86sim/` for the Linux
  iOS experiment. Do not add runtimes, apps, credentials, or device data to
  this repository.

## Device ownership and cleanup

UiAutomation is exclusive. Stop your own competing Maestro, Appium,
agent-device, or instrumentation session before starting Ashnazg. Never terminate or
take over somebody else's runner. Use a dedicated disposable emulator or test
device. The integration runner may install only its own fixtures and may create
only its own port forward. It must fail rather than replace an existing forward
or clean up another process's resources.

Keep MCP stdout protocol-clean. Keep tokens out of logs, screenshots, receipts,
issue reports, and pull requests. Use subprocess argument arrays rather than
shell interpolation, and make timeout, disconnect, retry, and cleanup behavior
explicit. A mutating operation must not be silently retried after an uncertain
disconnect.

## Pull request checklist

- [ ] The change is limited to the stated purpose and contains no secrets or
      private app data.
- [ ] Focused tests cover the changed behavior and relevant failure paths.
- [ ] Formatting, lint, build, and integration results are reported separately.
- [ ] Platform and evidence claims are scoped to the host/device actually used.
- [ ] Documentation and issue-facing instructions match the current behavior.
