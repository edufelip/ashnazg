import copy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

from scripts import commit_disconnect
from scripts.notes_service import NotesService

ROOT = Path(__file__).resolve().parents[1]


def request(**overrides):
    base = {
        "schema": 1, "run_id": "cut-1", "allow_live_execution": False,
        "edit": {"id": "E", "type": "save_note", "resource_key": 17, "value": "draft-E"},
        "fault": "disconnect_after_commit", "reconnect": True, "deadline_ms": 5000,
    }
    return {**base, **overrides}


class RecordingAdapter:
    """A scripted app with a string key, another edit type and its own pending wording."""

    offline_only = True

    def __init__(self, *, phase="after_commit", at_cut=1, final=1, pending_final=0, value="v2",
                 pending_offline=1, driver_writes=1, fail_at=None, cleanup=True):
        self.phase, self.at_cut, self.final = phase, at_cut, final
        self.pending_final, self.value, self.pending_offline = pending_final, value, pending_offline
        self.driver_writes, self.fail_at, self.cleanup = driver_writes, fail_at, cleanup
        self.calls = []
        self.reconnected = False
        self.sentinel = "untouched"

    def _call(self, name):
        self.calls.append(name)
        if self.fail_at == name:
            raise RuntimeError("adapter failed")

    def setup_session(self, run_id, fault):
        self._call("setup_session")
        return {"run_id": run_id, "session_id": "s-1"}

    def submit_edit(self, session, edit):
        self._call("submit_edit")
        self.edit = edit
        return {"driver_writes": self.driver_writes}

    def wait_fault(self, session, deadline_ms):
        self._call("wait_fault")
        return self.phase

    def observe(self, session):
        self._call("observe")
        pending = self.pending_final if self.reconnected else self.pending_offline
        return {"pending": pending, "outbox": [f"op-{n}" for n in range(pending)], "value": self.value}

    def read_commits(self, session):
        self._call("read_commits")
        count = self.final if self.reconnected else self.at_cut
        return [{"operation_id": f"op-{n}", "resource_key": self.edit["resource_key"], "value": self.edit["value"]}
                for n in range(count)]

    def reconnect(self, session):
        self._call("reconnect")
        self.reconnected = True

    def wait_settled(self, session, deadline_ms):
        self._call("wait_settled")
        return self.pending_final == 0

    def cleanup_session(self, session):
        self._call("cleanup_session")
        return self.cleanup


OTHER = {"id": "archive-9", "type": "archive_item", "resource_key": "item-9", "value": "v2"}


