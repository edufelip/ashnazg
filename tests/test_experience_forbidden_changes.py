import json
import unittest

from scripts.experience import durable_result
from scripts.experience.forbidden_changes import evaluate
from tests.fixtures.experience.checks import repeat, save_case


def inventory(*rows):
    return dict(rows=list(rows), count=len(rows), complete=True)


class ForbiddenChangesTests(unittest.TestCase):
    def setUp(self):
        self.req = save_case()
        self.changes = self.req["plan"]["changes"]
        self.after = self.req["observation"]["after"]

    def test_allowed_insert_cannot_hide_unrelated_deletion(self):
        reported = repeat(self, "outcome", self.req, durable_result.evaluate, 1)
        self.assertEqual(reported["persistence"], "passed")
        self.assertEqual(reported["changes"]["missing"], [])
        self.assertEqual(reported["changes"]["forbidden"], [["A", "records", 4, "membership", "delete"]])
        self.assertEqual(reported["outcome"], "failed")

    def test_intended_insert_alone_passes_but_no_op_cannot_pass(self):
        original = self.changes["before"]["rows"]
        self.after.update(inventory(*reversed(original), self.after["rows"][0]))
        self.assertEqual(durable_result.evaluate(self.req)["outcome"], "passed")
        self.after.update(inventory(*original))
        report = durable_result.evaluate(self.req)
        self.assertEqual(report["changes"]["missing"], self.changes["required"])
        self.assertEqual(report["outcome"], "failed")

    def test_permission_and_before_inventory_are_frozen_before_dispatch(self):
        check = durable_result.freeze(self.req["plan"])
        self.changes["allow"].append(["A", "records", 4, "membership", "delete"])
        self.changes["before"]["rows"].clear()
        self.assertEqual(check(self.req["receipt"], self.req["observation"])["outcome"], "failed")

    def test_another_collection_detects_owner_change_and_preserves_value_privacy(self):
        first = ["writer", "queue", "item-9", "subject"]
        other = ["reader", "queue", "item-9", "subject"]
        edit = [*first, "update"]
        report = evaluate(dict(before=inventory([*first, "private-before"], [*other, None]),
                               after=inventory([*first, "private-after"]),
                               allow=[edit], required=[edit]))
        self.assertEqual(report["forbidden"], [[*other, "delete"]])
        self.assertEqual(report["missing"], [])
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(report["outcome"], "failed")

    def test_null_missing_bool_integer_and_opaque_ids_are_distinct_and_ordered(self):
        first = ["A", "c", 1, "x"]
        second = ["A", "c", "1", "x"]
        third = ["B", "c", 2, "x"]
        report = evaluate(dict(before=inventory([*third, False], [*first, None]),
                               after=inventory([*third, 0], [*second, None]), allow=[], required=[]))
        self.assertEqual(report["forbidden"], [[*first, "delete"], [*second, "insert"], [*third, "update"]])

    def test_partial_observation_never_passes(self):
        for partial in [None, dict(self.after, complete=False), dict(self.after, count=3)]:
            self.req["observation"]["after"] = partial
            report = durable_result.evaluate(self.req)
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertIsNone(report["changes"]["forbidden"])

    def test_duplicate_paths_wildcards_and_broad_permissions_refused(self):
        path = ["A", "records", 17, "membership", "insert"]
        for allow in [[path, path], [["*", *path[1:]]], [[*path[:-1], "*"]], [path[:3]]]:
            with self.subTest(allow=allow), self.assertRaises(ValueError):
                evaluate(dict(self.changes, allow=allow, required=[], after=self.after))
        row = self.after["rows"][0]
        with self.assertRaises(ValueError):
            evaluate(dict(self.changes, after=inventory(row, row)))

    def test_no_credential_literals_in_record_paths(self):
        self.changes["before"]["rows"][0][0] = "token:private"
        with self.assertRaises(ValueError):
            evaluate(dict(self.changes, after=self.after))
