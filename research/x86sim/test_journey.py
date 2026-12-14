#!/usr/bin/env python3
"""Tests for journey.py. No simulator and no processes.

The x86sim CLI is a FakeApp: a callable that records each argument tuple and
answers from a small model of the ET-634 screens. Time is a FakeClock, so every
wait is instant and timeout behaviour is exact.

Run from the repository root:
    python3 -m unittest discover -s research/x86sim -p test_journey.py
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import journey

BUNDLE = "com.example.meer"
OTHER = "com.example.other"
API = "api.dev.guiabrecho.com.br"
STORAGE = "storage.googleapis.com"

# The flows are read from the sibling flows/ directory, so the test and the flow file cannot drift.
FLOWS = Path(__file__).resolve().parent / "flows"


def _flow_steps(name):
    return json.loads((FLOWS / name).read_text(encoding="utf-8"))["steps"]


ET634_STEPS = _flow_steps("et634-key-by-key.json")
CI_STEPS = _flow_steps("ci-guest-smoke.json")

NON_PASSING_ACTIONS = {"wait_dns", "assert_dns", "assert_stream"}


def _statuses_for(steps):
    """UI steps pass. DNS and stream steps are inconclusive: they never pass."""
    return ["inconclusive" if s["action"] in NON_PASSING_ACTIONS else "pass" for s in steps]

_CHARS = {usage: chr(ord("a") + usage - 4) for usage in range(4, 30)}  # HID 4..29 = a..z
_CHARS.update({usage: str((usage - 29) % 10) for usage in range(30, 40)})  # 30..38 = 1..9, 39 = 0
_CHARS[44] = " "


def _entry(app, url, status=200, error=None, mock_name=None, pending=False):
    """One net log entry in the documented schema (docs/schema/net-log.json)."""
    return {
        "id": "1.0", "kind": "request", "app": app, "pid": 1, "ts": 1.0,
        "method": "GET", "url": url, "status": status, "duration_ms": 5.0,
        "size": 10, "error": error, "mock": mock_name, "pending": pending,
    }


def _traffic():
    return [
        _entry(BUNDLE, f"https://{API}/v1/feed?token=SECRET"),
        _entry(BUNDLE, f"https://{API}/v1/locations?token=SECRET"),
        _entry(BUNDLE, f"https://{API}/v1/search?token=SECRET"),
        _entry(BUNDLE, f"https://{STORAGE}/banner.png?token=SECRET"),
        _entry(BUNDLE, f"https://{STORAGE}/logo.png?token=SECRET"),
        _entry(BUNDLE, f"https://{STORAGE}/stub.png", mock_name="stub"),
        _entry(OTHER, f"https://{API}/other", status=None, error="The request timed out. (-1001)"),
    ]


class FakeApp:
    """Stands in for `x86sim --phone NAME`. Every call is appended to `transcript`.

    screen: login, home, search, categories. lag: snapshots a typed key takes to show.
    stuck: the search field never changes. duplicate_search: a second visible
    search-input for the bundle. login_traffic: net entries added on the login tap.
    before_call: optional hook run with each call's args before it is answered, for
    making a call take time. timeouts: (command, timeout) for every call.
    """

    def __init__(self, screen="login", *, lag=0, stuck=False, duplicate_search=False, net=None,
                 display_upper=False):
        self.screen = screen
        self.field = ""
        self.chips = True
        self.lag = lag
        self.stuck = stuck
        self.duplicate_search = duplicate_search
        self.display_upper = display_upper  # the field shows upper case, as auto-capitalization does
        self.pending = []
        self.net = [] if net is None else list(net)
        self.login_traffic = _traffic()
        self.transcript = []
        self.timeouts = []
        self.before_call = None
        self.snapshot_failures = 0
        self.net_error = False
        self.failing = set()

    def __call__(self, *args, timeout=30):
        self.transcript.append(args)
        self.timeouts.append((args[0], timeout))
        if self.before_call:
            self.before_call(args)
        head = args[0]
        if head in self.failing:
            raise RuntimeError(f"{head} failed")
        if args in (("snapshot", "--json"), ("snapshot", "--all", "--json")):
            return self._snapshot()
        if args[:2] == ("net", "log"):
            if self.net_error:
                raise RuntimeError("net log unavailable")
            return json.dumps({"schema": 1, "phone": "fake", "requests": self.net, "total": len(self.net)})
        if head == "tap":
            return self._tap(args[1])
        if head == "key":
            # x86Sim parses a single digit as a literal character.
            usage = journey._usage_for_char(args[1]) if len(args[1]) == 1 else int(args[1], 10)
            return self._key(usage)
        if head == "screenshot":
            Path(args[1]).write_bytes(f"{self.screen}|{self.field}|{self.chips}".encode())
            return ""
        raise RuntimeError(f"fake CLI: unexpected command {args!r}")

    def _snapshot(self):
        if self.snapshot_failures:
            self.snapshot_failures -= 1
            raise RuntimeError("device busy")
        still = []
        for item in self.pending:
            item[0] -= 1
            if item[0] <= 0:
                self._apply(item[1])
            else:
                still.append(item)
        self.pending = still
        return json.dumps({"schema": 1, "phone": "fake", "front": [BUNDLE], "elements": self._elements()})

    def _apply(self, char):
        if self.screen == "search" and not self.stuck:
            self.field += char

    def _key(self, usage):
        if self.screen == "search" and usage == 40:
            self.chips = False
            return ""
        char = _CHARS.get(usage)
        if char is not None:
            if self.lag:
                self.pending.append([self.lag, char])
            else:
                self._apply(char)
        return ""

    def _tap(self, ref):
        if ref == "@e1" and self.screen == "login":
            self.screen = "home"
            self.net.extend(self.login_traffic)
            return ""
        if ref == "@e3" and self.screen == "home":
            self.screen, self.field, self.chips = "search", "", True
            return ""
        if ref == "@e7" and self.screen == "search":
            self.screen = "home"
            return ""
        if ref == "@e8" and self.screen == "home":
            self.screen = "categories"
            return ""
        if ref == "@e4" and self.screen == "search":
            return ""
        raise RuntimeError(f"no tappable element {ref}")

    def _elements(self):
        elements = []

        def add(app, ident, ref, role, value=None):
            element = {"app": app, "id": ident, "ref": ref, "role": role,
                       "frame": [10, 100, 300, 44], "layer": "app"}
            if value is not None:
                element["value"] = value
            elements.append(element)

        if self.screen == "login":
            add(BUNDLE, "login-guest-cta", "@e1", "button")
        if self.screen == "home":
            add(BUNDLE, "home-location-place", "@e2", "statictext")
            add(BUNDLE, "home-search-button", "@e3", "button")
            add(BUNDLE, "tab-categories", "@e8", "button")
        if self.screen == "search":
            shown = self.field.upper() if self.display_upper else self.field
            add(BUNDLE, "search-input", "@e4", "searchfield", value=shown)
            add(BUNDLE, "search-back-button", "@e7", "button")
            if self.chips:
                add(BUNDLE, "search-suggestion-Vestidos", "@e5", "button")
                add(BUNDLE, "search-suggestion-Dresses", "@e6", "button")
            if self.duplicate_search:
                add(BUNDLE, "search-input", "@e11", "searchfield", value=shown)
            add(OTHER, "search-input", "@e9", "searchfield", value="WRONG")
        if self.screen == "categories":
            add(BUNDLE, "categories-list", "@e10", "table")
        add(OTHER, "only-in-other-app", "@e12", "button")
        return elements


class FakeClock:
    """Time that only moves when journey sleeps. An hour of waiting is a runaway, not a test."""

    def __init__(self):
        self.start = 1000.0
        self.now = self.start
        self.sleeps = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps += 1
        self.now += seconds
        if self.sleeps > 20000 or self.now - self.start > 3600:
            raise AssertionError("unbounded wait: the fake clock never reached the deadline")


class JourneyTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        for name, fake in (("_monotonic", self.clock.monotonic), ("_sleep", self.clock.sleep)):
            patcher = mock.patch.object(journey, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "evidence"

    def run_flow(self, fake, steps, bundle=BUNDLE):
        return journey.run_flow(fake, bundle, steps, self.out)

    def keys_sent(self, fake):
        return [int(a[1], 10) for a in fake.transcript if a[0] == "key"]


class KeyMappingTests(unittest.TestCase):
    def test_characters_map_to_unshifted_hid_usages(self):
        self.assertEqual(journey._usage_for_char("a"), 4)
        self.assertEqual(journey._usage_for_char("b"), 5)
        self.assertEqual(journey._usage_for_char("z"), 29)
        self.assertEqual(journey._usage_for_char("1"), 30)
        self.assertEqual(journey._usage_for_char("0"), 39)
        self.assertEqual(journey._usage_for_char(" "), 44)

    def test_shifted_characters_are_refused(self):
        for char in ("B", "!", "\n", "é"):
            with self.subTest(char=char), self.assertRaises(ValueError):
                journey._usage_for_char(char)

    def test_named_and_numeric_keys(self):
        self.assertEqual(journey._usage_for_key("enter"), 40)
        self.assertEqual(journey._usage_for_key("Return"), 40)
        self.assertEqual(journey._usage_for_key(41), 41)
        for bad in ("type", True, 0, 256):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                journey._usage_for_key(bad)


class ValidationTests(JourneyTestCase):
    def test_unknown_action_refuses_the_whole_flow_before_any_dispatch(self):
        fake = FakeApp("search")
        steps = [
            {"action": "tap_id", "id": "search-back-button"},
            {"action": "type", "text": "hi"},
        ]
        with self.assertRaisesRegex(ValueError, "unknown action"):
            self.run_flow(fake, steps)
        self.assertEqual(fake.transcript, [])

    def test_shifted_text_is_refused_before_any_dispatch(self):
        fake = FakeApp("search")
        steps = [{"action": "text", "id": "search-input", "text": "Brecho"}]
        with self.assertRaisesRegex(ValueError, "no unshifted key"):
            self.run_flow(fake, steps)
        self.assertEqual(fake.transcript, [])

    def test_screenshot_names_must_be_unique_plain_names(self):
        fake = FakeApp("home")
        dup = [{"action": "screenshot", "name": "a"}, {"action": "screenshot", "name": "a"}]
        with self.assertRaisesRegex(ValueError, "used twice"):
            self.run_flow(fake, dup)
        with self.assertRaisesRegex(ValueError, "plain file name"):
            self.run_flow(fake, [{"action": "screenshot", "name": "../escape"}])
        self.assertEqual(fake.transcript, [])

    def test_bundle_and_timeouts_are_checked(self):
        fake = FakeApp("home")
        with self.assertRaisesRegex(ValueError, "bundle"):
            self.run_flow(fake, [{"action": "assert_visible", "id": "x"}], bundle="  ")
        with self.assertRaisesRegex(ValueError, "positive"):
            self.run_flow(fake, [{"action": "assert_visible", "id": "x", "timeout_s": 0}])
        self.assertEqual(fake.transcript, [])


class UiFlowTests(JourneyTestCase):
    def test_guest_titles_and_cta_must_be_unique_visible_and_ordered(self):
        for target, (cta, variants) in journey._GUEST_CONTENT.items():
            for labels in variants:
                a, b, c = [dict(app=BUNDLE, role="text", frame=[0, y, 10, 10]) for y in (5, 15, 25)]
                a.update(label=labels[0])
                b.update(label=labels[1])
                c.update(id=cta, role="button")
                def proof(*els):
                    return journey._guest_content({"elements": els}, BUNDLE, target)
                self.assertEqual(proof(a, b, c)["matched"], [cta])
                for bad in [(a, c), (a, b), (a, b, c, c), (a, dict(b, app=OTHER), c),
                            (a, b, dict(c, covered=True)), (dict(a, frame=[0, 40, 5, 5]), b, c)]:
                    self.assertIsNone(proof(*bad))

    def test_flattened_tab_containers_must_be_real_ancestors(self):
        for parent, child in [("favorites-guest-state", "favorites-login-cta"),
                              ("profile-scroll", "profile-guest-login-cta"), ("profile-header", None)]:
            card = dict(app=BUNDLE, id=child, ref="e8", frame=[5, 4, 30, 12])
            def call(*args, timeout):
                if args == ("snapshot", "--json"):
                    return json.dumps(dict(schema=1, elements=[card]))
                return json.dumps(dict(schema=1, **card, more={"path": [ancestor]}))
            step = [{"action": "assert_visible", "id": parent, "timeout_s": 1}]
            ancestor = "RCTView #" + parent
            self.assertEqual(self.run_flow(call, step)[0]["details"]["matched"], [parent])
            ancestor += "-other"
            with self.assertRaises(journey.JourneyStepError):
                self.run_flow(call, step)

    def test_flat_list_requires_the_visible_cards_actual_container(self):
        card = dict(app=BUNDLE, id="category-card-1", ref="e8", frame=[5, 4, 30, 12])
        def call(*args, timeout):
            if args == ("snapshot", "--json"):
                return json.dumps(dict(schema=1, elements=[card]))
            self.assertEqual(args, ("ax-inspect", "e8", "--json"))
            return json.dumps(dict(schema=1, **card, more={"path": [ancestor]}) | overrides)

        step = [{"action": "assert_visible", "id": "categories-list", "timeout_s": 1}]
        ancestor, overrides = "RCTScrollView #categories-list", {}
        self.assertIn("container", self.run_flow(call, step)[0]["details"]["source"])
        for ancestor, overrides in [
            ("RCTScrollView #categories-list-alt", {}),
            ("RCTScrollView #categories-list", {"app": OTHER}),
            ("RCTScrollView #categories-list", {"covered": True}),
            ("RCTScrollView #categories-list", {"id": "category-card-2"}),
        ]:
            with self.assertRaises(journey.JourneyStepError):
                self.run_flow(call, step)

    def test_et634_key_by_key_flow_passes_ui_and_leaves_dns_and_stream_inconclusive(self):
        fake = FakeApp("login")
        evidence = self.run_flow(fake, ET634_STEPS)

        statuses = [record["status"] for record in evidence]
        self.assertEqual(statuses, _statuses_for(ET634_STEPS))
        self.assertEqual(statuses[-1], "inconclusive")
        self.assertEqual(fake.field, "brecho")
        # b r e c h o, then Return (40). Numeric HID usages only; no `type`.
        self.assertEqual(self.keys_sent(fake), [5, 21, 8, 6, 11, 18, 40])
        self.assertFalse(any(a[0] == "type" for a in fake.transcript))
        for name in ("01-login", "02-guest-feed", "03-search-screen", "04-search-typed", "04b-search-submitted"):
            self.assertTrue((self.out / f"{name}.png").is_file(), name)

        written = json.loads((self.out / journey.EVIDENCE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(len(written["steps"]), len(ET634_STEPS))
        stream = evidence[-1]["details"]
        self.assertEqual(stream["http_200"], 5)
        self.assertEqual(stream["mock_excluded"], 1)
        self.assertEqual(stream["checks"], {
            "min_http_200": "pass", "max_timeout_1001": "pass", "max_metal_nil": "inconclusive",
        })
        self.assertIn(journey.METAL_LIMITATION, stream["limitations"])

    def test_each_key_waits_for_its_prefix_before_the_next_key(self):
        fake = FakeApp("login", lag=2)
        evidence = self.run_flow(fake, ET634_STEPS)
        self.assertEqual(fake.field, "brecho")
        self.assertEqual([r["status"] for r in evidence], _statuses_for(ET634_STEPS))

        key_positions = [i for i, a in enumerate(fake.transcript) if a[0] == "key"]
        self.assertEqual(len(key_positions), 7)
        for earlier, later in zip(key_positions, key_positions[1:]):
            between = fake.transcript[earlier + 1:later]
            self.assertIn(("snapshot", "--json"), between, "next key was sent before the field showed the prefix")

    def test_text_stops_at_the_first_prefix_that_never_shows(self):
        fake = FakeApp("search", stuck=True)
        steps = [{"action": "text", "id": "search-input", "text": "brecho", "prefix_timeout_s": 0.5, "timeout_s": 8}]
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, steps)
        self.assertEqual(ctx.exception.index, 0)
        self.assertEqual(self.keys_sent(fake), [5])
        self.assertEqual(ctx.exception.evidence[-1]["status"], "fail")

    def test_text_timeout_stops_dispatch_and_is_bounded(self):
        fake = FakeApp("search", lag=10)
        steps = [{"action": "text", "id": "search-input", "text": "brecho", "prefix_timeout_s": 5, "timeout_s": 1.0}]
        start = self.clock.now
        with self.assertRaises(journey.JourneyStepError):
            self.run_flow(fake, steps)
        self.assertEqual(len(self.keys_sent(fake)), 1)
        self.assertLessEqual(self.clock.now - start, 1.0 + 1e-6)

    def test_timeout_stops_dispatch_of_later_steps(self):
        fake = FakeApp("home")
        steps = [
            {"action": "assert_visible", "id": "search-input", "timeout_s": 1},
            {"action": "tap_id", "id": "home-search-button", "timeout_s": 15},
        ]
        start = self.clock.now
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, steps)
        self.assertEqual(ctx.exception.index, 0)
        self.assertEqual(len(ctx.exception.evidence), 1)
        self.assertFalse(any(a[0] == "tap" for a in fake.transcript))
        self.assertLessEqual(self.clock.now - start, 1.0 + 1e-6)

    def test_other_bundles_and_absent_elements_never_match(self):
        fake = FakeApp("search")
        with self.assertRaises(journey.JourneyStepError):
            self.run_flow(fake, [{"action": "assert_text", "id": "search-input", "equals": "WRONG", "timeout_s": 0.5}])
        with self.assertRaises(journey.JourneyStepError):
            self.run_flow(fake, [{"action": "assert_visible", "id": "only-in-other-app", "timeout_s": 0.5}])

    def test_two_visible_matches_fail_a_tap_without_dispatch(self):
        fake = FakeApp("search", duplicate_search=True)
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "tap_id", "id": "search-input", "timeout_s": 1}])
        self.assertIn("2 visible matches", ctx.exception.evidence[-1]["error"])
        self.assertFalse(any(a[0] == "tap" for a in fake.transcript))

    def test_assert_text_ignores_case_only_when_asked(self):
        fake = FakeApp("search")
        fake.field = "BRECHO"
        evidence = self.run_flow(fake, [
            {"action": "assert_text", "id": "search-input", "equals": "brecho", "ignore_case": True, "timeout_s": 1},
        ])
        self.assertEqual(evidence[0]["status"], "pass")
        with self.assertRaises(journey.JourneyStepError):
            self.run_flow(fake, [
                {"action": "assert_text", "id": "search-input", "equals": "brecho", "timeout_s": 0.5},
            ])

    def test_readback_compares_casefolded_values(self):
        # The field shows "BRECHO" for typed "brecho": the prefix check must still advance.
        fake = FakeApp("search", display_upper=True)
        evidence = self.run_flow(fake, [
            {"action": "text", "id": "search-input", "text": "brecho", "prefix_timeout_s": 1, "timeout_s": 8},
        ])
        self.assertEqual(evidence[0]["status"], "pass")
        self.assertEqual(self.keys_sent(fake), [5, 21, 8, 6, 11, 18])

    def test_a_late_successful_read_is_rejected_and_stops_later_keys(self):
        # The first readback's CLI call answers 3 s late. The field already shows "b", which
        # matches, but the answer arrives after the 2 s prefix window, so it must not count.
        fake = FakeApp("search")

        def slow_snapshot(args):
            if args == ("snapshot", "--json"):
                self.clock.now += 3.0

        fake.before_call = slow_snapshot
        steps = [{"action": "text", "id": "search-input", "text": "brecho", "prefix_timeout_s": 2.0, "timeout_s": 8}]
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, steps)
        self.assertEqual(self.keys_sent(fake), [5], "no key after a late read may be sent")
        self.assertIn("arrived after the deadline", ctx.exception.evidence[-1]["error"])

    def test_public_brecho_records_per_key_elapsed_and_casefold_prefixes(self):
        fake = FakeApp("login", lag=2, display_upper=True)
        evidence = self.run_flow(fake, ET634_STEPS)
        text_step = next(r for r in evidence if r["action"] == "text")
        details = text_step["details"]
        self.assertTrue(details["raw_values_recorded"])
        keys = details["per_key"]
        self.assertEqual(len(keys), len("brecho"))
        for i, key in enumerate(keys):
            with self.subTest(index=i):
                self.assertEqual(key["expected_prefix"], "brecho"[: i + 1])
                self.assertEqual(key["observed_prefix"], "BRECHO"[: i + 1])
                self.assertTrue(key["casefold_equal"])
                self.assertGreater(key["elapsed_s"], 0.0)  # lag=2: each key waits two snapshots
        self.assertLessEqual(sum(k["elapsed_s"] for k in keys), text_step["elapsed_s"] + 1e-6)

        readback = next(r for r in evidence if r["name"] == "readback-search-input-equals-brecho")
        self.assertTrue(readback["details"]["casefold_equal"])
        self.assertEqual(readback["details"]["expected"], "brecho")
        self.assertEqual(readback["details"]["observed"], "BRECHO")

    def test_arbitrary_flow_text_keeps_lengths_not_raw_values(self):
        fake = FakeApp("search")
        evidence = self.run_flow(fake, [
            {"action": "text", "name": "type-private", "id": "search-input", "text": "hunter2", "timeout_s": 8},
        ])
        details = evidence[0]["details"]
        self.assertFalse(details["raw_values_recorded"])
        self.assertEqual(len(details["per_key"]), len("hunter2"))
        for key in details["per_key"]:
            with self.subTest(index=key["index"]):
                self.assertTrue(key["casefold_equal"])
                self.assertEqual(key["observed_length"], key["index"] + 1)
                self.assertNotIn("expected_prefix", key)
                self.assertNotIn("observed_prefix", key)
        written = (self.out / journey.EVIDENCE_FILE).read_text(encoding="utf-8")
        self.assertNotIn("hunter", written)

    def test_a_failed_key_keeps_its_expected_and_observed_prefix(self):
        fake = FakeApp("search", stuck=True)
        steps = [{"action": "text", "id": "search-input", "text": "brecho", "prefix_timeout_s": 0.5, "timeout_s": 8}]
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, steps)
        failed = ctx.exception.evidence[-1]["details"]["per_key"]
        self.assertEqual(len(failed), 1)
        self.assertFalse(failed[0]["casefold_equal"])
        self.assertEqual(failed[0]["expected_prefix"], "b")
        self.assertEqual(failed[0]["observed_prefix"], "")

    def test_assert_absent_passes_once_the_element_is_gone(self):
        fake = FakeApp("search")
        evidence = self.run_flow(fake, [
            {"action": "key", "key": "enter"},
            {"action": "assert_absent", "id": "search-suggestion-Vestidos", "timeout_s": 2},
        ])
        self.assertEqual([r["status"] for r in evidence], ["pass", "pass"])

    def test_absence_rejects_covered_offscreen_or_missing_app(self):
        for elements in ([], [{"app": BUNDLE, "id": "chip", "covered": True}],
                         [{"app": BUNDLE, "id": "chip", "offscreen": True}]):
            def call(*args, timeout):
                self.assertEqual(args, ("snapshot", "--all", "--json"))
                return json.dumps(dict(schema=1, elements=elements))
            with self.assertRaises(journey.JourneyStepError):
                self.run_flow(call, [{"action": "assert_absent", "id": "chip", "timeout_s": 1}])

    def test_failed_tap_dispatch_is_a_failed_step_with_evidence(self):
        fake = FakeApp("home")
        fake.failing = {"tap"}
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "tap_id", "id": "home-search-button"}])
        self.assertIn("tap failed", ctx.exception.evidence[-1]["error"])
        written = json.loads((self.out / journey.EVIDENCE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(written["steps"][-1]["status"], "fail")

    def test_failed_dispatch_keeps_previous_key_checks_and_stops(self):
        fake = FakeApp("search")
        def call(*args, timeout):
            if args == ("key", "21"):
                raise RuntimeError("dispatch deadline")
            return fake(*args, timeout=timeout)

        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(call, [{"action": "text", "text": "brecho", "id": "search-input"}])
        keys = ctx.exception.evidence[-1]["details"]["per_key"]
        self.assertTrue(keys[0]["casefold_equal"])
        self.assertEqual(keys[1]["dispatch"], "unconfirmed")
        self.assertEqual(len(keys), 2)
        self.assertEqual(self.keys_sent(fake), [5])

    def test_cli_snapshot_failures_are_retried_within_the_timeout(self):
        fake = FakeApp("login")
        fake.snapshot_failures = 2
        evidence = self.run_flow(fake, [{"action": "assert_visible", "id": "login-guest-cta", "timeout_s": 10}])
        self.assertEqual(evidence[0]["status"], "pass")
        self.assertEqual(sum(1 for a in fake.transcript if a == ("snapshot", "--json")), 3)


class ScreenshotTests(JourneyTestCase):
    def test_first_screenshot_cannot_assert_a_change(self):
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(FakeApp("home"), [{"action": "screenshot", "name": "first", "assert_changed": True}])
        self.assertIn("no earlier screenshot", ctx.exception.evidence[-1]["error"])

    def test_identical_screen_fails_an_asserted_change(self):
        fake = FakeApp("home")
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [
                {"action": "screenshot", "name": "a", "assert_changed": False},
                {"action": "screenshot", "name": "b", "assert_changed": True},
            ])
        self.assertEqual(ctx.exception.index, 1)
        self.assertIsNone(ctx.exception.evidence[0]["details"]["changed"])
        self.assertIn("identical", ctx.exception.evidence[-1]["error"])

    def test_changed_screen_passes_and_keeps_a_hash_not_the_image(self):
        fake = FakeApp("home")
        evidence = self.run_flow(fake, [
            {"action": "screenshot", "name": "a", "assert_changed": False},
            {"action": "tap_id", "id": "home-search-button", "timeout_s": 5},
            {"action": "screenshot", "name": "b", "assert_changed": True},
        ])
        details = evidence[2]["details"]
        self.assertTrue(details["changed"])
        self.assertEqual(len(details["sha256"]), 64)
        self.assertNotIn("search", json.dumps(evidence[2]))  # screen text is not in the evidence


class NetworkTests(JourneyTestCase):
    def test_submission_requires_one_real_success_for_the_exact_query(self):
        store = f"https://{API}/stores?q=Brecho"
        valid = _entry(BUNDLE, store)
        for net, expected in [
            ([valid], True),
            ([_entry(BUNDLE, store.replace("Brecho", "Brecht"))], False),
            ([_entry(BUNDLE, store, mock_name="test")], False),
            ([_entry(BUNDLE, store, status=500)], False),
            ([_entry(OTHER, store)], False),
            ([valid, valid], False),
            (_traffic(), False),
        ]:
            result = journey.verify_submission(FakeApp("home", net=net), BUNDLE, "brecho")
            self.assertIs(result["verified"], expected)
            self.assertNotIn("https:", json.dumps(result))

    def test_skip_implicit_tap_snapshot_only_before_explicit_visibility_check(self):
        fake = FakeApp("login")
        self.run_flow(fake, CI_STEPS)
        self.assertEqual([a for a in fake.transcript if a[0] == "tap"],
                         [("tap", "@e1"), ("tap", "@e8", "--after", "none")])
        fake = FakeApp("home")
        self.run_flow(fake, [CI_STEPS[7]])
        self.assertIn(("tap", "@e8"), fake.transcript)

    def test_tap_success_still_requires_destination_without_retapping(self):
        fake = FakeApp("home")
        fake._tap = lambda ref: ""
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, CI_STEPS[7:9])
        self.assertEqual(ctx.exception.index, 1)
        self.assertEqual([a for a in fake.transcript if a[0] == "tap"],
                         [("tap", "@e8", "--after", "none")])

    def test_ci_guest_smoke_reaches_hosts_and_leaves_dns_and_metal_open(self):
        fake = FakeApp("login")
        evidence = self.run_flow(fake, CI_STEPS)
        statuses = [record["status"] for record in evidence]
        self.assertEqual(statuses, _statuses_for(CI_STEPS))

        dns = evidence[-2]
        self.assertEqual(dns["status"], "inconclusive")
        self.assertEqual([h["host"] for h in dns["details"]["hosts"]], [API, STORAGE])
        self.assertTrue(all(h["reachable"] and h["http_2xx"] >= 1 for h in dns["details"]["hosts"]))
        self.assertIn(journey.DNS_LIMITATION, dns["details"]["limitations"])

    def test_a_2xx_from_the_host_is_reachability_not_dns_resolution(self):
        fake = FakeApp("home", net=[_entry(BUNDLE, f"https://{API}/v1", 200)])
        evidence = self.run_flow(fake, [{"action": "assert_dns", "hosts": [API], "timeout_s": 1}])
        self.assertEqual(evidence[0]["status"], "inconclusive")
        host = evidence[0]["details"]["hosts"][0]
        self.assertTrue(host["reachable"])
        self.assertEqual(host["http_2xx"], 1)
        self.assertEqual(host["reason"], journey.REACHED_NOT_RESOLVED)
        self.assertIn(journey.DNS_LIMITATION, evidence[0]["details"]["limitations"])

    def test_a_real_dns_error_fails_even_when_the_host_also_answered(self):
        net = [
            _entry(BUNDLE, f"https://{API}/v1", 200),
            _entry(BUNDLE, f"https://{API}/v1", status=None,
                   error="A server with the specified hostname could not be found. (-1003)"),
        ]
        fake = FakeApp("home", net=net)
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "assert_dns", "hosts": [API], "timeout_s": 1}])
        self.assertIn(f"DNS failure for {API}", ctx.exception.evidence[-1]["error"])

    def test_a_stream_count_reached_only_after_the_deadline_fails(self):
        net = [_entry(BUNDLE, f"https://{API}/v1/{i}") for i in range(5)]
        fake = FakeApp("home", net=net)

        def slow_net(args):
            if args[:2] == ("net", "log"):
                self.clock.now += 2.0

        fake.before_call = slow_net
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "assert_stream", "min_http_200": 5, "timeout_s": 1}])
        self.assertIn("arrived only after the deadline", ctx.exception.evidence[-1]["error"])

    def test_mocked_responses_never_prove_dns(self):
        fake = FakeApp("home", net=[_entry(BUNDLE, f"https://{API}/v1", 200, mock_name="stub")])
        evidence = self.run_flow(fake, [
            {"action": "assert_dns", "hosts": [API], "timeout_s": 1},
        ])
        self.assertEqual(evidence[0]["status"], "inconclusive")

    def test_stream_counts_only_real_200s(self):
        net = [_entry(BUNDLE, f"https://{API}/v1/{i}") for i in range(4)]
        net.append(_entry(BUNDLE, f"https://{API}/mocked", mock_name="stub"))
        net.append(_entry(BUNDLE, f"https://{API}/truncated", 200, error="connection reset"))
        fake = FakeApp("home", net=net)
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "assert_stream", "min_http_200": 5, "timeout_s": 1}])
        self.assertIn("4 HTTP 200 responses, need 5", ctx.exception.evidence[-1]["error"])

    def test_timeouts_1001_for_the_bundle_fail_when_none_are_allowed(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200) for _ in range(5)]
        net.append(_entry(BUNDLE, f"https://{API}/slow", status=None, error="The request timed out. (-1001)"))
        fake = FakeApp("home", net=net)
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "assert_stream", "min_http_200": 5, "max_timeout_1001": 0, "timeout_s": 1}])
        self.assertIn("1 timeouts (-1001), allowed 0", ctx.exception.evidence[-1]["error"])

    def test_dns_error_fails_the_step(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", status=None,
                      error="A server with the specified hostname could not be found. (-1003)")]
        fake = FakeApp("home", net=net)
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "assert_dns", "hosts": [API], "timeout_s": 5}])
        self.assertIn(f"DNS failure for {API}", ctx.exception.evidence[-1]["error"])

    def test_dns_without_records_is_inconclusive_and_bounded(self):
        fake = FakeApp("home", net=[])
        start = self.clock.now
        evidence = self.run_flow(fake, [{"action": "wait_dns", "host": STORAGE, "timeout_s": 2}])
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertEqual(evidence[0]["details"]["hosts"][0]["reason"], "no requests recorded for this app")
        self.assertLessEqual(self.clock.now - start, 2.0 + 1e-6)
        self.assertGreaterEqual(sum(1 for a in fake.transcript if a[:2] == ("net", "log")), 2)

    def test_host_without_a_request_is_inconclusive_not_passed(self):
        fake = FakeApp("home", net=[_entry(BUNDLE, f"https://{API}/v1", 200)])
        evidence = self.run_flow(fake, [{"action": "wait_dns", "host": STORAGE, "timeout_s": 1}])
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertEqual(evidence[0]["details"]["hosts"][0]["reason"], "no request to this host recorded")

    def test_unreadable_net_log_fails_the_step(self):
        fake = FakeApp("home")
        fake.net_error = True
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_flow(fake, [{"action": "wait_dns", "host": STORAGE, "timeout_s": 1}])
        self.assertIn("net log could not be read", ctx.exception.evidence[-1]["error"])

    def test_other_apps_traffic_is_ignored(self):
        net = [_entry(OTHER, f"https://{API}/v1", 200), _entry(OTHER, f"https://{API}/v1", status=None, error="-1001")]
        fake = FakeApp("home", net=net)
        evidence = self.run_flow(fake, [{"action": "assert_stream", "max_timeout_1001": 0, "timeout_s": 1}])
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertEqual(evidence[0]["details"]["records"], 0)

    def test_evidence_keeps_no_urls_paths_tokens_or_bodies(self):
        fake = FakeApp("login")
        self.run_flow(fake, ET634_STEPS)
        text = (self.out / journey.EVIDENCE_FILE).read_text(encoding="utf-8")
        for leak in ("SECRET", "token", "https://", "/v1/", "banner.png", "logo.png", "stub.png"):
            with self.subTest(leak=leak):
                self.assertNotIn(leak, text)


class PollAndBudgetTests(JourneyTestCase):
    def test_budget_is_the_time_left_capped_at_the_call_timeout_with_no_floor(self):
        self.assertEqual(journey._budget(self.clock.now + 0.25), 0.25)
        self.assertEqual(journey._budget(self.clock.now + 600), journey.CALL_TIMEOUT_S)
        with self.assertRaises(journey._Expired):
            journey._budget(self.clock.now)

    def test_poll_rejects_a_match_that_arrives_after_the_deadline(self):
        def probe():
            self.clock.now += 2.0
            return "match"

        value, error, ok = journey._poll(self.clock.now + 1.0, probe, lambda v: v == "match")
        self.assertFalse(ok)
        self.assertEqual(value, "match")
        self.assertEqual(error, "result arrived after the deadline")

    def test_poll_accepts_a_match_received_in_time(self):
        value, error, ok = journey._poll(self.clock.now + 1.0, lambda: "match", lambda v: v == "match")
        self.assertTrue(ok)
        self.assertEqual(value, "match")
        self.assertIsNone(error)

    def test_every_cli_call_is_capped_to_the_steps_remaining_budget(self):
        fake = FakeApp("home")
        with self.assertRaises(journey.JourneyStepError):
            self.run_flow(fake, [{"action": "assert_visible", "id": "search-input", "timeout_s": 0.3}])
        snapshots = [t for command, t in fake.timeouts if command == "snapshot"]
        self.assertGreaterEqual(len(snapshots), 2)
        self.assertTrue(all(t <= 0.3 + 1e-9 for t in snapshots), snapshots)
        self.assertLess(min(snapshots), 1.0, "no call may be floored to one second")

    def test_a_key_dispatch_is_capped_to_the_steps_remaining_budget(self):
        fake = FakeApp("search")
        self.run_flow(fake, [{"action": "key", "key": "enter", "timeout_s": 0.4}])
        key_timeouts = [t for command, t in fake.timeouts if command == "key"]
        self.assertEqual(len(key_timeouts), 1)
        self.assertAlmostEqual(key_timeouts[0], 0.4, places=9)


class TimeoutTests(JourneyTestCase):
    def test_flow_is_bounded_when_the_screen_never_changes(self):
        fake = FakeApp("login")
        start = self.clock.now
        with self.assertRaises(journey.JourneyStepError):
            self.run_flow(fake, [{"action": "assert_visible", "id": "home-location-place", "timeout_s": 3}])
        self.assertLessEqual(self.clock.now - start, 3.0 + 1e-6)
        self.assertFalse(any(a[0] in ("tap", "key") for a in fake.transcript))


LOG_PREFIX = "2026-12-12 09:00:00 DEBUG "


def _dns_log(*hosts, answers=True):
    """Launcher DNS log lines for each host, as services::dns logs a getaddrinfo.

    Per host: the query, then the IPv4 answer and the IPv6 negative reply (an IPv4-only name
    has no AAAA). With answers=False only the query is logged.
    """
    lines = []
    for host in hosts:
        lines.append(f"{LOG_PREFIX}getaddrinfo {host} flags=0x2 proto=0 if=1")
        if answers:
            lines.append(f"{LOG_PREFIX}  -> {host} 1 1 answers")
            lines.append(f"{LOG_PREFIX}  -> {host} 28 negative -65554")
    return lines


class MdnsFactsTests(unittest.TestCase):
    def test_counts_are_per_exact_name_and_follow_their_query(self):
        lines = [
            f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1",
            f"{LOG_PREFIX}  -> {API} 1 2 answers",
            f"{LOG_PREFIX}  -> {API} 28 negative -65554",
            f"{LOG_PREFIX}  -> {API}.example.net 1 1 answers",   # a longer name is another host
            f"{LOG_PREFIX}  -> {API} 1 0 answers",              # zero answers is not positive
            f"{LOG_PREFIX}  -> {STORAGE} 1 1 answers",          # never queried: not counted
        ]
        facts = journey._mdns_facts(lines, [API, STORAGE])
        self.assertEqual(facts[API], {"queries": 1, "answers": 2, "negative": 1, "no_such_name": 0})
        self.assertEqual(facts[STORAGE], {"queries": 0, "answers": 0, "negative": 0, "no_such_name": 0})

    def test_an_answer_logged_before_its_query_does_not_count(self):
        lines = [f"{LOG_PREFIX}  -> {API} 1 1 answers", f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1"]
        self.assertEqual(journey._mdns_facts(lines, [API])[API]["answers"], 0)

    def test_no_such_name_and_multicast_answers_are_recognised(self):
        lines = [
            f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1",
            f"{LOG_PREFIX}  -> {API} 1 negative -65538",
            f"{LOG_PREFIX}getaddrinfo {STORAGE} flags=0x2 proto=0 if=1",
            f"{LOG_PREFIX}  -> {STORAGE} multicast DNS: answered",
        ]
        facts = journey._mdns_facts(lines, [API, STORAGE])
        self.assertEqual(facts[API]["no_such_name"], 1)
        self.assertEqual(facts[STORAGE]["answers"], 1)


class LauncherDnsTests(JourneyTestCase):
    def log_path(self):
        return self.out.parent / "launcher-dns.log"

    def write_log(self, lines):
        path = self.log_path()
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def dns_step(self, hosts=(API,), timeout=1):
        return {"action": "assert_dns", "hosts": list(hosts), "timeout_s": timeout}

    def run_dns(self, fake, steps, log):
        return journey.run_flow(fake, BUNDLE, steps, self.out, mdns_log=log)

    def test_dns_passes_only_with_query_answer_and_2xx_for_every_host(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200), _entry(BUNDLE, f"https://{STORAGE}/a.png", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API, STORAGE])],
                                self.write_log(_dns_log(API, STORAGE)))
        self.assertEqual(evidence[0]["status"], "pass")
        details = evidence[0]["details"]
        self.assertEqual([h["dns_answers"] for h in details["hosts"]], [1, 1])
        self.assertTrue(all(h["reachable"] for h in details["hosts"]))
        self.assertEqual(details["limitations"], [journey.DNS_PROOF_LIMITATION])
        self.assertNotIn(journey.DNS_LIMITATION, details["limitations"])
        self.assertTrue(details["launcher_dns_log_present"])

    def test_wait_dns_uses_the_same_proof(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        evidence = self.run_dns(FakeApp("home", net=net),
                                [{"action": "wait_dns", "host": API, "timeout_s": 1}],
                                self.write_log(_dns_log(API)))
        self.assertEqual(evidence[0]["status"], "pass")

    def test_http_2xx_alone_is_never_dns_proof(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API])],
                                self.write_log(["unrelated launcher line"]))
        self.assertEqual(evidence[0]["status"], "inconclusive")
        host = evidence[0]["details"]["hosts"][0]
        self.assertTrue(host["reachable"])
        self.assertEqual(host["reason"], "no getaddrinfo query for this host in the launcher DNS log")

    def test_a_positive_answer_without_a_2xx_is_not_a_pass(self):
        net = [_entry(BUNDLE, f"https://{STORAGE}/a.png", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API])],
                                self.write_log(_dns_log(API)))
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertEqual(evidence[0]["details"]["hosts"][0]["reason"],
                         "DNS answered, but the app has no real 2xx response from this host")

    def test_a_query_without_a_positive_answer_is_inconclusive(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API])],
                                self.write_log(_dns_log(API, answers=False)))
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertEqual(evidence[0]["details"]["hosts"][0]["reason"],
                         "no positive DNS answer for this host in the launcher DNS log")

    def test_only_the_exact_host_name_counts(self):
        lookalike = f"{API}.example.net"
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API])],
                                self.write_log(_dns_log(lookalike)))
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertEqual(evidence[0]["details"]["hosts"][0]["reason"],
                         "no getaddrinfo query for this host in the launcher DNS log")

    def test_an_answer_logged_before_its_query_does_not_count(self):
        lines = [f"{LOG_PREFIX}  -> {API} 1 1 answers", f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1"]
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API])], self.write_log(lines))
        self.assertEqual(evidence[0]["status"], "inconclusive")

    def test_a_real_no_such_name_fails_even_when_the_host_answered_http(self):
        lines = [f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1", f"{LOG_PREFIX}  -> {API} 1 negative -65538"]
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_dns(FakeApp("home", net=net), [self.dns_step([API])], self.write_log(lines))
        self.assertIn(f"DNS failure for {API}", ctx.exception.evidence[-1]["error"])

    def test_negative_replies_for_both_families_fail(self):
        lines = [
            f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1",
            f"{LOG_PREFIX}  -> {API} 1 negative -65554",
            f"{LOG_PREFIX}  -> {API} 28 negative -65554",
        ]
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.run_dns(FakeApp("home", net=net), [self.dns_step([API])], self.write_log(lines))
        self.assertIn(f"DNS failure for {API}", ctx.exception.evidence[-1]["error"])

    def test_multicast_dns_answer_counts_as_positive(self):
        lines = [f"{LOG_PREFIX}getaddrinfo {API} flags=0x2 proto=0 if=1", f"{LOG_PREFIX}  -> {API} multicast DNS: answered"]
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API])], self.write_log(lines))
        self.assertEqual(evidence[0]["status"], "pass")

    def test_a_missing_launcher_log_is_inconclusive_and_bounded(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        start = self.clock.now
        evidence = self.run_dns(FakeApp("home", net=net), [self.dns_step([API], timeout=2)], self.log_path())
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertFalse(evidence[0]["details"]["launcher_dns_log_present"])
        self.assertEqual(evidence[0]["details"]["hosts"][0]["reason"], "launcher DNS log not found")
        self.assertLessEqual(self.clock.now - start, 2.0 + 1e-6)

    def test_a_launcher_log_that_appears_late_is_read_again(self):
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        log = self.log_path()
        fake = FakeApp("home", net=net)

        def write_when_due(args):
            if args[:2] == ("net", "log") and self.clock.now >= self.clock.start + 1.0 and not log.exists():
                log.write_text("\n".join(_dns_log(API)) + "\n", encoding="utf-8")

        fake.before_call = write_when_due
        evidence = self.run_dns(fake, [self.dns_step([API], timeout=5)], log)
        self.assertEqual(evidence[0]["status"], "pass")
        self.assertLess(self.clock.now - self.clock.start, 5.0)

    def test_a_launcher_log_read_error_keeps_the_path_out_of_evidence(self):
        log = self.write_log(_dns_log(API))
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "Permission denied", str(log))):
            with self.assertRaises(journey.JourneyStepError) as ctx:
                self.run_dns(FakeApp("home", net=net), [self.dns_step([API])], log)
        error = ctx.exception.evidence[-1]["error"]
        self.assertEqual(error, "launcher DNS log could not be read (PermissionError)")
        self.assertNotIn(str(log), json.dumps(ctx.exception.evidence))

    def test_launcher_log_lines_never_reach_the_evidence(self):
        marker = "PRIVATE-LAUNCHER-LINE-7731"
        net = [_entry(BUNDLE, f"https://{API}/v1", 200)]
        log = self.write_log(_dns_log(API) + [f"{LOG_PREFIX}{marker} getaddrinfo {marker}.example flags=0x2"])
        self.run_dns(FakeApp("home", net=net), [self.dns_step([API])], log)
        text = (self.out / journey.EVIDENCE_FILE).read_text(encoding="utf-8")
        for leak in (marker, str(log), log.name, "getaddrinfo", "-> api"):
            with self.subTest(leak=leak):
                self.assertNotIn(leak, text)


class StreamProofTests(JourneyTestCase):
    def test_config_requires_a_real_timely_dev_get(self):
        good = _entry(BUNDLE, f"https://{API}/mobile/config?private=value")
        proof = journey._dev_config([good])
        self.assertEqual(proof, {"requests": [{"http_200": True, "duration_ms": 5.0}],
                                 "verified": True})
        for fields in ({"pending": True}, {"error": "timeout"}, {"mock": "example"},
                       {"status": 401}, {"duration_ms": 5000}, {"duration_ms": None},
                       {"duration_ms": -1}, {"duration_ms": float("nan")}):
            with self.subTest(fields=fields):
                self.assertFalse(journey._dev_config([dict(good, **fields), good])["verified"])
        for fields in ({"method": "POST"}, {"url": f"https://{API}/actuator/health"},
                       {"url": f"https://{STORAGE}/mobile/config"}, {"url": f"http://{API}/mobile/config"}):
            self.assertFalse(journey._dev_config([dict(good, **fields)])["verified"])

    def test_timeout_source_survives_log_truncation_without_disclosing_url(self):
        message = f"NSURLErrorDomain Code=-1001 https://{API}/mobile/config?private=value\n"
        logs = self.app_logs({"oslog.Meer.1.log": message + "x" * 70000})
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_timeout_1001": 0}, logs)
        step = ctx.exception.evidence[-1]
        self.assertEqual(step["details"]["timeout_sources"],
                         [{"url_error": True, "dev_api": True, "config": True}])
        self.assertNotIn("private", json.dumps(step))

    def app_logs(self, files):
        logs = self.out.parent / "app-logs"
        logs.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (logs / name).write_text(text, encoding="utf-8")
        return logs

    def net_200s(self, host, count):
        return [_entry(BUNDLE, f"https://{host}/v1/{i}") for i in range(count)]

    def stream(self, fake, step, logs):
        return journey.run_flow(fake, BUNDLE, [dict(action="assert_stream", timeout_s=1, **step)], self.out,
                                app_log_dir=logs)

    def test_stream_passes_with_real_200s_and_zero_app_log_counts(self):
        net = self.net_200s(API, 3) + self.net_200s(STORAGE, 2)
        logs = self.app_logs({"oslog.Meer.1.log": "2026 Meer started\nnil pointer in Foo\n"})
        evidence = self.stream(FakeApp("home", net=net),
                               {"min_http_200": 5, "max_timeout_1001": 0, "max_metal_nil": 0}, logs)
        self.assertEqual(evidence[0]["status"], "pass")
        details = evidence[0]["details"]
        self.assertEqual(details["metal_nil"], 0)
        self.assertEqual(details["app_timeouts_1001"], 0)
        self.assertEqual(details["app_log_files"], 1)
        self.assertEqual(details["api_host"], {"host": API, "http_200": 3})
        self.assertEqual(details["checks"], {"min_http_200": "pass", "max_timeout_1001": "pass", "max_metal_nil": "pass"})
        self.assertNotIn("limitations", details)

    def test_app_log_metal_nil_lines_fail_over_the_limit(self):
        logs = self.app_logs({"oslog.Meer.1.log": "CAMetalLayer drawable is nil\nCAMetalLayer layer nil\n"})
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 0}, logs)
        self.assertIn("2 CAMetalLayer nil lines in app log, allowed 0", ctx.exception.evidence[-1]["error"])

    def test_app_log_code_1001_lines_fail_over_the_limit_and_pass_within_it(self):
        logs = self.app_logs({"oslog.Meer.1.log": "CAMetalLayer layer nil\nerror Code=-1001 timed out\n"})
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.stream(FakeApp("home", net=self.net_200s(API, 5)),
                        {"max_timeout_1001": 0, "max_metal_nil": 1}, logs)
        self.assertIn("1 Code=-1001 in app log, allowed 0", ctx.exception.evidence[-1]["error"])
        evidence = self.stream(FakeApp("home", net=self.net_200s(API, 5)),
                               {"max_timeout_1001": 1, "max_metal_nil": 1}, logs)
        self.assertEqual(evidence[0]["status"], "pass")
        self.assertEqual((evidence[0]["details"]["metal_nil"], evidence[0]["details"]["app_timeouts_1001"]), (1, 1))

    def test_an_absent_app_log_is_inconclusive_never_zero(self):
        evidence = self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 0},
                               self.out.parent / "no-logs")
        self.assertEqual(evidence[0]["status"], "inconclusive")
        details = evidence[0]["details"]
        self.assertIsNone(details["metal_nil"])
        self.assertIsNone(details["app_timeouts_1001"])
        self.assertEqual(details["app_log_files"], 0)
        self.assertEqual(details["checks"]["max_metal_nil"], "inconclusive")
        self.assertIn(journey.METAL_LIMITATION, details["limitations"])

    def test_an_empty_app_log_file_is_not_a_source(self):
        logs = self.app_logs({"oslog.Meer.1.log": ""})
        evidence = self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 0}, logs)
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertIsNone(evidence[0]["details"]["metal_nil"])

    def test_only_meer_oslog_files_are_counted(self):
        logs = self.app_logs({"oslog.Other.1.log": "CAMetalLayer nil\n", "system.log": "CAMetalLayer nil\n"})
        evidence = self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 0}, logs)
        self.assertEqual(evidence[0]["status"], "inconclusive")
        self.assertIsNone(evidence[0]["details"]["metal_nil"])

        (logs / "oslog.Meer.2.log").write_text("ok line\n", encoding="utf-8")
        evidence = self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 0}, logs)
        self.assertEqual(evidence[0]["status"], "pass")
        self.assertEqual(evidence[0]["details"]["metal_nil"], 0)

    def test_app_log_failure_counts_even_without_net_records(self):
        logs = self.app_logs({"oslog.Meer.1.log": "CAMetalLayer x nil\n"})
        with self.assertRaises(journey.JourneyStepError) as ctx:
            self.stream(FakeApp("home", net=[]), {"max_metal_nil": 0}, logs)
        self.assertIn("1 CAMetalLayer nil lines in app log, allowed 0", ctx.exception.evidence[-1]["error"])

    def test_the_api_host_count_is_recorded_on_its_own(self):
        evidence = self.stream(FakeApp("home", net=self.net_200s(STORAGE, 5)), {"min_http_200": 5}, self.out)
        self.assertEqual(evidence[0]["status"], "pass")
        self.assertEqual(evidence[0]["details"]["api_host"], {"host": API, "http_200": 0})

    def test_stream_evidence_keeps_no_app_log_text_or_file_names(self):
        marker = "SECRET-APP-LOG-TEXT-4413"
        logs = self.app_logs({"oslog.Meer.9.log": f"{marker}\nok\n"})
        evidence = self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 1}, logs)
        self.assertEqual(evidence[0]["status"], "pass")
        text = (self.out / journey.EVIDENCE_FILE).read_text(encoding="utf-8")
        for leak in (marker, "oslog.Meer", "app-logs", "CAMetalLayer"):
            with self.subTest(leak=leak):
                self.assertNotIn(leak, text)

    def test_an_unreadable_app_log_keeps_the_path_out_of_evidence(self):
        logs = self.app_logs({"oslog.Meer.1.log": "ok\n"})
        with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "Permission denied", str(logs))):
            with self.assertRaises(journey.JourneyStepError) as ctx:
                self.stream(FakeApp("home", net=self.net_200s(API, 5)), {"max_metal_nil": 0}, logs)
        self.assertEqual(ctx.exception.evidence[-1]["error"], "app log could not be read (PermissionError)")
        self.assertNotIn(str(logs), json.dumps(ctx.exception.evidence))


class SourceArgumentTests(JourneyTestCase):
    def test_empty_or_wrong_source_paths_are_refused_before_any_dispatch(self):
        step = [{"action": "assert_visible", "id": "home-search-button", "timeout_s": 1}]
        for name, value in (("mdns_log", ""), ("app_log_dir", "  "), ("mdns_log", 3)):
            with self.subTest(name=name, value=value):
                fake = FakeApp("home")
                with self.assertRaisesRegex(ValueError, name):
                    journey.run_flow(fake, BUNDLE, step, self.out, **{name: value})
                self.assertEqual(fake.transcript, [])


if __name__ == "__main__":
    unittest.main()
