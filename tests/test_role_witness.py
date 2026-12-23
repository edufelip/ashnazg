import unittest

from scripts.role_witness import run


class RecordingRoleAdapter:
    """Offline recording fake modeling isolated per-actor sessions and an unrelated sentinel."""

    offline_only = True

    def __init__(
        self,
        *,
        leak_to: set[str] | None = None,
        duplicate_for: set[str] | None = None,
        disconnect_on_phase: dict[tuple[str, str], str] | None = None,
        fail_after_setup: str | None = None,
        cleanup_fail_actor: str | None = None,
        share_session_with: dict[str, str] | None = None,
        override_profile: dict[str, object] | None = None,
        fail_identity_actor: str | None = None,
    ):
        self.leak_to = set(leak_to or ())
        self.duplicate_for = set(duplicate_for or ())
        self.disconnect_on_phase = dict(disconnect_on_phase or {})
        self.fail_after_setup = fail_after_setup
        self.cleanup_fail_actor = cleanup_fail_actor
        self.share_session_with = dict(share_session_with or {})
        self.override_profile = dict(override_profile or {})
        self.fail_identity_actor = fail_identity_actor

        self.calls: list[tuple] = []
        self.active_sessions: dict[str, str] = {"sentinel-session": "unrelated-sentinel"}
        self.revision = 1
        self.grants: dict[object, set[str]] = {}
        self.phase_by_rev: dict[int, str] = {1: "initial"}
        self._counter = 0

    def open_session(self, actor: str, namespace: str) -> dict:
        self._counter += 1
        if actor in self.share_session_with:
            sid = self.share_session_with[actor]
        else:
            sid = f"sess-{actor}-{self._counter}"
        self.active_sessions[sid] = actor
        self.calls.append(("open_session", actor, namespace))
        profile = self.override_profile.get(actor, f"prof-{actor}-{self._counter}")
        return {"session_id": sid, "actor": actor, "profile_id": profile}

    def confirm_identity(self, session: dict, expected_actor: str) -> bool:
        self.calls.append(("confirm_identity", session["session_id"], expected_actor))
        if expected_actor == self.fail_identity_actor:
            return False
        return self.active_sessions.get(session["session_id"]) == expected_actor

    def sync_revision(self, session: dict, target_revision: int, *, timeout_ms: int) -> dict:
        self.calls.append(("sync_revision", session["actor"], target_revision))
        phase = self.phase_by_rev.get(target_revision, "unknown")
        if self.disconnect_on_phase.get((session["actor"], phase)) == "timeout":
            return {"revision": target_revision - 1, "reached": False}
        return {"revision": target_revision, "reached": True}

    def grant(self, writer_session: dict, resource_key, recipients: list[str], revision: int) -> dict:
        self.calls.append(("grant", writer_session["actor"], resource_key, tuple(recipients), revision))
        if self.fail_after_setup == "grant":
            raise RuntimeError("injected grant transport failure")
        self.revision = revision
        self.phase_by_rev[revision] = "granted"
        allowed = self.grants.setdefault(resource_key, set())
        allowed.update(recipients)
        allowed.update(self.leak_to)
        return {"status": "passed", "revision": revision}

    def revoke(self, writer_session: dict, resource_key, recipients: list[str], revision: int) -> dict:
        self.calls.append(("revoke", writer_session["actor"], resource_key, tuple(recipients), revision))
        if self.fail_after_setup == "revoke":
            raise RuntimeError("injected revoke transport failure")
        self.revision = revision
        self.phase_by_rev[revision] = "revoked"
        allowed = self.grants.setdefault(resource_key, set())
        allowed.difference_update(recipients)
        return {"status": "passed", "revision": revision}

    def _visible(self, actor: str, resource_key) -> list:
        if actor in self.grants.get(resource_key, set()):
            if actor in self.duplicate_for:
                return [resource_key, resource_key]
            return [resource_key]
        return []

    def observe_ui(self, session: dict, resource_key) -> list | None:
        actor = session["actor"]
        phase = self.phase_by_rev.get(self.revision, "initial")
        self.calls.append(("observe_ui", actor, resource_key, phase))
        if self.disconnect_on_phase.get((actor, phase)) in {"ui", "both"}:
            return None
        return self._visible(actor, resource_key)

    def observe_store(self, session: dict, resource_key, revision: int) -> dict | None:
        actor = session["actor"]
        phase = self.phase_by_rev.get(revision, "initial")
        self.calls.append(("observe_store", actor, resource_key, revision))
        if self.disconnect_on_phase.get((actor, phase)) in {"store", "both"}:
            return None
        return {
            "revision": revision,
            "visible_ids": self._visible(actor, resource_key),
            "source": "store-ro",
        }

    def close_session(self, session: dict) -> bool:
        self.calls.append(("close_session", session["session_id"], session["actor"]))
        self.active_sessions.pop(session["session_id"], None)
        return session["actor"] != self.cleanup_fail_actor


