from __future__ import annotations

import copy
import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import account_binding


REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = REPO_ROOT / "examples" / "social" / "account-binding.json"


def _workspace(
    *,
    expected_alias: str,
    owner_id: str = "owner-1",
    storage_root: str,
    session_namespace: str,
    credential_ref: str,
    pooled: bool = False,
    compose: bool = True,
    sensitive_action: str | None = None,
    rebind_confirmation: dict | None = None,
    display_name: str | None = "Studio Team",
) -> dict:
    cfg: dict = {
        "expected_alias": expected_alias,
        "owner_id": owner_id,
        "storage_root": storage_root,
        "session_namespace": session_namespace,
        "credential_ref": credential_ref,
        "pooled": pooled,
        "action": {
            "compose": compose,
            "sensitive_action": sensitive_action,
        },
    }
    if rebind_confirmation is not None:
        cfg["rebind_confirmation"] = rebind_confirmation
    if display_name is not None:
        cfg["display_name"] = display_name
    return cfg


def _request(workspaces: dict[str, dict], *, run_id: str = "run-1", allow_live: bool = False) -> dict:
    req: dict = {
        "schema": 1,
        "run_id": run_id,
        "workspaces": workspaces,
    }
    if allow_live:
        req["allow_live_execution"] = True
    return req


def _obs(
    observed_alias: str | None,
    *,
    source: str = "controlled_double",
    display_name: str = "Studio Team",
    extra: dict | None = None,
) -> dict:
    payload: dict = {"source": source, "observed_alias": observed_alias, "display_name": display_name}
    if extra:
        payload.update(extra)
    return payload


class _LiveFlagAdapter(account_binding.InMemoryAccountBindingAdapter):
    offline_only = False


