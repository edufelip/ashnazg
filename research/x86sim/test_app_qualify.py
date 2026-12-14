"""Qualification tests using synthetic non-Meer trial receipts."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import qualify
from test_qualify import GUEST_TIMES, HERMES, MEER, log_from, write_trial

BUNDLE = "org.example.catalog"
EXECUTABLE = "Catalog Simulator"
PROFILE = {
    "name": "catalog",
    "bundle": BUNDLE,
    "target": "catalog-start",
    "steps": [
        {"action": "assert_visible", "id": "catalog-start", "timeout_s": 20},
        {"action": "tap_id", "id": "catalog-start"},
        {"action": "assert_visible", "id": "catalog-list"},
        {"action": "tap_id", "id": "catalog-list"},
        {"action": "assert_visible", "id": "catalog-detail"},
    ],
}


class AppQualificationTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.runs = Path(temp) / "runs"

    def trial(self, name="ax0001", edit=lambda files: None):
        def configure(files):
            stages = dict(zip(qualify.GUEST_STAGES, GUEST_TIMES))
            files["log"] = log_from(stages)
            files["result"].update(
                profile=PROFILE["name"], bundle=BUNDLE, executable=EXECUTABLE,
                sha256={EXECUTABLE: MEER, "main.jsbundle": HERMES},
                stages=stages, visible_targets=[PROFILE["target"]],
                last_visible_ids=[PROFILE["target"]],
            )
            files["app_state"]["apps"][0]["bundle_id"] = BUNDLE
            rows = files["commands"]
            for row in rows:
                row["args"] = [BUNDLE if arg == qualify.BUNDLE else arg for arg in row["args"]]
            steps, calls = [], []
            for i, spec in enumerate(PROFILE["steps"]):
                action, ident = spec["action"], spec["id"]
                calls.append(["snapshot", "--json"])
                details = {"matched": [ident]}
                if action == "tap_id":
                    ref = f"e{i}"
                    details = {"id": ident, "ref": ref}
                    calls.append(["tap", ref, "--after", "none"])
                steps.append(dict(index=i, action=action, name=f"{action}:{ident}", status="pass",
                                  elapsed_s=0.5, details=details))
            files["result"]["journey"] = steps
            rows[-3:-3] = [dict(args=["--phone", name, *cmd], rc=0, seconds=0.2) for cmd in calls]
            edit(files)

        lines = write_trial(self.runs, name, configure)
        run = self.runs / name
        result = json.loads((run / "result.json").read_text())
        (run / "journey-evidence.json").write_text(json.dumps({"steps": result["journey"]}))
        return "\n".join(lines) + "\n"

    def qualify(self, log, count=1):
        return qualify.qualify(log, count, (MEER, HERMES), app_profile=PROFILE)

    def test_full_profile_batch_and_legacy_verdict(self):
        report = self.qualify(self.trial() + self.trial("ax0002"), count=2)
        self.assertTrue(report["qualified"], report)
        self.assertEqual(report["reference_sha256"], {"app": MEER, "main.jsbundle": HERMES})
        self.assertEqual(report["measurements"]["flow_steps_s"]["n"], 2)
        self.assertIn("launch_to_target_s", report["measurements"])
        legacy = "\n".join(write_trial(self.runs, "ax0003"))
        self.assertTrue(qualify.qualify(legacy, 1)["qualified"])

    def test_rejects_inconsistent_receipts_and_commands(self):
        def command(files, verb):
            return next(row for row in files["commands"] if qualify.verb(row["args"]) == verb)

        cases = (
            ("receipt profile or bundle", lambda f: f["result"].update(profile="other")),
            ("receipt profile or bundle", lambda f: f["result"].update(bundle="org.example.other")),
            ("receipt executable filename", lambda f: f["result"].update(executable="../Catalog")),
            ("binary hashes", lambda f: f["result"]["sha256"].update(Meer=MEER)),
            ("app hash differs", lambda f: f["result"]["sha256"].update({EXECUTABLE: "a" * 64})),
            ("main.jsbundle hash differs", lambda f: f["result"]["sha256"].update({"main.jsbundle": "a" * 64})),
            ("unexpected launch target", lambda f: command(f, "launch")["args"].__setitem__(-1, qualify.BUNDLE)),
            ("not foreground", lambda f: f["app_state"].update(locked=True)),
            ("target was not verified", lambda f: f["result"].update(last_visible_ids=[])),
            ("receipt records failure", lambda f: f["result"].update(failure="late install")),
            ("receipt stages", lambda f: f["result"]["stages"].pop("flow_done")),
            ("log timestamps disagree", lambda f: f["result"]["stages"].update(flow_done=99.0)),
            ("journey does not match", lambda f: f["result"]["journey"].pop()),
            ("did not pass", lambda f: f["result"]["journey"][1].update(status="fail")),
            ("visible target", lambda f: f["result"]["journey"][0]["details"].update(matched=["other"])),
            ("tapped target", lambda f: f["result"]["journey"][1]["details"].update(id="other")),
            ("tap commands do not match", lambda f: command(f, "tap")["args"].__setitem__(3, "e99")),
            ("snapshot commands do not support", lambda f: f["commands"].remove(command(f, "snapshot"))),
            ("command exit status", lambda f: command(f, "tap").update(rc=1)),
            ("command timing", lambda f: command(f, "stop").update(seconds=-1)),
            ("cleanup commands", lambda f: command(f, "device delete")["args"].pop()),
            ("network or screenshot", lambda f: f["commands"].insert(-3, dict(
                args=["--phone", f["result"]["device"], "net", "log", "--json"], rc=0, seconds=0.1))),
            ("journey step times exceed", lambda f: f["result"]["journey"][0].update(elapsed_s=60)),
        )
        for index, (violation, edit) in enumerate(cases):
            with self.subTest(violation=violation):
                report = self.qualify(self.trial(f"ax{index:04x}", edit))
                self.assertFalse(report["qualified"])
                self.assertIsNone(report["measurements"])
                self.assertTrue(any(violation in item for item in report["trials"][0]["violations"]), report)

    def test_rejects_executable_drift_and_repeated_attempts(self):
        def rename(files):
            result = files["result"]
            result["executable"] = "Another Catalog"
            result["sha256"]["Another Catalog"] = result["sha256"].pop(EXECUTABLE)

        first = self.trial()
        second = self.trial("ax0002", rename)
        self.assertIn("executable filename differs from the batch reference",
                      self.qualify(first + second, 2)["trials"][1]["violations"])
        self.assertIn("device repeated from attempt 1",
                      self.qualify(first + first, 2)["trials"][1]["violations"])

    def test_rejects_missing_and_conflicting_journey_receipts(self):
        log = self.trial()
        path = self.runs / "ax0001" / "journey-evidence.json"
        path.write_text('{"steps":[]}')
        self.assertIn("journey evidence differs from the result receipt",
                      self.qualify(log)["trials"][0]["violations"])
        path.unlink()
        self.assertFalse(self.qualify(log)["qualified"])

    def test_cli_profile_lookup_and_validation(self):
        log = self.runs.parent / "batch.log"
        log.write_text(self.trial())
        base = [str(log), "--count", "1"]
        expected = ["--expect-app-sha256", MEER, "--expect-hermes-sha256", HERMES]

        def get_profile(name):
            if name != PROFILE["name"]:
                raise ValueError(name)
            return PROFILE

        with patch.dict(sys.modules, app_profiles=SimpleNamespace(get_profile=get_profile)):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(qualify.main(base + ["--profile", "catalog"] + expected), 0)
            self.assertTrue(json.loads(out.getvalue())["qualified"])
            invalid = [
                expected, ["--profile", "catalog"] + expected[:2],
                ["--profile", "catalog"] + expected[2:], ["--profile", "missing"] + expected,
            ]
            invalid.extend(["--profile", "catalog", *expected, flag] for flag in
                           ("--guest", "--extended-guest", "--require-dev-ready"))
            invalid.append(["--profile", "catalog", *expected, "--expect-meer-sha256", MEER])
            for flags in invalid:
                with self.subTest(flags=flags), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as raised:
                        qualify.main(base + flags)
                    self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
