import unittest

from scripts.experience.screen_graph import Graph


class GraphTests(unittest.TestCase):
    def test_graph_adds_visible_actions_and_keeps_unknown_actions_unexplored(self):
        graph = Graph()
        graph.observe({"screen": "login", "nodes": [{"testId": "login-guest-cta", "role": "button", "visible": True, "enabled": True, "clickable": True},
                                                         {"testId": "hidden", "role": "button", "visible": False}]})
        self.assertEqual(graph.unexplored("login"), ["tap:login-guest-cta"])
        graph.observe({"screen": "home", "nodes": []})
        graph.transition("login", "tap:login-guest-cta", "home")
        self.assertEqual(graph.unexplored("login"), [])

    def test_graph_never_invents_coordinate_actions_or_accepts_duplicate_targets(self):
        graph = Graph()
        graph.observe({"screen": "home", "nodes": [{"role": "button", "visible": True, "frame": [0, 0, 10, 10]}]})
        self.assertEqual(graph.unexplored("home"), [])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            graph.observe({"screen": "bad", "nodes": [{"testId": "x", "visible": True, "enabled": True, "clickable": True},
                                                           {"testId": "x", "visible": True, "enabled": True, "clickable": True}]})

    def test_graph_rejects_unobserved_transition_and_serializes_stably(self):
        graph = Graph()
        graph.observe({"screen": "login", "nodes": []})
        with self.assertRaisesRegex(ValueError, "unobserved"):
            graph.transition("login", "tap:x", "login")
        self.assertEqual(graph.to_dict()["schema"], 1)

    def test_graph_rejects_nonsemantic_test_ids_and_edge_statuses(self):
        graph = Graph()
        with self.assertRaisesRegex(ValueError, "test ID"):
            graph.observe({"screen": "home", "nodes": [{"testId": 123, "visible": True,
                                                            "enabled": True, "clickable": True}]})
        graph.observe({"screen": "home", "nodes": [{"testId": "button", "visible": True,
                                                        "enabled": True, "clickable": True}]})
        with self.assertRaisesRegex(ValueError, "status"):
            graph.transition("home", "tap:button", "home", status="invented")

    def test_same_screen_states_have_independent_frontiers(self):
        graph = Graph()
        first = graph.observe({"screen": "home", "nodes": [
            {"testId": "open", "role": "button", "visible": True, "enabled": True, "clickable": True},
        ]})
        second = graph.observe({"screen": "home", "nodes": [
            {"testId": "save", "role": "button", "visible": True, "enabled": True, "clickable": True},
        ]})
        graph.observe({"screen": "next", "nodes": []})

        self.assertEqual(graph.unexplored("home", fingerprint=first), ["tap:open"])
        self.assertEqual(graph.unexplored("home", fingerprint=second), ["tap:save"])
        graph.transition("home", "tap:open", "next", source_fingerprint=first)
        self.assertEqual(graph.unexplored("home", fingerprint=first), [])
        self.assertEqual(graph.unexplored("home", fingerprint=second), ["tap:save"])

    def test_fingerprint_transition_must_match_observed_state(self):
        graph = Graph()
        first = graph.observe({"screen": "home", "nodes": [
            {"testId": "open", "role": "button", "visible": True, "enabled": True, "clickable": True},
        ]})
        second = graph.observe({"screen": "home", "nodes": [
            {"testId": "save", "role": "button", "visible": True, "enabled": True, "clickable": True},
        ]})
        graph.observe({"screen": "next", "nodes": []})

        with self.assertRaisesRegex(ValueError, "fingerprint"):
            graph.transition("home", "tap:save", "next", source_fingerprint=first)
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            graph.transition("home", "tap:open", "next", source_fingerprint=second)
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            graph.transition("home", "tap:open", "next", source_fingerprint=first,
                             target_fingerprint="missing")

    def test_legacy_graph_output_and_calls_remain_unchanged(self):
        graph = Graph()
        graph.observe({"screen": "login", "nodes": [
            {"testId": "continue", "role": "button", "visible": True, "enabled": True, "clickable": True},
        ]})
        graph.observe({"screen": "home", "nodes": []})
        graph.transition("login", "tap:continue", "home")

        self.assertEqual(graph.unexplored("login"), [])
        login = next(node for node in graph.to_dict()["nodes"] if node["screen"] == "login")
        self.assertEqual(login["actions"], ["tap:continue"])
        self.assertEqual(graph.to_dict()["edges"][0]["source"], "login")
        self.assertEqual(graph.to_dict()["edges"][0]["destination"], "home")

    def test_implicit_source_must_have_displayed_the_action(self):
        graph = Graph()
        graph.observe({"screen": "panel", "nodes": []})
        second = graph.observe({"screen": "panel", "nodes": [
            {"testId": "save", "visible": True, "enabled": True, "clickable": True},
        ]})
        graph.transition("panel", "tap:save", "panel")
        self.assertEqual(graph.unexplored("panel", fingerprint=second), [])
        self.assertEqual(graph.to_dict()["edges"][0]["source_fingerprint"], second)
