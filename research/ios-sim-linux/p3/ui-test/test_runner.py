#!/usr/bin/env python3
"""Unit tests for runner.py — no simulator, no Darling, no subprocess.

Run: python3 -m unittest discover -s p3/ui-test -p 'test_*.py' -v
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

import runner
from runner import CtlDriver, Runner, StepError, load_flow, nonwhite_pct, write_artifacts

HERE = Path(__file__).resolve().parent
FLOW = HERE / "flows" / "meer-guest-smoke.json"


class FakeClock:
    """Deterministic monotonic clock; sleeping advances it."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def make_png(path, nonwhite=0.0, size=100):
    image = Image.new("L", (size, size), 255)
    for i in range(int(round(nonwhite / 100.0 * size * size))):
        image.putpixel((i % size, i // size), 0)
    image.save(path, "PNG")


class FakeDriver:
    """Records ctl.py-equivalent calls; queued frames for screenshot/status."""

    def __init__(self, out):
        self.out = Path(out)
        self.calls = []
        self.seqs = []
        self.pngs = []
        self.nonwhite = []
        self.nonwhite_default = None
        self.default_seq = 1
        self.trees = []
        self.tree_default = []

    def screenshot(self, path):
        self.calls.append(("screenshot", str(path)))
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.nonwhite or self.nonwhite_default is not None:
            pct = self.nonwhite.pop(0) if self.nonwhite else self.nonwhite_default
            make_png(path, pct)
        else:
            path.write_bytes(self.pngs.pop(0) if self.pngs else b"frame")

    def status(self):
        self.calls.append(("status",))
        seq = self.seqs.pop(0) if self.seqs else self.default_seq
        return {"seq": seq, "age_ms": 12}

    def tap(self, x, y):
        self.calls.append(("tap", x, y))

    def swipe(self, x1, y1, x2, y2, duration_ms):
        self.calls.append(("swipe", x1, y1, x2, y2, duration_ms))

    def text(self, string):
        self.calls.append(("text", string))

    def key(self, name):
        self.calls.append(("key", name))

    def tree(self):
        self.calls.append(("tree",))
        return self.trees.pop(0) if self.trees else list(self.tree_default)


LOGIN_BUTTON = {"class": "UIButton", "id": "btn-login", "label": "Entrar",
                "text": "Entrar", "interactive": True,
                "x": 16, "y": 700, "w": 370, "h": 48, "cx": 201, "cy": 724}


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir()
        self.clock = FakeClock()
        self.driver = FakeDriver(self.out)

    def run_flow(self, steps, **kwargs):
        flow = kwargs.pop("flow", {"name": "t", "steps": steps})
        runner_ = Runner(flow, self.out, self.driver, clock=self.clock,
                         sleep=self.clock.sleep, **kwargs)
        return runner_, runner_.run()

    def test_wait_nonwhite_polls_until_threshold(self):
        self.driver.nonwhite = [1.0, 4.5]
        _, steps = self.run_flow([{"action": "wait_nonwhite", "min_pct": 3.0, "timeout_s": 10}])
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertAlmostEqual(steps[0]["nonwhite_pct"], 4.5, places=1)
        self.assertEqual(sum(1 for c in self.driver.calls if c[0] == "screenshot"), 2)

    def test_wait_nonwhite_times_out(self):
        self.driver.nonwhite_default = 0.0
        _, steps = self.run_flow([{"action": "wait_nonwhite", "min_pct": 3.0, "timeout_s": 1.0}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("non-white", steps[0]["error"])
        self.assertLessEqual(self.clock.now, 1.5)

    def test_tap_swipe_text_key(self):
        _, steps = self.run_flow([
            {"action": "tap", "x": 201, "y": 793},
            {"action": "swipe", "x1": 201, "y1": 650, "x2": 201, "y2": 250, "duration_ms": 400},
            {"action": "text", "text": "hello"},
            {"action": "key", "key": "enter"},
        ])
        self.assertEqual([s["status"] for s in steps], ["pass"] * 4, steps)
        self.assertEqual(self.driver.calls, [
            ("tap", 201.0, 793.0),
            ("swipe", 201.0, 650.0, 201.0, 250.0, 400),
            ("text", "hello"),
            ("key", "enter"),
        ])

    def test_tap_id_polls_until_the_element_appears(self):
        self.driver.trees = [[], [LOGIN_BUTTON]]
        _, steps = self.run_flow([{"action": "tap_id", "id": "btn-login", "timeout_s": 10}])
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertIn(("tap", 201, 724), self.driver.calls)
        self.assertEqual(steps[0]["id"], "btn-login")
        self.assertEqual(self.clock.sleeps, [0.5])

    def test_tap_id_times_out_without_tapping(self):
        self.driver.tree_default = []
        _, steps = self.run_flow([{"action": "tap_id", "id": "ghost", "timeout_s": 1}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("'ghost' not visible after 1s", steps[0]["error"])
        self.assertNotIn("tap", [call[0] for call in self.driver.calls])
        self.assertLessEqual(self.clock.now, 1.5)

    def test_tap_text_matches_label_case_insensitively(self):
        self.driver.trees = [[LOGIN_BUTTON]]
        _, steps = self.run_flow([{"action": "tap_text", "text": "entr", "timeout_s": 5}])
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertIn(("tap", 201, 724), self.driver.calls)

    def test_tap_text_times_out(self):
        self.driver.tree_default = [LOGIN_BUTTON]
        _, steps = self.run_flow([{"action": "tap_text", "text": "pagar", "timeout_s": 2}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("'pagar' not visible after 2s", steps[0]["error"])
        self.assertNotIn("tap", [call[0] for call in self.driver.calls])

    def test_assert_visible_passes_after_retry(self):
        self.driver.trees = [[], [LOGIN_BUTTON]]
        _, steps = self.run_flow([{"action": "assert_visible", "id": "btn-login",
                                   "timeout_s": 5}])
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertEqual((steps[0]["cx"], steps[0]["cy"]), (201, 724))
        self.assertNotIn("tap", [call[0] for call in self.driver.calls])

    def test_assert_visible_by_text_times_out(self):
        self.driver.tree_default = [LOGIN_BUTTON]
        _, steps = self.run_flow([{"action": "assert_visible", "text": "Carrinho",
                                   "timeout_s": 1}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("'Carrinho' not visible after 1s", steps[0]["error"])

    def test_assert_visible_requires_id_or_text(self):
        _, steps = self.run_flow([{"action": "assert_visible", "timeout_s": 1}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("needs an id or text", steps[0]["error"])

    def test_sleep_uses_injected_sleep(self):
        _, steps = self.run_flow([{"action": "sleep", "seconds": 3}])
        self.assertEqual(steps[0]["status"], "pass")
        self.assertEqual(self.clock.sleeps, [3.0])
        self.assertAlmostEqual(steps[0]["duration_s"], 3.0)

    def test_sleep_tolerates_float_seconds(self):
        _, steps = self.run_flow([{"action": "sleep", "seconds": 1.5}])
        self.assertEqual(self.clock.sleeps, [1.5])

    def test_wait_dns_passes_when_host_resolves(self):
        log = self.out / "mdns.log"
        log.write_text("mdns_shim[1]: addrinfo_request 'storage.googleapis.com' protocols 0\n")
        _, steps = self.run_flow([{"action": "wait_dns", "host": "storage.googleapis.com",
                                   "timeout_s": 5}], mdns_log=log)
        self.assertEqual(steps[0]["status"], "pass", steps[0])

    def test_wait_dns_fails_on_timeout(self):
        log = self.out / "mdns.log"
        log.write_text("mdns_shim[1]: addrinfo_request 'other.example' protocols 0\n")
        _, steps = self.run_flow([{"action": "wait_dns", "host": "storage.googleapis.com",
                                   "timeout_s": 1}], mdns_log=log)
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("storage.googleapis.com", steps[0]["error"])

    def test_wait_dns_fails_without_log(self):
        _, steps = self.run_flow([{"action": "wait_dns", "host": "x", "timeout_s": 1}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("not found", steps[0]["error"])

    def test_screenshot_first_needs_no_change(self):
        self.driver.pngs = [b"one"]
        _, steps = self.run_flow([{"action": "screenshot", "name": "01-login",
                                   "assert_changed": False}])
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertTrue((self.out / "01-login.png").exists())
        self.assertEqual(steps[0]["seq"], 1)
        self.assertEqual(steps[0]["md5"], runner.md5_file(self.out / "01-login.png"))

    def test_screenshot_assert_changed_passes(self):
        self.driver.pngs = [b"one", b"two"]
        self.driver.seqs = [5, 9]
        _, steps = self.run_flow([
            {"action": "screenshot", "name": "01-login", "assert_changed": False},
            {"action": "screenshot", "name": "02-feed", "assert_changed": True},
        ])
        self.assertEqual([s["status"] for s in steps], ["pass", "pass"], steps)

    def test_screenshot_assert_changed_fails_when_seq_does_not_advance(self):
        self.driver.pngs = [b"one", b"two"]
        self.driver.seqs = [5, 5]
        _, steps = self.run_flow([
            {"action": "screenshot", "name": "01-login"},
            {"action": "screenshot", "name": "02-feed", "assert_changed": True},
        ])
        self.assertEqual(steps[1]["status"], "fail")
        self.assertIn("seq did not advance", steps[1]["error"])
        self.assertEqual(steps[1]["seq"], 5)  # still reported for the report table

    def test_screenshot_assert_changed_fails_when_md5_identical(self):
        self.driver.pngs = [b"same", b"same"]
        self.driver.seqs = [5, 9]
        _, steps = self.run_flow([
            {"action": "screenshot", "name": "01-login"},
            {"action": "screenshot", "name": "02-feed", "assert_changed": True},
        ])
        self.assertEqual(steps[1]["status"], "fail")
        self.assertIn("identical", steps[1]["error"])

    def test_assert_dns_passes(self):
        log = self.out / "mdns.log"
        log.write_text("".join(f"addrinfo_request '{h}' protocols 0\n" for h in
                               ["api.dev.guiabrecho.com.br", "storage.googleapis.com"]))
        _, steps = self.run_flow([{"action": "assert_dns", "hosts": [
            "api.dev.guiabrecho.com.br", "storage.googleapis.com"]}], mdns_log=log)
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertEqual(steps[0]["hosts_ok"], 2)

    def test_assert_dns_fails_on_missing_host(self):
        log = self.out / "mdns.log"
        log.write_text("addrinfo_request 'api.dev.guiabrecho.com.br' protocols 0\n")
        _, steps = self.run_flow([{"action": "assert_dns", "hosts": [
            "api.dev.guiabrecho.com.br", "maps.googleapis.com"]}], mdns_log=log)
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("maps.googleapis.com", steps[0]["error"])
        self.assertEqual(steps[0]["missing"], ["maps.googleapis.com"])

    def write_stream(self, lines):
        path = self.out / "meer-stream.log"
        path.write_text("\n".join(lines) + "\n")
        return path

    def test_assert_stream_passes(self):
        stream = self.write_stream(
            ['Filtering the log data using "process == \\"Meer\\""',
             "Task <1> summary for task success {response_status=200, connection=6}",
             "Task <2> received response, status 200 content K"])
        _, steps = self.run_flow([{"action": "assert_stream", "min_http_200": 2,
                                   "max_timeout_1001": 0, "max_metal_nil": 0}],
                                 stream_log=stream)
        self.assertEqual(steps[0]["status"], "pass", steps[0])
        self.assertEqual(steps[0]["http_200"], 2)
        self.assertEqual(steps[0]["timeout_1001"], 0)
        self.assertEqual(steps[0]["metal_nil"], 0)

    def test_assert_stream_fails_on_timeout_1001(self):
        stream = self.write_stream(
            ["Task <1> summary for task success {response_status=200}",
             "Task <2> finished with error Error Domain=NSURLErrorDomain Code=-1001"])
        _, steps = self.run_flow([{"action": "assert_stream", "min_http_200": 1,
                                   "max_timeout_1001": 0}], stream_log=stream)
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("timeout_1001=1", steps[0]["error"])
        self.assertEqual(steps[0]["timeout_1001"], 1)

    def test_assert_stream_fails_on_metal_nil(self):
        stream = self.write_stream(
            ["Task <1> summary for task success {response_status=200}",
             "CAMetalLayer is nil, cannot create drawable"])
        _, steps = self.run_flow([{"action": "assert_stream", "min_http_200": 1,
                                   "max_metal_nil": 0}], stream_log=stream)
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("metal_nil=1", steps[0]["error"])
        self.assertEqual(steps[0]["metal_nil"], 1)

    def test_assert_stream_fails_when_http_200_too_low(self):
        stream = self.write_stream(["Task <1> summary for task success {response_status=200}"])
        _, steps = self.run_flow([{"action": "assert_stream", "min_http_200": 10}],
                                 stream_log=stream)
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("http_200=1 < 10", steps[0]["error"])

    def test_assert_stream_fails_without_log(self):
        _, steps = self.run_flow([{"action": "assert_stream", "min_http_200": 1}],
                                 stream_log=self.out / "missing.log")
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("not found", steps[0]["error"])

    def test_unknown_action_fails_step(self):
        _, steps = self.run_flow([{"action": "teleport"}])
        self.assertEqual(steps[0]["status"], "fail")
        self.assertIn("unknown action", steps[0]["error"])

    def test_step_record_shape(self):
        self.driver.pngs = [b"one"]
        _, steps = self.run_flow([{"action": "screenshot", "name": "01-login"}])
        for key in ("index", "name", "action", "status", "duration_s", "seq", "md5", "error"):
            self.assertIn(key, steps[0])

    def test_artifacts_are_written(self):
        self.driver.pngs = [b"one", b"two"]
        self.driver.seqs = [1, 2]
        runner_, steps = self.run_flow([
            {"action": "tap", "x": 1, "y": 2},
            {"action": "screenshot", "name": "01-login"},
            {"action": "screenshot", "name": "02-feed", "assert_changed": True},
        ])
        summary = {"flow": "t", "flow_file": str(FLOW), "mode": "attach", "pass": True,
                   "boot_s": None, "teardown_s": 0.1, "exit_code": 130, "total_s": 1.5,
                   "started_at": "2026-12-04T00:00:00+00:00", "steps": steps}
        write_artifacts(self.out, summary, runner_.images)

        results = json.loads((self.out / "results.json").read_text())
        self.assertEqual(results["flow"], "t")
        self.assertEqual(len(results["steps"]), 3)
        self.assertEqual(results["steps"][1]["md5"], runner.md5_file(self.out / "01-login.png"))

        tree = ET.parse(self.out / "junit.xml")
        suite = tree.getroot()
        self.assertEqual(suite.tag, "testsuite")
        self.assertEqual(suite.get("tests"), "3")
        self.assertEqual(suite.get("failures"), "0")
        self.assertEqual([c.get("name") for c in suite.findall("testcase")],
                         ["01-tap", "01-login", "02-feed"])

        report = (self.out / "report.html").read_text()
        self.assertIn("PASS", report)
        self.assertIn("01-login.png", report)
        self.assertIn("<img", report)

    def test_junit_marks_failures(self):
        _, steps = self.run_flow([{"action": "unknown"}])
        summary = {"flow": "t", "flow_file": "f", "mode": "attach", "pass": False,
                   "boot_s": None, "teardown_s": 0.0, "exit_code": None, "total_s": 0.1,
                   "started_at": "2026-12-04T00:00:00+00:00", "steps": steps}
        write_artifacts(self.out, summary, [])
        suite = ET.parse(self.out / "junit.xml").getroot()
        self.assertEqual(suite.get("failures"), "1")
        failure = suite.find("testcase/failure")
        self.assertIsNotNone(failure)
        self.assertIn("unknown action", failure.get("message"))
        self.assertIn("FAIL", (self.out / "report.html").read_text())

    def test_chained_run_records_previous_screenshot(self):
        self.driver.pngs = [b"a", b"b", b"c"]
        self.driver.seqs = [1, 2, 3]
        _, steps = self.run_flow([
            {"action": "screenshot", "name": "s1", "assert_changed": False},
            {"action": "screenshot", "name": "s2", "assert_changed": True},
            {"action": "screenshot", "name": "s3", "assert_changed": True},
        ])
        self.assertEqual([s["status"] for s in steps], ["pass"] * 3, steps)


class UnitTest(unittest.TestCase):
    def test_nonwhite_pct(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.png"
            make_png(path, 0.0)
            self.assertAlmostEqual(nonwhite_pct(path), 0.0, places=3)
            make_png(path, 25.0)
            self.assertAlmostEqual(nonwhite_pct(path), 25.0, places=1)

    def test_unknown_key_name_raises_before_running_ctl(self):
        with self.assertRaises(StepError):
            CtlDriver(port=1).key("hyperdrive")

    def test_numeric_key_usage_is_accepted(self):
        driver = CtlDriver(port=1, ctl="/nonexistent/ctl.py")
        with self.assertRaises(StepError):
            driver.key("40")  # reaches subprocess, which cannot run -> StepError

    def test_load_flow_json(self):
        flow = load_flow(FLOW)
        self.assertEqual(flow["name"], "meer-guest-smoke")


class FlowSchemaTest(unittest.TestCase):
    def setUp(self):
        self.flow = load_flow(FLOW)
        self.actions = [step["action"] for step in self.flow["steps"]]

    def test_name_and_step_sequence(self):
        self.assertEqual(self.flow["name"], "meer-guest-smoke")
        self.assertEqual(self.actions, [
            "wait_nonwhite", "screenshot", "tap", "wait_dns", "sleep", "screenshot",
            "swipe", "sleep", "screenshot", "swipe", "sleep", "tap", "sleep",
            "screenshot", "assert_dns", "assert_stream"])

    def test_every_action_is_implemented(self):
        for action in self.actions:
            self.assertTrue(hasattr(Runner, f"_step_{action}"), action)

    def test_guest_entry_and_scroll_coordinates(self):
        steps = self.flow["steps"]
        self.assertEqual((steps[2]["x"], steps[2]["y"]), (201, 793))
        self.assertEqual((steps[6]["x1"], steps[6]["y1"], steps[6]["x2"],
                          steps[6]["y2"], steps[6]["duration_ms"]),
                         (201, 650, 201, 250, 400))
        self.assertEqual((steps[11]["x"], steps[11]["y"]), (201, 620))

    def test_screenshot_names_and_change_assertions(self):
        shots = [s for s in self.flow["steps"] if s["action"] == "screenshot"]
        self.assertEqual([s["name"] for s in shots],
                         ["01-login", "02-guest-feed", "03-feed-scrolled", "04-store-detail"])
        self.assertEqual([s["assert_changed"] for s in shots], [False, True, True, True])

    def test_wait_nonwhite_and_wait_dns_budgets(self):
        wait = self.flow["steps"][0]
        self.assertEqual((wait["min_pct"], wait["timeout_s"]), (3.0, 30))
        dns = self.flow["steps"][3]
        self.assertEqual((dns["host"], dns["timeout_s"]), ("storage.googleapis.com", 25))

    def test_assertions(self):
        dns = self.flow["steps"][-2]
        self.assertEqual(dns["action"], "assert_dns")
        self.assertEqual(dns["hosts"], ["api.dev.guiabrecho.com.br",
                                       "storage.googleapis.com", "maps.googleapis.com"])
        stream = self.flow["steps"][-1]
        self.assertEqual(stream["action"], "assert_stream")
        self.assertEqual((stream["min_http_200"], stream["max_timeout_1001"],
                          stream["max_metal_nil"]), (10, 0, 0))


class StubCliFlowTest(unittest.TestCase):
    """Runs the shipped smoke flow end to end through a stub ctl.py (no simulator)."""

    def test_meer_guest_smoke_flow_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            stub = tmp / "stub_ctl.py"
            stub.write_text(STUB_CTL)
            mdns = tmp / "mdns-shim.log"
            mdns.write_text("".join(
                f"mdns_shim[1]: addrinfo_request '{host}' protocols 0\n" for host in
                ["storage.googleapis.com", "api.dev.guiabrecho.com.br", "maps.googleapis.com"]))
            stream = tmp / "meer-stream.log"
            stream.write_text("".join(
                f"Task <{i}> summary for task success {{response_status=200}}\n"
                for i in range(12)))
            out = tmp / "out"
            old_ctl, old_sleep = runner.CTL, runner.time.sleep
            runner.CTL, runner.time.sleep = stub, lambda seconds: None
            self.addCleanup(setattr, runner, "CTL", old_ctl)
            self.addCleanup(setattr, runner.time, "sleep", old_sleep)

            code = runner.main(["--flow", str(FLOW), "--out", str(out), "--attach",
                                "--mdns-log", str(mdns), "--stream-log", str(stream)])
            results = json.loads((out / "results.json").read_text())
            self.assertEqual(code, 0, results)
            self.assertTrue(results["pass"])
            self.assertEqual(len(results["steps"]), 16)
            self.assertEqual([s["status"] for s in results["steps"]], ["pass"] * 16)
            for name in ("01-login", "02-guest-feed", "03-feed-scrolled", "04-store-detail"):
                self.assertTrue((out / f"{name}.png").exists(), name)
            suite = ET.parse(out / "junit.xml").getroot()
            self.assertEqual((suite.get("tests"), suite.get("failures")), ("16", "0"))
            self.assertIn("<img", (out / "report.html").read_text())


class RobustnessTest(unittest.TestCase):
    """Review fixes: artifacts always written, session errors in JUnit/HTML, XML-safe text."""

    ARTIFACTS = ("results.json", "junit.xml", "report.html")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.out = self.tmpdir / "out"
        self.flow = self.tmpdir / "flow.json"
        self.flow.write_text(json.dumps({"name": "robust", "steps": [
            {"action": "tap", "x": 1, "y": 2}]}))

    def patch(self, obj, attr, value):
        old = getattr(obj, attr)
        setattr(obj, attr, value)
        self.addCleanup(setattr, obj, attr, old)

    def assert_artifacts(self):
        for name in self.ARTIFACTS:
            self.assertTrue((self.out / name).exists(), name)
        return (json.loads((self.out / "results.json").read_text()),
                ET.parse(self.out / "junit.xml").getroot(),
                (self.out / "report.html").read_text())

    def test_step_level_timeout_is_recorded_as_failed_step(self):
        class TimeoutDriver(FakeDriver):
            def tap(self, x, y):
                raise subprocess.TimeoutExpired(["ctl.py", "tap"], 120)

        clock = FakeClock()
        steps = Runner({"steps": [{"action": "tap", "x": 1, "y": 2},
                                  {"action": "tap"}]},  # missing x -> KeyError
                       self.out, TimeoutDriver(self.out), clock=clock, sleep=clock.sleep).run()
        self.assertEqual([s["status"] for s in steps], ["fail", "fail"])
        self.assertTrue(steps[0]["error"].startswith("TimeoutExpired: "), steps[0]["error"])
        self.assertTrue(steps[1]["error"].startswith("KeyError: "), steps[1]["error"])

    def test_non_steperror_in_main_still_writes_all_artifacts(self):
        def boom(self):
            raise subprocess.TimeoutExpired(["ctl.py", "status"], 120)

        self.patch(runner.Runner, "run", boom)
        code = runner.main(["--flow", str(self.flow), "--out", str(self.out), "--attach"])
        self.assertEqual(code, 1)
        results, suite, report = self.assert_artifacts()
        self.assertFalse(results["pass"])
        self.assertTrue(results["error"].startswith("TimeoutExpired: "), results["error"])
        self.assertEqual(suite.get("errors"), "1")
        self.assertIn("TimeoutExpired", report)

    def test_boot_failure_emits_session_error_testcase_and_html(self):
        test = self

        class FailingSession:
            def __init__(self, *args, **kwargs):
                self.session_dir = test.tmpdir

            def start(self):
                raise StepError("run-sim.sh exited 1 before the simulator came up")

            def stop(self):
                return 1, 0.0

        self.patch(runner, "SimSession", FailingSession)
        code = runner.main(["--flow", str(self.flow), "--out", str(self.out),
                            "--boot", str(self.tmpdir / "X.app")])
        self.assertEqual(code, 1)
        results, suite, report = self.assert_artifacts()
        self.assertEqual(results["steps"], [])
        self.assertEqual(results["exit_code"], 1)
        self.assertEqual(suite.get("errors"), "1")
        self.assertEqual(suite.get("tests"), "1")
        case = suite.find("testcase[@name='session']")
        self.assertIsNotNone(case)
        error = case.find("error")
        self.assertIsNotNone(error)
        self.assertIn("run-sim.sh exited 1", error.get("message"))
        self.assertIn("Session error", report)
        self.assertIn("run-sim.sh exited 1", report)

    def test_zero_step_summary_and_stream_error_render(self):
        summary = {"flow": "t", "flow_file": "f", "mode": "boot", "pass": False,
                   "boot_s": 1.0, "teardown_s": 0.5, "exit_code": 0, "total_s": 2.0,
                   "started_at": "2026-12-04T00:00:00+00:00", "steps": [],
                   "stream_error": "log stream produced no output within 90s"}
        write_artifacts(self.out, summary, [])
        _, suite, report = self.assert_artifacts()
        self.assertEqual(suite.get("errors"), "1")
        self.assertIsNotNone(suite.find("testcase[@name='session']/error"))
        self.assertIn("Log stream error", report)
        self.assertIn("log stream produced no output", report)

    def test_control_characters_are_stripped_from_junit(self):
        steps = [{"index": 1, "name": "s\x00tep", "action": "tap", "status": "fail",
                  "duration_s": 0.1, "seq": None, "md5": None,
                  "error": "\x1b[31mred\x1b[0m and nul\x00 byte\x0b"}]
        summary = {"flow": "t", "flow_file": "f", "mode": "attach", "pass": False,
                   "boot_s": None, "teardown_s": None, "exit_code": None, "total_s": 0.1,
                   "started_at": "2026-12-04T00:00:00+00:00", "steps": steps,
                   "error": "session\x1b oops"}
        write_artifacts(self.out, summary, [])
        raw = (self.out / "junit.xml").read_bytes()
        for bad in (b"\x1b", b"\x00", b"\x0b"):
            self.assertNotIn(bad, raw)
        suite = ET.fromstring(raw)  # well-formed XML 1.0
        failure = suite.find("testcase[@name='step']/failure")
        self.assertEqual(failure.get("message"), "[31mred[0m and nul byte")
        self.assertEqual(suite.find("testcase[@name='session']/error").get("message"),
                         "session oops")
        self.assertEqual(len(re.findall(r"<\?xml", raw.decode())), 1)

    def test_screenshot_name_path_traversal_is_rejected(self):
        clock = FakeClock()
        driver = FakeDriver(self.out)
        steps = Runner({"steps": [{"action": "screenshot", "name": "../escape"},
                                  {"action": "screenshot", "name": "sub/dir"}]},
                       self.out, driver, clock=clock, sleep=clock.sleep).run()
        self.assertEqual([s["status"] for s in steps], ["fail", "fail"])
        self.assertIn("invalid screenshot name", steps[0]["error"])
        self.assertFalse((self.tmpdir / "escape.png").exists())
        self.assertEqual(driver.calls, [])

    def test_img_src_is_url_encoded(self):
        summary = {"flow": "t", "flow_file": "f", "mode": "attach", "pass": True,
                   "boot_s": None, "teardown_s": None, "exit_code": None, "total_s": 0.1,
                   "started_at": "x", "steps": [{"index": 1, "name": "a", "action": "tap",
                                                "status": "pass", "duration_s": 0.0,
                                                "error": None}]}
        write_artifacts(self.out, summary, [{"name": "a b", "png": "a b#1.png"}])
        self.assertIn("src='a%20b%231.png'", (self.out / "report.html").read_text())

    def test_stream_regexes_are_tight(self):
        self.assertIsNone(runner.HTTP_200.search("status 2001 bytes"))
        self.assertIsNotNone(runner.HTTP_200.search("received response, status 200 content"))
        self.assertIsNone(runner.METAL_NIL.search("CAMetalLayer setDrawableSize: 390x844"))
        self.assertIsNotNone(runner.METAL_NIL.search("[CAMetalLayer nextDrawable] returning nil"))

    @unittest.skipIf("IOS_SIM_RESEARCH" in os.environ, "IOS_SIM_RESEARCH overrides the default")
    def test_research_root_defaults_to_repo_relative_path(self):
        self.assertEqual(runner.RESEARCH.resolve(), HERE.parents[1])


STUB_CTL = '''#!/usr/bin/env python3
"""Minimal ctl.py stand-in: real PNG frames, advancing seq, no simulator."""
import json, pathlib, sys
from PIL import Image

args = sys.argv[1:]
opts, i = {}, 0
while i < len(args) and args[i].startswith("--"):
    opts[args[i]] = args[i + 1]
    i += 2
cmd, rest = args[i], args[i + 1:]
counter = pathlib.Path(__file__).with_name("counter")
n = int(counter.read_text()) if counter.exists() else 0
if cmd == "screenshot":
    counter.write_text(str(n + 1))
    image = Image.new("RGB", (120, 240), (255, 255, 255))
    for x in range(60):
        for y in range(240):
            image.putpixel((x, y), (0, 0, 0))
    image.putpixel((n % 120, 0), (128, 128, 128) if n else (0, 0, 0))
    image.save(rest[0])
elif cmd == "status":
    print(json.dumps({"seq": 40 + n, "age_ms": 7}))
else:
    print(cmd, " ".join(rest))
'''


class MockInspector:
    """Loopback SimInspector stand-in: one JSON line per connection."""

    def __init__(self, payload):
        self.payload = payload
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.recv(256)
                conn.sendall(json.dumps(self.payload).encode() + b"\n")

    def close(self):
        self.sock.close()
        self.thread.join(timeout=2)


class WarmModeTest(unittest.TestCase):
    """--warm: session.env discovery, sim-ctl install/reset, stream teardown safety.

    Nothing here boots a simulator: p2/sim-ctl.sh and ctl.py are stubs.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "out"
        # A space in these paths proves the bash %q quoting round-trips.
        self.session_dir = self.root / "session dir"
        self.session_dir.mkdir()
        self.mdns = self.session_dir / "mdns-shim.log"
        self.mdns.write_text("addrinfo_request 'warm.example' protocols 0\n")
        self.env_path = self.root / "session.env"
        self.env_path.write_text(
            "LABEL=s2-warm\n"
            f"PREFIX={self.root}/prefix.1\n"
            "DEVICE=s2-warm\n"
            "SVC=com.apple.CoreSimulator.SimDevice.X\n"
            f"OUT='{self.session_dir}'\n"
            "HOST=127.0.0.1\n"
            "PORT=8899\n"
            f"MDNS_LOG='{self.mdns}'\n"
            f"FB_SHM={self.root}/fb.shm\n"
            f"HID_PIPE={self.root}/hid.pipe\n"
            f"SESSION_ROOT={self.root}/root\n")
        self.flow = self.root / "flow.json"
        self.flow.write_text(json.dumps({"name": "warm", "steps": [
            {"action": "screenshot", "name": "01-warm"},
            {"action": "assert_dns", "hosts": ["warm.example"]}]}))
        self.app = self.root / "Warm.app"
        self.app.mkdir()
        self.ctl = self.root / "stub_ctl.py"
        self.ctl.write_text(WARM_STUB_CTL)
        self.ctl.chmod(0o755)
        self.sim_ctl = self.root / "sim-ctl.sh"
        self.sim_ctl.write_text(WARM_STUB_SIM_CTL)
        self.sim_ctl.chmod(0o755)
        self.patch(runner, "SESSION_ENV", self.env_path)
        self.patch(runner, "CTL", self.ctl)
        self.patch(runner, "SIM_CTL", self.sim_ctl)
        self.patch(runner.time, "sleep", lambda seconds: None)

    def patch(self, obj, attr, value):
        old = getattr(obj, attr)
        setattr(obj, attr, value)
        self.addCleanup(setattr, obj, attr, old)

    def run_warm(self, *extra):
        return runner.main(["--flow", str(self.flow), "--out", str(self.out), "--warm", *extra])

    def results(self):
        return json.loads((self.out / "results.json").read_text())

    def test_read_session_env_parses_quoted_values(self):
        values = runner.read_session_env(self.env_path)
        self.assertEqual(values["LABEL"], "s2-warm")
        self.assertEqual(values["DEVICE"], "s2-warm")
        self.assertEqual(values["OUT"], str(self.session_dir))
        self.assertEqual(values["PORT"], "8899")
        self.assertEqual(len(values), 11)

    def test_warm_mode_discovers_session_metadata(self):
        code = self.run_warm()
        results = self.results()
        self.assertEqual(code, 0, results)
        self.assertEqual(results["mode"], "warm")
        self.assertIsNone(results["boot_s"])
        self.assertIsNone(results["exit_code"])  # nothing was booted or torn down
        self.assertEqual([s["status"] for s in results["steps"]], ["pass", "pass"])
        calls = (self.root / "ctl-calls").read_text()
        self.assertIn("--url http://127.0.0.1:8899", calls)  # PORT from session.env
        self.assertIn(f"--shm {self.root}/fb.shm", calls)
        self.assertIn(f"--hid-pipe {self.root}/hid.pipe", calls)

    def test_warm_reads_inspector_port_and_taps_by_id(self):
        tree = {"ok": True, "count": 1, "elements": [{
            "class": "UIButton", "id": "btn-login", "label": "Entrar", "interactive": True,
            "x": 10, "y": 20, "w": 100, "h": 40, "cx": 60, "cy": 40}]}
        server = MockInspector(tree)
        self.addCleanup(server.close)
        self.env_path.write_text(self.env_path.read_text() + f"INSPECTOR_PORT={server.port}\n")
        self.flow.write_text(json.dumps({"name": "warm-tree", "steps": [
            {"action": "tap_id", "id": "btn-login", "timeout_s": 5}]}))
        code = self.run_warm()
        self.assertEqual(code, 0, self.results())
        self.assertIn("tap 60 40", (self.root / "ctl-calls").read_text())

    def test_warm_app_installs_before_the_flow(self):
        code = self.run_warm("--warm-app", str(self.app))
        self.assertEqual(code, 0, self.results())
        self.assertEqual((self.root / "sim-ctl-calls").read_text(),
                         f"install {self.app.resolve()}")
        self.assertIn("app_setup_s", self.results())

    def test_warm_reset_uses_sim_ctl_reset(self):
        code = self.run_warm("--warm-app", str(self.app), "--warm-reset")
        self.assertEqual(code, 0, self.results())
        self.assertEqual((self.root / "sim-ctl-calls").read_text(),
                         f"reset {self.app.resolve()}")

    def test_warm_app_setup_failure_is_a_session_error(self):
        self.sim_ctl.write_text("#!/bin/sh\necho 'boom' >&2\nexit 3\n")
        code = self.run_warm("--warm-app", str(self.app))
        self.assertEqual(code, 1)
        self.assertIn("sim-ctl.sh install", self.results()["error"])

    def test_warm_without_session_env_fails_cleanly(self):
        self.env_path.unlink()
        code = self.run_warm()
        self.assertEqual(code, 1)
        results = self.results()
        self.assertIn("session.env", results["error"])
        self.assertEqual(results["mode"], "warm")
        for name in ("results.json", "junit.xml", "report.html"):
            self.assertTrue((self.out / name).exists(), name)

    def test_warm_session_root_falls_back_when_absent(self):
        self.env_path.write_text("".join(
            line + "\n" for line in self.env_path.read_text().splitlines()
            if not line.startswith("SESSION_ROOT=")))
        self.assertEqual(runner.WarmSession().session_root, runner.DEFAULT_W)

    def test_warm_start_stream_uses_session_descriptor(self):
        captured = {}

        def fake_start(device, prefix, service, session_root, stream_log, process,
                       timeout=90.0):
            captured.update(device=device, prefix=prefix, service=service,
                            session_root=session_root, process=process)
            return None, None

        self.patch(runner, "start_log_stream", fake_start)
        session = runner.WarmSession()
        session.start_stream("Meer")
        self.assertEqual(captured["device"], "s2-warm")
        self.assertEqual(captured["prefix"], f"{self.root}/prefix.1")
        self.assertEqual(captured["service"], "com.apple.CoreSimulator.SimDevice.X")
        self.assertEqual(captured["session_root"], self.root / "root")
        self.assertEqual(captured["process"], "Meer")

    def test_warm_stop_never_signals_the_simulator(self):
        class FakeProc:
            def __init__(self):
                self.terminated = False
                self.returncode = None

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def wait(self, timeout=None):
                return self.returncode

            def kill(self):
                self.returncode = -9

        class FakeHandle:
            closed = False

            def close(self):
                self.closed = True

        def forbidden(*args, **kwargs):
            raise AssertionError("warm mode must never signal the simulator")

        self.patch(runner.os, "killpg", forbidden)
        session = runner.WarmSession()
        session.stream = FakeProc()
        session._stream_fh = FakeHandle()
        code, seconds = session.stop()
        self.assertIsNone(code)
        self.assertGreaterEqual(seconds, 0)
        self.assertTrue(session.stream.terminated)
        self.assertTrue(session._stream_fh.closed)

    def test_warm_flags_require_warm_mode(self):
        with self.assertRaises(SystemExit):
            runner.parse_args(["--flow", "f", "--out", "o", "--attach",
                               "--warm-app", "X.app"])
        with self.assertRaises(SystemExit):
            runner.parse_args(["--flow", "f", "--out", "o", "--boot", "X.app", "--warm"])


WARM_STUB_CTL = '''#!/usr/bin/env python3
"""ctl.py stand-in for warm-mode tests: records argv, writes a frame, no simulator."""
import json, pathlib, sys
from PIL import Image

args = sys.argv[1:]
opts, i = {}, 0
while i < len(args) and args[i].startswith("--"):
    opts[args[i]] = args[i + 1]
    i += 2
pathlib.Path(__file__).with_name("ctl-calls").write_text(" ".join(args))
cmd, rest = args[i], args[i + 1:]
if cmd == "screenshot":
    Image.new("RGB", (40, 80), (10, 20, 30)).save(rest[0])
elif cmd == "status":
    print(json.dumps({"seq": 7, "age_ms": 1}))
'''

WARM_STUB_SIM_CTL = '''#!/usr/bin/env python3
"""p2/sim-ctl.sh stand-in: records the subcommand and app path, installs nothing."""
import pathlib, sys

pathlib.Path(__file__).with_name("sim-ctl-calls").write_text(" ".join(sys.argv[1:]))
print("stub sim-ctl ok")
'''


if __name__ == "__main__":
    unittest.main()
