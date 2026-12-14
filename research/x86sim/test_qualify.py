"""Tests for qualify.py. Synthetic evidence is written under a temp directory; the real-batch
checks read the historical logs only and are skipped when those logs are absent."""
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import qualify
from journey import API_HOST as JOURNEY_API_HOST, DNS_PROOF_LIMITATION

SCRIPT = Path(__file__).resolve().with_name("qualify.py")
REAL_LOGS = Path(os.environ["X86SIM_TRIAL_ROOT"]) / "logs" if os.getenv("X86SIM_TRIAL_ROOT") else None
MEER = "3" * 64
HERMES = "4" * 64
TIMES = (5.2, 5.3, 66.8, 68.9, 69.8, 82.8, 82.8, 83.4, 85.3, 90.4, 91.0, 92.5)
APP = "/synthetic/Meer.app"  # a host path the verifier must never print


def log_from(stages):
    return [f"{stage} {time}" for stage, time in stages.items()]


def trial_files(name, guest=False, extended=False):
    stages = dict(zip(qualify.STAGES, TIMES))
    files = {
        "result": {
            "device": name, "result": "pass", "stages": stages,
            "sha256": {"Meer": MEER, "main.jsbundle": HERMES},
            "observed_tcp_ports": [], "last_visible_ids": [qualify.LOGIN, "login-subtitle"],
            "visible_targets": [qualify.LOGIN],
        },
        "commands": [
            {"args": ["check", "--json"], "rc": 0, "seconds": 5.1},
            {"args": ["device", "create", "--model", "iPhone 17 Pro", name], "rc": 0, "seconds": 0.1},
            {"args": ["start", name], "rc": 0, "seconds": 1.2},
            {"args": ["--phone", name, "wait", "home", "300"], "rc": 0, "seconds": 60.3},
            {"args": ["device", "list", "--json"], "rc": 0, "seconds": 1.6},
            {"args": ["--phone", name, "gpu", "--json"], "rc": 0, "seconds": 0.4},
            {"args": ["--phone", name, "listapps", "--json"], "rc": 0, "seconds": 0.2},
            {"args": ["--phone", name, "install", APP], "rc": 0, "seconds": 12.8},
            {"args": ["--phone", name, "listapps", "--json"], "rc": 0, "seconds": 0.2},
            {"args": ["--phone", name, "launch", "--oslog", qualify.BUNDLE], "rc": 0, "seconds": 0.9},
            {"args": ["--phone", name, "app-state", qualify.BUNDLE, "--json"], "rc": 0, "seconds": 0.2},
            {"args": ["--phone", name, "snapshot", "--json"], "rc": 0, "seconds": 3.4},
            {"args": ["stop", name], "rc": 0, "seconds": 0.7},
            {"args": ["device", "delete", name, "--stop"], "rc": 0, "seconds": 0.3},
            {"args": ["device", "list", "--json"], "rc": 0, "seconds": 1.1},
        ],
        "metrics": [{"t": 0.04, "available": 15 << 30},
                    {"t": 1.04, "available": 14 << 30, "scope": "x86sim-42.scope",
                     "memory.max": str(12 << 30), "memory.swap.max": "0", "memory.swap.current": "0"}],
        "app_state": {"schema": 1, "phone": name, "locked": False, "apps": [{
            "bundle_id": qualify.BUNDLE, "installed": True, "running": True,
            "processes": [{"state": "foreground"}]}]},
        "log": log_from(stages),
        "omit": (),
    }
    return guest_files(files, name, extended) if guest else files


# ---- a passing ci-guest-smoke trial, as trial.py and journey.py write it -----------------

GUEST_TIMES = TIMES[:10] + (100.0, 100.6, 102.0)  # flow_done, stopped, cleaned
SCREENS = ("01-login", "02-guest-feed", "03-categories")
GUEST_STEP_SECONDS = 0.5
EXTENDED_TIMES = TIMES[:10] + (120.4, 121.0, 122.4)  # test_ready is 90.4, so a 30 s flow for 55 steps
EXTENDED_SCREENS = ("01-login", "02-guest-feed", "03-categories", "04-favorites", "05-profile")


def dns_host(host, answers=40, queries=2, http_2xx=3, reachable=True):
    return {"host": host, "http_2xx": http_2xx, "reachable": reachable,
            "dns_queries": queries, "dns_answers": answers}


def dns_details(*hosts):
    return {"hosts": list(hosts), "launcher_dns_log_present": True,
            "limitations": [DNS_PROOF_LIMITATION]}


def stream_details():
    return {"records": 77, "http_200": 59, "api_host": {"host": JOURNEY_API_HOST, "http_200": 6},
            "timeouts_1001": 0, "mock_excluded": 0, "app_log_files": 1, "metal_nil": 0,
            "app_timeouts_1001": 0,
            "checks": {"min_http_200": "pass", "max_timeout_1001": "pass", "max_metal_nil": "pass"}}


def guest_journey(screens):
    sha = {name: hashlib.sha256(data).hexdigest() for name, data in screens.items()}
    rows = [
        ("assert_visible", "assert_visible:login-guest-cta", {"matched": ["login-guest-cta"]}),
        ("screenshot", "01-login", {"file": "01-login.png", "sha256": sha["01-login"], "changed": None}),
        ("tap_id", "tap_id:login-guest-cta", {"id": "login-guest-cta", "ref": "e20"}),
        ("wait_dns", "wait_dns:storage.googleapis.com", dns_details(dns_host("storage.googleapis.com"))),
        ("assert_visible", "assert_visible:home-location-place", {"matched": ["home-location-place"]}),
        ("assert_visible", "assert_visible:tab-categories", {"matched": ["tab-categories"]}),
        ("screenshot", "02-guest-feed",
         {"file": "02-guest-feed.png", "sha256": sha["02-guest-feed"], "changed": True}),
        ("tap_id", "tap_id:tab-categories", {"id": "tab-categories", "ref": "e45"}),
        ("assert_visible", "assert_visible:categories-list",
         {"matched": ["categories-list"], "source": "ax-inspect container path"}),
        ("screenshot", "03-categories",
         {"file": "03-categories.png", "sha256": sha["03-categories"], "changed": True}),
        ("assert_dns", "assert_dns:api.dev.guiabrecho.com.br,storage.googleapis.com",
         dns_details(dns_host(JOURNEY_API_HOST, answers=1, queries=1, http_2xx=6),
                     dns_host("storage.googleapis.com", http_2xx=28))),
        ("assert_stream", "assert_stream", stream_details()),
    ]
    return [{"index": i, "action": action, "name": name, "status": "pass",
             "elapsed_s": GUEST_STEP_SECONDS, "details": details}
            for i, (action, name, details) in enumerate(rows)]


def guest_commands(name):
    def call(*args):
        return {"args": list(args), "rc": 0, "seconds": 0.2}
    return [
        {"args": ["check", "--json"], "rc": 0, "seconds": 5.1},
        {"args": ["device", "create", "--model", "iPhone 17 Pro", name], "rc": 0, "seconds": 0.1},
        {"args": ["start", name], "rc": 0, "seconds": 1.2},
        {"args": ["--phone", name, "wait", "home", "300"], "rc": 0, "seconds": 60.3},
        {"args": ["device", "list", "--json"], "rc": 0, "seconds": 1.6},
        {"args": ["--phone", name, "gpu", "--json"], "rc": 0, "seconds": 0.4},
        {"args": ["--phone", name, "listapps", "--json"], "rc": 0, "seconds": 0.2},
        {"args": ["--phone", name, "install", APP], "rc": 0, "seconds": 12.8},
        {"args": ["--phone", name, "listapps", "--json"], "rc": 0, "seconds": 0.2},
        call("--phone", name, "net", "capture", qualify.BUNDLE, "on", "--limit", "0"),
        call("--phone", name, "launch", "--oslog", qualify.BUNDLE),
        call("--phone", name, "app-state", qualify.BUNDLE, "--json"),
        call("--phone", name, "snapshot", "--json"),
        call("--phone", name, "screenshot", "/synthetic/01-login.png"),
        call("--phone", name, "tap", "e20"),
        call("--phone", name, "net", "log", "--json"),
        call("--phone", name, "snapshot", "--json"),
        call("--phone", name, "screenshot", "/synthetic/02-guest-feed.png"),
        call("--phone", name, "tap", "e45"),
        call("--phone", name, "snapshot", "--json"),
        call("--phone", name, "screenshot", "/synthetic/03-categories.png"),
        call("--phone", name, "net", "log", "--json"),
        call("--phone", name, "net", "log", "--json"),
        call("stop", name),
        {"args": ["device", "delete", name, "--stop"], "rc": 0, "seconds": 0.3},
        {"args": ["device", "list", "--json"], "rc": 0, "seconds": 1.1},
    ]


