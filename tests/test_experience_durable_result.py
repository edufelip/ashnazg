import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from scripts.android_simulated_services import service_receipt
from scripts.experience.durable_result import evaluate, freeze
from scripts.suite_evidence import FIELDS, verify
from scripts.suite_io import decode, encode, persist, read
from scripts.suite_runner import run_suite
from tests.fixtures.experience.checks import repeat, save_case
from tests.test_suite_runner import Worker, suite


def sqlite_save(path, commit):
    """The service finishes generation 2 even if it loses A's write."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE records(actor TEXT, id INTEGER, revision INTEGER, PRIMARY KEY(actor,id))")
        db.execute("CREATE TABLE watermark(revision INTEGER)")
        db.execute("INSERT INTO records VALUES ('B',17,2)")
        if commit:
            db.execute("INSERT INTO records VALUES ('A',17,2)")
        db.execute("INSERT INTO watermark VALUES (2)")
    return "saved", service_receipt("fixture", [{"route": "/save", "status": 200}])


def observe(path, assignment):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
        revision, = reader.execute("SELECT revision FROM watermark").fetchone()
        count, = reader.execute("SELECT count(*) FROM records WHERE actor=? AND id=? AND revision=?",
                                ("A", 17, 2)).fetchone()
    return dict(assignment=assignment, source="store", reopened=True, actor="A",
                resource_key=17, revision=revision, count=count)


class DurableResultTests(unittest.TestCase):
    def setUp(self):
        self.req = save_case()
        self.plan = self.req["plan"]
        del self.plan["changes"]
        del self.req["observation"]["after"]

    def test_reopen_detects_a_discard_despite_saved_and_http_200(self):
        for commit, expected in [(False, "failed"), (True, "passed")]:
            reports = []
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "fixture.sqlite"
                    check = freeze(self.plan)
                    label, service = sqlite_save(path, commit)
                    self.assertEqual((label, service["status_codes"]), ("saved", [200]))
                    original = path.read_bytes()
                    self.req["observation"] = observe(path, self.plan["assignment"])
                    report = check(self.req["receipt"], self.req["observation"])
                    self.assertEqual(report, evaluate(self.req))
                    self.assertEqual(report["runner"], "passed")
                    self.assertEqual(report["matching_rows"], int(commit))
                    self.assertEqual(report["outcome"], expected)
                    self.assertEqual(path.read_bytes(), original)
                    reports.append(report)
            self.assertEqual(reports[0], reports[1])

    def test_service_log_with_string_keys(self):
        self.plan.update(actor="sender", resource_key="msg-53", observer="log")
        for entries, expected in [([], "failed"), ([("sender", "msg-53", 2)], "passed"),
                                  (None, "inconclusive")]:
            self.req["observation"] = None if entries is None else dict(
                assignment=self.plan["assignment"], actor="sender", resource_key="msg-53",
                source="log", reopened=True, revision=2, count=entries.count(("sender", "msg-53", 2)))
            self.assertEqual(evaluate(self.req)["outcome"], expected)

    def test_suite_evidence_remains_verifiable_after_a_separate_failed_check(self):
        plan = self.plan
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            db = Path(tmp) / "fixture.sqlite"

            class SavingWorker(Worker):
                def bind_assignment(self, root, index, assignment):
                    self.identity = {k: assignment[k] for k in FIELDS}
                    self.check = freeze(dict(plan, assignment=self.identity, ui_assertion="visible"))

                def perform(self, case, cancelled):
                    sqlite_save(db, commit=False)
                    return "passed", [{"id": "visible", "status": "passed"}]

            worker = SavingWorker({"calls": []})
            result = run_suite(suite(1), root, [worker])
            self.assertEqual(result["status"], "passed")
            original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            receipt = decode(read(root / "recordings/0/receipt.json"))
            report = worker.check(receipt, observe(db, worker.identity))
            persist(root.parent / "outcome.json", encode(report))
            self.assertEqual(report["assignment"], worker.identity)
            self.assertEqual(report["outcome"], "failed")
            self.assertEqual(worker.shared["calls"], [0])
            self.assertEqual({p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, original)
            self.assertEqual(verify(root, result["run_id"], result["manifest_sha256"])["status"], "passed")

    def test_missing_stale_misbound_or_cached_reader_cannot_decide(self):
        observation = self.req.pop("observation")
        for change in [None, {"unavailable": True}, {"revision": 1}, {"revision": 3},
                       {"actor": "B"}, {"resource_key": "17"}, {"reopened": 1},
                       {"source": "view"}, {"source": "other"},
                       {"assignment": dict(self.plan["assignment"], attempt=2)}]:
            with self.subTest(change=change):
                read = change if not change or "unavailable" in change else dict(observation, **change)
                report = evaluate(dict(self.req, observation=read))
                self.assertEqual(report["outcome"], "inconclusive")
                self.assertIsNone(report["matching_rows"])
        self.plan["observer"] = "view"
        self.assertEqual(evaluate(dict(self.req, observation=dict(observation, source="view")))["outcome"],
                         "inconclusive")

    def test_runner_and_persistence_are_independent(self):
        receipt = self.req["receipt"]
        receipt.update(status="failed", assertions=[{"id": "saved", "status": "failed"}])
        report = evaluate(self.req)
        self.assertEqual((report["runner"], report["persistence"], report["outcome"]),
                         ("failed", "passed", "failed"))
        receipt["generation"] += 1
        with self.assertRaises(ValueError):
            evaluate(self.req)

    def test_frozen_expectation_and_ui_identity(self):
        check = freeze(self.plan)
        self.plan["expected_count"] = 0
        self.plan["assignment"]["attempt"] += 1
        self.assertEqual(check(self.req["receipt"], self.req["observation"])["outcome"], "passed")
        self.req["receipt"]["assertions"][0]["id"] = "other"
        self.assertEqual(check(self.req["receipt"], self.req["observation"])["outcome"], "inconclusive")

    def test_reject_ambiguous_types(self):
        for key in ("expected_count", "expected_revision", "resource_key"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                freeze(dict(self.plan, **{key: True}))

    def test_cli_is_read_only(self):
        repeat(self, "outcome", self.req, evaluate, 0)
        self.req["observation"] = None
        repeat(self, "outcome", self.req, evaluate, 1)

    def test_assignment_cannot_publish_credential_literals(self):
        self.plan["assignment"]["session_id"] = "bearer:private"
        with self.assertRaises(ValueError):
            freeze(self.plan)
