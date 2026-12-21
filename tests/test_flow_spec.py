import json
import subprocess
import sys
import unittest
from pathlib import Path

from scripts.flow_spec import (
    FlowError,
    FlowSpec,
    SIGNED_OUT_PROFILES,
    parse_flow,
    resolve_flow,
)


def sample_flow(**changes):
    value = {
        "schema": 1,
        "case_id": "guest.home",
        "requires": ["ui.tree", "ui.tap"],
        "steps": [
            {"id": "enter", "op": "tap", "target": {"testId": "login-guest-cta"}},
            {
                "id": "ready",
                "op": "assert_visible",
                "target": {"testId": "home-feed"},
                "timeout_ms": 5000,
                "platforms": {"ios": {"target": {"testId": "home-location-place"}}},
            },
        ],
    }
    value.update(changes)
    return value


class FlowSpecTests(unittest.TestCase):
    def test_natural_language_credentials_cannot_enter_a_recorded_text_step(self):
        for value in ("password example", "Bearer example", "API key example"):
            with self.assertRaisesRegex(FlowError, "credential"):
                parse_flow(sample_flow(requires=["ui.text"], steps=[
                    {"id": "write", "op": "text", "target": {"testId": "input"}, "value": value}]))

    def test_parses_a_strict_flow_and_resolves_selector_override(self):
        flow = parse_flow(sample_flow())
        self.assertIsInstance(flow, FlowSpec)
        self.assertEqual(flow.case_id, "guest.home")
        self.assertEqual(flow.requires, ("ui.tree", "ui.tap"))
        resolved = resolve_flow(flow, "ios")
        step = resolved.steps[1]
        self.assertEqual((step.id, step.op), ("ready", "assert_visible"))
        self.assertEqual(step.fields["target"], {"testId": "home-location-place"})
        self.assertEqual(step.target, {"testId": "home-location-place"})
        self.assertEqual(step.timeout_ms, 5000)
        self.assertEqual(resolve_flow(flow, "android").steps[1].target, {"testId": "home-feed"})

    def test_rejects_malformed_or_ambiguous_flow_inputs(self):
        cases = [
            (None, "flow must be an object"),
            ({"schema": 2}, "schema"),
            (sample_flow(requires=[]), "requires"),
            (sample_flow(unknown=True), "unknown"),
            (sample_flow(steps=[{"id": "a", "op": "wat"}]), "operation"),
            (
                sample_flow(
                    steps=[
                        {"id": "a", "op": "tap", "target": {"testId": "x"}},
                        {"id": "a", "op": "tap", "target": {"testId": "y"}},
                    ]
                ),
                "duplicate",
            ),
            (
                sample_flow(
                    steps=[{"id": "a", "op": "tap", "target": {"testId": "x", "text": "y"}}]
                ),
                "selector",
            ),
            (
                sample_flow(steps=[{"id": "a", "op": "tap", "target": {"x": 10, "y": 20}}]),
                "selector",
            ),
            (
                sample_flow(steps=[{"id": "a", "op": "tap", "target": {"testId": "x"}}], requires=["ui.tree"]),
                "capabil",
            ),
            (
                sample_flow(steps=[{"id": "a", "op": "tap", "target": {"testId": "x"}, "platforms": {"linux": {}}}]),
                "platform",
            ),
            (
                sample_flow(
                    steps=[
                        {
                            "id": "a",
                            "op": "tap",
                            "target": {"testId": "x"},
                            "platforms": {"ios": {"id": "other"}},
                        }
                    ]
                ),
                "override",
            ),
        ]
        for value, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(FlowError, message):
                    parse_flow(value)

    def test_rejects_bounded_fields_and_unknown_capabilities(self):
        with self.assertRaises(FlowError):
            parse_flow(sample_flow(requires=["ui.nope"]))
        with self.assertRaises(FlowError):
            parse_flow(sample_flow(steps=[{"id": "a", "op": "text", "target": {"testId": "input"}, "value": "x"}]))
        with self.assertRaises(FlowError):
            parse_flow(sample_flow(steps=[{"id": "a", "op": "tap", "target": {"testId": "x"}, "timeout_ms": 0}]))
        with self.assertRaisesRegex(FlowError, "credential"):
            parse_flow(
                sample_flow(
                    requires=["ui.tree", "ui.text"],
                    steps=[{"id": "a", "op": "text", "target": {"testId": "input"}, "value": "password=secret"}],
                )
            )
        with self.assertRaisesRegex(FlowError, "credential"):
            parse_flow(
                sample_flow(
                    requires=["ui.tree", "ui.text"],
                    steps=[{"id": "a", "op": "text", "target": {"testId": "password"}, "value": "fixture"}],
                )
            )

    def test_resolver_is_pure_and_rejects_unknown_platform(self):
        raw = sample_flow()
        flow = parse_flow(raw)
        before = json.loads(json.dumps(raw))
        with self.assertRaisesRegex(FlowError, "platform"):
            resolve_flow(flow, "linux")
        self.assertEqual(raw, before)
        self.assertEqual(flow.steps[1].target, {"testId": "home-feed"})

    def test_signed_out_profiles_resolve_on_both_platforms_without_mutating_actions(self):
        self.assertEqual(len(SIGNED_OUT_PROFILES), 4)
        terminals = {
            "profile.housegains.signed_out": "housegains.auth.password",
            "profile.mychampions.signed_out": "auth.signIn.passwordInput",
            "profile.comradia.signed_out": "welcome-cta-start",
            "profile.easypolitics.signed_out": "budget-stage-initial",
        }
        for profile in SIGNED_OUT_PROFILES:
            for platform in ("ios", "android"):
                resolved = resolve_flow(profile, platform)
                self.assertTrue(resolved.steps)
                self.assertEqual(resolved.steps[-1].op, "assert_visible")
                self.assertEqual(resolved.steps[-1].id, terminals[profile.case_id])
                self.assertNotIn(
                    resolved.steps[-1].id,
                    {step.id for step in resolved.steps[:-1]},
                )
                self.assertTrue(
                    all(step.op not in {"login", "signup", "send_email", "send_sms"} for step in resolved.steps)
                )
                self.assertTrue(all(step.op != "text" for step in resolved.steps))

    def test_check_cli_only_prints_resolved_case_counts(self):
        docs = Path("docs/flows.md")
        if not docs.exists():
            self.skipTest("docs/flows.md is implemented with I69")
        result = subprocess.run(
            [sys.executable, "scripts/flow_spec.py", "--check", str(docs)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("backend", result.stdout.lower())
        self.assertTrue(any(line.startswith("ios ") for line in result.stdout.splitlines()))
        self.assertTrue(any(line.startswith("android ") for line in result.stdout.splitlines()))