def extended_journey(screens):
    """Synthetic passing evidence for each step of the extended contract, in its order."""
    sha = {name: hashlib.sha256(data).hexdigest() for name, data in screens.items()}
    rows, shots = [], 0
    for index, (action, name, target) in enumerate(qualify.GUEST_EXTENDED_JOURNEY):
        if action == "assert_visible":
            details = {"matched": list(target)}
        elif action == "tap_id":
            details = {"id": target[0], "ref": f"e{100 + index}"}  # a distinct ref for each tap
        elif action == "screenshot":
            details = {"file": name + ".png", "sha256": sha[name], "changed": None if shots == 0 else True}
            shots += 1
        elif action == "wait_dns":
            details = dns_details(dns_host(target[0]))
        elif action == "assert_dns":
            details = dns_details(dns_host(JOURNEY_API_HOST, answers=1, queries=1, http_2xx=6),
                                  dns_host("storage.googleapis.com", http_2xx=28))
        else:
            details = stream_details()
        rows.append({"index": index, "action": action, "name": name, "status": "pass",
                     "elapsed_s": GUEST_STEP_SECONDS, "details": details})
    return rows


def extended_commands(name, journey):
    """Device commands for the extended journey: one per tap and screenshot, one net read per network step."""
    flow = []
    for step in journey:
        action = step["action"]
        if action == "assert_visible":
            flow.append(["--phone", name, "snapshot", "--json"])
        elif action == "screenshot":
            flow.append(["--phone", name, "screenshot", f"/synthetic/{step['name']}.png"])
        elif action == "tap_id":
            flow.append(["--phone", name, "tap", step["details"]["ref"]])
        else:  # wait_dns, assert_dns and assert_stream read the network log
            flow.append(["--phone", name, "net", "log", "--json"])
    commands = guest_commands(name)
    # Up to and including the launch's snapshot, then the flow, then stop and the cleanup.
    return commands[:13] + [{"args": args, "rc": 0, "seconds": 0.2} for args in flow] + commands[-3:]


def guest_files(files, name, extended=False):
    screens = {screen: qualify.PNG_MAGIC + screen.encode() * 8
               for screen in (EXTENDED_SCREENS if extended else SCREENS)}
    journey = extended_journey(screens) if extended else guest_journey(screens)
    files["result"]["stages"] = dict(zip(qualify.GUEST_STAGES, EXTENDED_TIMES if extended else GUEST_TIMES))
    files["result"]["journey"] = journey
    files["log"] = log_from(files["result"]["stages"])
    files["commands"] = extended_commands(name, journey) if extended else guest_commands(name)
    files["evidence"] = {"steps": copy.deepcopy(journey)}
    files["screens"] = screens
    return files


def edit_journey(files, edit):
    """Edit the journey in result.json and mirror it in journey-evidence.json, so only the check under test fails."""
    edit(files["result"]["journey"])
    files["evidence"] = {"steps": copy.deepcopy(files["result"]["journey"])}


def drop_stage(files, stage):
    del files["result"]["stages"][stage]
    files["log"] = [line for line in files["log"] if not line.startswith(stage + " ")]


def write_trial(runs, name, mutate=None, guest=False, extended=False):
    """Write one synthetic trial under runs/ and return its log block as lines."""
    files = trial_files(name, guest, extended)
    if mutate:
        mutate(files)
    run = runs / name
    run.mkdir(parents=True)
    (run / "result.json").write_text(json.dumps(files["result"]))
    commands = files["commands"]
    if isinstance(commands, bytes):  # a truncated receipt, written as is
        (run / "commands.jsonl").write_bytes(commands)
    else:
        (run / "commands.jsonl").write_text("".join(json.dumps(c) + "\n" for c in commands))
    (run / "metrics.jsonl").write_text("".join(json.dumps(m) + "\n" for m in files["metrics"]))
    (run / "app-state.json").write_text(json.dumps(files["app_state"]))
    (run / "install.log").write_text("installed\n")
    (run / "launch.log").write_text("launched\n")
    if guest:
        evidence = files["evidence"]
        if isinstance(evidence, bytes):
            (run / "journey-evidence.json").write_bytes(evidence)
        else:
            (run / "journey-evidence.json").write_text(json.dumps(evidence))
        for screen, data in files["screens"].items():
            (run / (screen + ".png")).write_bytes(data)
    for receipt in files["omit"]:
        (run / receipt).unlink()
    return [str(run), *files["log"]]


def problems(report, attempt=None):
    rows = [t for t in report["trials"] if attempt is None or t["attempt"] == attempt]
    return [v for t in rows for v in t["violations"]]


class Evidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runs = self.root / "runs"
        self.lines = []

    def add(self, name, mutate=None, runs=None):
        block = write_trial(runs or self.runs, name, mutate)
        self.lines += block
        return block

    def text(self):
        return "\n".join(self.lines) + "\n"

    def verdict(self, count, text=None, expected=None):
        return qualify.qualify(self.text() if text is None else text, count, expected)

    def cli(self, count, log_text=None, *extra):
        log = self.root / "BATCH.log"
        if log_text is not None:
            log.write_text(log_text)
        proc = subprocess.run([sys.executable, str(SCRIPT), str(log), "--count", str(count), *extra],
                              capture_output=True, text=True)
        return proc.returncode, proc.stdout


class CleanBatch(Evidence):
    def test_clean_batch_qualifies_in_run_order(self):
        for name in ("ax0001", "ax0002", "ax0003"):
            self.add(name)
        report = self.verdict(3)
        self.assertTrue(report["qualified"], report)
        self.assertEqual([t["attempt"] for t in report["trials"]], [1, 2, 3])
        self.assertEqual(report["passed_trials"], 3)
        self.assertEqual(report["distinct_passing_devices"], 3)
        self.assertEqual(report["reference_sha256"], {"Meer": MEER, "main.jsbundle": HERMES})

    def test_expected_hashes_accept_matching_batch(self):
        self.add("ax0001")
        self.assertTrue(self.verdict(1, expected=(MEER, HERMES))["qualified"])


class Measurements(Evidence):
    def test_durations_are_intervals_and_p95_is_nearest_rank(self):
        for index in range(20):
            def adjust(data):
                data["result"]["stages"]["installed"] -= index * .1
                data["log"] = log_from(data["result"]["stages"])
                data["metrics"][-1]["memory.peak"] = str(5 << 30)
            self.add(f"ax{index:04x}", adjust)
        summary = self.verdict(20)["measurements"]
        self.assertEqual(summary["install_s"], dict(n=20, min=11.1, median=12.05, p95=12.9, max=13.0))
        self.assertEqual(summary["created_to_login_s"]["median"], 85.1)
        self.assertEqual(summary["stop_s"]["max"], 0.7)
        self.assertEqual(summary["peak_scope_gib"]["median"], 5)
        self.assertNotIn("peak_pss_gib", summary)

    def test_incomplete_batch_has_no_success_only_summary(self):
        self.add("ax1000")
        self.assertIsNone(self.verdict(2)["measurements"])

    def test_wrong_model_is_rejected(self):
        self.add("ax1000", lambda data: data["commands"][1]["args"].__setitem__(3, "iPad"))
        self.assertFalse(self.verdict(1)["qualified"])

    def test_missing_host_check_is_rejected(self):
        self.add("ax1000", lambda data: data["commands"].pop(0))
        self.assertFalse(self.verdict(1)["qualified"])


