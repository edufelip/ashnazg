import json
from pathlib import Path
import unittest

from scripts.session_status import (
    StatusError,
    normalize_status,
    observe_x86sim_session,
    produce_android_status,
    produce_x86sim_session_status,
    produce_x86sim_status,
    serialize_status,
)


FIXTURES = Path(__file__).parent / "fixtures" / "session-contract"


def status(**changes):
    value = {
        "schema": 1,
        "session_id": "opaque-session",
        "generation": 1,
        "owner_id": "runner",
        "backend": "x86sim",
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

    def test_real_backend_producers_preserve_observed_readiness_and_cleanup(self):
        lease = {"session_id": "opaque-session", "generation": 1, "owner_id": "runner", "mode": "pool"}
        x86 = produce_x86sim_status(
            lease,
            host={"state": "ready", "target": "pool-1"},
            reserve={"admitted": True},
            cleanup={"state": "unknown"},
        )
        self.assertEqual(x86["backend"], "x86sim")
        self.assertEqual(x86["readiness"]["observed_target"], "pool-1")
        android = produce_android_status(
            {**lease, "mode": "retained"},
            agent={"state": "ready", "target": "android-1"},
            reserve={"admitted": True},
            cleanup={"state": "pending"},
        )
        self.assertIn(android["backend"], {"adb", "avd", "redroid", "android-vm"})

    def test_producers_do_not_claim_ready_without_observed_target(self):
        lease = {"session_id": "opaque-session", "generation": 1, "owner_id": "runner", "mode": "pool"}
        with self.assertRaises(StatusError):
            produce_x86sim_status(lease, host={"state": "ready"}, reserve={"admitted": True}, cleanup={"state": "unknown"})

    def test_flow_done_without_cleanup_stays_unknown(self):
        lease = {"session_id": "opaque-session", "generation": 1, "owner_id": "runner", "mode": "pool"}
        status = produce_x86sim_status(
            lease,
            host={"state": "ready", "target": "pool-1"},
            reserve={"admitted": True},
            cleanup={"flow_done": True},
        )
        self.assertEqual(status["cleanup"]["state"], "unknown")

    def test_x86sim_session_requires_tree_target_before_claiming_ready(self):
        session = {
            "name": "ax1234",
            "state": "running",
            "home": True,
            "responsive": True,
            "input": "ready",
            "backboardd": True,
        }
        self.assertEqual(observe_x86sim_session(session), {"state": "degraded"})
        tree = {
            "schema": 1,
            "phone": "ax1234",
            "elements": [{"app": "com.example.app", "id": "login-guest-cta", "frame": [1, 2, 30, 40]}],
        }
        observed = observe_x86sim_session(session, tree=tree, target="login-guest-cta", bundle_id="com.example.app")
        self.assertEqual(observed, {"state": "ready", "target": "login-guest-cta"})

    def test_x86sim_session_rejects_mismatched_phone_and_duplicate_visible_target(self):
        session = {
            "name": "ax1234",
            "state": "running",
            "home": True,
            "responsive": True,
            "input": "ready",
            "backboardd": True,
        }
        with self.assertRaises(StatusError):
            observe_x86sim_session(
                session,
                tree={"phone": "ax9999", "elements": []},
                target="login-guest-cta",
            )
        duplicate = {
            "phone": "ax1234",
            "elements": [
                {"id": "login-guest-cta", "frame": [1, 2, 30, 40]},
                {"id": "login-guest-cta", "frame": [5, 6, 30, 40]},
            ],
        }
        self.assertEqual(
            observe_x86sim_session(session, tree=duplicate, target="login-guest-cta"),
            {"state": "degraded"},
        )

    def test_x86sim_session_producer_keeps_cleanup_and_reserve_evidence_explicit(self):
        value = produce_x86sim_session_status(
            {"session_id": "opaque-session", "generation": 2, "owner_id": "runner", "mode": "interactive"},
            session={
                "name": "ax1234",
                "state": "running",
                "home": True,
                "responsive": True,
                "input": "ready",
                "backboardd": True,
            },
            tree={"phone": "ax1234", "elements": [{"id": "login-guest-cta", "frame": [0, 0, 10, 10]}]},
            target="login-guest-cta",
            reserve={"admitted": True, "available_bytes": 1234},
            cleanup={"flow_done": True},
        )
        self.assertEqual(value["readiness"]["state"], "ready")
        self.assertEqual(value["reserve"]["available_bytes"], 1234)
        self.assertEqual(value["cleanup"]["state"], "unknown")

