# Linux ReDroid backend

The container backend is an additional Linux acceptance lane. The existing Android emulator lane remains in `.github/workflows/quality.yml`; ReDroid does not replace it.

## Requirements

- Linux x86_64 or ARM64 with a local Unix-socket Docker daemon, the Docker Buildx plugin, and a Binder-capable host kernel. The hosted acceptance lane initially validates x86_64; ARM64 still needs its own runtime proof.
- Python 3.10 or newer, Android `adb` platform tools, and permission to access the Binder device nodes.
- The action caller must build the Ashnazg host and Android agent/fixture APKs before invoking the action.
- A command may use project scripts and artifacts in the caller's workspace. It runs only after the container is ready and receives the selected guest as `ANDROID_SERIAL`.

The action inputs are `command` (required multiline shell), `output-directory` (`artifacts/redroid`), `adb-port` (`5555`), and `boot-timeout` (`180` seconds). Port and timeout are range checked; the output directory cannot be empty, the filesystem root, or contain parent-directory path components. Input values are passed to the supervisor as distinct arguments. The command is intentionally interpreted by Bash and stored in a mode-0600 owned temporary file, removed on ordinary exit, failure, or handled signal.

On Linux x86_64 with kernel Binderfs support, `binder-bootstrap` accepts the
path to a trusted static launcher built from this checkout. The Action selects
the pinned Android 15 64-bit-only image and creates the Binder devices inside
its owned guest. The caller supplies local Docker access and the executable
described in the [development session guide](ubuntu-development.md#use-the-published-linux-package).
The `binder-bootstrap` and `image-provenance` inputs are mutually exclusive.

## Security and ownership

Only the explicit command input is executed as shell code. The action does not interpolate paths or numeric inputs into shell source. The supervisor is responsible for uniquely identifying and cleaning up only its own container and forwarding resources; it must not clean up foreign containers, devices, or host resources. ADB is expected to bind to host loopback. The workflow grants `contents: read`, pins every referenced GitHub Action to a commit, and uses only disposable hosted runners for its Binder probe. It may load the available `binder_linux` module and mounts a uniquely named Binderfs fixture on the disposable runner. Missing Binder character devices are allocated through the kernel Binderfs ioctl, with owned aliases and an always-run cleanup step. It never replaces foreign nodes, unloads a shared module, installs kernels, restarts Docker, or changes the runner image. The reusable Action itself still requires the caller to supply a Binder-capable host; CI provisioning is explicitly restricted to disposable GitHub runners.

## Provenance and validation

The supervisor writes a JSON receipt under the requested output directory. Bounded device/container diagnostics are collected only with explicit `ASHNAZG_CI_DIAGNOSTICS=1`; the disposable CI lane opts in. Child output goes to the caller's terminal or CI log. The boot timeout is independent of the command deadline (2400 seconds by default). Direct CLI callers may set `--command-timeout`; zero explicitly permits a persistent service, and is not the default for CI acceptance. Owned child process groups, ADB connections, containers and anonymous data volumes are cleaned on failure and handled signals; a cleanup failure makes an otherwise successful run fail. The workflow also retains source and runner metadata, Binder probe output, integration receipts and images, benchmark samples, the built host, and APKs even when the job fails. Pull requests check out the exact PR head SHA; pushes check out the triggering commit. Missing Binder support is a failure, not a skipped lane. The integration command runs the existing complete project integration runner with real Compose and React Native fixtures. The benchmark uses ten iterations across its ten measured paths (100 samples total); existing assertions are unchanged.

The default Android 15 source is the immutable upstream image index `redroid/redroid@sha256:81889852444606824d33eb0232fa5813bce3f0993afe871785120af0d7c991ad`. The plan's expected platform manifests are amd64 `sha256:25879821f13ffd38d5d6047d832379b96cf72ec520508b45036dca25cdc3737f` and arm64 `sha256:b21c57533662275928832602f7c09b83cb198aa9b271135ae49d978857d6795f`. The runtime must verify the resolved platform digest and record it in its receipt. When Docker already holds the image under the pinned index digest for the right architecture, the supervisor takes the platform digest from this pinned pair and does not contact the registry, so a later start works offline; the receipt records `image_identity` as `local-digest`, otherwise as `registry-index`. A tag alone is never enough. The GitHub lane is x86_64 only.

ReDroid is a third-party project. Review the [upstream documentation and third-party license notices](https://github.com/remote-android/redroid-doc/blob/master/README.md), [container source](https://github.com/remote-android/redroid), and [published image](https://hub.docker.com/r/redroid/redroid). The default remains the pinned upstream image. A caller may explicitly opt into a local derived image by passing `redroid.py run --image-provenance <descriptor.json>`; the descriptor is produced by `scripts/build_android_image.py`. The supervisor requires recipe version `0.2.0`, a clean checkout at the descriptor's exact source SHA, the known pinned base and platform digest, matching APK provenance labels, a local Unix-socket Docker daemon, and a fresh inspect matching the descriptor image ID. It launches by immutable local image ID, never by the descriptor's tag. Derived image defaults carry 720×1280, 320 dpi, guest GPU, memfd, and 60 fps; this static profile makes no dynamic governor claim.

For a derived image with baked-in agent and fixture APKs, run `scripts/integration.py --preinstalled-agent`. Before instrumentation starts, this mode requires both expected packages to resolve to `/system`, `/product`, or `/system_ext` APK paths and pulls those bytes to compare SHA-256 against the current build outputs. It then starts the harness with `install=False`. Without the flag, the existing install path and MCP `app_install` assertions remain in effect. Neither provenance nor these checks establish successful boot or performance; those still require a real hosted receipt and measured runtime evidence.