class CountAndIdentity(Evidence):
    def test_missing_attempt_fails(self):
        self.add("ax0001")
        self.add("ax0002")
        report = self.verdict(3)
        self.assertFalse(report["qualified"])
        self.assertIn("log lists 2 trial(s), expected 3", report["batch_violations"])

    def test_extra_attempt_fails(self):
        for name in ("ax0001", "ax0002", "ax0003"):
            self.add(name)
        report = self.verdict(2)
        self.assertFalse(report["qualified"])
        self.assertIn("log lists 3 trial(s), expected 2", report["batch_violations"])

    def test_duplicate_attempt_fails(self):
        first = self.add("ax0001")
        self.add("ax0002")
        self.lines += first  # relist the first attempt as attempt 3
        report = self.verdict(3)
        self.assertFalse(report["qualified"])
        self.assertEqual(report["passed_trials"], 2)
        self.assertIn("device repeated from attempt 1", problems(report, 3))

    def test_same_device_from_another_root_fails(self):
        self.add("ax0001")
        self.add("ax0001", runs=self.root / "other" / "runs")
        report = self.verdict(2)
        self.assertFalse(report["qualified"])
        self.assertIn("device repeated from attempt 1", problems(report, 2))

    def test_failed_attempt_is_not_filtered_out(self):
        self.add("ax0001", lambda f: f["result"].update(result="failed", error="boom"))
        self.add("ax0002")
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertEqual(len(report["trials"]), 2)
        self.assertIn("trial did not pass", problems(report, 1))
        self.assertIn("receipt records error", problems(report, 1))

    def test_retry_in_same_log_fails(self):
        def first_failed(f):
            f["result"]["result"] = "failed"
            f["result"]["failure"] = "install timed out"
        self.add("ax0001", first_failed)
        self.add("ax0002")
        report = self.verdict(2)
        self.assertFalse(report["qualified"])
        self.assertEqual(report["passed_trials"], 1)
        self.assertIn("receipt records failure", problems(report, 1))

    def test_stray_output_before_first_trial_fails(self):
        self.add("ax0001")
        report = self.verdict(1, text="boot noise\n" + self.text())
        self.assertFalse(report["qualified"])
        self.assertIn("output before the first trial", report["batch_violations"])


class CommandEvidence(Evidence):
    def test_failed_install_command_fails(self):
        self.add("ax0001", lambda f: f["commands"][7].update(rc=1))
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("command exit status not 0: install", problems(report, 1))

    def test_nonzero_check_fails_even_though_trial_accepts_it(self):
        self.add("ax0001", lambda f: f["commands"][0].update(rc=1))
        report = self.verdict(1)
        self.assertIn("command exit status not 0: check", problems(report, 1))

    def test_repeated_launch_fails(self):
        def twice(f):
            f["commands"].insert(10, dict(f["commands"][9]))
        self.add("ax0001", twice)
        self.assertIn("launch ran 2 times, expected once", problems(self.verdict(1), 1))

    def test_second_install_fails(self):
        self.add("ax0001", lambda f: f["commands"].insert(8, dict(f["commands"][7])))
        self.assertIn("install ran 2 times, expected once", problems(self.verdict(1), 1))

    def test_install_after_launch_fails(self):
        def swap(f):
            f["commands"][7], f["commands"][9] = f["commands"][9], f["commands"][7]
        self.add("ax0001", swap)
        self.assertIn("lifecycle commands out of order", problems(self.verdict(1), 1))

    def test_command_for_another_device_fails(self):
        self.add("ax0001", lambda f: f["commands"][12].update(args=["stop", "unrelated"]))
        self.assertIn("commands target another device", problems(self.verdict(1), 1))

    def test_missing_commands_receipt_fails(self):
        self.add("ax0001", lambda f: f.update(omit=("commands.jsonl",)))
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("receipts missing or not plain files: commands.jsonl", problems(report, 1))


class CleanupEvidence(Evidence):
    def test_incomplete_cleanup_fails(self):
        def no_delete(f):
            f["commands"] = [c for c in f["commands"] if c["args"][:2] != ["device", "delete"]]
            del f["result"]["stages"]["cleaned"]
            f["log"] = [line for line in f["log"] if not line.startswith("cleaned ")]
        self.add("ax0001", no_delete)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("device delete ran 0 times, expected once", problems(report, 1))
        self.assertIn("receipt stages are not one clean trial", problems(report, 1))

    def test_cleanup_error_recorded_fails(self):
        def leftovers(f):
            f["result"]["error"] = "leftovers: /synthetic/device"
            f["commands"].pop()  # the post-cleanup device list never ran
        self.add("ax0001", leftovers)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("receipt records error", problems(report, 1))
        self.assertIn("no device list after cleanup", problems(report, 1))

    def test_stopped_without_delete_fails(self):
        self.add("ax0001", lambda f: f["commands"].pop(13))  # the device delete row
        self.assertIn("device delete ran 0 times, expected once", problems(self.verdict(1), 1))


class LoginAndForeground(Evidence):
    def test_no_registration_or_snapshot_fails(self):
        self.add("ax0001", lambda f: f["commands"].pop(8))
        self.add("ax0002", lambda f: f["commands"].pop(11))
        self.assertEqual(self.verdict(2)["passed_trials"], 0)

    def test_swapped_or_low_reserve_trials_fail(self):
        self.add("ax0001", lambda f: f["metrics"][1].update({"memory.swap.current": "4096"}))
        self.add("ax0002", lambda f: f["metrics"][0].update(available=100))
        self.assertEqual(self.verdict(2)["passed_trials"], 0)

    def test_missing_login_evidence_fails(self):
        def no_login(f):
            f["result"]["visible_targets"] = []
            f["result"]["last_visible_ids"] = ["home-tab"]
        self.add("ax0001", no_login)
        self.assertIn("no login evidence: guest login button was not the verified target",
                  problems(self.verdict(1), 1))

    def test_other_visible_target_is_not_login_evidence(self):
        self.add("ax0001", lambda f: f["result"].update(visible_targets=["other-target"]))
        self.assertIn("no login evidence: guest login button was not the verified target",
                      problems(self.verdict(1), 1))

    def test_not_foreground_fails(self):
        self.add("ax0001", lambda f: f["app_state"]["apps"][0].update(processes=[{"state": "running"}]))
        self.assertIn("Meer was not foreground at launch for this device",
                      problems(self.verdict(1), 1))

    def test_app_state_for_another_device_fails(self):
        self.add("ax0001", lambda f: f["app_state"].update(phone="ax0009"))
        self.assertIn("Meer was not foreground at launch for this device",
                      problems(self.verdict(1), 1))


class HashEvidence(Evidence):
    def test_wrong_hermes_hash_fails(self):
        self.add("ax0001")
        self.add("ax0002", lambda f: f["result"]["sha256"].update({"main.jsbundle": "5" * 64}))
        report = self.verdict(2)
        self.assertFalse(report["qualified"])
        self.assertIn("main.jsbundle hash differs from the batch reference", problems(report, 2))

    def test_wrong_meer_hash_against_expected_fails_every_trial(self):
        self.add("ax0001")
        self.add("ax0002")
        report = self.verdict(2, expected=("0" * 64, HERMES))
        self.assertFalse(report["qualified"])
        self.assertIn("Meer hash differs from the batch reference", problems(report, 1))

    def test_malformed_hash_fails(self):
        self.add("ax0001", lambda f: f["result"]["sha256"].update({"Meer": "not-a-hash"}))
        self.assertIn("binary hashes missing or malformed", problems(self.verdict(1), 1))

    def test_unexpected_hash_key_fails(self):
        self.add("ax0001", lambda f: f["result"]["sha256"].update({"extra": MEER}))
        self.assertIn("binary hashes missing or malformed", problems(self.verdict(1), 1))


class TimestampEvidence(Evidence):
    def test_out_of_order_timestamps_fail(self):
        def cleaned_before_stopped(f):
            f["result"]["stages"]["cleaned"] = 10.0
            f["log"] = log_from(f["result"]["stages"])
        self.add("ax0001", cleaned_before_stopped)
        report = self.verdict(1)
        self.assertIn("receipt timestamps out of order", problems(report, 1))
        self.assertIn("logged timestamps out of order", problems(report, 1))

    def test_log_disagreeing_with_receipt_fails(self):
        def edited_log(f):
            f["log"] = log_from({**f["result"]["stages"], "installed": 99.0})
        self.add("ax0001", edited_log)
        self.assertIn("log timestamps disagree with receipt", problems(self.verdict(1), 1))

    def test_metrics_out_of_order_fail(self):
        self.add("ax0001", lambda f: f.update(metrics=[{"t": 2.0}, {"t": 1.0}]))
        self.assertIn("metrics samples missing or out of order", problems(self.verdict(1), 1))


class LogShape(Evidence):
    def test_traceback_inside_trial_fails(self):
        def traceback(f):
            f["log"].append("Traceback (most recent call last):")
        self.add("ax0001", traceback)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("unexpected output inside the trial", problems(report, 1))

    def test_repeat_stage_from_warm_path_fails(self):
        def warm(f):
            f["log"].insert(9, "repeat_launch_requested 84.0")
        self.add("ax0001", warm)
        self.assertIn("logged stages are not one clean trial", problems(self.verdict(1), 1))

    def test_device_mismatch_in_receipt_fails(self):
        self.add("ax0001", lambda f: f["result"].update(device="ax0009"))
        self.assertIn("receipt names a different device than its run directory",
                      problems(self.verdict(1), 1))


