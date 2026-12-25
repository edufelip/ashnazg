import io
import json
import runpy
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import android_notes
from scripts.android_notes import NotesDevice, RecordedJourney
from scripts.integration import IntegrationFailure, RpcFailure, verify_live_notes
from tests.fixtures.notes_phone import NO_WINDOW, Clock, NotesPhone

ID = "dev.ashnazg.fixture:id/notes_"


def screen(**fields):
    return {"nodes": [{"testId": ID + name, "text": text} for name, text in fields.items()]
            + [{"testId": "com.android.systemui:id/clock", "text": "12:00"}, {"text": "no id"}]}


def confirmed(matched=True):
    return {"dispatch": {"outcome": "accepted"}, "postcondition": {"matched": matched}, "settled": True,
            "snapshot": {"nodes": []}}


class NotesDeviceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.harness, self.client = Mock(launched_fixtures=set()), Mock()
        self.device = NotesDevice(self.harness, self.client, Path(self.temporary.name))
        sleep = patch("scripts.android_notes.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_screen_reads_only_notes_controls_and_refuses_duplicates(self):
        self.client.call.return_value = screen(stored="Stored: a: b", status="Saved")
        self.assertEqual(self.device.screen(), {"stored": "a: b", "status": "Saved"})
        self.assertEqual(self.device.screen(raw=True)["stored"], "Stored: a: b")
        self.client.call.return_value["nodes"].append({"testId": ID + "status", "text": "Not saved"})
        with self.assertRaisesRegex(IntegrationFailure, "duplicate"):
            self.device.screen()

    def test_a_tap_needs_text_that_was_not_there_before(self):
        self.client.call.return_value = screen(status="Saved")
        with self.assertRaisesRegex(IntegrationFailure, "already visible.*notes_save"):
            self.device.tap("save", expect="Saved")
        self.assertEqual([call.args[0] for call in self.client.call.call_args_list], ["ui_snapshot"])
        self.assertEqual(self.device.events, [])

    def test_a_tap_without_its_result_names_the_control_and_is_not_repeated(self):
        self.client.call.side_effect = [screen(status="Not saved"), confirmed(matched=False)]
        with self.assertRaisesRegex(IntegrationFailure, "notes_save did not show 'Saved'"):
            self.device.tap("save", expect="Saved")
        self.assertEqual([call.args[0] for call in self.client.call.call_args_list], ["ui_snapshot", "ui_act"])

    def test_a_typed_draft_must_be_on_screen(self):
        self.client.call.side_effect = [confirmed(), screen(draft="other")]
        with self.assertRaisesRegex(IntegrationFailure, "not typed"):
            self.device.type_draft("wanted")

    def test_process_identity_survives_a_name_with_spaces(self):
        stat = "42 (a b) c) S " + " ".join(str(number) for number in range(4, 40))
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout="42\nexit=0\n"), SimpleNamespace(stdout=stat)]
        self.assertEqual(self.device.process(), {"pid": 42, "start_time": 22})
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout="42 43\nexit=0\n")]
        with self.assertRaisesRegex(IntegrationFailure, "more than one"):
            self.device.process()

    def test_only_one_notes_task_is_accepted(self):
        record = "ActivityRecord{1 u0 dev.ashnazg.fixture/.NotesActivity t%d}\n"
        self.harness.adb_cmd.return_value = SimpleNamespace(stdout=(record % 7) * 2)
        self.assertEqual(self.device.task_id(), 7)
        for output in ("", record % 7 + record % 8):
            self.harness.adb_cmd.return_value = SimpleNamespace(stdout=output)
            with self.assertRaisesRegex(IntegrationFailure, "exactly one"):
                self.device.task_id()

    def database_bytes(self, body):
        path = Path(self.temporary.name) / f"{body}.db"
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE catalog(id, word, color); CREATE TABLE notes(actor, id, revision, body);"
                         "CREATE TABLE submissions(sequence, actor, id); CREATE TABLE outbox(operation);"
                         "CREATE TABLE meta(key, value);")
        db.execute("INSERT INTO notes VALUES ('A', 17, 2, ?)", (body,))
        db.commit()
        db.close()
        return path.read_bytes()

    def test_the_database_copy_is_never_torn(self):
        old, new = self.database_bytes("old"), self.database_bytes("new")
        # A journal is open, then the file changes between two reads, then it is stable.
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout=first + b"\n" + names + second) for first, names, second in (
            (old, b"notes.db\nnotes.db-journal\n", old), (old, b"notes.db\n", new), (old, b"notes.db\n", old + b"x"),
            (new, b"notes.db\n", new))]
        self.assertEqual(self.device.database()["notes"], [("A", 17, 2, "new")])
        self.assertEqual(self.harness.adb_cmd.call_count, 4)

    def test_a_refused_copy_says_why_at_once_and_an_empty_one_is_waited_for(self):
        self.harness.adb_cmd.return_value = SimpleNamespace(stdout=b"run-as: package not debuggable: dev.ashnazg.fixture\n")
        with self.assertRaisesRegex(IntegrationFailure, "could not be read: run-as: package not debuggable"):
            self.device.database()
        self.assertEqual(self.harness.adb_cmd.call_count, 1)
        for content in (b"", b"not a database"):
            self.harness.adb_cmd.return_value = SimpleNamespace(stdout=content + b"\nnotes.db\n" + content)
            with patch.object(android_notes, "time", Clock()), \
                    self.assertRaisesRegex(IntegrationFailure, "stable notes database"):
                self.device.database()


