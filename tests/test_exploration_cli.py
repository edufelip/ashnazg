"""CLI evidence on the self-contained six-state fixture."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts.experience.__main__ import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "exploration"
FIXTURE = EXAMPLES / "six-states.json"
WALK = EXAMPLES / "fixed-walk.json"


class ExplorationCliTests(unittest.TestCase):
    def invoke(self, budget, *, fixture=FIXTURE, compare=None, expected=0):
        args = ["explore", str(fixture), "--budget", str(budget)]
        if compare is not None:
            args.extend(["--compare", str(compare)])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        self.assertEqual(code, expected, err.getvalue())
        self.assertEqual((out if expected == 2 else err).getvalue(), "")
        return json.loads((err if expected == 2 else out).getvalue())

    def test_equal_budget_fixed_walk_starts_fresh_and_counts_distinct_edges(self):
        result = self.invoke(3, compare=WALK)
        self.assertEqual(result, self.invoke(3, compare=WALK))
        self.assertEqual(result["status"], "observed")
        self.assertFalse(result["live_backend"])
        self.assertEqual(result["path"], ["Home", "Search", "Filters", "Empty"])
        self.assertEqual(result["moves"], 3)
        self.assertEqual(result["distinct_transitions"], 3)
        self.assertEqual(result["fixed_walk"], {
            "case_id": "fixture.fixed-walk", "path": ["Home", "Side", "Home", "Side"],
            "moves": 3, "distinct_transitions": 2,
        })
        self.assertEqual(result["fixture_analysis"], {
            "reachable_unvisited": ["Side"], "unreachable": ["Unreachable"],
        })
        self.assertEqual([node["screen"] for node in result["graph"]["nodes"]],
                         ["Empty", "Filters", "Home", "Search"])
        self.assertEqual([(row["screen"], row["action"]) for row in result["frontier"]],
                         [("Home", "tap:b-side")])

    def test_preview_and_exhaustion_keep_policy_separate_from_observations(self):
        preview = self.invoke(0)
        self.assertEqual(preview["path"], ["Home"])
        self.assertEqual(preview["next_move"], {"screen": "Home", "action": "tap:z-search"})
        self.assertEqual(preview["graph"]["edges"], [])
        full = self.invoke(256)
        self.assertEqual(full["stop_reason"], "frontier_exhausted")
        self.assertEqual(full["frontier"], [])
        self.assertEqual(full["moves"], 8)
        self.assertEqual(full["distinct_transitions"], 5)
        self.assertEqual(full["fixture_analysis"]["reachable_unvisited"], [])
        self.assertNotIn("Unreachable", full["path"])
        self.assertNotIn("c-danger", json.dumps(full))

    def test_rejects_unsafe_or_incomparable_walks_and_invalid_files(self):
        self.invoke(-1, expected=2)
        self.invoke(2, compare=WALK, expected=2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.json"
            path.write_text('{"schema": 1, "schema": 1}', encoding="utf-8")
            self.assertIn("invalid JSON", self.invoke(3, fixture=path, expected=2)["error"])
            path.write_text("null", encoding="utf-8")
            self.invoke(3, compare=path, expected=2)
            for override in ({"target": {"text": "b-side"}}, {"target": {"testId": "c-danger"}},
                             {"platforms": {"ios": {"target": {"testId": "b-side"}}}},
                             {"op": "swipe", "direction": "up"}):
                with self.subTest(override=override):
                    flow = json.loads(WALK.read_text(encoding="utf-8"))
                    flow["steps"][0].update(override)
                    path.write_text(json.dumps(flow), encoding="utf-8")
                    self.invoke(3, compare=path, expected=2)