class CommandLine(Evidence):
    def test_clean_batch_exit_zero_and_json(self):
        self.add("ax0001")
        self.add("ax0002")
        code, out = self.cli(2, self.text())
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["qualified"])

    def test_mismatch_exits_nonzero(self):
        self.add("ax0001")
        code, out = self.cli(2, self.text())
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["qualified"])

    def test_output_omits_paths_device_names_and_commands(self):
        self.add("ax0001", lambda f: f["commands"][7].update(rc=1))
        code, out = self.cli(1, self.text())
        self.assertEqual(code, 1)
        for secret in (str(self.root), "ax0001", APP, "--phone", "iPhone 17 Pro"):
            self.assertNotIn(secret, out)
        self.assertIn("command exit status not 0: install", out)

    def test_unreadable_log_exits_nonzero(self):
        code, out = self.cli(1, None)
        self.assertEqual(code, 1)
        self.assertIn("log unreadable", json.loads(out)["batch_violations"][0])

    def test_300_missing_trials_is_a_failed_batch(self):
        code, out = self.cli(300, self.text())
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["required_passes"], 300)

    def test_count_outside_range_is_usage_error(self):
        code, _ = self.cli(301, self.text())
        self.assertEqual(code, 2)

    def test_malformed_expected_hash_is_usage_error(self):
        self.add("ax0001")
        code, _ = self.cli(1, self.text(), "--expect-meer-sha256", "ABC")
        self.assertEqual(code, 2)


@unittest.skipUnless(REAL_LOGS and (REAL_LOGS / "ten02.log").is_file(), "historical batch logs not present")
class HistoricalBatches(unittest.TestCase):
    # Hashes recorded in REPORT.md for the executable and the Hermes bundle.
    MEER_HISTORICAL = "3acc7e4dd35fbb94cae25456aa3edb359e9f145305cf8cab1647c92c5637fcdb"
    HERMES_HISTORICAL = "bcdae737d187fcdd8bdda0fc855a6c090f087c3cb58448a1068fe71069d8ef14"

    def run_cli(self, name, count, *extra):
        return subprocess.run([sys.executable, str(SCRIPT), str(REAL_LOGS / name), "--count", str(count),
                               *extra], capture_output=True, text=True)

    def test_ten02_qualifies_at_ten(self):
        proc = self.run_cli("ten02.log", 10,
                            "--expect-meer-sha256", self.MEER_HISTORICAL,
                            "--expect-hermes-sha256", self.HERMES_HISTORICAL)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        report = json.loads(proc.stdout)
        self.assertEqual((report["listed_trials"], report["passed_trials"], report["distinct_passing_devices"]),
                         (10, 10, 10))

    def test_ten01_fails_at_four_on_interrupted_attempt(self):
        proc = self.run_cli("ten01.log", 4)
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)
        self.assertEqual((report["listed_trials"], report["passed_trials"]), (4, 3))
        self.assertFalse(report["trials"][3]["passed"])


class GuestEvidence(Evidence):
    """Trials written as ci-guest-smoke runs, verified with --guest; as ci-guest-extended runs when extended."""
    extended = False

    def add(self, name, mutate=None, runs=None):
        block = write_trial(runs or self.runs, name, mutate, guest=True, extended=self.extended)
        self.lines += block
        return block

    def verdict(self, count, text=None, expected=None):
        return qualify.qualify(self.text() if text is None else text, count, expected, guest=True,
                               extended=self.extended)

    def cli(self, count, log_text=None, *extra):
        return super().cli(count, log_text, "--extended-guest" if self.extended else "--guest", *extra)


def dev_ready(edit=lambda *args: None):
    """Mutation that adds the host health probe and the app's configuration GET to a guest trial."""
    def prepare(files):
        result = files["result"]
        result["dev_health"] = [{"ready": False, "timeout": True},
                                {"ready": True, "rc": 0, "status": 200, "dns_s": .1, "total_s": .35}]
        stream = result["journey"][-1]["details"]
        request = {"http_200": True, "duration_ms": 401.2}
        stream["dev_config"] = {"verified": True, "requests": [request]}
        edit(result, stream, request)
        files["evidence"]["steps"] = copy.deepcopy(result["journey"])
    return prepare


class DevReadyEvidence(GuestEvidence):
    def add_ready(self, name, edit=lambda *args: None):
        self.add(name, dev_ready(edit))
        (self.runs / name / "oslog.Meer.23.log").write_text("started\n")

    def test_both_checks_and_separate_timings(self):
        self.add_ready("ax0001")
        rc, out = self.cli(1, self.text(), "--require-dev-ready")
        self.assertEqual(rc, 0, out)
        stats = json.loads(out)["measurements"]
        self.assertEqual(stats["config_ms"]["median"], 401.2)
        self.assertEqual(stats["health_s"]["median"], .35)
        self.assertTrue(self.verdict(1)["qualified"])

    def test_strict_mode_rejects_legacy(self):
        self.add("ax0001")
        self.assertEqual(self.cli(1, self.text(), "--require-dev-ready")[0], 1)

    def test_missing_and_contradictory_proof_cannot_pass(self):
        edits = [
            lambda r, s, q: r.pop("dev_health"),
            lambda r, s, q: r.update(dev_health=[]),
            lambda r, s, q: r["dev_health"][-1].update(ready=False),
            lambda r, s, q: r["dev_health"][0].update(ready=True),
            lambda r, s, q: r["dev_health"][-1].update(dns_s=.5),
            lambda r, s, q: r["dev_health"][-1].update(total_s=2),
            lambda r, s, q: r["dev_health"][-1].update(rc=1),
            lambda r, s, q: r["dev_health"][-1].update(status=500),
            lambda r, s, q: s.pop("dev_config"),
            lambda r, s, q: s.update(mock_excluded=1),
            lambda r, s, q: s["api_host"].update(http_200=100),
            lambda r, s, q: s["dev_config"].update(requests=[]),
            lambda r, s, q: s["dev_config"].update(verified=False),
            lambda r, s, q: s["dev_config"]["requests"].append(dict(q, http_200=False)),
            lambda r, s, q: q.update(duration_ms=True),
            lambda r, s, q: q.update(duration_ms=5000),
            lambda r, s, q: q.update(http_200=1),
        ]
        for i, edit in enumerate(edits):
            self.add_ready(f"ax{i:04d}", edit)
        for row in self.verdict(len(edits))["trials"]:
            self.assertFalse(row["passed"], row)

    def test_retained_log_required(self):
        self.add_ready("ax0001")
        log = self.runs / "ax0001/oslog.Meer.23.log"
        for marker in ("Code=-1001", "CAMetalLayer returned nil"):
            log.write_text(marker)
            self.assertFalse(self.verdict(1)["qualified"])
        log.write_text("")
        self.assertFalse(self.verdict(1)["qualified"])
        log.unlink()
        self.assertFalse(self.verdict(1)["qualified"])

    def test_configuration_evidence_needs_capture_before_launch(self):
        self.add_ready("ax0001")
        path = self.runs / "ax0001/commands.jsonl"
        lines = path.read_text().splitlines()
        capture = next(line for line in lines if '"capture"' in line)
        lines.remove(capture)
        lines.insert(-4, capture)
        path.write_text("\n".join(lines))
        self.assertFalse(self.verdict(1)["qualified"])


class GuestBatch(GuestEvidence):
    def test_clean_guest_batch_qualifies_and_reports_flow_durations(self):
        self.add("ax0001")
        self.add("ax0002")
        report = self.verdict(2)
        self.assertTrue(report["qualified"], report)
        self.assertEqual(report["flow"], "ci-guest-smoke")
        summary = report["measurements"]
        self.assertEqual(summary["flow_s"], dict(n=2, min=9.6, median=9.6, p95=9.6, max=9.6))
        self.assertEqual(summary["flow_steps_s"]["median"], 6.0)
        self.assertEqual(summary["flow_max_step_s"]["max"], 0.5)
        self.assertEqual(summary["stop_s"]["n"], 2)

    def test_flow_durations_are_the_receipt_intervals(self):
        self.add("ax0001")

        def slower(files):
            files["result"]["stages"].update({"flow_done": 103.0, "stopped": 103.6, "cleaned": 105.0})
            files["log"] = log_from(files["result"]["stages"])
            edit_journey(files, lambda steps: [step.update(elapsed_s=1.0) for step in steps])
        self.add("ax0002", slower)
        summary = self.verdict(2)["measurements"]
        self.assertEqual(summary["flow_s"], dict(n=2, min=9.6, median=11.1, p95=12.6, max=12.6))
        self.assertEqual(summary["flow_steps_s"]["max"], 12.0)

    def test_no_durations_for_an_unqualified_batch(self):
        self.add("ax0001")
        self.assertIsNone(self.verdict(2)["measurements"])

    def test_default_mode_does_not_accept_guest_trials(self):
        self.add("ax0001")
        report = qualify.qualify(self.text(), 1)
        self.assertFalse(report["qualified"])
        self.assertIn("logged stages are not one clean trial", problems(report, 1))