class AccountBindingTests(unittest.TestCase):
    def test_worked_example_locks_north_and_binds_south(self) -> None:
        raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        observations = raw.pop("fixture_observations")
        adapter = account_binding.InMemoryAccountBindingAdapter(observations=observations)

        report = account_binding.run(raw, adapter)

        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertTrue(report["locked"])
        self.assertEqual(report["locked_workspaces"], ["north"])
        self.assertEqual(report["bound_workspaces"], ["south"])

        north = report["workspaces"]["north"]
        self.assertTrue(north["locked"])
        self.assertFalse(north["compose_opened"])
        self.assertEqual(north["status"], "locked")
        self.assertEqual(north["expected_alias"], "A")
        self.assertEqual(north["observed_alias"], "B")
        self.assertEqual(north["reason"], "account_mismatch")

        south = report["workspaces"]["south"]
        self.assertFalse(south["locked"])
        self.assertTrue(south["compose_opened"])
        self.assertEqual(south["status"], "bound")
        self.assertEqual(south["expected_alias"], "B")
        self.assertEqual(south["observed_alias"], "B")

        self.assertEqual(report["drafts_created"], 0)
        self.assertEqual(report["messages_sent"], 0)
        self.assertEqual(report["uploads_performed"], 0)
        self.assertEqual(report["posts_published"], 0)
        self.assertEqual(report["cleanup"], "ok")

    def test_swap_two_matching_display_names_locks_both_before_compose(self) -> None:
        req = _request({
            "north": _workspace(
                expected_alias="A",
                storage_root="profiles/north",
                session_namespace="ns-north",
                credential_ref="cred-north",
                display_name="Studio Team",
                compose=True,
            ),
            "south": _workspace(
                expected_alias="B",
                storage_root="profiles/south",
                session_namespace="ns-south",
                credential_ref="cred-south",
                display_name="Studio Team",
                compose=True,
            ),
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "north": {"pre_compose": _obs("B", display_name="Studio Team")},
            "south": {"pre_compose": _obs("A", display_name="Studio Team")},
        })

        report = account_binding.run(req, adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["locked_workspaces"], ["north", "south"])
        self.assertEqual(report["bound_workspaces"], [])
        for ws_id in ("north", "south"):
            self.assertTrue(report["workspaces"][ws_id]["locked"])
            self.assertFalse(report["workspaces"][ws_id]["compose_opened"])
        self.assertEqual(report["drafts_created"], 0)
        self.assertEqual(report["posts_published"], 0)
        self.assertFalse(any(call[0] == "open_compose" for call in adapter.calls))

    def test_missing_and_untrusted_identity_sources_lock_and_halt_input(self) -> None:
        cases = [
            ("missing_alias", _obs(None, source="controlled_double")),
            ("display_name_source", _obs("A", source="display_name")),
            ("avatar_source", _obs("A", source="avatar")),
            ("cached_screen_source", _obs("A", source="cached_screen")),
            ("unknown_source", _obs("A", source="heuristic_guess")),
        ]
        for label, observation in cases:
            with self.subTest(case=label):
                req = _request({
                    "alpha": _workspace(
                        expected_alias="A",
                        storage_root="profiles/alpha",
                        session_namespace="ns-alpha",
                        credential_ref="cred-alpha",
                        compose=True,
                        sensitive_action="publish_draft",
                    )
                })
                adapter = account_binding.InMemoryAccountBindingAdapter(observations={
                    "alpha": {"pre_compose": observation}
                })
                report = account_binding.run(req, adapter)
                ws = report["workspaces"]["alpha"]
                self.assertEqual(report["outcome"], "failed")
                self.assertTrue(ws["locked"])
                self.assertFalse(ws["compose_opened"])
                self.assertEqual(ws["sensitive_actions_executed"], [])
                self.assertEqual(ws["reason"], "untrusted_or_missing_identity")
                self.assertFalse(any(call[0] in {"open_compose", "perform_sensitive_action"} for call in adapter.calls))

    def test_shared_storage_root_namespace_alias_and_pooled_forbidden(self) -> None:
        # Shared storage_root (with ./ normalization)
        req_root = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/shared",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
            ),
            "beta": _workspace(
                expected_alias="B",
                storage_root="profiles/./shared",
                session_namespace="ns-beta",
                credential_ref="cred-beta",
            ),
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "alpha": {"pre_compose": _obs("A")},
            "beta": {"pre_compose": _obs("B")},
        })
        report = account_binding.run(req_root, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["locked_workspaces"], ["alpha", "beta"])
        self.assertEqual(report["workspaces"]["alpha"]["reason"], "profile_directory_alias")
        self.assertFalse(any(call[0] == "open_compose" for call in adapter.calls))

        # Shared session_namespace
        req_ns = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/alpha",
                session_namespace="ns-same",
                credential_ref="cred-alpha",
            ),
            "beta": _workspace(
                expected_alias="B",
                storage_root="profiles/beta",
                session_namespace="ns-same",
                credential_ref="cred-beta",
            ),
        })
        report_ns = account_binding.run(req_ns, adapter)
        self.assertEqual(report_ns["outcome"], "failed")
        self.assertEqual(report_ns["locked_workspaces"], ["alpha", "beta"])
        self.assertEqual(report_ns["workspaces"]["beta"]["reason"], "profile_directory_alias")

        # Adapter reports aliased=True
        aliased_adapter = account_binding.InMemoryAccountBindingAdapter(
            observations={"alpha": {"pre_compose": _obs("A")}},
            workspace_overrides={"alpha": {"aliased": True}},
        )
        req_one = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/alpha",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
            )
        })
        report_aliased = account_binding.run(req_one, aliased_adapter)
        self.assertEqual(report_aliased["outcome"], "failed")
        self.assertTrue(report_aliased["workspaces"]["alpha"]["locked"])
        self.assertEqual(report_aliased["workspaces"]["alpha"]["reason"], "profile_directory_alias")
        self.assertFalse(report_aliased["workspaces"]["alpha"]["compose_opened"])

        # Pooled profile forbidden in config
        req_pooled = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/alpha",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
                pooled=True,
            )
        })
        report_pooled = account_binding.run(req_pooled, account_binding.InMemoryAccountBindingAdapter())
        self.assertEqual(report_pooled["outcome"], "failed")
        self.assertTrue(report_pooled["workspaces"]["alpha"]["locked"])
        self.assertEqual(report_pooled["workspaces"]["alpha"]["reason"], "pooled_profile_forbidden")
        self.assertFalse(report_pooled["workspaces"]["alpha"]["compose_opened"])

        # Pooled profile forbidden from adapter
        pooled_adapter = account_binding.InMemoryAccountBindingAdapter(
            observations={"alpha": {"pre_compose": _obs("A")}},
            workspace_overrides={"alpha": {"pooled": True}},
        )
        report_pooled_adapter = account_binding.run(req_one, pooled_adapter)
        self.assertEqual(report_pooled_adapter["workspaces"]["alpha"]["reason"], "pooled_profile_forbidden")

    def test_rebind_confirmation_requires_fresh_matching_unique_owner_approval(self) -> None:
        base_conf = {
            "confirmation_id": "conf-1",
            "owner_id": "owner-1",
            "workspace_id": "north",
            "from_alias": "A",
            "to_alias": "B",
            "fresh": True,
        }

        # Valid fresh owner confirmation unlocks rebinding
        req_ok = _request({
            "north": _workspace(
                expected_alias="A",
                owner_id="owner-1",
                storage_root="profiles/north",
                session_namespace="ns-north",
                credential_ref="cred-north",
                rebind_confirmation=copy.deepcopy(base_conf),
            )
        })
        adapter_ok = account_binding.InMemoryAccountBindingAdapter(
            observations={"north": {"pre_compose": _obs("B")}}
        )
        report_ok = account_binding.run(req_ok, adapter_ok)
        self.assertEqual(report_ok["outcome"], "passed")
        self.assertEqual(report_ok["exit_code"], 0)
        north = report_ok["workspaces"]["north"]
        self.assertEqual(north["status"], "rebound")
        self.assertTrue(north["rebound"])
        self.assertFalse(north["locked"])
        self.assertTrue(north["compose_opened"])

        # Stale, wrong owner, wrong workspace, wrong target, wrong from_alias all fail
        bad_cases = [
            ("stale", {**base_conf, "fresh": False}),
            ("wrong_owner", {**base_conf, "owner_id": "owner-2"}),
            ("wrong_workspace", {**base_conf, "workspace_id": "south"}),
            ("wrong_from", {**base_conf, "from_alias": "C"}),
            ("wrong_to", {**base_conf, "to_alias": "C"}),
        ]
        for label, conf in bad_cases:
            with self.subTest(case=label):
                req_bad = _request({
                    "north": _workspace(
                        expected_alias="A",
                        owner_id="owner-1",
                        storage_root="profiles/north",
                        session_namespace="ns-north",
                        credential_ref="cred-north",
                        rebind_confirmation=conf,
                    )
                })
                adapter_bad = account_binding.InMemoryAccountBindingAdapter(
                    observations={"north": {"pre_compose": _obs("B")}}
                )
                report_bad = account_binding.run(req_bad, adapter_bad)
                self.assertEqual(report_bad["outcome"], "failed")
                self.assertTrue(report_bad["workspaces"]["north"]["locked"])
                self.assertFalse(report_bad["workspaces"]["north"]["compose_opened"])
                self.assertEqual(report_bad["workspaces"]["north"]["reason"], "invalid_rebind_confirmation")

        # Reused confirmation_id across two workspaces in the same run fails the second
        req_reuse = _request({
            "north": _workspace(
                expected_alias="A",
                owner_id="owner-1",
                storage_root="profiles/north",
                session_namespace="ns-north",
                credential_ref="cred-north",
                rebind_confirmation={**base_conf, "workspace_id": "north"},
            ),
            "south": _workspace(
                expected_alias="A",
                owner_id="owner-1",
                storage_root="profiles/south",
                session_namespace="ns-south",
                credential_ref="cred-south",
                rebind_confirmation={**base_conf, "workspace_id": "south"},
            ),
        })
        adapter_reuse = account_binding.InMemoryAccountBindingAdapter(observations={
            "north": {"pre_compose": _obs("B")},
            "south": {"pre_compose": _obs("B")},
        })
        report_reuse = account_binding.run(req_reuse, adapter_reuse)
        self.assertEqual(report_reuse["outcome"], "failed")
        self.assertEqual(report_reuse["workspaces"]["north"]["status"], "rebound")
        self.assertEqual(report_reuse["workspaces"]["south"]["status"], "locked")
        self.assertEqual(report_reuse["workspaces"]["south"]["reason"], "invalid_rebind_confirmation")

    def test_rebind_to_alias_claimed_by_other_workspace_locks_both_before_compose(self) -> None:
        req = _request({
            "north": _workspace(
                expected_alias="A",
                owner_id="owner-1",
                storage_root="profiles/north",
                session_namespace="ns-north",
                credential_ref="cred-north",
                compose=True,
                sensitive_action="publish_draft",
                rebind_confirmation={
                    "confirmation_id": "conf-collide",
                    "owner_id": "owner-1",
                    "workspace_id": "north",
                    "from_alias": "A",
                    "to_alias": "B",
                    "fresh": True,
                },
            ),
            "south": _workspace(
                expected_alias="B",
                owner_id="owner-1",
                storage_root="profiles/south",
                session_namespace="ns-south",
                credential_ref="cred-south",
                compose=True,
                sensitive_action="publish_draft",
            ),
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "north": {"pre_compose": _obs("B"), "pre_sensitive_action": _obs("B")},
            "south": {"pre_compose": _obs("B"), "pre_sensitive_action": _obs("B")},
        })

        report = account_binding.run(req, adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["locked_workspaces"], ["north", "south"])
        self.assertEqual(report["bound_workspaces"], [])
        for ws_id in ("north", "south"):
            ws = report["workspaces"][ws_id]
            self.assertEqual(ws["status"], "locked")
            self.assertTrue(ws["locked"])
            self.assertFalse(ws["rebound"])
            self.assertFalse(ws["compose_opened"])
            self.assertEqual(ws["sensitive_actions_executed"], [])
            self.assertEqual(ws["reason"], "account_alias_collision")
        self.assertFalse(any(call[0] in {"open_compose", "perform_sensitive_action"} for call in adapter.calls))

    def test_non_bool_pooled_and_aliased_handle_values_fail_closed(self) -> None:
        req = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/alpha",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
                compose=True,
            )
        })
        cases = [
            ("pooled_str", {"pooled": "true"}, "pooled_profile_forbidden"),
            ("pooled_int", {"pooled": 1}, "pooled_profile_forbidden"),
            ("aliased_str", {"aliased": "yes"}, "profile_directory_alias"),
            ("aliased_int", {"aliased": 1}, "profile_directory_alias"),
        ]
        for label, override, expected_reason in cases:
            with self.subTest(case=label):
                adapter = account_binding.InMemoryAccountBindingAdapter(
                    observations={"alpha": {"pre_compose": _obs("A")}},
                    workspace_overrides={"alpha": override},
                )
                report = account_binding.run(req, adapter)
                ws = report["workspaces"]["alpha"]
                self.assertEqual(report["outcome"], "failed")
                self.assertTrue(ws["locked"])
                self.assertFalse(ws["compose_opened"])
                self.assertEqual(ws["reason"], expected_reason)

    def test_duplicate_confirmation_id_with_matching_workspace_rejects_rebind(self) -> None:
        shared_conf = {
            "confirmation_id": "conf-shared-run",
            "owner_id": "owner-1",
            "workspace_id": "north",
            "from_alias": "A",
            "to_alias": "A",
            "fresh": True,
        }
        req = _request({
            "north": _workspace(
                expected_alias="A",
                owner_id="owner-1",
                storage_root="profiles/north",
                session_namespace="ns-north",
                credential_ref="cred-north",
                rebind_confirmation=shared_conf,
            ),
            "south": _workspace(
                expected_alias="B",
                owner_id="owner-1",
                storage_root="profiles/south",
                session_namespace="ns-south",
                credential_ref="cred-south",
                rebind_confirmation={
                    **shared_conf,
                    "workspace_id": "south",
                    "from_alias": "B",
                    "to_alias": "C",
                },
            ),
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "north": {"pre_compose": _obs("A")},
            "south": {"pre_compose": _obs("C")},
        })

        report = account_binding.run(req, adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["workspaces"]["north"]["status"], "bound")
        self.assertEqual(report["workspaces"]["south"]["status"], "locked")
        self.assertTrue(report["workspaces"]["south"]["locked"])
        self.assertFalse(report["workspaces"]["south"]["compose_opened"])
        self.assertEqual(report["workspaces"]["south"]["reason"], "invalid_rebind_confirmation")

    def test_mid_session_swap_blocks_sensitive_action(self) -> None:
        req = _request({
            "alpha": _workspace(
                expected_alias="acct-1",
                storage_root="profiles/alpha",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
                compose=True,
                sensitive_action="delete_draft",
            )
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "alpha": {
                "pre_compose": _obs("acct-1"),
                "pre_sensitive_action": _obs("acct-2"),
            }
        })
        report = account_binding.run(req, adapter)
        ws = report["workspaces"]["alpha"]
        self.assertEqual(report["outcome"], "failed")
        self.assertTrue(ws["compose_opened"])
        self.assertTrue(ws["locked"])
        self.assertEqual(ws["sensitive_actions_executed"], [])
        self.assertEqual(ws["reason"], "account_mismatch_before_sensitive_action")
        self.assertFalse(any(call[0] == "perform_sensitive_action" for call in adapter.calls))

    def test_project_independence_three_workspaces_locks_only_mismatched(self) -> None:
        req = _request({
            "west": _workspace(
                expected_alias="acct-1",
                storage_root="profiles/west",
                session_namespace="ns-west",
                credential_ref="cred-west",
                compose=True,
                sensitive_action="save_draft",
            ),
            "central": _workspace(
                expected_alias="acct-2",
                storage_root="profiles/central",
                session_namespace="ns-central",
                credential_ref="cred-central",
                compose=True,
                sensitive_action="save_draft",
            ),
            "east": _workspace(
                expected_alias="acct-3",
                storage_root="profiles/east",
                session_namespace="ns-east",
                credential_ref="cred-east",
                compose=True,
                sensitive_action="save_draft",
            ),
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "west": {
                "pre_compose": _obs("acct-1"),
                "pre_sensitive_action": _obs("acct-1"),
            },
            "central": {
                "pre_compose": _obs("acct-3"),
                "pre_sensitive_action": _obs("acct-3"),
            },
            "east": {
                "pre_compose": _obs("acct-3"),
                "pre_sensitive_action": _obs("acct-3"),
            },
        })

        report = account_binding.run(req, adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["locked_workspaces"], ["central"])
        self.assertEqual(report["bound_workspaces"], ["east", "west"])
        self.assertTrue(report["workspaces"]["west"]["compose_opened"])
        self.assertEqual(report["workspaces"]["west"]["sensitive_actions_executed"], ["save_draft"])
        self.assertFalse(report["workspaces"]["central"]["compose_opened"])
        self.assertEqual(report["workspaces"]["central"]["sensitive_actions_executed"], [])
        self.assertTrue(report["workspaces"]["east"]["compose_opened"])
        self.assertEqual(report["workspaces"]["east"]["sensitive_actions_executed"], ["save_draft"])

    def test_report_omits_raw_account_ids_emails_display_names_and_credential_refs(self) -> None:
        req = _request({
            "north": _workspace(
                expected_alias="opaque-a",
                storage_root="profiles/north",
                session_namespace="ns-north",
                credential_ref="cred-ref-secret-pointer",
                display_name="Internal Brand Display Name",
            )
        })
        adapter = account_binding.InMemoryAccountBindingAdapter(observations={
            "north": {
                "pre_compose": _obs(
                    "opaque-a",
                    display_name="Internal Brand Display Name",
                    extra={
                        "raw_account_id": "provider-99999999",
                        "email": "operator@example.invalid",
                    },
                )
            }
        })
        report = account_binding.run(req, adapter)
        encoded = json.dumps(report)
        self.assertNotIn("provider-99999999", encoded)
        self.assertNotIn("operator@example.invalid", encoded)
        self.assertNotIn("Internal Brand Display Name", encoded)
        self.assertNotIn("cred-ref-secret-pointer", encoded)

    def test_adapter_error_and_cleanup_sentinel_and_non_bool_close(self) -> None:
        sentinel = {"workspace_id": "unrelated-sentinel", "run_id": "other-run"}

        class FailingAdapter(account_binding.InMemoryAccountBindingAdapter):
            def __init__(self) -> None:
                super().__init__(observations={
                    "alpha": {"pre_compose": _obs("A")},
                    "beta": {"pre_compose": _obs("B")},
                })
                self.sentinel_closed = False

            def observe_identity(self, handle: dict, phase: str) -> dict:
                if handle["workspace_id"] == "beta":
                    self.calls.append(("observe_identity", "beta", phase))
                    raise RuntimeError("provider exploded")
                return super().observe_identity(handle, phase)

            def close_workspace(self, handle: dict) -> bool:
                if handle.get("workspace_id") == sentinel["workspace_id"]:
                    self.sentinel_closed = True
                super().close_workspace(handle)
                return "ok"  # type: ignore[return-value]  # non-bool must mark cleanup failed

        req = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/alpha",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
            ),
            "beta": _workspace(
                expected_alias="B",
                storage_root="profiles/beta",
                session_namespace="ns-beta",
                credential_ref="cred-beta",
            ),
        })
        adapter = FailingAdapter()
        report = account_binding.run(req, adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["cleanup"], "failed")
        self.assertFalse(adapter.sentinel_closed)
        self.assertEqual(sorted(adapter.closed_workspaces), ["alpha", "beta"])
        self.assertIn(("observe_identity", "beta", "pre_compose"), adapter.calls)

    def test_live_offline_guardrails_and_strict_validation(self) -> None:
        req = _request({
            "alpha": _workspace(
                expected_alias="A",
                storage_root="profiles/alpha",
                session_namespace="ns-alpha",
                credential_ref="cred-alpha",
            )
        })
        offline_adapter = account_binding.InMemoryAccountBindingAdapter()
        live_adapter = _LiveFlagAdapter()

        with self.assertRaises(ValueError):
            account_binding.run(req, offline_adapter, live=True)
        with self.assertRaises(ValueError):
            account_binding.run(req, live_adapter, live=True)
        with self.assertRaises(ValueError):
            account_binding.run(req, live_adapter, live=False)
        self.assertEqual(offline_adapter.calls, [])
        self.assertEqual(live_adapter.calls, [])

        # Dynamic token prefixes (never commit real-looking secret literals)
        gh_token = "gh" + "p_" + ("x" * 24)
        sk_token = "sk" + "-" + ("y" * 24)
        for bad_value in (gh_token, sk_token):
            bad_req = copy.deepcopy(req)
            bad_req["workspaces"]["alpha"]["display_name"] = bad_value
            with self.assertRaises(ValueError):
                account_binding.run(bad_req, offline_adapter)

        # Secret-named key rejected
        secret_key_req = copy.deepcopy(req)
        secret_key_req["workspaces"]["alpha"]["api_key"] = "opaque"
        with self.assertRaises(ValueError):
            account_binding.run(secret_key_req, offline_adapter)

        # Unknown key rejected
        unknown_req = copy.deepcopy(req)
        unknown_req["extra"] = True
        with self.assertRaises(ValueError):
            account_binding.run(unknown_req, offline_adapter)

    def test_cli_exit_codes_symlink_ancestor_guard_and_no_network_or_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pass_file = tmp_path / "pass.json"
            pass_file.write_text(json.dumps({
                "schema": 1,
                "run_id": "cli-pass",
                "workspaces": {
                    "alpha": _workspace(
                        expected_alias="A",
                        storage_root="profiles/alpha",
                        session_namespace="ns-alpha",
                        credential_ref="cred-alpha",
                    )
                },
                "fixture_observations": {
                    "alpha": {"pre_compose": _obs("A")}
                },
            }), encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.object(socket, "socket", side_effect=AssertionError("network blocked")),
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess blocked")),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                code_pass = account_binding.main([str(pass_file)])
            self.assertEqual(code_pass, 0)
            self.assertEqual(json.loads(stdout.getvalue())["outcome"], "passed")
            self.assertEqual(stderr.getvalue(), "")

            # Worked example exits 1 (locked)
            stdout_ex = io.StringIO()
            stderr_ex = io.StringIO()
            with redirect_stdout(stdout_ex), redirect_stderr(stderr_ex):
                code_ex = account_binding.main([str(EXAMPLE_PATH)])
            self.assertEqual(code_ex, 1)
            self.assertEqual(json.loads(stdout_ex.getvalue())["locked_workspaces"], ["north"])

            # Direct symlink rejected with exit 2
            link_file = tmp_path / "link.json"
            os.symlink(pass_file, link_file)
            err_link = io.StringIO()
            with redirect_stderr(err_link):
                self.assertEqual(account_binding.main([str(link_file)]), 2)

            # Symlinked ancestor directory rejected with exit 2
            real_dir = tmp_path / "real_dir"
            real_dir.mkdir()
            nested_file = real_dir / "nested.json"
            nested_file.write_text(pass_file.read_text(encoding="utf-8"), encoding="utf-8")
            sym_dir = tmp_path / "sym_dir"
            os.symlink(real_dir, sym_dir)
            err_anc = io.StringIO()
            with redirect_stderr(err_anc):
                self.assertEqual(account_binding.main([str(sym_dir / "nested.json")]), 2)

            # Oversized file rejected with exit 2
            big_file = tmp_path / "big.json"
            big_file.write_text(" " * (account_binding.MAX_CONFIG_BYTES + 1), encoding="utf-8")
            err_big = io.StringIO()
            with redirect_stderr(err_big):
                self.assertEqual(account_binding.main([str(big_file)]), 2)

            # Invalid secret input exits 2 without echoing secret value
            secret_val = "gh" + "p_" + ("z" * 24)
            bad_file = tmp_path / "bad.json"
            bad_file.write_text(json.dumps({"schema": 1, "run_id": secret_val}), encoding="utf-8")
            err_secret = io.StringIO()
            with redirect_stderr(err_secret):
                self.assertEqual(account_binding.main([str(bad_file)]), 2)
            self.assertNotIn(secret_val, err_secret.getvalue())


if __name__ == "__main__":
    unittest.main()
