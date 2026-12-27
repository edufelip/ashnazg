"""Offline native / embedded browsing boundary tests."""
from __future__ import annotations

import contextlib
import copy
import hmac
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.workflows import hybrid

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/workflows"


def read(name):
    return json.loads((EXAMPLES / name).read_text())


class RecordingDriver:
    def __init__(self, states):
        self.states = iter(states)
        self.calls = []

    def exchange(self, command):
        self.calls.append(command["op"])
        return next(self.states)

    def close(self):
        self.calls.append("close")


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.plan = read("hybrid-help.json")
        self.states = read("hybrid-help-fixture.json")
        self.driver = RecordingDriver(self.states)

    def test_same_title_wrong_origin(self):
        self.states[1].update(origin="https://other.example.test", title="Help")
        result = hybrid.run(self.plan, self.driver)
        self.assertEqual(result["reason"], "origin_mismatch")
        self.assertFalse(result["passed"])
        self.assertEqual(result["web_actions"], 0)
        self.assertEqual(self.driver.calls, ["observe", "tap", "close"])

    def test_duplicate_screen_on_back(self):
        self.states[-1]["depth"] = 2
        result = hybrid.run(self.plan, self.driver)
        self.assertEqual(result["reason"], "stack_mismatch")
        self.assertFalse(result["returned"])
        self.assertEqual(self.driver.calls, ["observe", "tap", "tap", "back", "close"])

    def test_success_has_separate_observations_and_one_back(self):
        result = hybrid.run(self.plan, self.driver)
        self.assertTrue(result["passed"])
        self.assertTrue(result["returned"])
        self.assertEqual(result["mode"], "fixture")
        self.assertEqual(result["actions"], 3)
        self.assertEqual(result["web_actions"], 2)
        self.assertEqual(self.driver.calls, ["observe", "tap", "tap", "back", "close"])
        self.assertEqual([s["marker"] for s in result["observations"]],
                         ["settings", "help", "returns_policy", "settings"])
        self.assertNotIn("demo-help", json.dumps(result))

    def test_origin_and_redirect_confusion(self):
        for host in ["other.example.test", "help.example.test.attacker.test", "help.example.test.",
                     "help.example.test:8443", "help.example.test:", "help.example.test:000443",
                     "help.example.test:65536", "help.example.test:0", "help.example.test@evil.test",
                     "user:secret@help.example.test", "help.exa\tmple.test", "help.example.test?token=x",
                     "help.example.test#fragment", "help.example.test/path", "help.example.test\\@evil",
                     "ｈelp.example.test", "help.example.test\n", "*.example.test"]:
            with self.subTest(host=host):
                self.states[1]["origin"] = "https://" + host
                result = hybrid.run(self.plan, RecordingDriver(self.states))
                self.assertEqual(result["reason"], "origin_mismatch")
                self.assertEqual(result["web_actions"], 0)
        for value in [None, [], 12, "http://help.example.test", "file:///secret", "javascript:alert(1)"]:
            self.states[1]["origin"] = value
            self.assertEqual(hybrid.run(self.plan, RecordingDriver(self.states))["reason"], "origin_mismatch")
        self.states[1]["origin"] = "https://HELP.example.test:443"
        self.assertTrue(hybrid.run(self.plan, self.driver)["passed"])

    def test_ownership_context_and_marker_checked_on_each_transition(self):
        for i in range(len(self.states)):
            errors = [
                ({"app": "alien.debug"}, "owner_mismatch"),
                ({"surface": "browser"}, "surface_mismatch"),
                ({"depth": True}, "stack_mismatch"),
                ({"marker": "another_route"}, "marker_mismatch"),
            ]
            if i:
                errors.append(({"session_id": "stale"}, "session_mismatch"))
            if i in (1, 2):
                errors += [({"context": "other"}, "context_mismatch"),
                           ({"frame": "child"}, "context_mismatch"),
                           ({"committed": 1}, "context_mismatch"),
                           ({"redirects": None}, "redirect_mismatch"),
                           ({"redirects": ["https://tracker.test"]}, "redirect_mismatch"),
                           ({"origin": "https://other.test"}, "origin_mismatch")]
            else:
                errors.append(({"context": "leftover_web"}, "context_mismatch"))
            for change, reason in errors:
                with self.subTest(index=i, change=change):
                    states = copy.deepcopy(self.states)
                    states[i].update(change)
                    driver = RecordingDriver(states)
                    result = hybrid.run(self.plan, driver)
                    self.assertEqual(result["reason"], reason)
                    self.assertEqual(result["actions"], i)
                    self.assertEqual(driver.calls, ["observe", "tap", "tap", "back"][:i+1] + ["close"])

    def test_only_exact_explicit_redirect_chain_in_other_app(self):
        plan = read("hybrid-checkout.json")
        states = read("hybrid-checkout-fixture.json")
        self.assertTrue(hybrid.run(plan, RecordingDriver(states))["passed"])
        self.assertEqual(hybrid.run(self.plan, RecordingDriver(states))["reason"], "owner_mismatch")
        for chain in [[], ["https://identity.shop.test"], list(reversed(states[2]["redirects"])),
                      ["https://identity.shop.test", "https://outside.shop.test"]]:
            states[2]["redirects"] = chain
            result = hybrid.run(plan, RecordingDriver(states))
            self.assertEqual(result["reason"], "redirect_mismatch")
            self.assertEqual(result["web_actions"], 1)

    def test_all_plans_preflight_before_contact(self):
        for budget in [False, 3.0, 0, 2, 33, "3"]:
            driver = RecordingDriver(self.states)
            result = hybrid.run(dict(self.plan, budget=budget), driver)
            self.assertEqual((result["reason"], driver.calls), ("invalid_budget", ["close"]))
        for i, change in [(1, {"op": "evaluate"}), (0, {"target": "x; touch /tmp/unwanted"}),
                          (2, {"op": "tap", "target": "pay"}), (2, {"redirects": ["*"]}),
                          (1, {"text": "secret"}), (3, {"marker": "wrong"}), (1, {"url": "secret"}),
                          (0, {"op": "back"}), (1, {"redirects": ["https://a.test"] * 9})]:
            plan = copy.deepcopy(self.plan)
            plan["steps"][i].update(change)
            driver = RecordingDriver(self.states)
            result = hybrid.run(plan, driver)
            self.assertFalse(result["passed"])
            self.assertEqual(driver.calls, ["close"])
            self.assertNotIn("secret", json.dumps(result))

    def test_target_must_be_unique_and_action_allowed(self):
        for controls in [None, [], ["tap:pay"], ["tap:returns"] * 2, ["choose:returns"]]:
            self.states[1]["controls"] = controls
            result = hybrid.run(self.plan, RecordingDriver(self.states))
            self.assertEqual(result["reason"], "control_unavailable")
            self.assertEqual(result["web_actions"], 0)

    def test_adapter_errors_do_not_retry_or_disclose(self):
        self.assertEqual(hybrid.run(self.plan, object())["reason"], "unsupported_driver")
        self.states[1]["text"] = "secret"
        self.states[1]["session_token"] = "secret"
        with tempfile.TemporaryDirectory() as directory:
            sentinel = Path(directory).resolve() / "unrelated"
            sentinel.write_text("safe")

            def broken():
                yield from self.states[:2]
                raise RuntimeError("secret")

            driver = RecordingDriver(broken())
            result = hybrid.run(self.plan, driver)
            self.assertEqual(result["reason"], "adapter_failure")
            self.assertNotIn("secret", json.dumps(result))
            self.assertEqual(driver.calls, ["observe", "tap", "tap", "close"])
            self.assertEqual(sentinel.read_text(), "safe")
        self.driver.close = mock.Mock(side_effect=ValueError("secret"))
        result = hybrid.run(self.plan, self.driver)
        self.assertEqual(result["reason"], "cleanup_failure")
        self.assertFalse(result["passed"])
        self.assertNotIn("secret", json.dumps(result))

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hybrid.main(["hybrid", *map(str, args)])
        return code, out.getvalue(), err.getvalue()

    @mock.patch.object(hybrid.socket, "socket", side_effect=AssertionError("unexpected contact"))
    def test_cli_examples_and_no_live_fallback(self, connect):
        with tempfile.TemporaryDirectory() as directory:
            for name in ["help", "checkout"]:
                plan = EXAMPLES / f"hybrid-{name}.json"
                path = Path(directory).resolve() / name
                args = [plan, "--fixture", EXAMPLES / f"hybrid-{name}-fixture.json", "--output", path]
                code, out, err = self.cli(*args)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), json.loads(path.read_text()))
                self.assertEqual(json.loads(out)["mode"], "fixture")
                self.assertEqual(path.stat().st_mode & 0o077, 0)
                self.assertEqual(self.cli(*args)[0], 2)
                self.assertEqual(self.cli(*args, "--port", 3456)[0], 2)
                self.assertEqual(self.cli(plan, "--live")[0], 2)
            bad = Path(directory).resolve() / "bad"
            bad.write_text('{"app":"secret","app":"other"}')
            code, out, err = self.cli(bad, "--live")
            self.assertEqual(code, 2)
            self.assertNotIn("secret", out + err)
        connect.assert_not_called()

    @mock.patch.object(hybrid.socket, "socket")
    def test_private_proof_and_app_pinning_before_connection(self, connect):
        with tempfile.TemporaryDirectory() as directory:
            proof = Path(directory).resolve() / "binding"
            proof.write_text(json.dumps({"key": "ab" * 32, "app": "other.debug", "session_id": "demo-help"}))
            args = [EXAMPLES / "hybrid-help.json", "--live", "--port", 12345, "--proof-file"]
            proof.chmod(0o644)
            self.assertIn("unsafe_proof", self.cli(*args, proof)[2])
            proof.chmod(0o600)
            self.assertIn("invalid_binding", self.cli(*args, proof)[2])
            link = Path(directory).resolve() / "link"
            link.symlink_to(proof)
            self.assertEqual(self.cli(*args, link)[0], 2)
        connect.assert_not_called()

    def bridge(self, fault=None):
        """Independently encode the Android peer's wire format. Never open a network socket."""
        sock = mock.Mock()
        secret = bytes(range(32))
        binding = {"app": self.plan["app"], "session_id": "demo-help", "key": secret.hex()}
        commands = []
        replies = []
        chain = None

        def send(frame):
            nonlocal chain
            self.assertTrue(frame.endswith(b"\n"))
            if chain is None:
                chain = frame[:-1]
                self.assertRegex(chain, b"^[a-f0-9]{64}$")
            else:
                body = frame[64:-1]
                chain = hmac.digest(secret, b"C" + chain + body, "sha256").hex().encode()
                self.assertEqual(frame[:64], chain)
                commands.append(json.loads(body))
            state = self.states[len(commands)]
            body = json.dumps(state).encode()
            chain = hmac.digest(secret, b"S" + chain + body, "sha256").hex().encode()
            frame = chain + body + b"\n"
            if len(commands) == 1 and fault:
                frame = fault(frame)
            replies.extend([frame[:50], frame[50:]] if frame else [b""])

        sock.sendall.side_effect = send
        sock.recv.side_effect = lambda size: replies.pop(0)
        with mock.patch.object(hybrid.socket, "socket", return_value=sock):
            result = hybrid.run(self.plan, hybrid.DebugBridge(31617, binding, self.plan["app"]))
        sock.connect.assert_called_once_with(("127.0.0.1", 31617))
        sock.close.assert_called_once()
        self.assertNotIn(binding["key"], json.dumps(result))
        return result, commands

    def test_authenticated_frames_are_bound_to_preceding_state(self):
        result, commands = self.bridge()
        self.assertTrue(result["passed"])
        self.assertEqual([cmd["op"] for cmd in commands], ["tap", "tap", "back"])
        self.assertEqual(commands[0]["navigation"], ["https://help.example.test"])
        self.assertEqual(commands[1]["expected"]["context"], "support")
        self.assertNotIn("navigation", commands[2])
        self.assertNotIn("demo-help", json.dumps(commands))

    def test_bridge_rejects_tampering_wrong_proof_session_and_lost_reply(self):
        for fault, reason in [(lambda f: f.replace(b"help", b"trap"), "unauthenticated_bridge"),
                              (lambda f: b"", "bridge_disconnected"),
                              (lambda f: b"x" * hybrid.MAX_FRAME, "bridge_timeout_or_oversize")]:
            result, commands = self.bridge(fault)
            self.assertEqual(result["reason"], reason)
            self.assertEqual(len(commands), 1)
        self.states[0]["session_id"] = "stale"
        result, commands = self.bridge()
        self.assertEqual(result["reason"], "session_mismatch")
        self.assertEqual(commands, [])

    def test_block_indistinguishable_page_transition_and_ambiguous_replay(self):
        self.plan["steps"][2]["marker"] = "help"
        self.assertEqual(hybrid.run(self.plan, self.driver)["reason"], "indistinguishable_state")
        self.states[1]["controls"].append("tap:unrelated")
        result = hybrid.run(read("hybrid-help.json"), hybrid.Fixture(self.states))
        self.assertFalse(result["passed"])
        self.assertEqual(result["web_actions"], 0)

    def test_cli_invalid_arguments_and_private_input_do_not_echo(self):
        for args in [("--live", "--port", "private-value"), ("--fixture", "x", "--live"),
                     ("--live", "--private-value"), ("--liv",)]:
            code, out, err = self.cli(EXAMPLES / "hybrid-help.json", *args)
            self.assertEqual(code, 2)
            self.assertNotIn("private-value", out + err)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "states.json"
            self.states[-1]["marker"] = "private-value"
            path.write_text(json.dumps(self.states))
            code, out, err = self.cli(EXAMPLES / "hybrid-help.json", "--fixture", path)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["reason"], "marker_mismatch")
            self.assertNotIn("private-value", out + err)
