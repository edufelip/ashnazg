"""Tests for N03 dependency drift detection (scripts/pin_audit.py)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import pin_audit


REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_SHA = "a" * 40
STALE_SHA = "b" * 40
OTHER_SHA = "c" * 40
DIGEST_A = "sha256:" + ("1" * 64)
DIGEST_B = "sha256:" + ("2" * 64)
HEX64_A = "3" * 64
HEX64_B = "4" * 64


class RecordingAdapter:
    """Offline recording fake implementing PinAuditAdapter."""

    def __init__(
        self,
        workflows: dict[str, str],
        *,
        fail_on: str | None = None,
        close_return: object = True,
        offline_only: bool = True,
    ) -> None:
        self.offline_only = offline_only
        self._workflows = dict(workflows)
        self._fail_on = fail_on
        self._close_return = close_return
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.closed_workspaces: list[str] = []

    def open_workspace(self, run_id: str) -> dict[str, object]:
        self.calls.append(("open_workspace", (run_id,)))
        if self._fail_on == "open_workspace":
            raise RuntimeError("boom during open")
        return {"run_id": run_id, "workspace_id": f"ws-{run_id}"}

    def read_workflow(self, workspace: dict[str, object], rel_path: str) -> str:
        self.calls.append(("read_workflow", (workspace["workspace_id"], rel_path)))
        if self._fail_on == "read_workflow":
            raise RuntimeError("boom during read")
        return self._workflows[rel_path]

    def close_workspace(self, workspace: dict[str, object]) -> bool:
        self.calls.append(("close_workspace", (workspace["workspace_id"],)))
        self.closed_workspaces.append(str(workspace["workspace_id"]))
        if self._fail_on == "close_workspace":
            raise RuntimeError("boom during close")
        return self._close_return  # type: ignore[return-value]


def _base_policy() -> dict[str, object]:
    return {
        "external_actions": {
            "actions/checkout": {
                "sha": EXPECTED_SHA,
                "version_comment": "v4",
            },
        },
        "reusable_workflows": {},
    }


def _nested_with_checkout_at_line_17(sha: str, comment: str = "v4") -> str:
    lines = [
        "name: Nested",
        "on: workflow_call",
        "jobs:",
        "  verify:",
        "    runs-on: ubuntu-latest",
        "    steps:",
        "      - name: First",
        "        run: echo one",
        "      - name: Second",
        "        run: echo two",
        "      - name: Third",
        "        run: echo three",
        "      - name: Fourth",
        "        run: echo four",
        "      - name: Fifth",
        "        run: echo five",
        f"      - uses: actions/checkout@{sha} # {comment}",
    ]
    assert len(lines) == 17
    return "\n".join(lines) + "\n"


def _ci_with_three_checkouts(sha: str = EXPECTED_SHA, comment: str = "v4") -> str:
    return (
        "name: CI\n"
        "on: push\n"
        "jobs:\n"
        "  build:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{sha} # {comment}\n"
        "      - run: echo build\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{sha} # {comment}\n"
        "  lint:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{sha} # {comment}\n"
    )


class TestPinAudit(unittest.TestCase):
    def test_worked_example_detects_single_nested_stale_checkout(self) -> None:
        workflows = {
            "ci.yml": _ci_with_three_checkouts(EXPECTED_SHA, "v4"),
            "nested.yml": _nested_with_checkout_at_line_17(STALE_SHA, "v4"),
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "worked-example-1",
            "workflows": ["ci.yml", "nested.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["run_id"], "worked-example-1")
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(result["files_modified"], 0)
        self.assertEqual(result["cleanup"], "ok")
        self.assertEqual(result["finding_locations"], [["nested.yml", 17]])
        self.assertEqual(len(result["findings"]), 1)
        finding = result["findings"][0]
        self.assertEqual(finding["file"], "nested.yml")
        self.assertEqual(finding["line"], 17)
        self.assertEqual(finding["kind"], "external_action")
        self.assertEqual(finding["reason"], "stale_pin")
        self.assertEqual(finding["expected_revision"], EXPECTED_SHA)
        self.assertEqual(finding["expected_version_comment"], "v4")
        self.assertIn(EXPECTED_SHA, finding["proposed_fix"])
        self.assertIn("# v4", finding["proposed_fix"])
        self.assertEqual(len(result["proposed_fixes"]), 1)
        self.assertEqual(
            adapter.calls,
            [
                ("open_workspace", ("worked-example-1",)),
                ("read_workflow", ("ws-worked-example-1", "ci.yml")),
                ("read_workflow", ("ws-worked-example-1", "nested.yml")),
                ("close_workspace", ("ws-worked-example-1",)),
            ],
        )

    def test_valid_version_comment_on_wrong_sha_fails(self) -> None:
        workflows = {
            "ci.yml": f"steps:\n  - uses: actions/checkout@{STALE_SHA} # v4\n",
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "comment-spoof",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["finding_locations"], [["ci.yml", 2]])
        self.assertEqual(result["findings"][0]["reason"], "stale_pin")

    def test_correct_sha_with_wrong_or_missing_version_comment_fails(self) -> None:
        workflows = {
            "ci.yml": (
                "steps:\n"
                f"  - uses: actions/checkout@{EXPECTED_SHA} # v3\n"
                f"  - uses: actions/checkout@{EXPECTED_SHA}\n"
            ),
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "comment-mismatch",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["finding_locations"], [["ci.yml", 2], ["ci.yml", 3]])
        self.assertEqual(
            [f["reason"] for f in result["findings"]],
            ["version_comment_mismatch", "version_comment_mismatch"],
        )

    def test_source_lock_stale_collection_fails_even_when_guest_built_true(self) -> None:
        adapter = RecordingAdapter({"ci.yml": "name: Empty\n"})
        request = {
            "schema": 1,
            "run_id": "stale-sources",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
            "bindings": {
                "source_lock": {
                    "expected_packages": {"curl": HEX64_A},
                    "observed_packages": {"curl": HEX64_A},
                    "collected_package_digests": {"curl": HEX64_B},
                    "guest_built": True,
                },
            },
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["checks"]["source_lock"]["status"], "failed")
        self.assertIn(
            "stale_source_collection",
            [f["reason"] for f in result["findings"]],
        )

    def test_unknown_dynamic_and_unpinned_tag_fail_explicitly(self) -> None:
        workflows = {
            "ci.yml": (
                "steps:\n"
                "  - uses: ${{ inputs.action }}\n"
                "  - uses: actions/checkout@v4\n"
                "  - uses: docker://alpine:latest\n"
            ),
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "dynamic-and-tag",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        reasons = [(f["line"], f["reason"], f["kind"]) for f in result["findings"]]
        self.assertEqual(
            reasons,
            [
                (2, "unknown_dynamic_form", "unknown_dynamic_form"),
                (3, "unpinned_ref", "external_action"),
                (4, "unknown_dynamic_form", "unknown_dynamic_form"),
            ],
        )

    def test_uses_inside_run_block_scalar_and_comments_ignored(self) -> None:
        workflows = {
            "ci.yml": (
                "steps:\n"
                "  # uses: actions/checkout@v2\n"
                "  - name: Print example\n"
                "    run: |\n"
                "      echo 'uses: actions/checkout@v1'\n"
                "      uses: ${{ inputs.fake }}\n"
                "  - name: Folded\n"
                "    run: >-\n"
                "      uses: bad/action@main\n"
                f"  - uses: actions/checkout@{EXPECTED_SHA} # v4\n"
            ),
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "block-scalar",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["exit_code"], 0)

    def test_distinguishes_local_reusable_and_external_references(self) -> None:
        text = (
            "jobs:\n"
            "  call:\n"
            f"    uses: org/repo/.github/workflows/ci.yml@{EXPECTED_SHA} # v1\n"
            "  build:\n"
            "    steps:\n"
            "      - uses: ./.github/actions/local\n"
            f"      - uses: actions/checkout@{EXPECTED_SHA} # v4\n"
            "      - uses: ../outside/action\n"
        )
        entries = pin_audit.scan_workflow_uses(text, "ci.yml")
        self.assertEqual(
            [(e["line"], e["kind"]) for e in entries],
            [
                (3, "reusable_workflow"),
                (6, "local_action"),
                (7, "external_action"),
                (8, "unknown_dynamic_form"),
            ],
        )

    def test_green_and_stale_fixtures_from_examples(self) -> None:
        green_path = REPO_ROOT / "examples" / "ci" / "pin-audit-green.json"
        stale_path = REPO_ROOT / "examples" / "ci" / "pin-audit-stale.json"
        green_req = json.loads(green_path.read_text(encoding="utf-8"))
        stale_req = json.loads(stale_path.read_text(encoding="utf-8"))

        green_res = pin_audit.run(green_req, pin_audit.InMemoryPinAuditAdapter(green_req["workflows"]))
        self.assertEqual(green_res["outcome"], "passed")
        self.assertEqual(green_res["findings"], [])
        self.assertEqual(green_res["files_modified"], 0)
        for name in ("workflows", "supervisor", "image", "catalog", "source_lock"):
            self.assertEqual(green_res["checks"][name]["status"], "passed")

        stale_res = pin_audit.run(stale_req, pin_audit.InMemoryPinAuditAdapter(stale_req["workflows"]))
        self.assertEqual(stale_res["outcome"], "failed")
        self.assertEqual(stale_res["finding_locations"], [["nested.yml", 17]])
        self.assertEqual(stale_res["files_modified"], 0)
        self.assertEqual(len(stale_res["proposed_fixes"]), 1)

    def test_local_adapter_reads_regular_file_and_rejects_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf = root / "nested.yml"
            wf.write_text(_nested_with_checkout_at_line_17(STALE_SHA, "v4"), encoding="utf-8")
            link = root / "linked.yml"
            os.symlink(wf, link)

            adapter = pin_audit.LocalPinAuditAdapter(root)
            request = {
                "schema": 1,
                "run_id": "local-ok",
                "workflows": ["nested.yml"],
                "policy": _base_policy(),
            }
            res = pin_audit.run(request, adapter)
            self.assertEqual(res["outcome"], "failed")
            self.assertEqual(res["finding_locations"], [["nested.yml", 17]])

            ws = adapter.open_workspace("sym-check")
            with self.assertRaises(ValueError):
                adapter.read_workflow(ws, "linked.yml")
            with self.assertRaises(ValueError):
                adapter.read_workflow(ws, "../escape.yml")

    def test_project_independence_custom_policy_and_revisions(self) -> None:
        workflows = {
            "custom/deploy.yml": (
                "steps:\n"
                f"  - uses: acme/custom-action@{OTHER_SHA} # v9\n"
                f"  - uses: acme/other-action@{STALE_SHA} # v2\n"
            ),
        }
        policy = {
            "external_actions": {
                "acme/custom-action": {"sha": OTHER_SHA, "version_comment": "v9"},
            },
            "reusable_workflows": {},
        }
        request = {
            "schema": 1,
            "run_id": "custom-repo",
            "workflows": ["custom/deploy.yml"],
            "policy": policy,
        }
        result = pin_audit.run(request, RecordingAdapter(workflows))
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["finding_locations"], [["custom/deploy.yml", 3]])
        self.assertEqual(result["findings"][0]["reason"], "unapproved_reference")

    def test_adapter_failure_after_setup_and_sentinel_cleanup(self) -> None:
        sentinel = {"workspace_id": "ws-unrelated-sentinel"}
        workflows = {"ci.yml": _ci_with_three_checkouts()}
        adapter = RecordingAdapter(workflows, fail_on="read_workflow")
        request = {
            "schema": 1,
            "run_id": "adapter-fail",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "adapter_error")
        self.assertEqual(result["cleanup"], "ok")
        self.assertEqual(adapter.closed_workspaces, ["ws-adapter-fail"])
        self.assertNotIn(sentinel["workspace_id"], adapter.closed_workspaces)
        self.assertEqual(
            adapter.calls,
            [
                ("open_workspace", ("adapter-fail",)),
                ("read_workflow", ("ws-adapter-fail", "ci.yml")),
                ("close_workspace", ("ws-adapter-fail",)),
            ],
        )

        # Non-bool close_workspace marks cleanup failed without crashing.
        bad_close = RecordingAdapter(workflows, close_return="yes")
        res_bad_close = pin_audit.run(request, bad_close)
        self.assertEqual(res_bad_close["outcome"], "failed")
        self.assertEqual(res_bad_close["cleanup"], "failed")
        self.assertEqual(res_bad_close["reason"], "cleanup_failed")

    def test_live_and_offline_guardrails_and_strict_validation(self) -> None:
        adapter = RecordingAdapter({"ci.yml": "name: ok\n"})
        req = {
            "schema": 1,
            "run_id": "guard-test",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }
        # live=True with offline adapter must fail before adapter calls.
        with self.assertRaises(ValueError):
            pin_audit.run({**req, "allow_live_execution": True}, adapter, live=True)
        self.assertEqual(adapter.calls, [])

        # live=True without allow_live_execution must fail before adapter calls.
        live_adapter = RecordingAdapter({"ci.yml": "name: ok\n"}, offline_only=False)
        with self.assertRaises(ValueError):
            pin_audit.run(req, live_adapter, live=True)
        self.assertEqual(live_adapter.calls, [])

        # live=False with live adapter must fail before adapter calls.
        with self.assertRaises(ValueError):
            pin_audit.run(req, live_adapter, live=False)
        self.assertEqual(live_adapter.calls, [])

        # Unknown key rejected.
        with self.assertRaises(ValueError):
            pin_audit.run({**req, "extra_field": 1}, adapter)

        # Credential literal rejected.
        with self.assertRaises(ValueError):
            pin_audit.run({**req, "run_id": "token=secretvalue"}, adapter)

    def test_distinct_bindings_checks_fail_individually(self) -> None:
        adapter = RecordingAdapter({"ci.yml": "name: ok\n"})
        request = {
            "schema": 1,
            "run_id": "bindings-drift",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
            "bindings": {
                "supervisor": {
                    "expected_revision": EXPECTED_SHA,
                    "observed_revision": STALE_SHA,
                },
                "image": {
                    "expected_digest": f"ghcr.io/example/app@{DIGEST_A}",
                    "observed_digest": "ghcr.io/example/app:latest",
                },
                "catalog": {
                    "expected_source_sha": EXPECTED_SHA,
                    "observed_source_sha": OTHER_SHA,
                    "expected_version": "1.0.0",
                    "observed_version": "1.0.0",
                },
            },
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["checks"]["workflows"]["status"], "passed")
        self.assertEqual(result["checks"]["supervisor"]["status"], "failed")
        self.assertEqual(result["checks"]["image"]["status"], "failed")
        self.assertEqual(result["checks"]["catalog"]["status"], "failed")
        self.assertEqual(result["checks"]["source_lock"]["status"], "skipped")
        self.assertEqual(
            sorted(f["reason"] for f in result["findings"]),
            ["catalog_drift", "image_drift", "supervisor_drift"],
        )

    def test_cli_exit_codes_and_zero_network_or_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_req = Path(tmp) / "invalid.json"
            bad_req.write_text('{"schema": 2}', encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
                mock.patch("sys.stdout", stdout),
                mock.patch("sys.stderr", stderr),
            ):
                rc_green = pin_audit.main([str(REPO_ROOT / "examples" / "ci" / "pin-audit-green.json")])
                self.assertEqual(rc_green, 0)
                parsed_green = json.loads(stdout.getvalue())
                self.assertEqual(parsed_green["outcome"], "passed")

                stdout.truncate(0)
                stdout.seek(0)
                rc_stale = pin_audit.main([str(REPO_ROOT / "examples" / "ci" / "pin-audit-stale.json")])
                self.assertEqual(rc_stale, 1)
                parsed_stale = json.loads(stdout.getvalue())
                self.assertEqual(parsed_stale["finding_locations"], [["nested.yml", 17]])

                rc_bad = pin_audit.main([str(bad_req)])
                self.assertEqual(rc_bad, 2)

    def test_flow_mapping_uses_are_audited_and_comments_ignored(self) -> None:
        workflows = {
            "ci.yml": (
                "steps:\n"
                "  - { uses: actions/checkout@v4 }\n"
                "  - name: foo # { uses: ignored@main }\n"
                f"  - {{ name: ok, uses: \"actions/checkout@{EXPECTED_SHA}\" }} # v4\n"
                "  - steps: [{ uses: actions/checkout@v4 }, { uses: bad/unpinned@main }]\n"
            ),
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "flow-mappings",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(
            [(f["line"], f["reference"], f["reason"]) for f in result["findings"]],
            [
                (2, "actions/checkout@v4", "unpinned_ref"),
                (5, "bad/unpinned@main", "unapproved_reference"),
                (5, "actions/checkout@v4", "unpinned_ref"),
            ],
        )

    def test_source_lock_extra_collected_entry_fails_even_when_guest_built_true(self) -> None:
        adapter = RecordingAdapter({"ci.yml": "name: Empty\n"})
        request = {
            "schema": 1,
            "run_id": "extra-collected-source",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
            "bindings": {
                "source_lock": {
                    "expected_packages": {"curl": HEX64_A},
                    "observed_packages": {"curl": HEX64_A},
                    "collected_package_digests": {"curl": HEX64_A, "evil_extra": HEX64_B},
                    "guest_built": True,
                },
            },
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["checks"]["source_lock"]["status"], "failed")
        self.assertEqual(
            [(f["reason"], f["reference"]) for f in result["findings"]],
            [("stale_source_collection", f"evil_extra:{HEX64_B}")],
        )

    def test_cli_rejects_symlink_and_oversized_json_without_leaking_secrets(self) -> None:
        secret = "SUPER_SECRET_TOKEN_VALUE_12345"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target.json"
            target.write_text(json.dumps({"schema": 1, "run_id": secret}), encoding="utf-8")
            link = Path(tmp) / "link.json"
            os.symlink(target, link)

            oversized = Path(tmp) / "big.json"
            padding = "x" * (1024 * 1024 + 64)
            oversized.write_text(
                json.dumps({"schema": 1, "run_id": secret, "pad": padding}),
                encoding="utf-8",
            )

            with self.assertRaises(ValueError):
                pin_audit._load_json_request(link)
            with self.assertRaises(ValueError):
                pin_audit._load_json_request(oversized)

            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                rc_sym = pin_audit.main([str(link)])
                sym_err = stderr.getvalue()
                sym_out = stdout.getvalue()

                stdout.truncate(0)
                stdout.seek(0)
                stderr.truncate(0)
                stderr.seek(0)

                rc_big = pin_audit.main([str(oversized)])
                big_err = stderr.getvalue()
                big_out = stdout.getvalue()

            self.assertEqual(rc_sym, 2)
            self.assertNotIn(secret, sym_err)
            self.assertNotIn(secret, sym_out)

            self.assertEqual(rc_big, 2)
            self.assertNotIn(secret, big_err)
            self.assertNotIn(secret, big_out)

    def test_reusable_workflow_nested_subdir_and_rejects_traversal(self) -> None:
        text = (
            "jobs:\n"
            "  nested:\n"
            f"    uses: org/repo/.github/workflows/sub/ci.yaml@{EXPECTED_SHA} # v1\n"
            "  traversal:\n"
            f"    uses: org/repo/.github/workflows/../secret.yaml@{EXPECTED_SHA} # v1\n"
        )
        entries = pin_audit.scan_workflow_uses(text, "ci.yml")
        self.assertEqual(
            [(e["line"], e["kind"]) for e in entries],
            [
                (3, "reusable_workflow"),
                (5, "unknown_dynamic_form"),
            ],
        )

    def test_tab_indented_line_inside_block_scalar_ignored(self) -> None:
        workflows = {
            "ci.yml": (
                "steps:\n"
                "  - name: Script with tab\n"
                "    run: |\n"
                "\tuses: bad/action@main\n"
                f"  - uses: actions/checkout@{EXPECTED_SHA} # v4\n"
            ),
        }
        adapter = RecordingAdapter(workflows)
        request = {
            "schema": 1,
            "run_id": "tab-block-scalar",
            "workflows": ["ci.yml"],
            "policy": _base_policy(),
        }

        result = pin_audit.run(request, adapter)

        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["exit_code"], 0)

    def test_multiline_flow_mappings_extract_uses_cleanly(self) -> None:
        text = (
            "steps:\n"
            "  - {\n"
            "    name: foo, uses: actions/checkout@v4\n"
            "  }\n"
            "  - {\n"
            "    uses: actions/checkout@v4, name: step\n"
            "  }\n"
            "  - {\n"
            f"    uses: actions/checkout@{EXPECTED_SHA} # v4\n"
            "  }\n"
            "  - name: quote-brace\n"
            "    echo: \"}\"\n"
            f"  - uses: actions/checkout@{EXPECTED_SHA} # v4\n"
        )
        entries = pin_audit.scan_workflow_uses(text, "ci.yml")
        self.assertEqual(
            [(e["line"], e["reference"], e["version_comment"]) for e in entries],
            [
                (3, "actions/checkout@v4", None),
                (6, "actions/checkout@v4", None),
                (9, f"actions/checkout@{EXPECTED_SHA}", "v4"),
                (13, f"actions/checkout@{EXPECTED_SHA}", "v4"),
            ],
        )

    def test_space_plus_tab_line_inside_block_scalar_ignored(self) -> None:
        text = (
            "steps:\n"
            "  - name: s\n"
            "    run: |\n"
            "    \tuses: bad/action@main\n"
        )
        entries = pin_audit.scan_workflow_uses(text, "ci.yml")
        self.assertEqual(entries, [])

    def test_external_action_rejects_dot_dot_traversal(self) -> None:
        text = f"steps:\n  - uses: org/../repo@{EXPECTED_SHA} # v1\n"
        entries = pin_audit.scan_workflow_uses(text, "ci.yml")
        self.assertEqual(
            [(e["line"], e["kind"]) for e in entries],
            [(2, "unknown_dynamic_form")],
        )


if __name__ == "__main__":
    unittest.main()
