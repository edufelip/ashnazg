import copy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import process_restore

ROOT = Path(__file__).resolve().parents[1]


def request(**overrides):
    base = {"schema": 1, "run_id": "restore-1", "allow_live_execution": False,
            "draft": {"owner": "A", "resource_key": 17, "route": "Editor", "marker": "draft-D"}}
    return {**base, **overrides}


class RestoreTests(unittest.TestCase):
    def run_with(self, defect="none", adapter=None, **overrides):
        return process_restore.run(request(**overrides), adapter or process_restore.SyntheticApp(defect=defect))

    def test_a_draft_survives_process_death_without_a_submission(self):
        report = self.run_with()
        self.assertEqual((report["outcome"], report["reasons"]), ("passed", []), report)
        death = report["arms"]["process_death"]
        self.assertEqual(death["lifecycle"], "process_replaced")
        self.assertNotEqual(death["before"]["process"], death["after"]["process"])
        self.assertEqual(death["before"]["task_id"], death["after"]["task_id"])
        self.assertEqual((death["after"]["owner"], death["after"]["draft_matches"], death["after"]["submit_count"]),
                         ("A", True, 0))
        self.assertEqual(report["arms"]["foreground"]["lifecycle"], "process_survived")
        fresh = report["arms"]["fresh_launch"]
        self.assertEqual((fresh["lifecycle"], fresh["after"]["draft_matches"]), ("fresh_launch", False))
        self.assertEqual(report["live_execution"], "not_performed")

    def test_the_draft_text_is_not_kept(self):
        self.assertNotIn("draft-D", json.dumps(self.run_with()))

    def test_each_restore_defect_is_named(self):
        for defect, reasons in (("wrong-owner", ["wrong_owner"]), ("lose-draft", ["lost_draft"]),
                                ("resubmit-on-restore", ["unexpected_submission"]),
                                ("wrong-route", ["wrong_route"]), ("wrong-record", ["wrong_record"])):
            with self.subTest(defect=defect):
                report = self.run_with(defect)
                self.assertEqual((report["outcome"], report["reasons"]), ("failed", reasons))

    def test_a_surviving_process_cannot_stand_in_for_process_death(self):
        report = self.run_with(adapter=process_restore.SyntheticApp(survives_kill=True))
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["process_death:process_survived"]))

    def test_a_reused_pid_is_still_a_new_process(self):
        report = self.run_with(adapter=process_restore.SyntheticApp(reuse_pid=True))
        self.assertEqual(report["outcome"], "passed")
        death = report["arms"]["process_death"]
        self.assertEqual(death["before"]["process"]["pid"], death["after"]["process"]["pid"])

    def test_cleared_data_or_a_new_task_is_not_a_restore(self):
        for option, lifecycle in (("clears_data", "data_cleared"), ("loses_task", "fresh_launch")):
            with self.subTest(option=option):
                report = self.run_with(adapter=process_restore.SyntheticApp(**{option: True}))
                self.assertEqual((report["outcome"], report["reasons"]),
                                 ("inconclusive", [f"process_death:{lifecycle}"]))

    def test_a_control_that_shows_the_draft_on_a_fresh_launch_blocks_the_verdict(self):
        report = self.run_with(adapter=process_restore.SyntheticApp(draft_everywhere=True))
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["fresh_launch:draft_present"]))

    def test_a_draft_that_was_never_there_proves_nothing(self):
        app = process_restore.SyntheticApp()
        app.open_draft = lambda session, draft: process_restore.SyntheticApp.open_draft(
            app, session, {**draft, "marker": ""})
        report = self.run_with(adapter=app)
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["process_death:draft_not_prepared"]))

    def test_another_draft_type_and_identity(self):
        draft = {"owner": "clinic-7", "resource_key": "form-3", "route": "Intake", "marker": "v9"}
        report = self.run_with(draft=draft)
        self.assertEqual(report["outcome"], "passed")
        report = self.run_with("wrong-owner", draft=draft)
        self.assertEqual((report["outcome"], report["reasons"]), ("failed", ["wrong_owner"]))

    def test_an_adapter_failure_after_setup_still_cleans_up(self):
        app = process_restore.SyntheticApp()

        def broken(session):
            app.calls.append("lose_process")
            raise OSError("no device")

        app.lose_process = broken
        report = self.run_with(adapter=app)
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["process_death:adapter_error:OSError"]))
        self.assertEqual(app.calls, ["setup_session", "open_draft", "observe", "background", "lose_process",
                                     "cleanup_session"])
        self.assertTrue(report["cleanup_verified"])

    def test_ctrl_c_still_cleans_up(self):
        app = process_restore.SyntheticApp()
        with patch.object(app, "background", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_with(adapter=app)
        self.assertEqual(app.calls[-1], "cleanup_session")

    def test_unverified_cleanup_cannot_pass(self):
        app = process_restore.SyntheticApp()
        app.cleanup_session = lambda session: None
        report = self.run_with(adapter=app)
        self.assertEqual((report["outcome"], report["reasons"]), ("inconclusive", ["cleanup_unverified"]))

    def test_malformed_observations_are_inconclusive(self):
        for change in ({"submit_count": True}, {"process": {"pid": 1}}, {"process": {"pid": 0, "start_time": 1}},
                       {"task_id": None}, {"namespace": ""}, {"draft": 3}, {"extra": 1}):
            with self.subTest(change=change):
                app = process_restore.SyntheticApp()
                real = app.observe
                app.observe = lambda session: {**real(session), **change}
                report = self.run_with(adapter=app)
                self.assertEqual((report["outcome"], report["reasons"]),
                                 ("inconclusive", ["process_death:invalid_observation"]))

    def test_requests_are_strict_and_live_use_is_explicit(self):
        draft = request()["draft"]
        for bad in ({"schema": 1.0}, {"extra": 1}, {"draft": {"owner": "A"}}, {"draft": {**draft, "marker": "a b"}},
                    {"draft": {**draft, "marker": "token:abc"}}, {"allow_live_execution": 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_with(**bad)
        with self.assertRaises(ValueError):
            process_restore.run(request(), process_restore.SyntheticApp(), live=True)
        live = process_restore.SyntheticApp()
        live.offline_only = False
        with self.assertRaises(ValueError):
            process_restore.run(request(), live)
        with self.assertRaises(ValueError):
            process_restore.run(request(), live, live=True)
        report = process_restore.run(request(allow_live_execution=True), live, live=True)
        self.assertEqual(report["live_execution"], "performed")

    def test_the_request_is_not_changed_and_repeats_agree(self):
        source = request()
        before = copy.deepcopy(source)
        first, second = (process_restore.run(source, process_restore.SyntheticApp()) for _ in range(2))
        self.assertEqual((source, first), (before, second))

    def test_example_command(self):
        example = ROOT / "examples/resilience/process-restore.json"
        for defect, code in (("none", 0), ("wrong-owner", 1)):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(process_restore.main([str(example), "--defect", defect]), code)
            self.assertEqual(json.loads(output.getvalue())["live_execution"], "not_performed")


if __name__ == "__main__":
    unittest.main()
