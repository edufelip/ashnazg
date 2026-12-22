"""End-to-end decisions on disposable, unrelated semantic graphs."""
import unittest

from scripts.frontier import run


class Guest:
    offline_only = True

    def __init__(self, routes, *, names=None):
        self.routes = routes
        self.names = names or {}
        self.current = next(iter(routes))
        self.history = []
        self.actions = []

    def observe(self):
        return {"screen": self.names.get(self.current, self.current), "nodes": [
            {"testId": key, "visible": True, "enabled": True, "clickable": True, "role": "button"}
            for key in self.routes[self.current]
        ]}

    def tap(self, test_id):
        self.actions.append(test_id)
        self.history.append(self.current)
        self.current = self.routes[self.current][test_id]

    def back(self):
        self.actions.append("back")
        self.current = self.history.pop()


def explore(routes, budget, **options):
    guest = Guest(routes)
    allowed = {screen: list(actions) for screen, actions in routes.items()}
    return run({"budget": budget, "allowed": allowed, **options}, guest)


class FrontierTests(unittest.TestCase):
    def test_three_forward_moves_reach_hidden_empty_state(self):
        report = explore({"Home": {"find": "Search", "other": "Help"},
                          "Search": {"filters": "Filters"}, "Filters": {"apply": "Empty"},
                          "Empty": {}, "Help": {}}, 3, allow_back=True)
        self.assertEqual(report["path"], ["Home", "Search", "Filters", "Empty"])
        self.assertEqual(report["moves"], 3)
        self.assertEqual([(row["screen"], row["action"]) for row in report["frontier"]],
                         [("Home", "tap:other")])
        self.assertEqual(report["stop_reason"], "budget_exhausted")
        self.assertEqual(len(report["graph"]["edges"]), 3)

    def test_changed_screen_hint_is_preferred_but_never_counts_as_observed(self):
        routes = {"Desk": {"a": "Notes", "z": "Archive"}, "Notes": {}, "Archive": {}}
        options = dict(changed_screens=["Drafts"], hints={"Desk": {"z": "Drafts"}})
        preview = explore(routes, 0, **options)
        self.assertEqual(preview["moves"], 0)
        self.assertEqual(preview["next_move"]["action"], "tap:z")
        self.assertEqual([row["screen"] for row in preview["graph"]["nodes"]], ["Desk"])
        observed = explore(routes, 1, **options)
        self.assertEqual(observed["path"], ["Desk", "Archive"])
        self.assertEqual(observed["graph"]["edges"][0]["destination"], "Archive")

    def test_rare_destination_then_lexical_id_independent_of_node_order(self):
        routes = {"Inbox": {"show": "Menu"}, "Menu": {"z": "Later", "a": "Inbox", "b": "Detail"},
                  "Later": {}, "Detail": {}}
        hints = {"Menu": {"a": "Inbox", "b": "Detail", "z": "Later"}}
        report = explore(routes, 2, hints=hints)
        self.assertEqual(report["path"], ["Inbox", "Menu", "Detail"])
        self.assertEqual([row["action"] for row in report["frontier"]], ["tap:z", "tap:a"])
        routes["Menu"] = dict(reversed(routes["Menu"].items()))
        self.assertEqual(explore(routes, 2, hints=hints), report)

    def test_cycle_ends_without_repeating_any_edge(self):
        report = explore({"A": {"to-b": "B"}, "B": {"to-a": "A"}}, 20, allow_back=True)
        self.assertEqual(report["path"], ["A", "B", "A"])
        self.assertEqual(report["moves"], 2)
        self.assertEqual(report["frontier"], [])
        self.assertEqual(report["stop_reason"], "frontier_exhausted")

    def test_back_costs_one_move_and_only_returns_to_observed_work(self):
        routes = {"Start": {"a": "First", "b": "Second"}, "First": {}, "Second": {}}
        report = explore(routes, 3, allow_back=True)
        self.assertEqual(report["path"], ["Start", "First", "Start", "Second"])
        self.assertEqual([s["action"] for s in report["steps"]], ["tap:a", "back", "tap:b"])
        self.assertEqual(report["moves"], 3)
        self.assertEqual(len(report["graph"]["edges"]), 2)
        blocked = explore(routes, 3)
        self.assertEqual(blocked["moves"], 1)
        self.assertEqual(blocked["stop_reason"], "no_route")
        self.assertEqual(blocked["frontier"][0]["action"], "tap:b")

    def test_same_screen_can_reveal_a_new_semantic_state(self):
        guest = Guest({"v1": {"next": "v2", "other": "End"}, "v2": {"next": "End"}, "End": {}},
                      names={"v1": "Panel", "v2": "Panel"})
        report = run({"budget": 2, "allowed": {"Panel": ["next", "other"]}}, guest)
        self.assertEqual(guest.actions, ["next", "next"])
        self.assertEqual(report["path"], ["Panel", "Panel", "End"])
        sources = {row["source_fingerprint"] for row in report["graph"]["edges"]}
        self.assertEqual(len(sources), 2)
        self.assertEqual([row["action"] for row in report["frontier"]], ["tap:other"])
        self.assertIn(report["frontier"][0]["fingerprint"], sources)


    def test_reserves_return_cost_before_a_lower_priority_detour(self):
        routes = {"Hub": {"a": "Branch", "b": "Goal"}, "Branch": {"child": "Leaf"},
                  "Goal": {}, "Leaf": {}}
        for budget in (3, 4):
            report = explore(routes, budget, allow_back=True, changed_screens=["Hub"])
            self.assertEqual(report["path"], ["Hub", "Branch", "Hub", "Goal"])
            self.assertEqual([r["action"] for r in report["frontier"]], ["tap:child"])

    def test_avoids_back_when_budget_cannot_buy_the_remaining_tap(self):
        routes = {"Hub": {"a": "Branch", "b": "Goal"}, "Branch": {}, "Goal": {}}
        report = explore(routes, 2, allow_back=True)
        self.assertEqual(report["moves"], 1)
        self.assertEqual(report["stop_reason"], "insufficient_budget")
        self.assertEqual(report["next_move"], {"screen": "Branch", "action": "back"})

    def test_unexpected_back_stops_before_another_tap(self):
        guest = Guest({"Hub": {"a": "Branch", "b": "Goal"}, "Branch": {}, "Goal": {}})
        guest.back = lambda: guest.actions.append("back")
        report = run({"budget": 3, "allowed": {"Hub": ["a", "b"]}, "allow_back": True}, guest)
        self.assertEqual(guest.actions, ["a", "back"])
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["stop_reason"], "unexpected_back")
        self.assertEqual(len(report["graph"]["edges"]), 1)

    def test_changed_ancestor_takes_priority_even_with_budget_for_a_detour(self):
        routes = {"Hub": {"a": "B", "b": "Goal"}, "B": {"c": "C"}, "C": {"d": "D"},
                  "D": {}, "Goal": {}}
        report = explore(routes, 6, allow_back=True, changed_screens=["Hub"])
        self.assertEqual([s["action"] for s in report["steps"]], ["tap:a", "back", "tap:b"])
        self.assertEqual(report["path"], ["Hub", "B", "Hub", "Goal"])
        self.assertEqual([(r["screen"], r["action"]) for r in report["frontier"]], [("B", "tap:c")])
        self.assertEqual(report["stop_reason"], "no_route")

    def test_insufficient_budget_for_changed_branch_keeps_affordable_local_work(self):
        routes = {"Hub": {"a": "B", "b": "Goal"}, "B": {"c": "C"}, "C": {}, "Goal": {}}
        report = explore(routes, 2, allow_back=True, changed_screens=["Hub"])
        self.assertEqual(report["path"], ["Hub", "B", "C"])
        self.assertEqual(report["moves"], 2)
        self.assertEqual([r["action"] for r in report["frontier"]], ["tap:b"])
