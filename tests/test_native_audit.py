"""Unit tests for scripts.native_audit (U01)."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import native_audit
from scripts.native_audit import AuditUnavailable, RecordedAuditAdapter, run

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "accessibility"
ANDROID_RULE = "SpeakableTextPresentCheck"
IOS_RULE = "sufficientElementDescription"
SOURCES = {"android": "android-atf", "ios": "apple-xctest"}
RULES = {"android": ANDROID_RULE, "ios": IOS_RULE}


def finding(platform, target="save", screen="home", state="missing_label", **changes):
    return {"type": "finding", "source": SOURCES[platform], "screen": screen, "state": state,
            "scope": "app", "rule": RULES[platform], "target": target,
            "severity": "error" if platform == "android" else "not_reported", **changes}


def scan(platform, findings, screen="home", state="missing_label", **changes):
    return {"type": "scan", "source": SOURCES[platform], "screen": screen, "state": state, "scope": "app",
            "findings": findings, "truncated": False, "evaluated_rules": [RULES[platform]],
            "not_run_rules": [], **changes}


def request(*platforms, audits=(("home", "missing_label"),), **changes):
    return {"schema": 1, "run_id": "audit-1", "platforms": list(platforms or ("android", "ios")),
            "audits": [{"screen": screen, "state": state} for screen, state in audits], **changes}


class RecordingAdapter:
    """Fake that records calls. A platform mapped to an exception raises it from collect()."""

    offline_only = True

    def __init__(self, output, *, completed=True, close=True):
        self.output, self.completed, self.close = output, completed, close
        self.calls, self.open = [], {"sentinel"}

    def open_session(self, run_id, platform):
        self.calls.append(("open", platform))
        if self.output.get(platform) is None:
            raise AuditUnavailable("no_result")
        self.open.add(platform)
        return {"platform": platform}

    def collect(self, handle, audits):
        self.calls.append(("collect", handle["platform"]))
        output = self.output[handle["platform"]]
        if isinstance(output, Exception):
            raise output
        lines = [line if isinstance(line, str) else json.dumps(line) for line in output]
        return {"completed": self.completed, "reason": None if self.completed else "audit_process_failed",
                "lines": lines}

    def close_session(self, handle):
        self.calls.append(("close", handle["platform"]))
        self.open.discard(handle["platform"])
        return self.close


class NativeAuditTests(unittest.TestCase):
    def test_worked_example_one_android_issue_and_no_apple_result(self):
        adapter = RecordingAdapter({"android": [finding("android"), scan("android", 1)], "ios": None})
        report = run(request(), adapter)
        self.assertEqual(report["issues"], 1)
        self.assertEqual(report["uncovered"], ["ios"])
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["outcome"], "issues_found")
        self.assertEqual(report["platforms"][1]["status"], "untested")
        self.assertEqual(report["platforms"][1]["reason"], "no_result")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(adapter.calls, [("open", "android"), ("collect", "android"), ("close", "android"),
                                         ("open", "ios")])

    def test_same_missing_label_on_both_platforms_stays_two_findings(self):
        adapter = RecordingAdapter({p: [finding(p), scan(p, 1)] for p in SOURCES})
        report = run(request(aliases={p: {"save": "home.save"} for p in SOURCES}), adapter)
        self.assertEqual(report["issues"], 2)
        self.assertEqual([(row["platform"], row["rule"], row["alias"]) for row in report["findings"]],
                         [("android", ANDROID_RULE, "home.save"), ("ios", IOS_RULE, "home.save")])
        self.assertEqual((report["uncovered"], report["coverage"]), ([], "complete"))

    def test_only_identical_records_are_merged(self):
        states = (("home", "missing_label"), ("home", "dark"))
        lines = [finding("android"), finding("android"), finding("android", target="other"),
                 finding("android", severity="warning"), scan("android", 4),
                 finding("android", state="dark"), scan("android", 1, state="dark")]
        report = run(request("android", audits=states), RecordingAdapter({"android": lines}))
        self.assertEqual(report["issues"], 4)
        self.assertEqual([row["occurrences"] for row in report["findings"]], [2, 1, 1, 1])
        # Two controls without an identifier may be different controls, so they are never merged.
        unnamed = [finding("android", target="unidentified")] * 2 + [scan("android", 2)]
        self.assertEqual(run(request("android"), RecordingAdapter({"android": unnamed}))["issues"], 2)

    def test_clean_needs_a_completed_scan_that_ran_the_required_rule(self):
        required = {"required_rules": {"android": [ANDROID_RULE]}}
        clean = run(request("android", **required), RecordingAdapter({"android": [scan("android", 0)]}))
        self.assertEqual((clean["outcome"], clean["exit_code"]), ("no_automated_findings", 0))
        cases = {
            "empty output": ([], "untested", "not_reported"),
            "rule not run": ([scan("android", 0, evaluated_rules=["Other"], not_run_rules=[ANDROID_RULE])],
                             "untested", "required_rule_not_run"),
            "nothing evaluated": ([scan("android", 0, evaluated_rules=[])], "untested", "no_rule_evaluated"),
            "cut off": ([finding("android")], "failed", "truncated"),
            "count differs": ([scan("android", 1)], "failed", "truncated"),
            "marked truncated": ([scan("android", 0, truncated=True)], "failed", "truncated"),
        }
        for name, (lines, status, reason) in cases.items():
            with self.subTest(name):
                spec = request("android", **({} if name == "nothing evaluated" else required))
                report = run(spec, RecordingAdapter({"android": lines}))
                audit = report["platforms"][0]["audits"][0]
                self.assertEqual((audit["status"], audit["reason"]), (status, reason))
                self.assertEqual(report["uncovered"], ["android"])
                self.assertNotEqual(report["exit_code"], 0)

    def test_unparseable_output_is_a_failure(self):
        for name, lines in {
            "not json": ["{"], "unknown type": [scan("android", 0, type="summary")],
            "extra field": [finding("android", text="Private note"), scan("android", 1)],
            "wrong source": [scan("ios", 0)], "bad severity": [finding("android", severity="fine"), scan("android", 1)],
            "two scans": [scan("android", 0)] * 2, "boolean count": [scan("android", False)],
            "rule never ran": [finding("android", rule="Other"), scan("android", 1)],
            "rule ran and did not": [scan("android", 0, not_run_rules=[ANDROID_RULE])],
            "too many": [finding("android")] * (native_audit.MAX_LINES + 1),
        }.items():
            with self.subTest(name):
                report = run(request("android"), RecordingAdapter({"android": lines}))
                self.assertEqual(report["platforms"][0]["reason"], "unparseable_output")
                self.assertEqual(report["platforms"][0]["status"], "failed")
                self.assertEqual((report["outcome"], report["exit_code"]), ("incomplete", 1))
                self.assertNotIn("Private note", json.dumps(report))

    def test_failed_process_is_never_clean_but_keeps_its_findings(self):
        lines = [finding("android"), scan("android", 1), scan("android", 0, state="corrected")]
        audits = (("home", "missing_label"), ("home", "corrected"))
        report = run(request("android", audits=audits), RecordingAdapter({"android": lines}, completed=False))
        self.assertEqual([row["status"] for row in report["platforms"][0]["audits"]], ["failed", "failed"])
        self.assertEqual(report["issues"], 1)
        self.assertEqual(report["uncovered"], ["android"])

    def test_adapter_failure_after_setup_cleans_up_and_spares_the_sentinel(self):
        adapter = RecordingAdapter({"android": RuntimeError("secret detail"), "ios": [scan("ios", 0)]})
        report = run(request(), adapter)
        self.assertEqual(adapter.calls, [("open", "android"), ("collect", "android"), ("close", "android"),
                                         ("open", "ios"), ("collect", "ios"), ("close", "ios")])
        self.assertEqual(adapter.open, {"sentinel"})
        self.assertEqual((report["platforms"][0]["status"], report["platforms"][0]["reason"]),
                         ("failed", "adapter_error"))
        self.assertEqual(report["platforms"][1]["status"], "clean")
        self.assertNotIn("secret detail", json.dumps(report))

    def test_failed_cleanup_is_not_a_clean_run(self):
        report = run(request("android"), RecordingAdapter({"android": [scan("android", 0)]}, close=False))
        self.assertEqual(report["platforms"][0]["cleanup"], "failed")
        self.assertEqual((report["outcome"], report["exit_code"]), ("cleanup_failed", 1))
        # Only an adapter that never touches a device may say that there was nothing to clean up.
        for offline, cleanup in ((True, "not_needed"), (False, "failed")):
            adapter = RecordingAdapter({"android": [scan("android", 0)]}, close=None)
            adapter.offline_only = offline
            report = run({**request("android"), "allow_live_execution": not offline}, adapter, live=not offline)
            self.assertEqual(report["platforms"][0]["cleanup"], cleanup)

    def test_unplanned_audits_are_listed_not_counted(self):
        lines = [scan("android", 0), finding("android", screen="other"), scan("android", 1, screen="other")]
        report = run(request("android"), RecordingAdapter({"android": lines}))
        self.assertEqual(report["issues"], 0)
        self.assertEqual(report["unplanned"], [
            {"platform": "android", "screen": "other", "state": "missing_label", "findings": 1}])
        self.assertEqual(report["exit_code"], 1)

    def test_human_review_is_always_separate_and_not_performed(self):
        report = run(request("android"), RecordingAdapter({"android": [scan("android", 0)]}))
        self.assertEqual(report["human_review"]["status"], "not_performed")
        with self.assertRaises(ValueError):
            run(request("android", human_review="passed"), RecordingAdapter({}))

    def test_live_execution_must_be_allowed_twice(self):
        offline, live = RecordingAdapter({}), RecordingAdapter({})
        live.offline_only = False
        for spec, adapter, flag in ((request(), live, False), (request(), offline, True), (request(), live, True)):
            with self.assertRaises(ValueError):
                run(spec, adapter, live=flag)
        self.assertEqual(offline.calls + live.calls, [])

    def test_an_alias_may_name_a_password_field_and_may_not_hold_a_password(self):
        aliases = {"android": {"password": "login.password"}}
        self.assertEqual(run(request(aliases=aliases), RecordingAdapter({}))["outcome"], "incomplete")
        for names in ({"password": "token:hunter" + "2"}, {"token:hunter" + "2": "login"}):
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "credential"):
                run(request(aliases={"android": names}), RecordingAdapter({}))

    def test_rejects_invalid_requests(self):
        for changes in ({"schema": True}, {"run_id": "a b"}, {"platforms": []}, {"platforms": ["web"]},
                        {"platforms": ["android", "android"]}, {"audits": []}, {"extra": 1},
                        {"audits": [{"screen": "a", "state": "b"}] * 2}, {"required_rules": {"web": []}},
                        {"aliases": {"android": {"save": "bad alias"}}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                run({**request(), **changes}, RecordingAdapter({}))


class RecordedRunTests(unittest.TestCase):
    """Output of a real `am instrument` run on an API 35 emulator and of a real iOS 26.5 simulator run."""

    text = (EXAMPLES / "native-audit-android.txt").read_text(encoding="utf-8")

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("socket.socket", side_effect=AssertionError), \
                mock.patch("subprocess.run", side_effect=AssertionError), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = native_audit.main([str(arg) for arg in args])
        return code, out.getvalue(), err.getvalue()

    def test_example_reports_one_finding_per_seeded_screen(self):
        code, out, _ = self.cli(EXAMPLES / "native-audit.json")
        report = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual([(row["rule"], row["target"], row["screen"]) for row in report["findings"]],
                         [(ANDROID_RULE, "audit_notes_save", "notes"), (ANDROID_RULE, "audit_queue_retry", "queue"),
                          (IOS_RULE, "audit-notes-save", "notes"), (IOS_RULE, "audit-queue-retry", "queue")])
        for platform in report["platforms"]:
            self.assertEqual([row["status"] for row in platform["audits"]], ["issues", "clean", "issues", "clean"])
            self.assertEqual(platform["cleanup"], "not_needed")  # Reading a file proves nothing about a device.
        # The aliases show that both platforms mean the same button, and the findings still stay apart.
        self.assertEqual([row["alias"] for row in report["findings"]], ["notes.save", "queue.retry"] * 2)
        self.assertEqual((report["issues"], report["uncovered"], report["coverage"]), (4, [], "complete"))
        self.assertIn("TextContrastCheck", report["platforms"][0]["audits"][0]["not_run_rules"])

    def test_a_rule_that_skipped_the_whole_screen_is_listed_as_not_run(self):
        # `ClickableSpanCheck` does nothing on this Android version, and there was no text to compare for contrast.
        code, out, _ = self.cli(EXAMPLES / "native-audit.json")
        for audit in json.loads(out)["platforms"][0]["audits"]:
            for rule in ("ClickableSpanCheck", "TextContrastCheck"):
                self.assertIn(rule, audit["not_run_rules"])
                self.assertNotIn(rule, audit["evaluated_rules"])

    def test_a_platform_without_a_recording_stays_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            value = json.loads((EXAMPLES / "native-audit.json").read_text())
            value["recordings"]["ios"] = None
            Path(tmp, "native-audit-android.txt").write_text(self.text)
            Path(tmp, "request.json").write_text(json.dumps(value))
            code, out, _ = self.cli(Path(tmp, "request.json"))
        report = json.loads(out)
        self.assertEqual((code, report["issues"], report["uncovered"], report["coverage"]), (1, 2, ["ios"], "incomplete"))

    def report(self, text):
        audits = (("notes", "missing_label"), ("notes", "corrected"))
        return run(request("android", audits=audits), RecordedAuditAdapter({"android": text}))["platforms"][0]

    def test_cut_off_failed_or_skipped_run_is_not_clean(self):
        cut = self.text[:self.text.index("INSTRUMENTATION_STATUS: test=notesCorrectedLabelIsNotReported")]
        self.assertEqual(self.report(cut)["reason"], "audit_process_cut_off")
        mid_line = self.text[:self.text.index('"state":"corrected"')]
        self.assertEqual(self.report(mid_line)["reason"], "unparseable_output")
        self.assertEqual(self.report(self.text.replace("OK (4 tests)", "FAILURES!!!"))["reason"],
                         "audit_process_failed")
        self.assertEqual(self.report(self.text.replace("STATUS_CODE: 0", "STATUS_CODE: -4", 1))["reason"],
                         "audit_test_skipped")
        self.assertEqual(self.report("INSTRUMENTATION_RESULT: stream=\n\nOK (0 tests)\n\nINSTRUMENTATION_CODE: -1\n")
                         ["reason"], "audit_test_not_run")
        for text in (cut, mid_line, "", "x" * (native_audit.MAX_OUTPUT_BYTES + 1)):
            self.assertIn(self.report(text)["status"], {"failed", "untested"})

    def test_windows_line_endings_do_not_change_the_result(self):
        self.assertEqual(self.report(self.text.replace("\n", "\r\n")), self.report(self.text))

    def test_cli_rejects_a_recording_outside_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "request.json"
            path.write_text(json.dumps({**request("android"), "recordings": {"android": "../other.txt"}}))
            code, out, err = self.cli(path)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("invalid native-audit request", err)


class InstrumentationAdapterTests(unittest.TestCase):
    component = "org.example.test/org.example.Runner"

    def adapter(self, replies):
        self.commands = []

        def execute(command, **options):
            self.commands.append(command)
            self.assertNotIn("shell", options)
            reply = replies[len(self.commands) - 1]
            if isinstance(reply, Exception):
                raise reply
            return subprocess.CompletedProcess(command, 0, stdout=reply, stderr=b"")

        return native_audit.InstrumentationAuditAdapter(
            serial="emulator-5590", component=self.component, test_class="org.example.AuditTest", execute=execute)

    def run_live(self, adapter):
        return run(request("android", allow_live_execution=True), adapter, live=True)

    def test_commands_always_name_the_device(self):
        body = "".join(f"INSTRUMENTATION_STATUS: ashnazgAudit={json.dumps(line)}\n"
                       for line in (finding("android"), scan("android", 1)))
        done = f"{body}INSTRUMENTATION_RESULT: stream=\n\nOK (1 test)\n\nINSTRUMENTATION_CODE: -1\n".encode()
        listed = f"instrumentation:{self.component} (target=org.example)\n".encode()
        report = self.run_live(self.adapter([b"device\n", listed, done, b"", b"", b"exit=1\n"]))
        self.assertEqual((report["issues"], report["live_execution"]), (1, "performed"))
        prefix = ["adb", "-s", "emulator-5590"]
        self.assertEqual(self.commands, [
            [*prefix, "get-state"], [*prefix, "shell", "pm", "list", "instrumentation"],
            [*prefix, "shell", "am", "instrument", "-w", "-r", "-e", "class", "org.example.AuditTest", self.component],
            [*prefix, "shell", "am", "force-stop", "org.example.test"],
            [*prefix, "shell", "am", "force-stop", "org.example"],
            [*prefix, "shell", "pidof org.example.test org.example; echo exit=$?"]])

    def test_a_process_that_is_still_running_is_not_a_verified_cleanup(self):
        listed = f"instrumentation:{self.component} (target=org.example)\r\n".encode()
        for left, cleanup in ((b"exit=1\r\n", "verified"), (b"4242\nexit=0\n", "failed"), (b"", "failed"),
                              (b"sh: pidof: inaccessible or not found\nexit=127\n", "failed"),
                              (subprocess.CalledProcessError(1, "adb"), "failed")):
            report = self.run_live(self.adapter([b"device\n", listed, b"", b"", b"", left]))
            self.assertEqual(report["platforms"][0]["cleanup"], cleanup)

    def test_missing_device_or_test_apk_is_untested(self):
        for replies, reason in (([b"offline\n"], "device_unavailable"),
                                ([b"device\n", b""], "audit_test_not_installed")):
            report = self.run_live(self.adapter(replies))
            self.assertEqual((report["platforms"][0]["status"], report["platforms"][0]["reason"]),
                             ("untested", reason))
            self.assertEqual(report["live_execution"], "not_performed")

    def test_timeout_fails_and_still_stops_the_test_package(self):
        listed = f"instrumentation:{self.component} (target=org.example)\n".encode()
        report = self.run_live(self.adapter([b"device\n", listed, subprocess.TimeoutExpired("adb", 1), b"", b"", b"exit=1\n"]))
        self.assertEqual((report["platforms"][0]["status"], report["platforms"][0]["cleanup"]), ("failed", "verified"))
        self.assertEqual([command[-2:] for command in self.commands[-3:-1]],
                         [["force-stop", "org.example.test"], ["force-stop", "org.example"]])


if __name__ == "__main__":
    unittest.main()
