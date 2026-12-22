# Normalized session status contract

The normalized status is schema `1` and is deliberately smaller than any
backend's private receipt. It carries the lease identity (`session_id`,
positive `generation`, and `owner_id`), the registered `backend`, observed
execution `mode`, optional build identity, readiness, host reserve evidence,
cleanup evidence, and an optional expiry timestamp. Credentials, raw logs,
arbitrary command output, and secret URLs do not cross this boundary.

`backend` is one of `redroid`, `android-vm`, `adb`, `avd`, `google-apksim`,
`aglose-apksim`, `x86sim`, `darling`, or `apple-sim`. `mode` is one of `fresh`,
`retained`, `quickboot`, `pool`, `relaunch`, `reuse`, or `interactive`.
Readiness and cleanup states are fixed enums. A `clean` cleanup claim is valid
only when both `device_empty` and `helpers_empty` were observed as `true`;
missing evidence remains unknown rather than becoming a default.

Rust's `src/session_contract.rs` and Python's `scripts/session_status.py`
validate the same strict JSON fixtures under
`tests/fixtures/session-contract/`. Both reject unknown top-level and nested
fields, invalid enum values, empty or path-like identifiers, zero generations,
malformed digests, nonboolean admission, negative reserve values, and
unverified cleanup claims. Both canonicalize hexadecimal digests to lowercase
when serializing.

The fixture tests intentionally deserialize and reserialize valid examples and
reject every `invalid-status-*.json` example in both languages.

Run `cargo test --locked --test session_contract` and
`python3 -B -m unittest discover -s tests -p 'test_session_status_contract.py'`
to verify the cross-language examples.

## Observed status

The Android suite may write a private `<index>.status.json` next to an
assignment. Its run identity connects the observation to the frozen case.
The backend reports readiness after the semantic and pixel checks. The
worker records cleanup only after checking the fixture, helper and forward
and receiving its authority's release receipt. A missing status file cannot
substitute for any required result or cleanup record.

The isolated x86Sim probe records `session_status` on each successful take.
Member ID and phone name must agree with a single ready, active, unparked
member. These are acquisition-time observations with cleanup pending.
The scenario records subsequent release, erase and pool teardown separately.
Local generations distinguish successive holds of the same named device.
A disposable marker written on the first hold must disappear on the next
hold. The probe verifies the runtime's reported data and cache locations
before boot, keeps command metadata in a private journal and rejects a
mismatched owner before release or deletion. These tests do not establish
that the upstream engine itself issues revocable lease tokens.

## Linux x86Sim read-only bridge

`scripts/linux_ios_mcp.py` consumes the existing compatibility interface with
fixed argv only:

```text
ashnazg x86sim --root ROOT session status
ashnazg x86sim --root ROOT session tree
```

It accepts the lease identity from the owning caller and returns only the
normalized schema-1 projection. A running phone is `degraded` until a caller
supplies an expected target and one fresh tree contains exactly one visible,
enabled element for that target (and, when supplied, the expected bundle).
The adapter never infers a target from the first tree element. Missing reserve
evidence is represented as `admitted: false`; active-session cleanup remains
`pending`; neither is upgraded by a successful status command.

The bridge has no start, install, launch, tap, type, screenshot, stop, shell,
or credential transport. Its focused fake-controller tests verify the exact
status/tree argv, private-root checks, phone/tree identity fencing, and that
raw controller fields do not cross the normalized boundary.
