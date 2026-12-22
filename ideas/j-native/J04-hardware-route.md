# J04 · Route specific hardware claims to an owned phone

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Declare requirements for Play services, integrity, camera or OEM behavior. Reserve a labeled reference phone only for those assertions.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

**Related inputs** · [M01 · Qualify a backend per claim](../m-runtimes/M01-claim-registry.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`src/route.rs`](../../src/route.rs) · `RunArgs`, `run`
- [`src/session_contract.rs`](../../src/session_contract.rs) · `SessionStatus`, `normalize_status`

## Input and expected result

Claim requirements, reference-device capabilities, approved pool and lease status → selected device class or unmet requirements.

**Worked example** · A guest has simulated camera access and phone P has verified optical capture. A barcode optics claim selects only P.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "requirement": "optical_capture",
    "available": {"guest": ["simulated_camera"], "P": ["optical_capture"]},
    "approved_and_idle": ["P", "guest"]
  },
  "expect": {"selected": "P", "eligible": ["P"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the typed decision and result in `src/hardware_route.rs`. Expose the module from `src/lib.rs`. Keep CLI parsing and transport-specific I/O in the existing callers.
2. [ ] Add `rust-tests/hardware_route.rs` and register `[[test]]` with `name = "hardware_route"` and `path = "rust-tests/hardware_route.rs"` in `Cargo.toml`. Start with the worked example and a separate rejection test using local fakes. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Model physical camera, OEM services and genuine attestation separately from simulated camera and service doubles. Populate from trusted observations with freshness limits, never from app requests.
4. [ ] Filter eligible devices by owner, availability, assurance level and required capabilities before scoring cost. Prefer a qualified guest only for claims it can establish. Reserve the phone explicitly.
5. [ ] Test one guest and one dedicated labeled phone. Produce a dry-run reason for each route and confirm unrelated devices receive no commands. Keep hardware evidence vendor-specific.
6. [ ] Check the public entry point as well as the library decision. For an unavailable or denied path, verify that the backend call count is zero.

## Verification

- [ ] **Acceptance** · A workflow needing a genuine device verdict cannot be passed by a guest with a mocked response.
- [ ] **Failure case** · A guest returning mocked Play data cannot satisfy a genuine integrity requirement. A busy phone must leave the task blocked at the requested assurance level.
- [ ] **[Project independence](../README.md#project-independence)** · Change the pool labels, capabilities and ownership. Decisions must follow the current inventory and claim requirements.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after registering the integration target. The existing contract suite checks compatibility.

```sh
cargo fmt --check
cargo test --locked --test hardware_route
cargo test --locked --test contract
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.
- [Google · Play Integrity verdicts](https://developer.android.com/google/play/integrity/verdicts) — Device and app environment signals.