class CommitDisconnectTests(unittest.TestCase):
    def run_loopback(self, recovery="reconcile", **overrides):
        with tempfile.TemporaryDirectory() as directory:
            adapter = commit_disconnect.LoopbackAdapter(Path(directory), recovery=recovery)
            return commit_disconnect.run(request(**overrides), adapter)

    def test_one_edit_survives_a_reply_cut_after_the_commit(self):
        report = self.run_loopback()
        self.assertEqual(report["outcome"], "passed", report)
        self.assertEqual(report["data"]["committed_edits"], ["E"])
        self.assertEqual(report["data"]["outbox"], [])
        self.assertEqual(report["connection"], {
            "fault": "disconnect_after_commit", "phase": "after_commit", "commits_at_cut": 1,
            "pending_while_offline": 1, "reconnected": True})
        self.assertEqual(report["driver_writes"], 1)
        self.assertEqual(report["live_execution"], "not_performed")

    def test_a_request_dropped_before_the_commit_is_a_distinct_result(self):
        report = self.run_loopback(fault="disconnect_before_commit")
        self.assertEqual(report["outcome"], "passed", report)
        self.assertEqual((report["connection"]["phase"], report["connection"]["commits_at_cut"]), ("before_commit", 0))
        self.assertEqual(report["data"]["committed_edits"], ["E"])

    def test_the_healthy_control_is_never_cut(self):
        report = self.run_loopback(fault="none")
        self.assertEqual(report["outcome"], "passed", report)
        self.assertEqual((report["connection"]["phase"], report["connection"]["reconnected"]), ("none", False))

    def test_an_edit_that_never_clears_fails_without_any_cut(self):
        adapter = RecordingAdapter(pending_final=1)
        report = commit_disconnect.run(request(edit=OTHER, fault="none"), adapter)
        self.assertEqual((report["outcome"], report["reasons"]), ("failed", ["stuck_pending"]))
        self.assertNotIn("wait_fault", adapter.calls)

    def test_a_second_commit_fails_although_the_value_is_right(self):
        report = self.run_loopback(recovery="resend-new-operation")
        self.assertEqual((report["outcome"], report["reasons"]), ("failed", ["duplicate_commit"]))
        self.assertEqual(report["data"]["committed_edits"], ["E", "E"])
        self.assertTrue(report["data"]["value_matches"])

    def test_a_badge_that_never_clears_fails_although_the_value_is_right(self):
        report = self.run_loopback(recovery="never-reconcile", deadline_ms=200)
        self.assertEqual((report["outcome"], report["reasons"]), ("failed", ["stuck_pending"]))
        self.assertEqual(report["data"]["committed_edits"], ["E"])
        self.assertTrue(report["data"]["value_matches"])

    def test_another_edit_type_key_and_indicator_use_the_same_rules(self):
        passed = commit_disconnect.run(request(edit=OTHER), RecordingAdapter())
        self.assertEqual((passed["outcome"], passed["data"]["committed_edits"]), ("passed", ["archive-9"]))
        doubled = commit_disconnect.run(request(edit=OTHER), RecordingAdapter(final=2))
        self.assertEqual((doubled["outcome"], doubled["reasons"]), ("failed", ["duplicate_commit"]))

    def test_lost_edit_wrong_value_and_hidden_pending_state_are_named(self):
        for adapter, reason in ((RecordingAdapter(final=0), "lost_edit"),
                                (RecordingAdapter(value="v1"), "wrong_value"),
                                (RecordingAdapter(pending_offline=0), "pending_not_shown")):
            with self.subTest(reason=reason):
                report = commit_disconnect.run(request(edit=OTHER), adapter)
                self.assertEqual((report["outcome"], report["reasons"]), ("failed", [reason]))

    def test_a_commit_for_something_else_is_not_ignored(self):
        adapter = RecordingAdapter()
        real = adapter.read_commits
        adapter.read_commits = lambda session: real(session) + [
            {"operation_id": "op-x", "resource_key": "item-10", "value": "v2"}]
        report = commit_disconnect.run(request(edit=OTHER), adapter)
        self.assertEqual((report["outcome"], report["reasons"]), ("failed", ["unexpected_commit"]))
        self.assertEqual(report["data"]["other_commits"], 1)

    def test_a_fault_that_did_not_happen_proves_nothing(self):
        for adapter, reason in ((RecordingAdapter(phase="none"), "fault_not_observed"),
                                (RecordingAdapter(phase="timeout"), "fault_not_observed"),
                                (RecordingAdapter(phase="before_commit", at_cut=0), "fault_not_observed"),
                                (RecordingAdapter(at_cut=0), "commit_state_contradicts_phase"),
                                (RecordingAdapter(driver_writes=2), "driver_repeated_the_write")):
            with self.subTest(reason=reason):
                report = commit_disconnect.run(request(edit=OTHER), adapter)
                self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", [reason]))
                self.assertEqual(adapter.calls[-1], "cleanup_session")

    def test_without_reconnection_there_is_no_recovery_verdict(self):
        report = commit_disconnect.run(request(edit=OTHER, reconnect=False), RecordingAdapter())
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["not_reconnected"]))
        self.assertEqual(report["connection"]["commits_at_cut"], 1)

    def test_an_adapter_failure_after_setup_still_cleans_up(self):
        adapter = RecordingAdapter(fail_at="reconnect")
        report = commit_disconnect.run(request(edit=OTHER), adapter)
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["adapter_error:RuntimeError"]))
        self.assertEqual(adapter.calls, ["setup_session", "submit_edit", "wait_fault", "read_commits",
                                         "observe", "reconnect", "cleanup_session"])
        self.assertEqual(adapter.sentinel, "untouched")
        self.assertTrue(report["cleanup_verified"])

    def test_unverified_cleanup_cannot_pass(self):
        report = commit_disconnect.run(request(edit=OTHER), RecordingAdapter(cleanup=False))
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["cleanup_unverified"]))

    def test_malformed_observations_are_inconclusive(self):
        for name, value in (("observe", lambda s: {"pending": True, "outbox": [], "value": "v2"}),
                            ("observe", lambda s: {"pending": 1, "outbox": [], "value": "v2"}),
                            ("read_commits", lambda s: [{"operation_id": "x"}]),
                            ("read_commits", lambda s: None),
                            ("submit_edit", lambda s, e: {"driver_writes": 0})):
            with self.subTest(name=name):
                adapter = RecordingAdapter()
                setattr(adapter, name, value)
                report = commit_disconnect.run(request(edit=OTHER), adapter)
                self.assertEqual(report["outcome"], "inconclusive")

    def test_requests_are_strict_and_live_use_is_explicit(self):
        for bad in ({"schema": True}, {"fault": "timeout"}, {"reconnect": 1}, {"deadline_ms": 0},
                    {"deadline_ms": 10**9}, {"edit": {"id": "E"}}, {"extra": 1},
                    {"edit": {**OTHER, "value": "password:hunter2"}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                commit_disconnect.run(request(**bad), RecordingAdapter())
        with self.assertRaises(ValueError):
            commit_disconnect.run(request(), RecordingAdapter(), live=True)
        live = RecordingAdapter()
        live.offline_only = False
        with self.assertRaises(ValueError):
            commit_disconnect.run(request(), live)
        with self.assertRaises(ValueError):
            commit_disconnect.run(request(), live, live=True)
        report = commit_disconnect.run(request(edit=OTHER, allow_live_execution=True), live, live=True)
        self.assertEqual(report["live_execution"], "performed")

    def test_the_request_is_not_changed_and_repeats_agree(self):
        source = request()
        before = copy.deepcopy(source)
        reports = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as directory:
                reports.append(commit_disconnect.run(source, commit_disconnect.LoopbackAdapter(Path(directory))))
        self.assertEqual(source, before)
        self.assertEqual(*reports)

    def test_example_command(self):
        example = ROOT / "examples/resilience/commit-disconnect.json"
        for recovery, code in (("reconcile", 0), ("resend-new-operation", 1)):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(commit_disconnect.main([str(example), "--recovery", recovery]), code)
            self.assertEqual(json.loads(output.getvalue())["live_execution"], "not_performed")


class NotesServiceTests(unittest.TestCase):
    def test_one_operation_commits_once_and_a_changed_replay_conflicts(self):
        with tempfile.TemporaryDirectory() as directory, NotesService(Path(directory)) as service:
            self.assertEqual(service.write("op-1", "A", 17, "x")["status"], "committed")
            self.assertEqual(service.write("op-1", "A", 17, "x")["status"], "committed")
            self.assertEqual(service.write("op-1", "A", 17, "y")["status"], "conflict")
            self.assertEqual([row["body"] for row in service.commits()], ["x"])
            with self.assertRaises(ValueError):
                service.write("op-2", "A", "17", "x")
        with self.assertRaises(ValueError):
            NotesService(Path("/nonexistent"), fault="slow")


if __name__ == "__main__":
    unittest.main()
