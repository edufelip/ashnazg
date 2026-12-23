# F03 · Require a reason for every permission

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Link an expected system prompt to a test requirement and stop on unexpected access requests.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [`tests/test_permission_intent.py`](../../tests/test_permission_intent.py) |

**Required when implementing F03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

**Related inputs** · [F01 · Give tools an explicit action scope](F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/mcp.rs`](../../src/mcp.rs) · `AshnazgServer`, `ui_act`, `app_install`
- [`scripts/android_control_probe.py`](../../scripts/android_control_probe.py) · `check_current`, `drop_response`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`

## Input and expected result

Declared task, allowed system permission, requesting package and observed system dialog → expected, unexpected or unrecognized prompt.

**Worked example** · An approved QR task may expect Camera for com.demo. A Contacts prompt in that same app remains untouched.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"app": "com.demo", "expected": "Camera", "observed": "Contacts"},
  "expect": {"permission_granted": false, "prompt_actions": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/permission_intent.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_permission_intent.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Declare the minimum allowed permission and phase per fixture operation before running. Observe trusted system-window identity and requesting package. Never classify by prompt text alone.
4. [x] Route unknown prompts to a safe stop. For a disposable fixture with preauthorized access, select the narrowest supported grant. For attended sessions require operator control. Log only normalized decision metadata.
5. [x] Run a controlled QR fixture with expected camera access and an unrelated contacts request. Verify no action on the second prompt and restore only the test profile’s original permissions.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Opening a QR scanner may request camera access. An unrelated contacts prompt remains untouched.
- [x] **Failure case** · A lookalike dialog drawn by the app cannot receive a system permission action. A simulated API success cannot prove that the dialog appeared.
- [x] **[Project independence](../README.md#project-independence)** · Try the same prompt under two package IDs with different approved tasks. No package may receive an implicit permission.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_control_probe.py).

```sh
python3 -B -m unittest -v tests.test_permission_intent
python3 -B -m unittest -v tests.test_android_control_probe
```

## Progress log

- `2026-12-23`: Implemented `scripts/permission_intent.py` (`run(request, adapter, *, live=False)`) and `tests/test_permission_intent.py` covering trusted system-window verification, narrowest-grant selection (`one_time` → `while_in_use` → `selected_only` → `foreground_only` → `always`), attended/read-only refusal, lookalike and simulated-API rejection, per-package isolation, and `finally:` profile restore/cleanup preserving sentinel profiles. Verified offline with `python3 -B -m unittest -v tests.test_permission_intent` and `python3 -B -m unittest -v tests.test_android_control_probe`. Untested path: live Android/iOS OS permission dialog automation (`live=True`) remains outside this offline unit suite.

## References

- [Allow to Achieve](https://arxiv.org/abs/2608.04755) — Unnecessary permission grants during mobile tasks.
- [Android · UI Automator](https://developer.android.com/training/testing/other-components/ui-automator) — Window handling and bounded UI queries.
