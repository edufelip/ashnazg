# J03 · Distinguish billing evidence tiers

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Report local simulation, sandbox and provider evidence separately for each configured entitlement and account.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/ios_observation.py`](../../scripts/experience/ios_observation.py) · `produce_ios_observation`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`

## Input and expected result

Platform, fixture role, purchase environment, observed transaction and entitlement revision → evidence tier and role-specific verdict.

**Worked example** · A local StoreKit success for account A leaves control account B unchanged and provider confirmation unknown.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "tier": "local_storekit",
    "purchaser": "A",
    "control": "B",
    "transaction": "success",
    "entitlement": "feature_x"
  },
  "expect": {
    "local_grants": ["A"],
    "control_changed": false,
    "provider_confirmation": "unknown"
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/billing_tiers.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_billing_tiers.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define distinct enums for in-process mock, local StoreKit, store sandbox and independently verified provider test receipt. Never infer the tier from a premium badge or app flag.
4. [ ] Use two synthetic profiles and load the expected entitlement matrix from the scenario. Keep product IDs and role names in the fixture. Exercise pending, success, repeated event, expiration and interruption. Correlate redacted transaction alias and fresh entitlement observation.
5. [ ] Render a matrix for each role with store state, app state and authorized provider readback. If provider access is absent keep that cell unverified. Never initiate a real charge.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A synthetic renewal grants the correct fixture entitlement but never appears as a provider-verified purchase.
- [ ] **Failure case** · A mock renewal showing premium access must not count as provider confirmation. A canceled transaction must not grant the control account access.
- [ ] **[Project independence](../README.md#project-independence)** · Switch product IDs, entitlement names and the number of roles. Only the adapter and scenario change. Local evidence must remain local.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_billing_tiers
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Google Play · billing tests](https://developer.android.com/google/play/billing/test) — License testing and Play Billing Lab.
- [Apple · StoreKit tests](https://developer.apple.com/documentation/xcode/testing-in-app-purchases-with-storekit-transaction-manager-in-code) — Testing transaction states under Xcode.
