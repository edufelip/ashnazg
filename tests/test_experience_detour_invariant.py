import json
import unittest

from scripts.experience.detour_invariant import evaluate
from scripts.experience.detour_fixture import Fixture
from scripts.suite_io import decode, read
from tests.fixtures.experience.checks import EXAMPLES, repeat


class DetourTests(unittest.TestCase):
    def setUp(self):
        self.req = decode(read(EXAMPLES / "exploration/search-detour.json"))
        self.fixture = self.req["fixture"]
        self.panel = self.fixture["panels"][0]

    def test_filter_reset_and_different_equal_length_results(self):
        report = repeat(self, "detour", self.req, evaluate, 1)
        self.assertEqual((report["invariant"], report["outcome"]), ("same_entities", "failed"))
        self.assertEqual(report["first_difference"], "filter")
        self.assertEqual(report["differences"], ["filter", "entities"])
        self.assertEqual(report["baseline"], ["type", "filter", "submit"])
        self.assertEqual(report["variant"], ["type", "filter", "help", "return", "submit"])
        self.assertEqual(report["seed"], 31)
        self.assertNotIn("coat", json.dumps(report))
        observed = []

        class Search(Fixture):
            def snapshot(self):
                state = super().snapshot()
                if state["screen"] == "Results":
                    observed.append(state["fields"]["entities"])
                return state

        self.req["approved_invariants"]["ids_only"] = ["entities"]
        self.req["invariant"] = "ids_only"
        self.assertEqual(evaluate(self.req, fork=Search)["first_difference"], "entities")
        self.assertEqual(observed, [[2, 7], [1, 8]])

    def test_once_per_action_on_independent_branches(self):
        self.panel.pop("reset_on_close")
        logs = []

        class Recording(Fixture):
            def __init__(self, fixture, seed):
                super().__init__(fixture, seed)
                self.log = []
                logs.append(self.log)

            def tap(self, key):
                self.log.append(key)
                super().tap(key)

        report = evaluate(self.req, fork=Recording)
        self.assertEqual(logs, [["Coat", "Blue", "Search"], ["Coat", "Blue", "Help", "Back", "Search"]])
        self.assertEqual(report["outcome"], "passed")
        self.assertIsNone(report["first_difference"])
        repeat(self, "detour", self.req, evaluate, 0)

    def test_editor_preview_requires_no_search_logic(self):
        self.req["flow"].update(case_id="editor", steps=[
            {"id": "write", "op": "tap", "target": {"testId": "Compose"}}])
        self.req.update(insert_after="write", approved_invariants={"same_draft": ["body"]}, invariant="same_draft", detour=[
            {"id": "preview", "op": "tap", "target": {"testId": "Preview"}},
            {"id": "exit", "op": "tap", "target": {"testId": "Done"}}])
        self.req["fixture"] = {
            "start": "Editor", "fields": {"body": ""},
            "actions": {"Compose": {"from": "Editor", "to": "Editor", "set": {"body": "private draft"}}},
            "panels": [{"from": "Editor", "panel": "Reader", "open": "Preview", "close": "Done",
                        "reset_on_close": {"body": ""}}],
            "dataset": []}
        report = evaluate(self.req)
        self.assertEqual((report["outcome"], report["first_difference"]), ("failed", "body"))
        self.assertNotIn("private draft", json.dumps(report))
        self.req["fixture"]["panels"][0].pop("reset_on_close")
        self.assertEqual(evaluate(self.req)["outcome"], "passed")

    def test_drift_is_incomparable_even_if_field_mismatches(self):
        class Changed(Fixture):
            def tap(self, key):
                super().tap(key)
                if key == "Back":
                    self.dataset.clear()

        report = evaluate(self.req, fork=Changed)
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "dataset_changed"))
        self.assertIsNone(report["first_difference"])

    def test_failed_return_stops_before_submit(self):
        class Lost(Fixture):
            def tap(self, key):
                super().tap(key)
                if key == "Back":
                    self.screen = "SomewhereElse"

        report = evaluate(self.req, fork=Lost)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["variant"][-1], "return")

    def test_different_logical_destinations_are_not_a_business_mismatch(self):
        class Redirect(Fixture):
            def tap(self, key):
                super().tap(key)
                if key == "Search" and not self.fields["filter"]:
                    self.screen = "AnotherScreen"

        report = evaluate(self.req, fork=Redirect)
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "different_final_screen"))
        self.assertIsNone(report["differences"])

    def test_must_compare_observed_fields(self):
        self.req["approved_invariants"]["same_entities"] = ["unobserved"]
        self.assertEqual(evaluate(self.req)["outcome"], "inconclusive")
        for fields in [[], ["draft", "draft"], ["*"]]:
            with self.assertRaises(ValueError):
                evaluate(dict(self.req, approved_invariants={"same_entities": fields}))

    def test_reject_unapproved_detours_and_ambiguous_steps(self):
        for update in [{"insert_after": "missing"}, {"insert_after": "submit"},
                       {"detour": self.req["detour"][:1]}, {"seed": True}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                evaluate(dict(self.req, **update))
        self.req["detour"][0]["target"]["testId"] = "Search"
        with self.assertRaises(ValueError):
            evaluate(self.req)
        self.req["detour"][0].update(id="type", target={"testId": "Help"})
        with self.assertRaises(ValueError):
            evaluate(self.req)

    def test_branch_identity_and_offline_only_are_mandatory(self):
        guest = Fixture(self.fixture, 31)
        with self.assertRaises(ValueError):
            evaluate(self.req, fork=lambda *_: guest)
        class Live(Fixture):
            offline_only = False

        with self.assertRaises(ValueError):
            evaluate(self.req, fork=Live)

    def test_no_credential_literals_in_action_report(self):
        self.req["detour"][0]["id"] = "token:private"
        with self.assertRaises(ValueError):
            evaluate(self.req)

    def test_unapproved_invariant_and_field_override_cannot_pass(self):
        self.panel.pop("reset_on_close")
        self.assertEqual(evaluate(self.req)["compared_fields"], ["draft", "filter", "entities"])
        for update in [{"invariant": "unapproved"}, {"compare": ["draft"]}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                evaluate(dict(self.req, **update), fork=lambda *_: self.fail("unexpected fixture launch"))
