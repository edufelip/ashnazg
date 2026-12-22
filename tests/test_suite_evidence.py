import unittest
from scripts.suite_evidence import classify, belongs

class EvidenceTests(unittest.TestCase):
    def test_late_and_misrouted_results_cannot_match(self):
        assigned = dict(run_id="r1", manifest_sha256="a" * 64, case_id="home",
                        replica=0, attempt=1, worker_id="w1", session_id="s1",
                        generation=11, backend="redroid", mode="pool")
        row = dict(assigned, status="passed")
        self.assertTrue(belongs(assigned, row))
        for update in (dict(generation=10), dict(run_id="r2"), dict(mode="fresh"),
                       dict(worker_id="w2"), dict(manifest_sha256="b" * 64),
                       dict(attempt=True), dict(case_id=None)):
            self.assertFalse(belongs(assigned, dict(row, **update)))
        self.assertFalse(belongs(assigned, {}))

    def test_all_assertions_exactly_once_on_first_attempt(self):
        plan = {("home", 0): ("login", "feed")}
        ok = dict(case_id="home", replica=0, attempt=1, status="passed",
                  assertions=[dict(id=x, status="passed") for x in ("login", "feed")])
        self.assertEqual(classify(plan, [ok]), "passed")
        for rows in ([], [ok, ok], [dict(ok, assertions=ok["assertions"][:1])],
                     [dict(ok, assertions=ok["assertions"] * 2)],
                     [dict(ok, attempt=2)], [dict(ok, replica=False)]):
            self.assertEqual(classify(plan, rows), "incomplete")
        self.assertEqual(classify(plan, [dict(ok, status="failed")]), "incomplete")
        failed = dict(ok, status="failed", assertions=[ok["assertions"][0],
                      {"id": "feed", "status": "failed"}])
        self.assertEqual(classify(plan, [failed, dict(ok, attempt=2)]), "failed")
        self.assertEqual(classify(plan, [dict(ok, status="unsupported")]), "unsupported")

    def test_malformed_rows_fail_closed(self):
        plan = {("home", 0): ("login", "feed")}
        ok = dict(case_id="home", replica=0, attempt=1, status="passed",
                  assertions=[dict(id=x, status="passed") for x in ("login", "feed")])
        for bad in ({}, None, dict(ok, case_id=[]), dict(ok, attempt=False),
                    dict(ok, assertions=None), dict(ok, assertions=[None]),
                    dict(ok, assertions=list(reversed(ok["assertions"])))):
            self.assertEqual(classify(plan, [bad]), "incomplete")