class RoleWitnessTests(unittest.TestCase):
    def _base_request(self, **overrides):
        req = {
            "schema": 1,
            "namespace": "fixture-ns",
            "writer": "W",
            "resource_key": "R",
            "revision": 2,
            "readers": ["A", "B"],
            "grant_to": ["A"],
            "revoke_from": ["A"],
        }
        req.update(overrides)
        return req

    def test_worked_example_grant_and_revoke_across_isolated_sessions(self):
        adapter = RecordingRoleAdapter()
        report = run(self._base_request(), adapter)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["execution_mode"], "sequential_isolated")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["observed"]["granted"], {"A": ["R"], "B": []})
        self.assertEqual(report["observed"]["revoked"], {"A": [], "B": []})
        for actor in ("W", "A", "B"):
            self.assertEqual(report["roles"][actor]["cleanup"], "verified")
        # Unrelated sentinel survives cleanup.
        self.assertEqual(adapter.active_sessions, {"sentinel-session": "unrelated-sentinel"})

    def test_failure_case_leak_to_b_fails_and_disconnecting_b_is_inconclusive(self):
        leaked = RecordingRoleAdapter(leak_to={"B"})
        leak_report = run(self._base_request(), leaked)
        self.assertEqual(leak_report["outcome"], "failed")
        self.assertEqual(leak_report["observed"]["granted"]["A"], ["R"])
        self.assertEqual(leak_report["observed"]["granted"]["B"], ["R"])
        self.assertEqual(leak_report["roles"]["B"]["store"], "failed")

        disconnected = RecordingRoleAdapter(disconnect_on_phase={("B", "granted"): "both"})
        disc_report = run(self._base_request(), disconnected)
        self.assertEqual(disc_report["outcome"], "inconclusive")
        self.assertEqual(disc_report["roles"]["B"]["store"], "inconclusive")
        self.assertEqual(disc_report["roles"]["B"]["ui"], "inconclusive")
        self.assertEqual(disconnected.active_sessions, {"sentinel-session": "unrelated-sentinel"})

    def test_duplicate_multiplicity_fails_acceptance(self):
        dup = RecordingRoleAdapter(duplicate_for={"A"})
        report = run(self._base_request(), dup)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["observed"]["granted"]["A"], ["R", "R"])

    def test_project_independence_two_allowed_readers_and_one_denied_control(self):
        req = self._base_request(
            writer="owner",
            resource_key=42,
            readers=["editor1", "editor2", "outsider"],
            grant_to=["editor1", "editor2"],
            revoke_from=["editor2"],
        )
        clean = RecordingRoleAdapter()
        report = run(req, clean)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(
            report["observed"]["granted"],
            {"editor1": [42], "editor2": [42], "outsider": []},
        )
        self.assertEqual(
            report["observed"]["revoked"],
            {"editor1": [42], "editor2": [], "outsider": []},
        )

        # Leak to outsider fails; disconnecting outsider leaves negative proof inconclusive.
        leaked = RecordingRoleAdapter(leak_to={"outsider"})
        self.assertEqual(run(req, leaked)["outcome"], "failed")
        missing_control = RecordingRoleAdapter(disconnect_on_phase={("outsider", "granted"): "store"})
        self.assertEqual(run(req, missing_control)["outcome"], "inconclusive")

    def test_adapter_failure_after_setup_cleans_up_acquired_sessions_and_preserves_sentinel(self):
        failing = RecordingRoleAdapter(fail_after_setup="grant")
        report = run(self._base_request(), failing)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(failing.active_sessions, {"sentinel-session": "unrelated-sentinel"})
        closed_actors = [call[2] for call in failing.calls if call[0] == "close_session"]
        self.assertEqual(sorted(closed_actors), ["A", "B", "W"])

    def test_rejects_non_offline_adapter_and_shared_sessions(self):
        class LiveLikeAdapter(RecordingRoleAdapter):
            offline_only = False

        with self.assertRaisesRegex(ValueError, "offline_only"):
            run(self._base_request(), LiveLikeAdapter())

        shared = RecordingRoleAdapter(share_session_with={"B": "sess-W-1"})
        report = run(self._base_request(), shared)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "shared_session_identity")
        # Original owner W is cleaned up cleanly; colliding actor B is marked failed.
        self.assertEqual(report["roles"]["W"]["cleanup"], "verified")
        self.assertEqual(report["roles"]["B"]["cleanup"], "failed")
        self.assertEqual(shared.active_sessions, {"sentinel-session": "unrelated-sentinel"})

        # Non-string shared profile_id (e.g. int 42) must still fail isolation.
        shared_int_prof = RecordingRoleAdapter(override_profile={"W": 42, "A": 42})
        int_report = run(self._base_request(), shared_int_prof)
        self.assertEqual(int_report["outcome"], "failed")
        self.assertEqual(int_report["reason"], "shared_session_identity")

        # Unhashable profile_id fails cleanly as invalid_session_handle, not adapter_error.
        bad_prof = RecordingRoleAdapter(override_profile={"A": {"nested": True}})
        bad_report = run(self._base_request(), bad_prof)
        self.assertEqual(bad_report["outcome"], "failed")
        self.assertEqual(bad_report["reason"], "invalid_session_handle")

    def test_confirmed_leak_is_not_masked_by_later_adapter_exception_and_identity_mismatch_fails(self):
        leak_then_crash = RecordingRoleAdapter(leak_to={"B"}, fail_after_setup="revoke")
        report = run(self._base_request(), leak_then_crash)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "unauthorized_visibility")
        self.assertEqual(report["roles"]["B"]["store"], "failed")
        self.assertEqual(leak_then_crash.active_sessions, {"sentinel-session": "unrelated-sentinel"})
        # Exact call trace confirms grant happened once and cleanup ran for all acquired actors.
        self.assertEqual(sum(1 for c in leak_then_crash.calls if c[0] == "grant"), 1)
        self.assertEqual(
            sorted(c[2] for c in leak_then_crash.calls if c[0] == "close_session"),
            ["A", "B", "W"],
        )

        bad_id = RecordingRoleAdapter(fail_identity_actor="A")
        id_report = run(self._base_request(), bad_id)
        self.assertEqual(id_report["outcome"], "failed")
        self.assertEqual(id_report["reason"], "identity_mismatch")

        # Mid-setup open_session failure closes already-acquired sessions and reports adapter_error.
        class MidSetupFailAdapter(RecordingRoleAdapter):
            def open_session(self, actor: str, namespace: str) -> dict:
                if actor == "A":
                    raise RuntimeError("session setup failed on A")
                return super().open_session(actor, namespace)

        mid_fail = MidSetupFailAdapter()
        mid_report = run(self._base_request(), mid_fail)
        self.assertEqual(mid_report["outcome"], "inconclusive")
        self.assertEqual(mid_report["reason"], "adapter_error")
        self.assertEqual(mid_report["roles"]["W"]["cleanup"], "verified")
        self.assertEqual(mid_report["roles"]["A"]["cleanup"], "unknown")
        self.assertEqual(mid_fail.active_sessions, {"sentinel-session": "unrelated-sentinel"})

    def test_concurrent_isolated_mode_cleanup_failure_and_revision_timeout(self):
        concurrent = RecordingRoleAdapter()
        report = run(self._base_request(execution_mode="concurrent_isolated"), concurrent)
        self.assertEqual(report["execution_mode"], "concurrent_isolated")
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["observed"]["granted"], {"A": ["R"], "B": []})
        self.assertEqual(report["observed"]["revoked"], {"A": [], "B": []})

        dirty = RecordingRoleAdapter(cleanup_fail_actor="B")
        dirty_report = run(self._base_request(), dirty)
        self.assertEqual(dirty_report["roles"]["B"]["cleanup"], "failed")
        self.assertEqual(dirty_report["outcome"], "failed")
        self.assertEqual(dirty_report["reason"], "cleanup_failed")

        timed_out = RecordingRoleAdapter(disconnect_on_phase={("B", "granted"): "timeout"})
        timeout_report = run(self._base_request(), timed_out)
        self.assertEqual(timeout_report["outcome"], "inconclusive")
        self.assertEqual(timeout_report["reason"], "revision_timeout")
