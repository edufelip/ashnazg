import unittest

from scripts.android_simulated_services import service_receipt
from scripts.permission_intent import run


class RecordingPermissionAdapter:
    """Offline recording fake for OS permission prompts and profile restoration."""

    offline_only = True

    def __init__(
        self,
        *,
        prompt: dict | None = None,
        original_permissions: list[str] | None = None,
        fail_at: str | None = None,
        restore_ok: bool = True,
        close_ok: bool = True,
    ):
        self.prompt = prompt
        self.original_permissions = list(original_permissions or [])
        self.fail_at = fail_at
        self.restore_ok = restore_ok
        self.close_ok = close_ok

        self.calls: list[tuple] = []
        self.profiles: dict[str, list[str]] = {
            "sentinel-profile": ["Location"],
        }
        self.active_sessions: dict[str, str] = {
            "sentinel-session": "sentinel-profile",
        }

    def open_profile(self, app: str, profile_id: str) -> dict:
        self.calls.append(("open_profile", app, profile_id))
        if self.fail_at == "open_profile":
            raise RuntimeError("injected open_profile failure")
        sid = f"perm-sess-{profile_id}"
        self.profiles[profile_id] = list(self.original_permissions)
        self.active_sessions[sid] = profile_id
        return {
            "session_id": sid,
            "profile_id": profile_id,
            "app": app,
            "original_permissions": list(self.original_permissions),
        }

    def observe_prompt(self, session: dict) -> dict | None:
        self.calls.append(("observe_prompt", session["session_id"]))
        if self.fail_at == "observe_prompt":
            raise RuntimeError("injected observe_prompt failure")
        return None if self.prompt is None else dict(self.prompt)

    def act_on_prompt(self, session: dict, grant_mode: str) -> dict:
        self.calls.append(("act_on_prompt", session["session_id"], grant_mode))
        if self.fail_at == "act_on_prompt":
            raise RuntimeError("injected act_on_prompt failure")
        perm = self.prompt["permission"]
        self.profiles[session["profile_id"]].append(perm)
        return {"granted": True, "grant_mode": grant_mode}

    def restore_permissions(self, session: dict, original_permissions: list[str]) -> bool:
        self.calls.append(("restore_permissions", session["profile_id"], tuple(original_permissions)))
        if self.fail_at == "restore_permissions":
            raise RuntimeError("injected restore failure")
        if self.restore_ok:
            self.profiles[session["profile_id"]] = list(original_permissions)
        return self.restore_ok

    def close_profile(self, session: dict) -> bool:
        self.calls.append(("close_profile", session["session_id"]))
        self.active_sessions.pop(session["session_id"], None)
        return self.close_ok


