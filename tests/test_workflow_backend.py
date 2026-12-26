"""Deterministic loopback dependency backend tests."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock


def _record_request(*, run_id: str = "backend-record", requests=None, **extra):
    value = {
        "schema": 1,
        "run_id": run_id,
        "mode": "record",
        "fixture": "owned-default",
        "allow_loopback": True,
        "clock": {"start": 100.0, "advances": [0.5, 1.0]},
        "requests": requests or [
            {"method": "GET", "path": "/v1/state"},
            {"method": "POST", "path": "/v1/write",
             "body": {"key": "alpha", "value": "one", "revision": 0}},
            {"method": "GET", "path": "/v1/state"},
        ],
    }
    value.update(extra)
    return value


class _FailingAdapter:
    offline_only = True
    network_calls = 0

    def __init__(self):
        self.calls = []

    def request(self, method, path, *, headers, body, timeout):
        self.calls.append((method, path))
        raise RuntimeError("adapter secret must not escape")

    def reset(self):
        self.calls.append("reset")
        return True

    def close(self):
        self.calls.append("close")
        return True


class _ResetFailureAdapter(_FailingAdapter):
    def request(self, method, path, *, headers, body, timeout):
        return {"status": 200, "headers": {}, "body": {"ok": True}}

    def reset(self):
        self.calls.append("reset")
        return False


class WorkflowBackendTests(unittest.TestCase):
    def test_loopback_record_replay_is_deterministic_and_resets_state(self):
        from scripts.workflows.backend import run

        request = _record_request()
        before = copy.deepcopy(request)
        recorded = run(request)
        self.assertEqual(recorded["status"], "passed")
        self.assertEqual(recorded["outcome"], "passed")
        self.assertEqual(recorded["live_execution"], "loopback_fixture")
        self.assertEqual(recorded["network_calls"], 0)
        self.assertEqual(recorded["external_calls"], 0)
        self.assertTrue(recorded["reset_verified"])
        self.assertEqual(recorded["clock"]["now"], 101.5)
        self.assertEqual(recorded["state"]["values"], {"alpha": "one"})
        self.assertEqual(request, before)

        replay_request = {
            "schema": 1,
            "run_id": "backend-replay",
            "mode": "replay",
            "fixture": "owned-default",
            "clock": {"start": 100.0, "advances": [0.5, 1.0]},
            "requests": request["requests"],
            "recording": recorded["recording"],
        }
        replayed = run(replay_request)
        self.assertEqual(replayed["status"], "passed")
        self.assertEqual(replayed["live_execution"], "replayed")
        self.assertEqual(replayed["events"], recorded["events"])
        self.assertEqual(replayed["state"], recorded["state"])
        self.assertEqual(replayed["recording"], recorded["recording"])

        # Every run gets a fresh fixture; a second recording starts at revision 0.
        fresh = run(_record_request(run_id="backend-fresh", requests=[
            {"method": "GET", "path": "/v1/state"},
        ]))
        self.assertEqual(fresh["status"], "passed")
        self.assertEqual(fresh["state"], {"revision": 0, "values": {}})

    def test_injected_faults_are_bounded_and_deterministic_across_128_trials(self):
        from scripts.workflows.backend import run

        faults = ("offline", "timeout", "expired_auth", "conflicting_write")
        reports = []
        for trial in range(128):
            fault = faults[trial % len(faults)]
            if fault == "conflicting_write":
                requests = [{"method": "POST", "path": "/v1/write",
                             "body": {"key": "k", "value": trial, "revision": 99}}]
            else:
                requests = [{"method": "GET", "path": "/v1/state", "fault": fault}]
            request = _record_request(run_id=f"fault-{trial:03d}", requests=requests,
                                      clock={"start": 10.0, "advances": [0.25]})
            report = run(request)
            reports.append(report)
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["reason"], fault)
            self.assertTrue(report["reset_verified"])
            self.assertEqual(report["external_calls"], 0)
            self.assertLessEqual(len(report["events"]), 4)
        self.assertEqual(
            [(report["run_id"], report["reason"]) for report in reports[:8]],
            [(f"fault-{trial:03d}", faults[trial % len(faults)]) for trial in range(8)],
        )

    def test_concurrent_runs_are_isolated_and_have_stable_event_order(self):
        from scripts.workflows.backend import run

        def one(index):
            request = _record_request(
                run_id=f"parallel-{index:02d}",
                requests=[
                    {"method": "POST", "path": "/v1/write",
                     "body": {"key": "same", "value": index, "revision": 0}},
                    {"method": "GET", "path": "/v1/state"},
                ],
                clock={"start": 200.0, "advances": [0.0, 0.0]},
            )
            return run(request)

        with ThreadPoolExecutor(max_workers=8) as pool:
            reports = list(pool.map(one, range(24)))
        self.assertEqual(sorted(report["run_id"] for report in reports),
                         [f"parallel-{index:02d}" for index in range(24)])
        for index, report in enumerate(sorted(reports, key=lambda item: item["run_id"])):
            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["state"]["values"], {"same": index})
            self.assertEqual([event["seq"] for event in report["events"]], [0, 1])

    def test_security_boundary_rejects_public_upstream_credentials_and_replay_drift(self):
        from scripts.workflows.backend import run

        for upstream in ("http://example.com", "http://8.8.8.8:80", "https://127.0.0.1:1",
                         f"http://user:{secrets.token_hex(8)}@127.0.0.1:1"):
            with self.subTest(upstream=upstream):
                request = _record_request(upstream=upstream)
                with self.assertRaises(ValueError):
                    run(request)

        secret = _record_request(requests=[
            {"method": "POST", "path": "/v1/write",
             "body": {"password": secrets.token_hex(16), "revision": 0}},
        ])
        with self.assertRaises(ValueError):
            run(secret)

        recorded = run(_record_request())
        drift = {
            "schema": 1,
            "run_id": "replay-drift",
            "mode": "replay",
            "fixture": "owned-default",
            "requests": [
                {"method": "GET", "path": "/v1/state"},
                {"method": "GET", "path": "/v1/state"},
                {"method": "GET", "path": "/v1/state"},
            ],
            "recording": recorded["recording"],
        }
        replayed = run(drift)
        self.assertEqual(replayed["status"], "failed")
        self.assertEqual(replayed["reason"], "replay_mismatch")
        self.assertNotIn("do-not-print", json.dumps(replayed, sort_keys=True))

    def test_replay_rejects_adapter_and_preserves_json_types(self):
        from scripts.workflows import backend

        recorded = backend.run(_record_request())
        replay_request = {
            "schema": 1, "run_id": "replay-types", "mode": "replay",
            "fixture": "owned-default", "requests": copy.deepcopy(_record_request()["requests"]),
            "recording": copy.deepcopy(recorded["recording"]),
        }
        replay_request["requests"][1]["body"]["revision"] = False
        replayed = backend.run(replay_request)
        self.assertEqual(replayed["status"], "failed")
        self.assertEqual(replayed["reason"], "replay_mismatch")
        with self.assertRaises(ValueError):
            backend.run(replay_request, _FailingAdapter())

    def test_failed_adapter_reset_cannot_report_passed(self):
        from scripts.workflows import backend

        report = backend.run(_record_request(requests=[
            {"method": "GET", "path": "/v1/state"},
        ]), _ResetFailureAdapter())
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["reason"], "reset_failed")
        self.assertFalse(report["reset_verified"])

    def test_raising_reset_does_not_skip_adapter_close(self):
        from scripts.workflows import backend

        class RaisingReset(_ResetFailureAdapter):
            def reset(self):
                raise RuntimeError("private diagnostics")

        adapter = RaisingReset()
        report = backend.run(_record_request(), adapter)
        self.assertEqual(report["status"], "failed")
        self.assertFalse(report["reset_verified"])
        self.assertTrue(report["cleanup_verified"])
        self.assertEqual(adapter.calls[-1], "close")

    def test_upstream_recording_does_not_claim_owned_fixture(self):
        from scripts.workflows import backend

        fixture = backend.LoopbackFixture(backend.FixtureClock(0), backend._StateModel({}))
        fixture.start()
        try:
            config = _record_request(upstream=f"http://127.0.0.1:{fixture.port}")
            report = backend.run(config)
            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["live_execution"], "loopback_upstream")
            self.assertEqual(report["state"]["revision"], 1)
            self.assertEqual(report["reset_scope"], "local_state_model")
            self.assertIsNone(report["upstream_reset_verified"])
            with self.assertRaises(ValueError):
                backend.run(config, _FailingAdapter())
        finally:
            fixture.close()

    def test_credential_shaped_response_text_is_rejected_before_receipt(self):
        from scripts.workflows import backend

        for body in ({"message": "Bearer CANARY123"},
                     {"message": "Basic CANARY123"},
                     {"message": "token=CANARY123"},
                     {"Bearer CANARY123": "opaque"}):
            with self.subTest(body=body):
                credential_body = body

                class CredentialAdapter:
                    offline_only = True
                    network_calls = 0

                    def request(self, method, path, *, headers, body, timeout):
                        return backend.HTTPResult(200, {}, credential_body)

                report = backend.run(_record_request(requests=[
                    {"method": "GET", "path": "/v1/state"},
                ]), CredentialAdapter())
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["reason"], "adapter_error")
                self.assertNotIn("CANARY123", json.dumps(report, sort_keys=True))

        for body in ("token=CANARY123", {"token=CANARY123": "opaque"}):
            with self.subTest(request_body=body):
                with self.assertRaises(ValueError):
                    backend.run(_record_request(requests=[
                        {"method": "POST", "path": "/v1/write", "body": body},
                    ]))

    def test_adapter_failure_returns_fixed_reason_and_resets_owned_state(self):
        from scripts.workflows.backend import run

        adapter = _FailingAdapter()
        request = _record_request(run_id="adapter-failure", requests=[
            {"method": "GET", "path": "/v1/state"},
        ])
        report = run(request, adapter)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertTrue(report["reset_verified"])
        self.assertTrue(report["cleanup_verified"])
        self.assertEqual(adapter.calls, [("GET", "/v1/state"), "reset", "close"])
        self.assertNotIn("adapter secret", json.dumps(report, sort_keys=True))

    def test_cli_reads_fixture_and_writes_only_sanitized_json(self):
        from scripts.workflows import backend

        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / "backend.json"
            fixture.write_text(json.dumps(_record_request()), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = backend.main(["backend", "--input", str(fixture)])
            self.assertEqual(code, 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report["operation"], "backend")
            self.assertEqual(report["status"], "passed")
            self.assertNotIn("127.0.0.1:", output.getvalue())

    def test_no_socket_is_created_for_replay(self):
        from scripts.workflows import backend

        recorded = backend.run(_record_request())
        request_rows = _record_request()["requests"]
        request = {
            "schema": 1,
            "run_id": "replay-no-socket",
            "mode": "replay",
            "fixture": "owned-default",
            "requests": request_rows,
            "recording": recorded["recording"],
        }
        with mock.patch.object(backend.http.client, "HTTPConnection",
                               side_effect=AssertionError("replay opened socket")):
            report = backend.run(request)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["network_calls"], 0)
        self.assertEqual(request["requests"], request_rows)


if __name__ == "__main__":
    unittest.main()