class PlainTrialUnderGuest(Evidence):
    def test_plain_trial_is_not_a_guest_run(self):
        self.add("ax0001")
        report = qualify.qualify(self.text(), 1, guest=True)
        self.assertFalse(report["qualified"])
        self.assertIn("logged stages are not one clean trial", problems(report, 1))
        self.assertIn("receipts missing or not plain files: journey-evidence.json, 01-login.png, "
                      "02-guest-feed.png, 03-categories.png", problems(report, 1))


class GuestFlowOrder(GuestEvidence):
    def test_missing_flow_done_fails(self):
        def no_flow_done(files):
            drop_stage(files, "flow_done")
        self.add("ax0001", no_flow_done)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("receipt stages are not one clean trial", problems(report, 1))
        self.assertIn("logged stages are not one clean trial", problems(report, 1))

    def test_flow_done_only_in_the_log_fails(self):
        def receipt_lacks_flow_done(files):
            del files["result"]["stages"]["flow_done"]
        self.add("ax0001", receipt_lacks_flow_done)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("receipt stages are not one clean trial", problems(report, 1))

    def test_device_stopped_before_flow_done_fails(self):
        def stopped_first(files):
            lines = files["log"]
            i, j = (next(k for k, line in enumerate(lines) if line.startswith(s + " "))
                    for s in ("flow_done", "stopped"))
            lines[i], lines[j] = lines[j], lines[i]
        self.add("ax0001", stopped_first)
        self.assertIn("logged stages are not one clean trial", problems(self.verdict(1), 1))

    def test_flow_done_after_cleanup_fails(self):
        def late(files):
            files["result"]["stages"]["flow_done"] = 103.0
            files["log"] = log_from(files["result"]["stages"])
        self.add("ax0001", late)
        report = self.verdict(1)
        self.assertIn("receipt timestamps out of order", problems(report, 1))
        self.assertIn("logged timestamps out of order", problems(report, 1))

    def test_failed_stream_run_like_the_real_failure_fails(self):
        def failed(files):
            result = files["result"]
            result["result"] = "failed"
            result["error"] = result["failure"] = "step 11 (assert_stream) failed: 1 Code=-1001 in app log"
            del result["journey"]
            drop_stage(files, "flow_done")
            files["evidence"]["steps"][-1].update(status="fail", error="1 Code=-1001 in app log, allowed 0")
        self.add("ax0001", failed)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        for message in ("trial did not pass", "receipt records error", "receipt records failure",
                        "result receipt has no journey", "logged stages are not one clean trial"):
            self.assertIn(message, problems(report, 1))

    def test_truncated_journey_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps.pop()))
        self.assertIn("journey does not match ci-guest-smoke", problems(self.verdict(1), 1))

    def test_extra_journey_step_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps.append(dict(steps[-1], index=12))))
        self.assertIn("journey does not match ci-guest-smoke", problems(self.verdict(1), 1))

    def test_steps_out_of_order_fail(self):
        def swap(steps):
            steps[4], steps[5] = steps[5], steps[4]
        self.add("ax0001", lambda f: edit_journey(f, swap))
        self.assertIn("journey does not match ci-guest-smoke", problems(self.verdict(1), 1))

    def test_inconclusive_stream_step_fails(self):
        def inconclusive(files):
            edit_journey(files, lambda steps: steps[11].update(status="inconclusive"))
            files["result"]["result"] = "inconclusive"
        self.add("ax0001", inconclusive)
        report = self.verdict(1)
        self.assertIn("journey step 11 did not pass", problems(report, 1))
        self.assertIn("trial did not pass", problems(report, 1))

    def test_passing_step_that_also_has_an_error_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps[3].update(error="late")))
        self.assertIn("journey step 3 did not pass", problems(self.verdict(1), 1))

    def test_evidence_disagreeing_with_result_fails(self):
        def contradict(files):
            files["evidence"]["steps"][2]["details"]["ref"] = "e99"
        self.add("ax0001", contradict)
        self.assertIn("journey evidence differs from the result receipt", problems(self.verdict(1), 1))

    def test_extra_key_in_evidence_fails(self):
        self.add("ax0001", lambda f: f["evidence"].update(summary="all good"))
        self.assertIn("journey evidence differs from the result receipt", problems(self.verdict(1), 1))

    def test_evidence_missing_its_last_step_fails(self):
        self.add("ax0001", lambda f: f["evidence"]["steps"].pop())
        self.assertIn("journey evidence differs from the result receipt", problems(self.verdict(1), 1))

    def test_truncated_evidence_file_fails(self):
        self.add("ax0001", lambda f: f.update(evidence=b'{"steps": [{"index": 0'))
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("journey-evidence.json is unreadable", problems(report, 1))

    def test_missing_evidence_file_fails(self):
        self.add("ax0001", lambda f: f.update(omit=("journey-evidence.json",)))
        report = self.verdict(1)
        self.assertIn("receipts missing or not plain files: journey-evidence.json", problems(report, 1))

    def test_truncated_commands_receipt_fails(self):
        self.add("ax0001", lambda f: f.update(commands=b'{"args": ["check", "--json"], "rc": 0'))
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("commands.jsonl is unreadable", problems(report, 1))

    def test_step_times_exceeding_the_flow_interval_fail(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: [s.update(elapsed_s=5.0) for s in steps]))
        self.assertIn("journey step times exceed the flow interval", problems(self.verdict(1), 1))

    def test_negative_step_time_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps[0].update(elapsed_s=-1)))
        self.assertIn("journey timing is missing", problems(self.verdict(1), 1))


class GuestTargets(GuestEvidence):
    def test_wrong_tapped_target_fails(self):
        self.add("ax0001", lambda f: edit_journey(
            f, lambda steps: steps[2]["details"].update(id="home-location-place")))
        self.assertIn("tapped target is not the expected one", problems(self.verdict(1), 1))

    def test_tapped_target_without_a_ref_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps[7]["details"].update(ref="")))
        report = self.verdict(1)
        self.assertIn("tapped target is not the expected one", problems(report, 1))
        self.assertIn("tap commands do not match the journey", problems(report, 1))

    def test_wrong_visible_target_fails(self):
        self.add("ax0001", lambda f: edit_journey(
            f, lambda steps: steps[4]["details"].update(matched=["tab-categories"])))
        self.assertIn("visible target is not the expected one", problems(self.verdict(1), 1))

    def test_visible_target_matching_two_elements_fails(self):
        self.add("ax0001", lambda f: edit_journey(
            f, lambda steps: steps[0]["details"].update(matched=["login-guest-cta", "login-subtitle"])))
        self.assertIn("visible target is not the expected one", problems(self.verdict(1), 1))

    def test_tap_without_implicit_snapshot_requires_following_assertion(self):
        def append_flags(files, ref, flags):
            for row in files["commands"]:
                if row["args"][2:] == ["tap", ref]:
                    row["args"].extend(flags)
        self.add("ax0001", lambda f: append_flags(f, "e45", ["--after", "none"]))
        self.assertTrue(self.verdict(1)["qualified"])
        self.add("ax0002", lambda f: append_flags(f, "e20", ["--after", "none"]))
        self.add("ax0003", lambda f: append_flags(f, "e45", ["--after", "diff"]))
        for trial in [2, 3]:
            self.assertIn("tap commands do not match the journey", problems(self.verdict(3), trial))

    def test_tap_command_for_another_ref_fails(self):
        def other_ref(files):
            for row in files["commands"]:
                if row["args"][2:4] == ["tap", "e45"]:
                    row["args"][3] = "e46"
        self.add("ax0001", other_ref)
        self.assertIn("tap commands do not match the journey", problems(self.verdict(1), 1))

    def test_missing_tap_command_fails(self):
        self.add("ax0001", lambda f: f.update(commands=[r for r in f["commands"] if r["args"][2:3] != ["tap"]]))
        self.assertIn("tap commands do not match the journey", problems(self.verdict(1), 1))

    def test_extra_screenshot_command_fails(self):
        def extra(files):
            index = next(i for i, r in enumerate(files["commands"]) if r["args"][2:3] == ["screenshot"])
            files["commands"].insert(index, dict(files["commands"][index]))
        self.add("ax0001", extra)
        self.assertIn("screenshot commands do not match the journey", problems(self.verdict(1), 1))

    def test_no_net_log_read_fails(self):
        self.add("ax0001", lambda f: f.update(commands=[r for r in f["commands"] if r["args"][2:4] != ["net", "log"]]))
        self.assertIn("no net log read for the stream evidence", problems(self.verdict(1), 1))

    def test_flow_command_after_stop_fails(self):
        def after_stop(files):
            name = files["result"]["device"]
            index = next(i for i, r in enumerate(files["commands"]) if r["args"][:1] == ["stop"])
            files["commands"].insert(index + 1, {"args": ["--phone", name, "tap", "e20"], "rc": 0, "seconds": 0.2})
        self.add("ax0001", after_stop)
        self.assertIn("flow commands run outside the launched session", problems(self.verdict(1), 1))