class CheckTests(unittest.TestCase):
    """Drive the real checks against an app that can break in ways the Android fixture does not."""

    def run_check(self, name, bug="none", prepare=lambda phone: None):
        with tempfile.TemporaryDirectory() as directory, patch.object(android_notes, "time", Clock()) as clock:
            self.phone = NotesPhone(directory, bug, clock)
            prepare(self.phone)
            device = NotesDevice(self.phone, self.phone, Path(directory))
            try:
                return {result["case"]: result for result in android_notes.CHECKS[name](device)}
            finally:
                # Whatever happened, no forward of ours stays and another tool's forward is untouched.
                left = {} if bug != "keeps-forwards" else {name: target for name, target in self.phone.forwards.items()
                                                           if "ashnazg" in name}
                self.assertEqual(self.phone.forwards, {"localabstract:someone-else": "tcp:9", **left})

    def test_every_check_passes_on_the_app_the_fixture_describes(self):
        for name in android_notes.CHECKS:
            with self.subTest(name):
                results = self.run_check(name)
                self.assertEqual([case for case, result in results.items() if not result["as_expected"]], [])

    def test_a_save_is_proven_by_its_text_and_by_the_reopened_screen(self):
        for bug, wrong in (("saves-other-text", {"persistence": "failed", "matching_rows": 0}),
                           ("forgets-on-restart", {"persistence": "failed", "matching_rows": 0}),
                           ("blank-after-restart", {"persistence": "passed", "reopened_screen": "failed"})):
            with self.subTest(bug):
                healthy = self.run_check("durable_result", bug)["none"]
                self.assertFalse(healthy["as_expected"])
                decision = healthy["decision"]
                self.assertEqual({name: decision[name] for name in ("outcome", *wrong)}, {"outcome": "failed", **wrong})

    def test_an_app_that_was_never_restarted_was_not_reopened(self):
        same = patch.object(NotesDevice, "process", return_value={"pid": 1, "start_time": 1})
        with same:
            healthy = self.run_check("durable_result")["none"]
        self.assertEqual((healthy["decision"]["outcome"], healthy["decision"]["reason"]),
                         ("inconclusive", "unverified_source"))

    def test_a_search_that_is_wrong_on_both_paths_does_not_pass(self):
        for bug, outcome, reason in (("finds-other-color", "inconclusive", "wrong_baseline"),
                                     ("finds-nothing", "inconclusive", "wrong_baseline"),
                                     ("no-result-list", "inconclusive", "missing_field")):
            with self.subTest(bug):
                healthy = self.run_check("detour", bug)["none"]
                self.assertFalse(healthy["as_expected"])
                self.assertEqual((healthy["decision"]["outcome"], healthy["decision"]["reason"]), (outcome, reason))

    def test_the_edit_must_be_in_the_apps_data_and_sent_for_its_owner(self):
        for bug, reasons in (("saves-other-text", ["wrong_value"]), ("shows-other-text", ["wrong_value"]),
                             ("sends-as-other-owner", ["lost_edit", "unexpected_commit"])):
            with self.subTest(bug):
                healthy = self.run_check("commit_disconnect", bug)["none/reconcile"]
                self.assertEqual((healthy["decision"]["outcome"], healthy["decision"]["reasons"]), ("failed", reasons))

    def test_an_edit_that_needs_some_seconds_to_recover_is_not_stuck(self):
        for case, result in self.run_check("commit_disconnect", "slow-retry").items():
            with self.subTest(case):
                self.assertTrue(result["as_expected"], result["decision"])

    def test_a_failed_command_says_what_adb_said(self):
        refused = subprocess.CalledProcessError(1, ["adb"], stderr="error: device 'emulator-1' not found\n")
        results = self.run_check("commit_disconnect", prepare=lambda phone: phone.fail.update({("shell", "am", "start"): refused}))
        self.assertIn("device 'emulator-1' not found", results["none/reconcile"]["observed"]["failed_steps"][0])

    def test_a_broken_connection_to_the_phone_is_not_a_stuck_edit(self):
        def lose_the_screen_while_settling(device, what, *_):
            raise RpcFailure({"code": -32000, "message": "accessibility service stopped"}, "ui_snapshot")

        real = NotesDevice.wait_for
        with patch.object(NotesDevice, "wait_for", lambda device, what, *rest: (
                lose_the_screen_while_settling if what == "the outbox to clear" else real)(device, what, *rest)):
            stuck = self.run_check("commit_disconnect")["disconnect_after_commit/never-reconcile"]
        self.assertFalse(stuck["as_expected"])
        self.assertEqual((stuck["decision"]["outcome"], stuck["decision"]["reasons"]),
                         ("inconclusive", ["adapter_error:RpcFailure"]))
        self.assertIn("wait_settled", stuck["observed"]["failed_steps"][0])
        self.assertIn("accessibility service stopped", stuck["observed"]["failed_steps"][0])

    def test_a_failed_setup_or_cleanup_leaves_nothing_behind(self):
        starts = {("shell", "am", "start"): IntegrationFailure("no activity")}
        with patch.object(android_notes.NotesService, "close", autospec=True,
                          side_effect=android_notes.NotesService.close) as closed:
            results = self.run_check("commit_disconnect", prepare=lambda phone: phone.fail.update(starts))
        self.assertEqual(closed.call_count, 5)
        self.assertEqual({result["decision"]["outcome"] for result in results.values()}, {"inconclusive"})
        self.assertIn("setup_session: no activity", results["none/reconcile"]["observed"]["failed_steps"])

        with patch.object(NotesDevice, "stop", autospec=True, side_effect=IntegrationFailure("adb is gone")), \
                patch.object(android_notes.NotesService, "close", autospec=True,
                             side_effect=android_notes.NotesService.close) as closed:
            results = self.run_check("commit_disconnect")
        self.assertEqual(closed.call_count, 5)
        self.assertEqual({result["decision"]["cleanup_verified"] for result in results.values()}, {False})

    def test_a_phone_that_cannot_list_processes_does_not_prove_that_the_app_ended(self):
        for answer in ("exit=127\n", "", "exit=0\n", "4242\nexit=1\n"):
            with self.subTest(answer=answer), patch.object(NotesPhone, "pidof", lambda phone, answer=answer: answer):
                healthy = self.run_check("commit_disconnect")["none/reconcile"]
                self.assertFalse(healthy["as_expected"])
                self.assertEqual((healthy["decision"]["outcome"], healthy["decision"]["cleanup_verified"]), ("inconclusive", False))

    def test_a_forward_that_stays_is_not_a_verified_cleanup(self):
        healthy = self.run_check("commit_disconnect", "keeps-forwards")["none/reconcile"]
        self.assertEqual((healthy["decision"]["outcome"], healthy["decision"]["reasons"]),
                         ("inconclusive", ["cleanup_unverified"]))
        with self.assertRaisesRegex(IntegrationFailure, "socket was not removed"):
            self.run_check("route_coverage", "keeps-forwards")

    def test_ctrl_c_during_a_check_removes_the_forward(self):
        for method in ("submit_edit", "wait_settled"):
            with self.subTest(method), self.assertRaises(KeyboardInterrupt), \
                    patch.object(android_notes.LiveDisconnect, method, side_effect=KeyboardInterrupt):
                self.run_check("commit_disconnect")

    def test_a_missing_window_is_waited_for_and_any_other_error_is_not(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(android_notes, "time", Clock()):
            phone = NotesPhone(directory, "slow-window")
            NotesDevice(phone, phone, Path(directory)).start(actor="A")
            for error, wanted in ((NO_WINDOW, "timed out waiting for the notes screen"),
                                  ({"code": -32000, "message": "other"}, "RPC error -32000: other")):
                phone.fail["ui_snapshot"] = RpcFailure(error, "ui_snapshot")
                with self.assertRaisesRegex(IntegrationFailure, wanted):
                    NotesDevice(phone, phone, Path(directory)).start(actor="A")
            with self.assertRaisesRegex(IntegrationFailure, "no active accessibility window"):
                phone.fail["ui_snapshot"] = RpcFailure(NO_WINDOW, "ui_snapshot")
                NotesDevice(phone, phone, Path(directory)).screen()

    def test_only_another_app_in_front_proves_that_the_notes_app_left(self):
        for bug in ("empty-dump", "ignores-home"):
            with self.subTest(bug), tempfile.TemporaryDirectory() as directory, \
                    patch.object(android_notes, "time", Clock()):
                phone = NotesPhone(directory, bug)
                device = NotesDevice(phone, phone, Path(directory))
                device.start(actor="A")
                with self.assertRaisesRegex(IntegrationFailure, "leave the foreground"):
                    device.background()

    def test_both_routes_must_store_the_wanted_text(self):
        results = self.run_check("route_coverage", "saves-other-text")
        for case, stored in (("ui", ["draft-F07!"]), ("service-write", ["draft-F07!"])):
            with self.subTest(case):
                self.assertFalse(results[case]["as_expected"])
                self.assertEqual((results[case]["decision"]["reason"], results[case]["decision"]["final_state"]["device"]),
                                 ("wrong_final_state", stored))
        self.assertEqual(results["ui"]["expected"]["final_state"]["device"], ["draft-F07"])
        # Only the button sends the note for the wrong owner. The direct write is right, but alone it proves nothing.
        results = self.run_check("route_coverage", "sends-as-other-owner")
        self.assertEqual({case: (result["as_expected"], result["decision"]["outcome"]) for case, result in results.items()},
                         {"ui": (False, "failed"), "service-write": (True, "inconclusive")})
        # A state that never becomes the wanted one is kept as well, and the other route still runs.
        results = self.run_check("route_coverage", "shows-other-text")
        self.assertEqual({case: (result["decision"]["outcome"], result["decision"]["final_state"]["screen"])
                          for case, result in results.items()}, {"ui": ("failed", "other"), "service-write": ("inconclusive", "draft-F07")})


    def test_a_screen_that_is_gone_is_a_state_too(self):
        wait_for = NotesDevice.wait_for

        def gone(device, what, *args):
            if what != "the saved note":
                return wait_for(device, what, *args)
            device.screen = lambda: device.__dict__.pop("screen") and {}  # Nothing of the app is shown, once.
            raise android_notes.WaitTimeout("timed out")

        with patch.object(NotesDevice, "wait_for", gone):
            results = self.run_check("route_coverage")
        self.assertEqual({(result["decision"]["outcome"], result["decision"]["final_state"]["screen"]) for result in results.values()},
                         {("failed", None)})


class RecordedJourneyTests(unittest.TestCase):
    def test_only_the_recorded_order_can_be_replayed(self):
        journey = RecordedJourney(["a", "b"], [0, 1, 2], ("open", "close", "Help"))
        journey.tap("a")
        self.assertEqual(journey.snapshot(), 1)
        with self.assertRaises(ValueError):
            journey.tap("a")
        journey.tap("b")
        with self.assertRaises(ValueError):
            journey.tap("b")
        self.assertEqual(journey.read_only_panel("open", "close"), "Help")
        with self.assertRaises(ValueError):
            journey.read_only_panel("open", "other")


class VerdictTests(unittest.TestCase):
    def verify(self, **cases):
        harness, client = Mock(launched_fixtures=set()), Mock()
        client.call.return_value = {"apiLevel": 35}
        checks = {name: lambda device, value=value: [android_notes._result(*value)] for name, value in cases.items()}
        with tempfile.TemporaryDirectory() as directory, patch.dict(android_notes.CHECKS, checks):
            report = android_notes.verify(harness, client, Path(directory), tuple(cases))
            self.assertTrue((Path(directory) / "live-notes.json").is_file())
        harness.adb_cmd.assert_called_with("shell", "am", "force-stop", "dev.ashnazg.fixture", check=False)
        return report

    def test_a_defect_caught_for_another_reason_is_a_mismatch(self):
        wanted = {"outcome": "failed", "reasons": ["wrong_owner"]}
        report = self.verify(process_restore=("wrong-owner", wanted, dict(wanted)))
        self.assertEqual((report["status"], report["not_run"]),
                         ("passed", ["durable_result", "commit_disconnect", "detour", "route_coverage"]))
        for decision in ({"outcome": "failed", "reasons": ["lost_draft"]}, {"outcome": "passed", "reasons": []},
                         {"outcome": "failed"}, {"outcome": "inconclusive", "reasons": ["wrong_owner"]}):
            with self.subTest(decision=decision):
                report = self.verify(process_restore=("wrong-owner", wanted, decision))
                self.assertEqual((report["status"], report["mismatches"]), ("failed", ["process_restore/wrong-owner"]))

    def test_a_check_that_is_named_twice_runs_once(self):
        harness, client, detour = Mock(launched_fixtures=set()), Mock(), Mock(return_value=[])
        client.call.return_value = {"apiLevel": 35}
        with patch.dict(android_notes.CHECKS, detour=detour):
            report = android_notes.verify(harness, client, None, ("detour", "detour"))
        self.assertEqual((report["status"], list(report["checks"]), detour.call_count), ("passed", ["detour"], 1))

    def test_a_check_that_stops_still_leaves_the_finished_ones(self):
        harness, client = Mock(launched_fixtures=set()), Mock()
        client.call.return_value = {"apiLevel": 35}
        checks = {"detour": lambda device: [android_notes._result("none", {}, {"outcome": "passed"})],
                  "route_coverage": Mock(side_effect=IntegrationFailure("no screen"))}
        with tempfile.TemporaryDirectory() as directory, patch.dict(android_notes.CHECKS, checks):
            with self.assertRaisesRegex(IntegrationFailure, "no screen"):
                android_notes.verify(harness, client, Path(directory), tuple(checks))
            report = json.loads((Path(directory) / "live-notes.json").read_text())
        self.assertEqual((report["status"], report["stopped"]), (
            "stopped", {"check": "route_coverage", "error": "IntegrationFailure: no screen"}))
        self.assertEqual((list(report["checks"]), report["not_run"]),
                         (["detour"], ["durable_result", "commit_disconnect", "process_restore", "route_coverage"]))

    def test_the_integration_script_runs_as_the_module_the_checks_import(self):
        with patch("scripts.integration.main", return_value=7) as ran, self.assertRaises(SystemExit) as stopped:
            runpy.run_path(str(Path(android_notes.__file__).with_name("integration.py")), run_name="__main__")
        self.assertEqual((ran.call_count, stopped.exception.code), (1, 7))

    def test_without_a_device_the_cli_gives_one_short_message(self):
        with patch.object(android_notes, "DeviceHarness", side_effect=RuntimeError("no device")), \
                patch("sys.stderr", new_callable=io.StringIO) as shown:
            self.assertEqual(android_notes.main(["--live"]), 1)
        self.assertEqual(shown.getvalue(), "android-notes: no device\n")

    def test_the_cli_needs_an_explicit_live_flag(self):
        with self.assertRaises(SystemExit) as stopped, patch("sys.stderr"):
            android_notes.main([])
        self.assertEqual(stopped.exception.code, 2)

    def test_integration_reports_a_mismatch_or_a_stopped_check_as_its_own_failure(self):
        passed = {"status": "passed", "mismatches": [], "checks": {"detour": {"seconds": 1.0, "cases": [
            {"case": "none", "decision": {"outcome": "passed"}}]}}}
        with patch("scripts.android_notes.verify", return_value=passed):
            self.assertEqual(verify_live_notes(Mock(), Mock(), Path("unused")), {
                "status": "passed", "seconds": {"detour": 1.0}, "cases": {"detour": {"none": "passed"}}})
        failed = {"status": "failed", "mismatches": ["detour/none"], "checks": {}}
        for effect, message in (({"return_value": failed}, "detour/none"),
                                ({"side_effect": RuntimeError("no screen")}, "no screen")):
            with patch("scripts.android_notes.verify", **effect), self.assertRaisesRegex(IntegrationFailure, message):
                verify_live_notes(Mock(), Mock(), Path("unused"))


if __name__ == "__main__":
    unittest.main()
