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

