# Signed-out iOS canaries

The four profiles use a private arm64 iOS Simulator DEV build and fresh Hermes bytecode. Keep the runtime, app, signing material and device evidence on the authorized host. No app login, outbound email, password reset or SMS is part of these tests.

| Profile | Expected signed-out journey |
| --- | --- |
| housegains | Choose the sticker theme, open email recovery and return to sign-in |
| mychampions | Open password recovery and return to sign-in |
| comradia | Open phone entry from Welcome and return |
| easypolitics | Open methodology, open Sources and close the sheet |

## Local verification

Use the host setup in [README](README.md), a fresh CLI installation from this revision and a private directory with mode 0700. Each fixture needs an embedded release Hermes bundle, the registered DEV identifier, UIKit scene support and OTA updates disabled. A Mac builds the fixture from a known source commit. Verify its archive checksum before extraction. Any native dependency, iOS project, build plugin or app config change requires a new fixture and a matching dependency installation.

Install the project's frozen dependencies at the base revision in a dedicated checkout. Set ASHNAZG_X86SIM_PREFIX to the installed CLI directory, X86SIM_TRIAL_ROOT to the existing private runtime root, and put Node 24 on PATH. From the installed share/ashnazg/x86sim directory, use full paths and commit IDs.

```bash
./export-isolated.sh "$profile" "$repo" "$base" "$head" "$fresh"
python3 profile_batch.py "$profile" "$fixture" "$fresh/build/output" "$evidence" --count 1
```

The exporter uses Bubblewrap with no network, a clean environment, a temporary home, the committed application tree and read-only dependencies. The trial signs a private copy, pins the executable and Hermes hashes, checks navigation by accessibility ID and verifies device removal. Inspect results/verdict.json for the batch decision. Every invocation needs a fresh evidence directory. Run 50 and then a separate 300 fresh devices per profile on the same build before considering a required check. Keep failed attempts and investigate them. Every trial releases the device lock, including when a batch fails.

## Advisory GitHub Actions

Use profile_ci.py as a periodic, single-owner user service on the private Linux host. It requires authenticated gh access to read Actions runs and source and post commit statuses. Pass a private JSON file keyed by profile name. Each entry has repo (absolute local dependency checkout path), base (full source SHA used for the fixture) and app (absolute path to the verified DEV .app). Use only the official repository in a dedicated checkout. Check the installed SHA256SUMS against a trusted digest before starting the service.

The host accepts owner-triggered pushes or manual dispatches of .github/workflows/ashnazg-ios.yml on the allowlisted branch. It fetches that branch and rejects a different head. Public PR code and fork runs cannot submit work to this service. The hosted workflow has read-only status access and binds the originating commit, run ID, attempt and status author. The host publishes only a success or failure description. A missing result times out. Keep the jobs advisory during qualification.

The service stores each attempt in actions/ next to its configuration. It leaves the local batch verdict and diagnostic logs in private storage. Retain failure and qualification evidence separately from routine canaries. Disable the timer and revert the corresponding workflow to roll back. Existing Android, release and distribution workflows are independent.
