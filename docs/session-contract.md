# Normalized session status contract

The normalized status is schema `1` and is deliberately smaller than any
backend's private receipt. It carries the lease identity (`session_id`,
positive `generation`, and `owner_id`), the registered `backend`, observed
execution `mode`, optional build identity, readiness, host reserve evidence,
cleanup evidence, and an optional expiry timestamp. Credentials, raw logs,
arbitrary command output, and secret URLs do not cross this boundary.

`backend` is one of `redroid`, `android-vm`, `adb`, `avd`, `google-apksim`,
`aglose-apksim`, or `apple-sim`. `mode` is one of `fresh`,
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