class GuestDNS(GuestEvidence):
    def dns_case(self, edit, message="DNS evidence is not positive"):
        self.add("ax0001", lambda f: edit_journey(f, edit))
        self.assertIn(message, problems(self.verdict(1), 1))

    def test_no_positive_answer_fails(self):
        self.dns_case(lambda steps: steps[3]["details"]["hosts"][0].update(dns_answers=0))

    def test_no_query_fails(self):
        self.dns_case(lambda steps: steps[10]["details"]["hosts"][0].update(dns_queries=0))

    def test_unreachable_host_fails(self):
        self.dns_case(lambda steps: steps[10]["details"]["hosts"][1].update(reachable=False))

    def test_dns_error_marker_fails(self):
        self.dns_case(lambda steps: steps[10]["details"]["hosts"][0].update(dns_error=True))

    def test_launcher_log_absent_fails(self):
        self.dns_case(lambda steps: steps[3]["details"].update(launcher_dns_log_present=False))

    def test_weakened_limitation_fails(self):
        self.dns_case(lambda steps: steps[3]["details"].update(
            limitations=["HTTP 2xx shows the host was reached; DNS resolution is not proven"]))

    def test_api_host_missing_from_assert_dns_fails(self):
        self.dns_case(lambda steps: steps[10]["details"].update(hosts=[steps[10]["details"]["hosts"][1]]),
                      message="DNS hosts are not the expected ones")


class GuestScreens(GuestEvidence):
    def test_empty_screenshot_fails(self):
        self.add("ax0001", lambda f: f["screens"].update({"02-guest-feed": b""}))
        self.assertIn("screenshot is empty or not a PNG", problems(self.verdict(1), 1))

    def test_non_png_screenshot_fails(self):
        self.add("ax0001", lambda f: f["screens"].update({"03-categories": b"not an image"}))
        self.assertIn("screenshot is empty or not a PNG", problems(self.verdict(1), 1))

    def test_screenshot_hash_mismatch_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps[6]["details"].update(sha256="0" * 64)))
        self.assertIn("screenshot hash differs from its file", problems(self.verdict(1), 1))

    def test_screenshot_repeating_an_earlier_one_fails(self):
        def repeat(files):
            files["screens"]["03-categories"] = files["screens"]["02-guest-feed"]
            digest = hashlib.sha256(files["screens"]["02-guest-feed"]).hexdigest()
            edit_journey(files, lambda steps: steps[9]["details"].update(sha256=digest))
        self.add("ax0001", repeat)
        self.assertIn("screenshot repeats an earlier one", problems(self.verdict(1), 1))

    def test_first_screenshot_claiming_a_change_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps[1]["details"].update(changed=True)))
        self.assertIn("screenshot change flag is wrong", problems(self.verdict(1), 1))

    def test_later_screenshot_without_a_change_fails(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps[6]["details"].update(changed=None)))
        self.assertIn("screenshot change flag is wrong", problems(self.verdict(1), 1))

    def test_screenshot_with_another_name_fails(self):
        self.add("ax0001", lambda f: edit_journey(
            f, lambda steps: steps[1]["details"].update(file="02-guest-feed.png")))
        self.assertIn("screenshot is not the expected file", problems(self.verdict(1), 1))

    def test_missing_screenshot_file_fails(self):
        self.add("ax0001", lambda f: f.update(omit=("03-categories.png",)))
        self.assertIn("receipts missing or not plain files: 03-categories.png", problems(self.verdict(1), 1))


class GuestStream(GuestEvidence):
    def stream_case(self, edit, message):
        self.add("ax0001", lambda f: edit_journey(f, edit))
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn(message, problems(report, 1))

    def test_fewer_than_five_http_200_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].update(http_200=4),
                         "fewer than five real HTTP 200 responses")

    def test_boolean_is_not_a_count(self):
        self.stream_case(lambda steps: steps[11]["details"].update(http_200=True),
                         "fewer than five real HTTP 200 responses")

    def test_failed_stream_check_fails(self):
        self.stream_case(lambda steps: steps[11]["details"]["checks"].update(max_timeout_1001="fail"),
                         "stream checks did not all pass")

    def test_timeout_in_net_log_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].update(timeouts_1001=1),
                         "Code=-1001 seen in the stream")

    def test_timeout_in_app_log_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].update(app_timeouts_1001=1),
                         "Code=-1001 seen in the stream")

    def test_metal_nil_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].update(metal_nil=1),
                         "CAMetalLayer nil seen or not checked")

    def test_metal_nil_not_taken_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].update(metal_nil=None, app_log_files=0),
                         "no non-empty app log evidence")

    def test_no_app_log_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].update(app_log_files=0),
                         "no non-empty app log evidence")

    def test_records_below_http_200_is_contradictory(self):
        self.stream_case(lambda steps: steps[11]["details"].update(records=3),
                         "stream counts are contradictory")

    def test_api_host_without_a_real_200_fails(self):
        self.stream_case(lambda steps: steps[11]["details"]["api_host"].update(http_200=0),
                         "API host has no real HTTP 200 response")

    def test_incomplete_stream_evidence_fails(self):
        self.stream_case(lambda steps: steps[11]["details"].pop("records"),
                         "stream evidence is incomplete")

    def test_failing_stream_step_fails(self):
        def failing(steps):
            steps[11].update(status="fail", error="1 Code=-1001 in app log, allowed 0")
        self.stream_case(failing, "journey step 11 did not pass")


class GuestCleanup(GuestEvidence):
    def test_missing_device_delete_fails(self):
        self.add("ax0001", lambda f: f.update(commands=[
            r for r in f["commands"] if r["args"][:2] != ["device", "delete"]]))
        self.assertIn("device delete ran 0 times, expected once", problems(self.verdict(1), 1))

    def test_missing_post_cleanup_list_fails(self):
        self.add("ax0001", lambda f: f["commands"].pop())
        self.assertIn("no device list after cleanup", problems(self.verdict(1), 1))

    def test_missing_cleaned_stage_fails(self):
        self.add("ax0001", lambda f: drop_stage(f, "cleaned"))
        self.assertIn("receipt stages are not one clean trial", problems(self.verdict(1), 1))

    def test_stop_that_failed_fails(self):
        self.add("ax0001", lambda f: next(r for r in f["commands"] if r["args"][:1] == ["stop"]).update(rc=1))
        self.assertIn("command exit status not 0: stop", problems(self.verdict(1), 1))

    def test_repeated_device_fails(self):
        self.add("ax0001")
        self.add("ax0001", runs=self.root / "other" / "runs")
        report = self.verdict(2)
        self.assertFalse(report["qualified"])
        self.assertIn("device repeated from attempt 1", problems(report, 2))


class GuestCommandLine(GuestEvidence):
    def test_cli_accepts_a_clean_guest_batch(self):
        self.add("ax0001")
        code, out = self.cli(1, self.text())
        self.assertEqual(code, 0, out)
        report = json.loads(out)
        self.assertTrue(report["qualified"])
        self.assertEqual(report["flow"], "ci-guest-smoke")

    def test_cli_rejects_a_plain_trial_under_guest(self):
        self.lines += write_trial(self.runs, "ax0001")  # written without flow receipts
        code, out = self.cli(1, self.text())
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["qualified"])

    def test_default_cli_rejects_a_guest_trial(self):
        self.add("ax0001")
        code, _ = Evidence.cli(self, 1, self.text())
        self.assertEqual(code, 1)

    def test_guest_output_omits_paths_devices_and_commands(self):
        self.add("ax0001", lambda f: edit_journey(f, lambda steps: steps.pop()))
        code, out = self.cli(1, self.text())
        self.assertEqual(code, 1)
        for secret in (str(self.root), "ax0001", APP, "--phone", "iPhone 17 Pro", "/synthetic"):
            self.assertNotIn(secret, out)
        self.assertIn("journey does not match ci-guest-smoke", out)


