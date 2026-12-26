"""Focused offline safety tests for the live debugging console."""

from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from scripts.workflows import console


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "workflows" / "console-session.json"


class RecordingAdapter(console.TrustedSessionAdapter):
    def __init__(self, *, session_id: str = "session-a", barrier: threading.Event | None = None):
        self._session_id = session_id
        self.snapshot_id = 0
        self.calls: list[tuple[str, object]] = []
        self.barrier = barrier

    @property
    def session_id(self):
        return self._session_id

    def read_model(self):
        self.snapshot_id += 1
        self.calls.append(("snapshot", self.snapshot_id))
        return {
            "session_id": self._session_id,
            "snapshot_id": self.snapshot_id,
            "devices": [{"id": "phone-a", "state": "ready"}],
            "screenshots": [],
            "logs": [{"message": "authorization: should-not-leak", "token": "secret-token"}],
            "network": [{"url": "https://fixture.invalid/path?q=secret"}],
            "resources": [{"name": "cpu", "value": "12%"}],
        }

    def dispatch_action(self, action):
        self.calls.append(("action", dict(action)))
        if self.barrier is not None:
            self.barrier.wait(timeout=2)
        return {"accepted": True, "authorization": "not-retained", "action": dict(action)}


class MarkerlessAdapter(RecordingAdapter):
    def read_model(self):
        model = super().read_model()
        model.pop("snapshot_id", None)
        return model


