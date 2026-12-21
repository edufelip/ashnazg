import json
from pathlib import Path
import unittest

from scripts.session_status import (
    StatusError,
    normalize_status,
    produce_android_status,
    serialize_status,
)


FIXTURES = Path(__file__).parent / "fixtures" / "session-contract"


def status(**changes):
    value = {
        "schema": 1,
        "session_id": "opaque-session",
        "generation": 1,
        "owner_id": "runner",
        "backend": "apple-sim",
        "mode": "fresh",
        "readiness": {"state": "unknown"},
        "reserve": {"admitted": False},
        "cleanup": {"state": "unknown"},
    }
    value.update(changes)
    return value


class SessionStatusContractTests(unittest.TestCase):
    def test_shared_valid_fixtures_round_trip_through_python_serializer(self):
        paths = sorted(FIXTURES.glob("valid-status*.json"))
        self.assertGreaterEqual(len(paths), 3)
        for path in paths:
            with self.subTest(path=path.name):
                value = json.loads(path.read_text(encoding="utf-8"))
                normalized = normalize_status(value)
                self.assertEqual(json.loads(serialize_status(value)), normalized)

    def test_shared_invalid_fixtures_are_rejected(self):
        paths = sorted(FIXTURES.glob("invalid-status*.json"))
        self.assertGreaterEqual(len(paths), 7)
        for path in paths:
            with self.subTest(path=path.name):
                with self.assertRaises(StatusError):
                    normalize_status(json.loads(path.read_text(encoding="utf-8")))

    def test_keeps_lease_identity_and_unknown_evidence_distinct(self):
        normalized = normalize_status(status())
        self.assertEqual(normalized["session_id"], "opaque-session")
        self.assertEqual(normalized["readiness"]["state"], "unknown")
        self.assertEqual(normalized["cleanup"]["state"], "unknown")

    def test_rejects_missing_or_invalid_lease_fields(self):
        for field, value in (("session_id", ""), ("generation", 0), ("owner_id", ""), ("backend", "darwin"), ("mode", "cold")):
            candidate = status(**{field: value})
            with self.subTest(field=field):
                with self.assertRaises(StatusError):
                    normalize_status(candidate)

    def test_rejects_unverified_reserve_and_cleanup_claims(self):
        with self.assertRaises(StatusError):
            normalize_status(status(reserve={"admitted": "yes"}))
        with self.assertRaises(StatusError):
            normalize_status(status(reserve={"admitted": False, "available_bytes": -1}))
        with self.assertRaises(StatusError):
            normalize_status(status(cleanup={"state": "clean"}))
        clean = status(cleanup={"state": "clean", "device_empty": True, "helpers_empty": True})
        self.assertEqual(normalize_status(clean)["cleanup"]["state"], "clean")

    def test_rejects_arbitrary_diagnostics_outside_normalized_payload(self):
        candidate = status(build={"bundle_id": "com.example.app", "secret": "no"}, debug="drop")
        with self.assertRaises(StatusError):
            normalize_status(candidate)

    def test_android_producer_preserve_observed_readiness_and_cleanup(self):
        lease = {"session_id": "opaque-session", "generation": 1, "owner_id": "runner", "mode": "pool"}
        android = produce_android_status(
            {**lease, "mode": "retained"},
            agent={"state": "ready", "target": "android-1"},
            reserve={"admitted": True},
            cleanup={"state": "pending"},
        )
        self.assertEqual(android["backend"], "adb")
        self.assertEqual(android["readiness"]["observed_target"], "android-1")
        self.assertEqual(android["cleanup"]["state"], "pending")

    def test_producers_do_not_claim_ready_without_observed_target(self):
        lease = {"session_id": "opaque-session", "generation": 1, "owner_id": "runner", "mode": "pool"}
        with self.assertRaises(StatusError):
            produce_android_status(lease, agent={"state": "ready"}, reserve={"admitted": True}, cleanup={"state": "unknown"})

    def test_flow_done_without_cleanup_stays_unknown(self):
        lease = {"session_id": "opaque-session", "generation": 1, "owner_id": "runner", "mode": "pool"}
        status = produce_android_status(
            lease,
            agent={"state": "ready", "target": "pool-1"},
            reserve={"admitted": True},
            cleanup={"flow_done": True},
        )
        self.assertEqual(status["cleanup"]["state"], "unknown")