class ExtendedEvidence(GuestEvidence):
    """Trials written as ci-guest-extended runs, verified with --extended-guest (which requires dev readiness)."""
    extended = True

    def add_ready(self, name, mutate=None):
        prepare = dev_ready()

        def both(files):
            if mutate:
                mutate(files)
            prepare(files)
        self.add(name, both)
        (self.runs / name / "oslog.Meer.23.log").write_text("started\n")

    def case(self, mutate, message):
        self.add_ready("ax0001", mutate)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn(message, problems(report, 1))

    def journey_case(self, edit, message):
        self.case(lambda files: edit_journey(files, edit), message)


def journey_refs(files):
    return [s["details"]["ref"] for s in files["result"]["journey"] if s["action"] == "tap_id"]


def _index(rows, args):
    return next(i for i, row in enumerate(rows) if row["args"] == args)


def _shot(name):
    return ["--phone", "ax0001", "screenshot", f"/synthetic/{name}.png"]


def _tap(ref):
    return ["--phone", "ax0001", "tap", ref]


class ExtendedBatch(ExtendedEvidence):
    def test_rendered_guest_content(self):
        def change(steps):
            steps[11]["details"] = dict(matched=["favorites-login-cta"], source="visible guest content",
                                        titles=["Favorites", "Sign in to see your favorites"])
            steps[47]["details"] = dict(matched=["profile-guest-login-cta"], source="visible guest content",
                                        titles=["Profile", "Guest"])
        self.add_ready("ax0001", lambda files: edit_journey(files, change))
        self.assertTrue(self.verdict(1)["qualified"])

    def test_cta_alone_cannot_prove_rendered_guest_content(self):
        def change(steps):
            steps[11]["details"] = dict(matched=["favorites-login-cta"], source="visible guest content",
                                        titles=["Favorites"])
        self.journey_case(change, "visible target is not the expected one")

    def test_clean_extended_batch_qualifies_and_reports_flow_durations(self):
        self.add_ready("ax0001")
        self.add_ready("ax0002")
        report = self.verdict(2)
        self.assertTrue(report["qualified"], report)
        self.assertEqual(report["flow"], "ci-guest-extended")
        self.assertTrue(report["require_dev_ready"])
        summary = report["measurements"]
        self.assertEqual(summary["flow_s"], dict(n=2, min=30.0, median=30.0, p95=30.0, max=30.0))
        self.assertEqual(summary["flow_steps_s"]["median"], 27.5)
        self.assertEqual(summary["flow_max_step_s"]["max"], 0.5)
        self.assertEqual(summary["config_ms"]["median"], 401.2)
        self.assertEqual(summary["health_s"]["median"], .35)

    def test_cli_accepts_clean_extended_batch(self):
        self.add_ready("ax0001")
        code, out = self.cli(1, self.text())
        self.assertEqual(code, 0, out)
        report = json.loads(out)
        self.assertTrue(report["qualified"])
        self.assertEqual(report["flow"], "ci-guest-extended")
        self.assertTrue(report["require_dev_ready"])

    def test_extended_run_without_readiness_evidence_fails(self):
        self.add("ax0001")
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("DEV health attempts are missing or inconsistent", problems(report, 1))

    def test_guest_smoke_verdict_rejects_an_extended_run(self):
        self.add_ready("ax0001")
        report = qualify.qualify(self.text(), 1, guest=True, require_dev_ready=True)
        self.assertFalse(report["qualified"])
        self.assertIn("journey does not match ci-guest-smoke", problems(report, 1))

    def test_extended_verdict_rejects_a_guest_smoke_run(self):
        self.lines += write_trial(self.runs, "ax0001", guest=True)  # the 12-step guest run has no 04 or 05 receipts
        report = qualify.qualify(self.text(), 1, extended=True)
        self.assertFalse(report["qualified"])
        self.assertIn("receipts missing or not plain files: 04-favorites.png, 05-profile.png",
                      problems(report, 1))

    def test_extended_run_leaves_guest_contract_unchanged(self):
        before = (qualify.GUEST_FLOW, qualify.GUEST_JOURNEY, qualify.GUEST_RECEIPTS)
        self.add_ready("ax0001")
        self.assertTrue(self.verdict(1)["qualified"])
        guest_text = "\n".join(write_trial(self.root / "guest" / "runs", "ax0002", guest=True)) + "\n"
        guest = qualify.qualify(guest_text, 1, guest=True)
        self.assertTrue(guest["qualified"], guest)
        self.assertEqual(guest["flow"], "ci-guest-smoke")
        self.assertEqual(before, (qualify.GUEST_FLOW, qualify.GUEST_JOURNEY, qualify.GUEST_RECEIPTS))

    def test_300_count_is_still_supported(self):
        self.add_ready("ax0001")
        code, out = self.cli(300, self.text())
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertEqual((report["required_passes"], report["listed_trials"], report["passed_trials"]),
                         (300, 1, 1))
        self.assertFalse(report["qualified"])

    def test_extended_output_omits_paths_devices_and_commands(self):
        self.add_ready("ax0001", lambda f: edit_journey(f, lambda steps: steps.pop()))
        code, out = self.cli(1, self.text())
        self.assertEqual(code, 1)
        for secret in (str(self.root), "ax0001", APP, "--phone", "iPhone 17 Pro", "/synthetic"):
            self.assertNotIn(secret, out)
        self.assertIn("journey does not match ci-guest-extended", out)


class ExtendedCommandOrder(ExtendedEvidence):
    def test_screenshot_commands_out_of_order_fail(self):
        def swap(files):
            rows = files["commands"]
            a, b = _index(rows, _shot("03-categories")), _index(rows, _shot("04-favorites"))
            rows[a], rows[b] = rows[b], rows[a]
        self.add_ready("ax0001", swap)
        report = self.verdict(1)
        self.assertFalse(report["qualified"])
        self.assertIn("device calls do not match the journey order", problems(report, 1))

    def test_tap_commands_out_of_order_fail(self):
        def swap(files):
            refs = journey_refs(files)
            rows = files["commands"]
            a, b = _index(rows, _tap(refs[0])), _index(rows, _tap(refs[1]))
            rows[a], rows[b] = rows[b], rows[a]
        self.add_ready("ax0001", swap)
        self.assertIn("device calls do not match the journey order", problems(self.verdict(1), 1))

    def test_login_screenshot_after_its_tap_fails(self):
        def move(files):
            rows = files["commands"]
            shot = rows.pop(_index(rows, _shot("01-login")))
            rows.insert(_index(rows, _tap(journey_refs(files)[0])) + 1, shot)
        self.add_ready("ax0001", move)
        self.assertIn("device calls do not match the journey order", problems(self.verdict(1), 1))

    def test_screenshot_command_for_another_step_fails(self):
        def retarget(files):
            rows = files["commands"]
            rows[_index(rows, _shot("02-guest-feed"))]["args"][3] = "/synthetic/05-profile.png"
        self.add_ready("ax0001", retarget)
        report = self.verdict(1)
        self.assertIn("device calls do not match the journey order", problems(report, 1))

    def test_extra_tap_command_fails(self):
        def duplicate(files):
            rows = files["commands"]
            first = _index(rows, _tap(journey_refs(files)[1]))
            rows.insert(first + 1, dict(rows[first]))
        self.add_ready("ax0001", duplicate)
        report = self.verdict(1)
        self.assertIn("tap commands do not match the journey", problems(report, 1))
        self.assertIn("device calls do not match the journey order", problems(report, 1))


class GuestOrderNotEnforced(GuestEvidence):
    def test_guest_verdict_does_not_check_command_order(self):
        def swap(files):
            rows = files["commands"]
            a, b = _index(rows, _shot("02-guest-feed")), _index(rows, _shot("03-categories"))
            rows[a], rows[b] = rows[b], rows[a]
        self.add("ax0001", swap)
        self.assertTrue(self.verdict(1)["qualified"])