class WorkflowConsoleTest(unittest.TestCase):
    def test_fixture_contains_all_panels_and_redaction_is_recursive(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        adapter = console.FixtureSessionAdapter(fixture)
        controller = console.ConsoleController(adapter)
        model = controller.snapshot()

        self.assertEqual({"devices", "screenshots", "logs", "network", "resources"},
                         set(model["sections"]))
        serialized = json.dumps(model)
        self.assertNotIn("fixture-token-do-not-retain", serialized)
        self.assertNotIn("?token=", serialized)
        self.assertIn("<redacted>", serialized)

    def test_untrusted_adapter_is_rejected_before_any_operation(self):
        class Fake:
            session_id = "session-a"

            def read_model(self):
                raise AssertionError("must not be called")

            def dispatch_action(self, action):
                raise AssertionError("must not be called")

        with self.assertRaises(console.TrustError):
            console.ConsoleController(Fake())

    def test_worked_example_invalidates_agent_tap_on_human_takeover(self):
        adapter = RecordingAdapter()
        controller = console.ConsoleController(adapter, epoch=9)
        controller.snapshot()
        queued = controller.queue_action({"kind": "tap", "target": "A"}, "agent", 9)

        state = controller.request_takeover("human", "inspect the screen", 60)
        self.assertEqual((state["owner_id"], state["epoch"], state["state"]),
                         ("human", 10, "human_owned"))
        with self.assertRaises(console.EpochError):
            controller.dispatch_queued(queued["command_id"], "agent", 9)
        self.assertEqual([kind for kind, _ in adapter.calls], ["snapshot"])

    def test_queued_command_cannot_cross_session_identity(self):
        first_adapter = RecordingAdapter(session_id="session-a")
        second_adapter = RecordingAdapter(session_id="session-b")
        first = console.ConsoleController(first_adapter)
        second = console.ConsoleController(second_adapter)
        first.snapshot()
        second.snapshot()
        queued = first.queue_action({"kind": "key", "key": "ENTER"}, "agent", 0)
        with self.assertRaises(console.EpochError):
            second.dispatch_queued(queued["command_id"], "agent", 0)
        self.assertEqual([kind for kind, _ in second_adapter.calls], ["snapshot"])

    def test_only_active_human_can_return_and_late_ack_is_fenced(self):
        clock = [100.0]
        adapter = RecordingAdapter()
        controller = console.ConsoleController(adapter, clock=lambda: clock[0])
        controller.snapshot()
        state = controller.request_takeover("alice", "debug", 5, now=clock[0])
        self.assertEqual(state["epoch"], 1)
        with self.assertRaises(console.OwnershipError):
            controller.request_takeover("bob", "steal", 5, now=clock[0])
        with self.assertRaises(console.OwnershipError):
            controller.return_to_agent("bob", 1, now=clock[0])
        clock[0] = 106.0
        expired = controller.expire(now=clock[0])
        self.assertEqual((expired["state"], expired["frozen"], expired["epoch"]),
                         ("frozen", True, 2))
        with self.assertRaises(console.EpochError):
            controller.return_to_agent("alice", 1, now=clock[0])
        returned = controller.return_to_agent("alice", 2, now=clock[0])
        self.assertEqual((returned["state"], returned["requires_snapshot"], returned["epoch"]),
                         ("awaiting_snapshot", True, 3))

    def test_older_human_snapshot_cannot_lower_the_resume_threshold(self):
        adapter = RecordingAdapter()
        adapter.snapshot_id = 9
        controller = console.ConsoleController(adapter)
        controller.snapshot()
        takeover = controller.request_takeover("alice", "inspect", 30)
        adapter.snapshot_id = 0
        controller.snapshot()
        controller.return_to_agent("alice", takeover["epoch"])
        with self.assertRaises(console.FreshSnapshotError):
            controller.snapshot()
        adapter.snapshot_id = 10
        self.assertEqual(controller.snapshot()["console"]["state"], "agent_owned")

    def test_markerless_snapshot_cannot_resume_agent_after_handoff(self):
        adapter = MarkerlessAdapter()
        controller = console.ConsoleController(adapter)
        controller.snapshot()
        takeover = controller.request_takeover("alice", "inspect", 30)
        controller.return_to_agent("alice", takeover["epoch"])
        with self.assertRaises(console.FreshSnapshotError):
            controller.snapshot()
        with self.assertRaises(console.FreshSnapshotError):
            controller.queue_action({"kind": "key", "key": "ENTER"}, "agent", controller.epoch)

    def test_authorization_redaction_consumes_the_whole_credential(self):
        for scheme in ("Bearer", "Basic", "bAsIc"):
            header = f"Authorization: {scheme} CANARY123"
            with self.subTest(scheme=scheme):
                self.assertNotIn("CANARY123", json.dumps(console.redact({header: header})))
                self.assertNotIn("CANARY123", console.redact(header))

    def test_takeover_reason_redacts_bearer_credentials(self):
        controller = console.ConsoleController(RecordingAdapter())
        controller.snapshot()
        state = controller.request_takeover("alice", "Bearer CANARY123", 30)
        serialized = json.dumps(state)
        self.assertNotIn("CANARY123", serialized)
        self.assertIn("Bearer <redacted>", serialized)

    def test_large_valid_screenshot_survives_model_bounding(self):
        payload = base64.b64encode(b"png-payload" * 900).decode("ascii")
        image = "data:image/png;base64," + payload
        self.assertGreater(len(image), console.MAX_TEXT)
        adapter = RecordingAdapter()
        original_read = adapter.read_model

        def read_model():
            model = original_read()
            model["screenshots"] = [{"id": "shot", "src": image}]
            return model

        adapter.read_model = read_model
        model = console.ConsoleController(adapter).snapshot()
        self.assertEqual(model["screenshots"][0]["src"], image)
        self.assertEqual(model["sections"]["screenshots"][0]["src"], image)

    def test_command_ids_always_satisfy_dispatch_identifier_rules(self):
        from unittest.mock import patch
        controller = console.ConsoleController(RecordingAdapter())
        controller.snapshot()
        for prefix in ("-", "_"):
            with patch.object(console.secrets, "token_urlsafe", return_value=prefix + "valid-entropy"):
                item = controller.queue_action({"kind": "key", "key": "ENTER"}, "agent", controller.epoch)
                result = controller.dispatch_queued(item["command_id"], "agent", controller.epoch)
                self.assertEqual(result["status"], "dispatched")

    def test_return_requires_fresh_snapshot_before_agent_input(self):
        adapter = RecordingAdapter()
        controller = console.ConsoleController(adapter)
        controller.snapshot()
        takeover = controller.request_takeover("alice", "inspect", 30)
        controller.return_to_agent("alice", takeover["epoch"])
        with self.assertRaises(console.FreshSnapshotError):
            controller.queue_action({"kind": "key", "key": "ENTER"}, "agent", controller.epoch)
        refreshed = controller.snapshot()
        self.assertEqual(refreshed["console"]["state"], "agent_owned")
        queued = controller.queue_action({"kind": "key", "key": "ENTER"}, "agent", controller.epoch)
        self.assertEqual(controller.dispatch_queued(queued["command_id"], "agent", controller.epoch)["status"], "dispatched")

    def test_dispatch_and_takeover_are_linearized_under_a_barrier(self):
        barrier = threading.Event()
        entered = threading.Event()

        class BarrierAdapter(RecordingAdapter):
            def dispatch_action(self, action):
                entered.set()
                return super().dispatch_action(action)

        adapter = BarrierAdapter(barrier=barrier)
        controller = console.ConsoleController(adapter)
        controller.snapshot()
        command = controller.queue_action({"kind": "tap", "target": "A"}, "agent", 0)
        dispatch_result: list[object] = []
        takeover_result: list[object] = []

        def dispatch():
            try:
                dispatch_result.append(controller.dispatch_queued(command["command_id"], "agent", 0))
            except Exception as exc:  # pragma: no cover - assertion below reports it
                dispatch_result.append(exc)

        def takeover():
            try:
                takeover_result.append(controller.request_takeover("alice", "inspect", 30))
            except Exception as exc:  # pragma: no cover - assertion below reports it
                takeover_result.append(exc)

        worker = threading.Thread(target=dispatch)
        worker.start()
        self.assertTrue(entered.wait(1))
        handoff = threading.Thread(target=takeover)
        handoff.start()
        time.sleep(0.03)
        self.assertTrue(handoff.is_alive(), "takeover must wait for the in-flight owner operation")
        barrier.set()
        worker.join(2)
        handoff.join(2)
        self.assertEqual(len(dispatch_result), 1)
        self.assertEqual(len(takeover_result), 1)
        self.assertFalse(isinstance(dispatch_result[0], Exception))
        self.assertFalse(isinstance(takeover_result[0], Exception))
        self.assertEqual([kind for kind, _ in adapter.calls].count("action"), 1)
        self.assertEqual(controller.state()["owner_id"], "alice")

    def test_html_is_self_contained_and_never_executes_model_text(self):
        adapter = RecordingAdapter()
        controller = console.ConsoleController(adapter)
        model = controller.snapshot()
        model["logs"].append({"message": "</script><script>evil()</script>"})
        document = console.render_html(model)
        self.assertIn("Devices", document)
        self.assertIn("textContent", document)
        self.assertNotIn("<script>evil()", document)
        self.assertIn("\\u003c/script\\u003e", document)
        self.assertNotIn("fixture.invalid/path?q=secret", document)
        self.assertNotIn("src=\"https://", document)
        self.assertNotIn("eval(", document)

    def _request(self, connection, method, path, *, body=None, headers=None):
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        return response.status, dict(response.getheaders()), data

    def test_loopback_server_requires_bearer_and_fences_origin(self):
        adapter = RecordingAdapter()
        controller = console.ConsoleController(adapter)
        controller.snapshot()
        server = console.create_server(controller, host="127.0.0.1", token="t" * 40)
        host, port = server.server_address[:2]
        serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        serving.start()
        connection = http.client.HTTPConnection(host, port, timeout=2)
        try:
            status, headers, shell = self._request(connection, "GET", "/")
            self.assertEqual(status, 200)
            self.assertNotIn("Set-Cookie", headers)
            self.assertNotIn(b"t" * 40, shell)
            self.assertNotIn(b"should-not-leak", shell)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            status, _, _ = self._request(connection, "GET", "/state")
            self.assertEqual(status, 401)
            auth = {"Authorization": "Bearer " + server.auth_token}
            status, _, state = self._request(connection, "GET", "/state", headers=auth)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(state)["session_id"], "session-a")
            payload = json.dumps({"human_id": "alice", "reason": "inspect", "timeout_seconds": 30})
            status, _, _ = self._request(connection, "POST", "/takeover", body=payload,
                                         headers={**auth, "Content-Type": "application/json"})
            self.assertEqual(status, 403)
            status, _, result = self._request(connection, "POST", "/takeover", body=payload,
                                              headers={**auth, "Origin": server.allowed_origin,
                                                       "Content-Type": "application/json"})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(result)["console"]["owner_id"], "alice")
        finally:
            connection.close()
            server.shutdown()
            serving.join(2)
            server.server_close()
        with self.assertRaises(console.ConsoleError):
            console.create_server(controller, host="0.0.0.0", token="t" * 40)

    def test_cli_writes_a_new_redacted_html_sample_without_server(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "console.html"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(console.main(["console", "--fixture", str(FIXTURE), "--html", str(target)]), 0)
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["live_execution"], "not_performed")
            self.assertTrue(target.is_file())
            document = target.read_text(encoding="utf-8")
            self.assertNotIn("fixture-token-do-not-retain", document)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(console.main(["console", "--fixture", str(FIXTURE), "--html", str(target)]), 2)


if __name__ == "__main__":
    unittest.main()
