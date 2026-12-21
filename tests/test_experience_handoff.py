import json
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from scripts.experience.handoff import acknowledge, request_handoff, resume_once
from scripts.experience.contracts import read_json


class WorkerHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "request.json"
        self.request = request_handoff(self.path, handoff_id="job1", reason="Confirm counter",
                                       expected_input="resume", expires_at=time.time()+60)
        self.snapshot = Mock(return_value={"snapshotId": 5, "truncated": False})
        self.check = Mock()
        self.dispatch = Mock()

    def attempt(self):
        return resume_once(self.path, self.request, previous_snapshot_id=4, check_lease=self.check,
                           snapshot=self.snapshot, dispatch=self.dispatch)

    def ack(self, response="resume"):
        acknowledge(self.path, "job1", response, now=time.time(), expected_revision=self.request["revision"])

    def test_wait_then_resume_requires_one_fresh_read(self):
        self.assertFalse(self.attempt())
        self.snapshot.assert_not_called()
        self.dispatch.assert_not_called()
        self.ack()
        self.assertTrue(self.attempt())
        self.snapshot.assert_called_once()
        self.dispatch.assert_called_once_with(self.snapshot.return_value)
        self.assertEqual(read_json(self.path)["status"], "consumed")

    def test_wrong_response_cannot_resume(self):
        self.ack("later")
        with self.assertRaises(ValueError):
            self.attempt()
        self.snapshot.assert_not_called()
        self.dispatch.assert_not_called()

    def test_stale_or_truncated_observations_keep_input_fenced(self):
        self.ack()
        for value in (None, {"snapshotId": 4}, {"snapshotId": 6, "truncated": True}):
            self.snapshot.return_value = value
            with self.assertRaises(ValueError):
                self.attempt()
        self.dispatch.assert_not_called()

    def test_lease_loss_during_snapshot_cannot_dispatch(self):
        self.ack()
        self.check.side_effect = [None, RuntimeError("revoked")]
        with self.assertRaisesRegex(RuntimeError, "revoked"):
            self.attempt()
        self.dispatch.assert_not_called()

    def test_expiry_during_snapshot_cannot_dispatch(self):
        self.ack()
        with patch("scripts.experience.handoff.time.time", side_effect=[time.time(), self.request["expires_at"]]):
            with self.assertRaises(TimeoutError):
                self.attempt()
        self.dispatch.assert_not_called()

    def test_lost_reply_cannot_dispatch_twice(self):
        self.ack()
        self.dispatch.side_effect = TimeoutError("lost reply")
        with self.assertRaises(TimeoutError):
            self.attempt()
        with self.assertRaises(ValueError):
            self.attempt()
        self.dispatch.assert_called_once()


class HandoffTests(unittest.TestCase):
    def test_acknowledgement_is_single_use_and_expiry_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            request_handoff(path, handoff_id="h1", reason="Approve fixture screen", expected_input="yes or no", expires_at=20)
            self.assertEqual(acknowledge(path, "h1", "yes", now=10)["status"], "acknowledged")
            with self.assertRaisesRegex(ValueError, "awaiting"):
                acknowledge(path, "h1", "yes", now=11)

    def test_wrong_id_expired_and_sensitive_input_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            request_handoff(path, handoff_id="h1", reason="Approve fixture screen", expected_input="yes or no", expires_at=20)
            with self.assertRaisesRegex(ValueError, "awaiting"):
                acknowledge(path, "wrong", "yes", now=10)
            with self.assertRaises(TimeoutError):
                acknowledge(path, "h1", "yes", now=20)
            with self.assertRaisesRegex(ValueError, "credential"):
                request_handoff(path, handoff_id="h2", reason="Enter password", expected_input="password", expires_at=30)

    def test_acknowledgement_requires_nonempty_response(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            request_handoff(path, handoff_id="h1", reason="Approve", expected_input="yes", expires_at=20)
            with self.assertRaisesRegex(ValueError, "response"):
                acknowledge(path, "h1", "  ", now=1)

    def test_acknowledgement_uses_revision_compare_and_swap(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            item = request_handoff(path, handoff_id="h1", reason="Approve", expected_input="yes", expires_at=20)
            with self.assertRaisesRegex(ValueError, "revision"):
                acknowledge(path, "h1", "yes", now=1, expected_revision="0" * 64)
            result = acknowledge(path, "h1", "yes", now=1, expected_revision=item["revision"])
            self.assertEqual(result["status"], "acknowledged")

    def test_request_does_not_overwrite_an_existing_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            request_handoff(path, handoff_id="h1", reason="Approve", expected_input="yes", expires_at=20)
            with self.assertRaisesRegex(ValueError, "exists"):
                request_handoff(path, handoff_id="h2", reason="Approve", expected_input="yes", expires_at=30)
            self.assertEqual(read_json(path)["id"], "h1")

    def test_acknowledgement_rejects_tampered_revision_and_nonwaiting_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff.json"
            request_handoff(path, handoff_id="h1", reason="Approve", expected_input="yes", expires_at=20)
            item = read_json(path)
            item["reason"] = "Changed after publication"
            path.write_text(json.dumps(item), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "revision"):
                acknowledge(path, "h1", "yes", now=1)

            # A caller cannot bypass single-use semantics by changing the
            # expected state to an already acknowledged value.
            request_handoff(path.with_name("second.json"), handoff_id="h2", reason="Approve",
                            expected_input="yes", expires_at=20)
            with self.assertRaisesRegex(ValueError, "awaiting"):
                acknowledge(path.with_name("second.json"), "h2", "yes", now=1,
                             expected_status="acknowledged")

    def test_handoff_rejects_symlinked_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actual = root / "actual"
            actual.mkdir()
            alias = root / "alias"
            alias.symlink_to(actual, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                request_handoff(alias / "handoff.json", handoff_id="h1", reason="Approve",
                                expected_input="yes", expires_at=20)

