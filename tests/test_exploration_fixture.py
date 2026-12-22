import json
import unittest
from pathlib import Path

from scripts.experience.exploration_fixture import ExplorationFixture


FIXTURE = Path(__file__).parents[1] / "examples" / "exploration" / "six-states.json"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class ExplorationFixtureTests(unittest.TestCase):
    def test_sample_has_six_states_chain_side_cycle_and_unreachable_state(self):
        payload = load_fixture()
        self.assertEqual(set(payload["screens"]), {"Home", "Search", "Filters", "Empty", "Side", "Unreachable"})
        fixture = ExplorationFixture(payload)

        self.assertEqual(fixture.observe()["screen"], "Home")
        self.assertEqual(fixture.tap("z-search")["screen"], "Search")
        self.assertEqual(fixture.tap("a-filter")["screen"], "Filters")
        self.assertEqual(fixture.tap("a-empty")["screen"], "Empty")
        self.assertEqual(fixture.unreachable(), ["Unreachable"])

        fixture = ExplorationFixture(payload)
        self.assertEqual(fixture.tap("b-side")["screen"], "Side")
        self.assertEqual(fixture.tap("a-home")["screen"], "Home")
        self.assertEqual(fixture.tap("b-side")["screen"], "Side")

    def test_observe_is_graph_compatible_and_hides_routes(self):
        fixture = ExplorationFixture(load_fixture())
        snapshot = fixture.observe()

        self.assertEqual(snapshot["screen"], "Home")
        self.assertEqual(
            set(snapshot["nodes"][0]),
            {"testId", "role", "visible", "enabled", "clickable", "destructive"},
        )
        self.assertTrue(all("to" not in node for node in snapshot["nodes"]))
        danger = next(node for node in snapshot["nodes"] if node["testId"] == "c-danger")
        self.assertEqual(danger, {
            "testId": "c-danger", "role": "button", "visible": True,
            "enabled": False, "clickable": True, "destructive": True,
        })

        first = fixture.observe()
        first["nodes"][0]["testId"] = "changed"
        self.assertNotEqual(first, fixture.observe())

    def test_tap_enforces_scope_and_node_state_and_back_uses_history(self):
        fixture = ExplorationFixture(load_fixture())
        with self.assertRaisesRegex(ValueError, "not allowed"):
            fixture.tap("not-allowed")
        with self.assertRaisesRegex(ValueError, "destructive"):
            fixture.tap("c-danger")

        self.assertEqual(fixture.tap("b-side")["screen"], "Side")
        self.assertEqual(fixture.back()["screen"], "Home")
        with self.assertRaisesRegex(ValueError, "destructive"):
            fixture.tap("c-danger")

        fixture = ExplorationFixture(load_fixture())
        with self.assertRaisesRegex(ValueError, "history"):
            fixture.back()

    def test_request_is_a_fresh_policy_snapshot_without_routes(self):
        fixture = ExplorationFixture(load_fixture())
        policy = fixture.request(3)

        self.assertEqual(policy, {
            "budget": 3,
            "allowed": {
                "Empty": [],
                "Filters": ["a-empty"],
                "Home": ["z-search", "b-side", "c-danger"],
                "Search": ["a-filter"],
                "Side": ["a-home"],
                "Unreachable": ["a-nowhere"],
            },
            "changed_screens": ["Search", "Filters", "Empty"],
            "allow_back": True,
            "hints": {
                "Home": {"z-search": "Search"},
            },
        })
        self.assertFalse(any("to" in value for value in policy["allowed"].values()))
        policy["allowed"]["Home"].append("mutated")
        policy["hints"]["Home"]["z-search"] = "mutated"
        self.assertNotIn("mutated", fixture.request(3)["allowed"]["Home"])
        self.assertEqual(fixture.request(3)["hints"]["Home"]["z-search"], "Search")

        with self.assertRaisesRegex(ValueError, "budget"):
            fixture.request(-1)
        with self.assertRaisesRegex(ValueError, "budget"):
            fixture.request(257)

    def test_validation_rejects_unknown_fields_bad_edges_and_non_boolean_flags(self):
        payload = load_fixture()
        payload["extra"] = True
        with self.assertRaisesRegex(ValueError, "top-level"):
            ExplorationFixture(payload)

        payload = load_fixture()
        payload["screens"]["Home"][0]["visible"] = 1
        with self.assertRaisesRegex(ValueError, "boolean"):
            ExplorationFixture(payload)

        payload = load_fixture()
        payload["screens"]["Home"][0]["to"] = "Missing"
        with self.assertRaisesRegex(ValueError, "target"):
            ExplorationFixture(payload)

        payload = load_fixture()
        payload["allowed"]["Home"].append("Missing")
        with self.assertRaisesRegex(ValueError, "allowed"):
            ExplorationFixture(payload)

        payload = load_fixture()
        payload["hints"]["Home"]["missing"] = "Search"
        with self.assertRaisesRegex(ValueError, "hint"):
            ExplorationFixture(payload)

        payload = load_fixture()
        payload["screens"]["Home"].append({"testId": "z-search", "to": "Search"})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ExplorationFixture(payload)

        payload = load_fixture()
        payload["screens"]["bad name"] = []
        payload["allowed"]["bad name"] = []
        with self.assertRaisesRegex(ValueError, "identifier"):
            ExplorationFixture(payload)


if __name__ == "__main__":
    unittest.main()