class PermissionIntentTests(unittest.TestCase):
    def _qr_request(self, **overrides):
        req = {
            "schema": 1,
            "task": "qr_scan",
            "phase": "open_scanner",
            "app": "com.demo",
            "profile_id": "test-qr",
            "session_scope": "fixture",
            "preauthorized": True,
            "allowed_permissions": {
                "com.demo": [{"task": "qr_scan", "phase": "open_scanner", "permission": "Camera"}]
            },
        }
        req.update(overrides)
        return req

    def test_worked_example_contacts_prompt_in_camera_task_remains_untouched(self):
        adapter = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Contacts",
                "supported_grants": ["one_time", "while_in_use"],
                "phase": "open_scanner",
                "prompt_text": "Allow com.demo to access contacts? token=secret123",
            }
        )
        report = run(self._qr_request(), adapter)
        self.assertEqual(report["classification"], "unexpected")
        self.assertFalse(report["permission_granted"])
        self.assertEqual(report["prompt_actions"], 0)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "unexpected_permission")
        self.assertNotIn("secret123", repr(report))
        self.assertEqual(adapter.profiles["sentinel-profile"], ["Location"])

    def test_acceptance_expected_camera_selects_narrowest_grant_and_restores_only_test_profile(self):
        adapter = RecordingPermissionAdapter(
            original_permissions=["Notifications"],
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["always", "while_in_use", "one_time"],
                "phase": "open_scanner",
                "prompt_text": "Allow com.demo to take pictures?",
            },
        )
        report = run(self._qr_request(), adapter)
        self.assertEqual(report["classification"], "expected")
        self.assertTrue(report["permission_granted"])
        self.assertEqual(report["grant_mode"], "one_time")
        self.assertEqual(report["prompt_actions"], 1)
        self.assertEqual(report["outcome"], "passed")
        self.assertTrue(report["restored"])
        self.assertEqual(report["cleanup"], "verified")
        self.assertEqual(adapter.profiles["test-qr"], ["Notifications"])
        self.assertEqual(adapter.profiles["sentinel-profile"], ["Location"])

    def test_failure_case_lookalike_app_dialog_and_simulated_api_cannot_prove_or_grant(self):
        # App-drawn lookalike dialog masquerading as a Camera prompt must never get a system action.
        lookalike = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.demo",
                "window_type": "app_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
                "prompt_text": "Allow Camera access",
            }
        )
        lookalike_report = run(self._qr_request(), lookalike)
        self.assertEqual(lookalike_report["classification"], "unrecognized")
        self.assertFalse(lookalike_report["permission_granted"])
        self.assertEqual(lookalike_report["prompt_actions"], 0)
        self.assertEqual(lookalike_report["outcome"], "failed")
        self.assertEqual(lookalike_report["reason"], "untrusted_window")

        # Simulated API HTTP 200 without an observed system dialog cannot prove the dialog appeared.
        no_dialog = RecordingPermissionAdapter(prompt=None)
        sim = service_receipt("camera-sim", [{"route": "/qr/init", "status": 200}])
        missing_report = run(self._qr_request(simulated_service=sim), no_dialog)
        self.assertEqual(missing_report["classification"], "not_observed")
        self.assertFalse(missing_report["permission_granted"])
        self.assertEqual(missing_report["prompt_actions"], 0)
        self.assertEqual(missing_report["outcome"], "inconclusive")
        self.assertEqual(missing_report["reason"], "prompt_not_observed")

    def test_attended_session_requires_operator_control_with_zero_prompt_actions(self):
        adapter = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            }
        )
        report = run(self._qr_request(session_scope="attended"), adapter)
        self.assertEqual(report["classification"], "expected")
        self.assertFalse(report["permission_granted"])
        self.assertEqual(report["prompt_actions"], 0)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "attended_requires_operator")

    def test_project_independence_two_packages_never_receive_implicit_permissions(self):
        policy = {
            "com.alpha.scanner": [{"task": "barcode", "phase": "scan", "permission": "Camera"}],
            "com.beta.notes": [{"task": "dictate", "phase": "record", "permission": "Microphone"}],
        }
        prompt_beta_camera = {
            "window_package": "com.android.permissioncontroller",
            "window_type": "system_permission_dialog",
            "requesting_package": "com.beta.notes",
            "permission": "Camera",
            "supported_grants": ["while_in_use"],
            "phase": "record",
        }
        beta_adapter = RecordingPermissionAdapter(prompt=prompt_beta_camera)
        beta_report = run(
            self._qr_request(
                app="com.beta.notes",
                task="dictate",
                phase="record",
                allowed_permissions=policy,
            ),
            beta_adapter,
        )
        self.assertEqual(beta_report["classification"], "unexpected")
        self.assertFalse(beta_report["permission_granted"])
        self.assertEqual(beta_report["prompt_actions"], 0)

        prompt_alpha_camera = dict(prompt_beta_camera, requesting_package="com.alpha.scanner", phase="scan")
        alpha_adapter = RecordingPermissionAdapter(prompt=prompt_alpha_camera)
        alpha_report = run(
            self._qr_request(
                app="com.alpha.scanner",
                task="barcode",
                phase="scan",
                allowed_permissions=policy,
            ),
            alpha_adapter,
        )
        self.assertTrue(alpha_report["permission_granted"])
        self.assertEqual(alpha_report["grant_mode"], "while_in_use")
        self.assertEqual(alpha_report["outcome"], "passed")

    def test_adapter_failure_after_setup_restores_and_preserves_sentinel(self):
        failing = RecordingPermissionAdapter(
            original_permissions=["Notifications"],
            fail_at="observe_prompt",
        )
        report = run(self._qr_request(), failing)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertTrue(report["restored"])
        self.assertEqual(report["cleanup"], "verified")
        self.assertEqual(
            [c[0] for c in failing.calls],
            ["open_profile", "observe_prompt", "restore_permissions", "close_profile"],
        )
        self.assertEqual(failing.profiles["sentinel-profile"], ["Location"])
        self.assertEqual(failing.active_sessions, {"sentinel-session": "sentinel-profile"})

    def test_rejects_non_offline_adapter_without_live_flag(self):
        class LiveLike(RecordingPermissionAdapter):
            offline_only = False

        with self.assertRaisesRegex(ValueError, "offline_only"):
            run(self._qr_request(), LiveLike())

    def test_scope_and_metadata_edge_cases(self):
        expected_prompt = {
            "window_package": "com.android.permissioncontroller",
            "window_type": "system_permission_dialog",
            "requesting_package": "com.demo",
            "permission": "Camera",
            "supported_grants": ["one_time"],
            "phase": "open_scanner",
        }
        # read_only scope and preauthorized=False both refuse grants with zero prompt actions.
        for overrides in ({"session_scope": "read_only"}, {"preauthorized": False}):
            adapter = RecordingPermissionAdapter(prompt=expected_prompt)
            report = run(self._qr_request(**overrides), adapter)
            self.assertEqual(report["classification"], "expected")
            self.assertFalse(report["permission_granted"])
            self.assertEqual(report["prompt_actions"], 0)
            self.assertEqual(report["outcome"], "failed")
            self.assertEqual(report["reason"], "scope_forbids_grant")

        # Requesting package mismatch in a trusted system window is rejected without acting.
        mismatch = RecordingPermissionAdapter(
            prompt=dict(expected_prompt, requesting_package="com.other.app")
        )
        mismatch_report = run(self._qr_request(), mismatch)
        self.assertEqual(mismatch_report["classification"], "unexpected")
        self.assertEqual(mismatch_report["prompt_actions"], 0)
        self.assertEqual(mismatch_report["outcome"], "failed")
        self.assertEqual(mismatch_report["reason"], "requesting_package_mismatch")

    def test_open_and_restore_failures_report_accurate_cleanup_status(self):
        # Failure during open_profile never acquired a session, so cleanup stays unknown (not cleanup_failed).
        open_fail = RecordingPermissionAdapter(fail_at="open_profile")
        open_report = run(self._qr_request(), open_fail)
        self.assertEqual(open_report["outcome"], "inconclusive")
        self.assertEqual(open_report["reason"], "adapter_error")
        self.assertEqual(open_report["cleanup"], "unknown")
        self.assertEqual([c[0] for c in open_fail.calls], ["open_profile"])

        # Restore failure after a grant marks cleanup failed while still closing the profile.
        restore_fail = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            },
            restore_ok=False,
        )
        restore_report = run(self._qr_request(), restore_fail)
        self.assertEqual(restore_report["outcome"], "failed")
        self.assertEqual(restore_report["reason"], "cleanup_failed")
        self.assertFalse(restore_report["restored"])
        self.assertEqual(restore_report["cleanup"], "failed")
        self.assertEqual(
            [c[0] for c in restore_fail.calls],
            ["open_profile", "observe_prompt", "act_on_prompt", "restore_permissions", "close_profile"],
        )

    def test_mismatched_session_handle_never_closes_sentinel_and_malformed_orig_perms_fails(self):
        class MismatchedHandleAdapter(RecordingPermissionAdapter):
            def open_profile(self, app: str, profile_id: str) -> dict:
                self.calls.append(("open_profile", app, profile_id))
                return {
                    "session_id": "sentinel-session",
                    "profile_id": "sentinel-profile",
                    "app": app,
                    "original_permissions": ["Location"],
                }

        mismatch_adapter = MismatchedHandleAdapter()
        mismatch_report = run(self._qr_request(), mismatch_adapter)
        self.assertEqual(mismatch_report["outcome"], "failed")
        self.assertEqual(mismatch_report["reason"], "invalid_session_handle")
        self.assertEqual(mismatch_report["cleanup"], "failed")
        self.assertEqual([c[0] for c in mismatch_adapter.calls], ["open_profile"])
        self.assertIn("sentinel-session", mismatch_adapter.active_sessions)

        class MalformedPermsAdapter(RecordingPermissionAdapter):
            def open_profile(self, app: str, profile_id: str) -> dict:
                handle = super().open_profile(app, profile_id)
                handle["original_permissions"] = "not-a-list"
                return handle

        bad_perms = MalformedPermsAdapter()
        bad_perms_report = run(self._qr_request(), bad_perms)
        self.assertEqual(bad_perms_report["outcome"], "failed")
        self.assertEqual(bad_perms_report["reason"], "invalid_session_handle")
        self.assertEqual(bad_perms_report["cleanup"], "failed")
        self.assertEqual([c[0] for c in bad_perms.calls], ["open_profile", "close_profile"])
        self.assertIn("sentinel-session", bad_perms.active_sessions)

    def test_unrecognized_grant_mode_never_escalates_and_strict_bool_cleanup(self):
        # Unknown/misspelled narrower grant alongside 'always' must fail closed, never escalate.
        escalation_adapter = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["allow_once", "always"],
                "phase": "open_scanner",
            }
        )
        esc_report = run(self._qr_request(), escalation_adapter)
        self.assertEqual(esc_report["classification"], "expected")
        self.assertFalse(esc_report["permission_granted"])
        self.assertEqual(esc_report["prompt_actions"], 0)
        self.assertEqual(esc_report["outcome"], "failed")
        self.assertEqual(esc_report["reason"], "unsupported_grant_mode")
        self.assertNotIn("act_on_prompt", [c[0] for c in escalation_adapter.calls])

        # Non-boolean truthy return from restore/close must NOT pass cleanup verification.
        truthy_cleanup = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            },
            restore_ok={"ok": False},  # type: ignore[arg-type]
            close_ok="false",  # type: ignore[arg-type]
        )
        truthy_report = run(self._qr_request(), truthy_cleanup)
        self.assertFalse(truthy_report["restored"])
        self.assertEqual(truthy_report["cleanup"], "failed")
        self.assertEqual(truthy_report["outcome"], "failed")
        self.assertEqual(truthy_report["reason"], "cleanup_failed")

    def test_isolated_window_spoofing_phase_mismatch_action_failures_and_request_validation(self):
        # 1. Untrusted package spoofing window_type="system_permission_dialog"
        spoofed_pkg = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.demo",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            }
        )
        r_pkg = run(self._qr_request(), spoofed_pkg)
        self.assertEqual(r_pkg["classification"], "unrecognized")
        self.assertEqual(r_pkg["reason"], "untrusted_window")
        self.assertNotIn("act_on_prompt", [c[0] for c in spoofed_pkg.calls])

        # 2. Trusted window_package with non-dialog window_type
        spoofed_type = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "toast",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            }
        )
        r_type = run(self._qr_request(), spoofed_type)
        self.assertEqual(r_type["classification"], "unrecognized")
        self.assertEqual(r_type["reason"], "untrusted_window")
        self.assertNotIn("act_on_prompt", [c[0] for c in spoofed_type.calls])

        # 3. Unexpected phase
        wrong_phase = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "background_sync",
            }
        )
        r_phase = run(self._qr_request(), wrong_phase)
        self.assertEqual(r_phase["classification"], "unexpected")
        self.assertEqual(r_phase["reason"], "unexpected_phase")
        self.assertNotIn("act_on_prompt", [c[0] for c in wrong_phase.calls])

        # 4. act_on_prompt exception and mismatched grant_mode reply
        act_exc = RecordingPermissionAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            },
            fail_at="act_on_prompt",
        )
        r_exc = run(self._qr_request(), act_exc)
        self.assertEqual(r_exc["outcome"], "inconclusive")
        self.assertEqual(r_exc["reason"], "adapter_error")
        self.assertEqual(r_exc["prompt_actions"], 1)
        self.assertEqual(r_exc["cleanup"], "verified")

        class BadGrantReplyAdapter(RecordingPermissionAdapter):
            def act_on_prompt(self, session: dict, grant_mode: str) -> dict:
                self.calls.append(("act_on_prompt", session["session_id"], grant_mode))
                return {"granted": True, "grant_mode": "always"}

        bad_reply = BadGrantReplyAdapter(
            prompt={
                "window_package": "com.android.permissioncontroller",
                "window_type": "system_permission_dialog",
                "requesting_package": "com.demo",
                "permission": "Camera",
                "supported_grants": ["one_time"],
                "phase": "open_scanner",
            }
        )
        r_bad = run(self._qr_request(), bad_reply)
        self.assertEqual(r_bad["outcome"], "failed")
        self.assertEqual(r_bad["reason"], "grant_action_failed")
        self.assertFalse(r_bad["permission_granted"])

        # 5. Request validation rejects app in trusted_system_windows, extra keys, and credentials
        with self.assertRaises(ValueError):
            run(self._qr_request(trusted_system_windows=["com.demo"]), RecordingPermissionAdapter())
        with self.assertRaises(ValueError):
            run(self._qr_request(unknown_key=1), RecordingPermissionAdapter())
        with self.assertRaises(ValueError):
            run(self._qr_request(task="bearer:secret"), RecordingPermissionAdapter())
