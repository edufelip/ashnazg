import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import android_notes
from scripts.android_notes import NotesDevice, RecordedJourney
from scripts.integration import IntegrationFailure, verify_live_notes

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
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout="42\n"), SimpleNamespace(stdout=stat)]
        self.assertEqual(self.device.process(), {"pid": 42, "start_time": 22})
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout="42 43\n")]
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
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout=item) for item in (
            old, b"notes.db\nnotes.db-journal\n", old, b"notes.db\n", new, new, b"notes.db\n", new)]
        self.assertEqual(self.device.database()["notes"], [("A", 17, 2, "new")])
        self.assertEqual(self.harness.adb_cmd.call_count, 8)

    def test_a_copy_that_is_not_a_database_is_refused(self):
        self.harness.adb_cmd.side_effect = [SimpleNamespace(stdout=item) for item in (
            b"run-as: package not debuggable", b"notes.db\n", b"run-as: package not debuggable")]
        with self.assertRaisesRegex(IntegrationFailure, "could not be copied"):
            self.device.database()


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
        self.assertEqual(self.verify(process_restore=("wrong-owner", wanted, dict(wanted)))["status"], "passed")
        for decision in ({"outcome": "failed", "reasons": ["lost_draft"]}, {"outcome": "passed", "reasons": []},
                         {"outcome": "failed"}, {"outcome": "inconclusive", "reasons": ["wrong_owner"]}):
            with self.subTest(decision=decision):
                report = self.verify(process_restore=("wrong-owner", wanted, decision))
                self.assertEqual((report["status"], report["mismatches"]), ("failed", ["process_restore/wrong-owner"]))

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