class ExtendedJourney(ExtendedEvidence):
    def test_truncated_journey_fails(self):
        self.journey_case(lambda steps: steps.pop(), "journey does not match ci-guest-extended")

    def test_extra_step_fails(self):
        self.journey_case(lambda steps: steps.append(dict(steps[-1], index=len(steps))),
                          "journey does not match ci-guest-extended")

    def test_swapped_tab_steps_fail(self):
        def swap(steps):
            steps[16], steps[17] = steps[17], steps[16]
        self.journey_case(swap, "journey does not match ci-guest-extended")

    def test_profile_header_with_another_target_fails(self):
        self.journey_case(lambda steps: steps[47]["details"].update(matched=["tab-home"]),
                          "visible target is not the expected one")

    def test_profile_header_matching_two_elements_fails(self):
        self.journey_case(lambda steps: steps[47]["details"].update(matched=["profile-header", "profile-scroll"]),
                          "visible target is not the expected one")

    def test_tab_tapped_by_another_id_fails(self):
        self.journey_case(lambda steps: steps[41]["details"].update(id="tab-home"),
                          "tapped target is not the expected one")

    def test_failed_step_in_the_middle_fails(self):
        def fail(steps):
            steps[33].update(status="fail", error="tab-home not visible")
        self.journey_case(fail, "journey step 33 did not pass")

    def test_passing_step_that_also_has_an_error_fails(self):
        self.journey_case(lambda steps: steps[20].update(error="late"), "journey step 20 did not pass")

    def test_steps_beyond_the_flow_interval_fail(self):
        self.journey_case(lambda steps: [step.update(elapsed_s=1.0) for step in steps],
                          "journey step times exceed the flow interval")


class ExtendedDNSStream(ExtendedEvidence):
    def test_api_host_missing_from_final_dns_check_fails(self):
        self.journey_case(lambda steps: steps[53]["details"].update(hosts=[steps[53]["details"]["hosts"][1]]),
                          "DNS hosts are not the expected ones")

    def test_launcher_dns_log_absent_fails(self):
        self.journey_case(lambda steps: steps[3]["details"].update(launcher_dns_log_present=False),
                          "DNS evidence is not positive")

    def test_final_stream_below_five_responses_fails(self):
        self.journey_case(lambda steps: steps[54]["details"].update(http_200=4),
                          "fewer than five real HTTP 200 responses")

    def test_final_stream_timeout_fails(self):
        self.journey_case(lambda steps: steps[54]["details"].update(timeouts_1001=1),
                          "Code=-1001 seen in the stream")

    def test_final_stream_metal_nil_fails(self):
        self.journey_case(lambda steps: steps[54]["details"].update(metal_nil=1),
                          "CAMetalLayer nil seen or not checked")


class ExtendedScreens(ExtendedEvidence):
    def test_favorites_hash_mismatch_fails(self):
        self.journey_case(lambda steps: steps[12]["details"].update(sha256="0" * 64),
                          "screenshot hash differs from its file")

    def test_profile_hash_mismatch_fails(self):
        self.journey_case(lambda steps: steps[50]["details"].update(sha256="0" * 64),
                          "screenshot hash differs from its file")

    def test_favorites_repeating_the_guest_feed_fails(self):
        def repeat(files):
            files["screens"]["04-favorites"] = files["screens"]["02-guest-feed"]
            digest = hashlib.sha256(files["screens"]["02-guest-feed"]).hexdigest()
            edit_journey(files, lambda steps: steps[12]["details"].update(sha256=digest))
        self.case(repeat, "screenshot repeats an earlier one")

    def test_empty_profile_screenshot_fails(self):
        self.case(lambda files: files["screens"].update({"05-profile": b""}),
                  "screenshot is empty or not a PNG")

    def test_profile_screenshot_claiming_another_file_fails(self):
        self.journey_case(lambda steps: steps[50]["details"].update(file="04-favorites.png"),
                          "screenshot is not the expected file")

    def test_profile_screenshot_without_change_flag_fails(self):
        self.journey_case(lambda steps: steps[50]["details"].update(changed=None),
                          "screenshot change flag is wrong")

    def test_missing_favorites_receipt_fails(self):
        self.case(lambda files: files.update(omit=("04-favorites.png",)),
                  "receipts missing or not plain files: 04-favorites.png")


class ExtendedContract(unittest.TestCase):
    """The extended contract must be exactly the flow file research/x86sim/flows/ci-guest-extended.json."""
    FLOW = Path(__file__).resolve().parent / "flows" / "ci-guest-extended.json"
    # SHA-256 of the 55-step ios-linux-sim-guest-smoke.json in meer-x86sim-canary, which the copy must equal.
    CANARY_SHA256 = "64e9888415ff540be597f779fd3c90e8a0d5ccf9fd128d28c408977f04981183"

    def test_flow_file_is_the_canary_copy(self):
        self.assertEqual(hashlib.sha256(self.FLOW.read_bytes()).hexdigest(), self.CANARY_SHA256)

    def test_contract_is_the_flow_file(self):
        steps = json.loads(self.FLOW.read_text())["steps"]
        derived = [(s["action"], GuestContract.flow_label(s), GuestContract.flow_target(s)) for s in steps]
        self.assertEqual(len(derived), 55)
        self.assertEqual(derived, list(qualify.GUEST_EXTENDED_JOURNEY))
        stream = steps[-1]
        self.assertEqual((stream["min_http_200"], stream["max_timeout_1001"], stream["max_metal_nil"]),
                         (qualify.GUEST_MIN_HTTP_200, 0, 0))

    def test_flow_name_and_label(self):
        self.assertEqual(json.loads(self.FLOW.read_text())["name"], "ios-linux-sim-guest-smoke")
        self.assertEqual(qualify.EXTENDED_PROFILE.label, self.FLOW.stem)

    def test_receipts_are_the_guest_receipts_plus_every_screenshot(self):
        shots = [name + ".png" for action, name, _ in qualify.GUEST_EXTENDED_JOURNEY if action == "screenshot"]
        self.assertEqual(shots, ["01-login.png", "02-guest-feed.png", "03-categories.png",
                                 "04-favorites.png", "05-profile.png"])
        self.assertEqual(qualify.EXTENDED_RECEIPTS, ("journey-evidence.json", *shots))


class GuestContract(unittest.TestCase):
    """The guest contract must be exactly the flow file research/x86sim/flows/ci-guest-smoke.json."""

    @staticmethod
    def flow_label(step):
        if step.get("name"):
            return step["name"]
        target = step.get("id") or step.get("host") or ",".join(step.get("hosts") or step.get("ids") or [])
        return f"{step['action']}:{target}" if target else step["action"]

    @staticmethod
    def flow_target(step):
        for key in ("id", "host"):
            if key in step:
                return (step[key],)
        return tuple(step["hosts"]) if "hosts" in step else None

    def test_contract_is_the_flow_file(self):
        flow = json.loads((Path(__file__).resolve().parent / "flows" / "ci-guest-smoke.json").read_text())
        steps = flow["steps"]
        derived = [(s["action"], self.flow_label(s), self.flow_target(s)) for s in steps]
        self.assertEqual(derived, list(qualify.GUEST_JOURNEY))
        stream = steps[-1]
        self.assertEqual((stream["min_http_200"], stream["max_timeout_1001"], stream["max_metal_nil"]),
                         (qualify.GUEST_MIN_HTTP_200, 0, 0))

    def test_guest_stage_order(self):
        stages = qualify.GUEST_STAGES
        self.assertEqual(stages.index("flow_done"), stages.index("stopped") - 1)
        self.assertEqual(stages.index("test_ready"), stages.index("flow_done") - 1)

    def test_dns_limitation_and_api_host_match_journey(self):
        self.assertEqual(qualify.GUEST_DNS_LIMITATION, DNS_PROOF_LIMITATION)
        self.assertEqual(qualify.API_HOST, JOURNEY_API_HOST)


@unittest.skipUnless(REAL_LOGS and (REAL_LOGS / "matchx2.log").is_file(), "historical batch logs not present")
class GuestHistoricalBatches(unittest.TestCase):
    def run_guest(self, name):
        return subprocess.run([sys.executable, str(SCRIPT), str(REAL_LOGS / name), "--count", "1", "--guest"],
                              capture_output=True, text=True)

    def test_matchx2_is_a_guest_pass(self):
        proc = self.run_guest("matchx2.log")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        report = json.loads(proc.stdout)
        self.assertEqual((report["listed_trials"], report["passed_trials"], report["distinct_passing_devices"]),
                         (1, 1, 1))
        self.assertIn("flow_s", report["measurements"])

    def test_matchx1_stream_failure_is_not_a_guest_pass(self):
        proc = self.run_guest("matchx1.log")
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)
        self.assertEqual(report["passed_trials"], 0)
        self.assertIn("unexpected output inside the trial", problems(report, 1))

    def test_real_guest_output_names_no_device_or_path(self):
        proc = self.run_guest("matchx2.log")
        self.assertNotIn(str(REAL_LOGS), proc.stdout)
        self.assertIsNone(re.search(r"ax[0-9a-f]{4}", proc.stdout))


if __name__ == "__main__":
    unittest.main()
