import unittest
from pathlib import Path

from scripts.experience.observer_lineage import evaluate
from scripts.suite_io import decode, read
from tests.fixtures.experience.checks import repeat

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class ObserverLineageTests(unittest.TestCase):
    def test_worked_example_shared_cache_collapses_and_store_reader_adds_second_root(self):
        report = evaluate({
            "schema": 1,
            "assertion_id": "persistence",
            "required_independent_roots": 2,
            "registry": {
                "ui_label": {"family": "ui_cache", "approved": True},
                "debug_logger": {"family": "ui_cache", "approved": True},
                "store_reader": {"family": "persisted_db", "approved": True},
            },
            "observations": [
                {"id": "label", "producer": "ui_label", "origin": "cache7", "revision": 2},
                {"id": "debugLog", "producer": "debug_logger", "origin": "cache7", "revision": 2},
                {"id": "storeReader", "producer": "store_reader", "origin": "store", "revision": 2},
            ],
        })
        self.assertEqual(report["independent_roots"], 2)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["unresolved_provenance"], [])
        self.assertEqual(report["missing_origins"], [])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_failure_case_toast_and_log_from_same_cache_fail_when_database_required(self):
        fixture = decode(read(EXAMPLES / "outcomes" / "observer-lineage-shared-cache.json"))
        report = evaluate(fixture)
        self.assertEqual(report["independent_roots"], 1)
        self.assertEqual(report["missing_origins"], ["persisted_db"])
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["witness_groups"][0]["witnesses"], ["debug_log", "toast"])

    def test_rejects_cycles_and_unknown_parents_and_flags_unapproved_producers(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            evaluate({
                "schema": 1,
                "registry": {"p": {"family": "f", "approved": True}},
                "lineage_edges": {"a": ["b"], "b": ["a"]},
                "observations": [{"id": "o1", "producer": "p", "origin": "a", "parents": ["a"]}],
            })

        with self.assertRaisesRegex(ValueError, "unknown parent"):
            evaluate({
                "schema": 1,
                "registry": {"p": {"family": "f", "approved": True}},
                "observations": [{"id": "o1", "producer": "p", "origin": "root1", "parents": ["missing_node"]}],
            })

        unapproved = evaluate({
            "schema": 1,
            "required_independent_roots": 2,
            "registry": {"p1": {"family": "ui_cache", "approved": True}},
            "observations": [
                {"id": "o1", "producer": "p1", "origin": "cache1"},
                {"id": "o2", "producer": "rogue_reader", "origin": "db1"},
            ],
        })
        self.assertEqual(unapproved["independent_roots"], 1)
        self.assertEqual(unapproved["unresolved_provenance"], ["o2"])
        self.assertEqual(unapproved["outcome"], "inconclusive")

    def test_project_independence_custom_producers_and_multi_hop_dag(self):
        report = evaluate({
            "schema": 1,
            "assertion_id": "queue.ack",
            "required_independent_roots": 2,
            "required_families": ["client_view", "broker_wal"],
            "registry": {
                "badge_probe": {"family": "client_view", "approved": True},
                "trace_tap": {"family": "client_view", "approved": True},
                "wal_scanner": {"family": "broker_wal", "approved": True},
            },
            "lineage_edges": {
                "panel_model": ["mem_buf"],
                "trace_ring": ["mem_buf"],
                "mem_buf": [],
                "wal_segment": [],
            },
            "observations": [
                {"id": "w1", "producer": "badge_probe", "origin": "mem_buf", "parents": ["panel_model"], "transport": "ipc"},
                {"id": "w2", "producer": "trace_tap", "origin": "mem_buf", "parents": ["trace_ring"], "transport": "http"},
                {"id": "w3", "producer": "wal_scanner", "origin": "wal_segment", "parents": ["wal_segment"], "transport": "file"},
            ],
        })
        self.assertEqual(report["independent_roots"], 2)
        self.assertEqual(report["outcome"], "passed")
        # Transport differences alone never split shared-ancestor witnesses.
        grouped = {tuple(g["roots"]): g["witnesses"] for g in report["witness_groups"]}
        self.assertEqual(grouped[("mem_buf",)], ["w1", "w2"])
        self.assertEqual(grouped[("wal_segment",)], ["w3"])

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self):
        fixture = decode(read(EXAMPLES / "outcomes" / "observer-lineage-shared-cache.json"))
        repeat(self, "observer-lineage", fixture, evaluate, 1)

        passing = dict(fixture)
        passing["observations"] = list(fixture["observations"]) + [
            {"id": "db_read", "producer": "store_reader", "origin": "store_ro", "revision": 2}
        ]
        repeat(self, "observer-lineage", passing, evaluate, 0)

    def test_origin_enforcement_unapproved_ancestors_composite_join_and_deep_chain(self):
        # Empty parents cannot detach observations from their declared shared origin.
        empty_parents = evaluate({
            "schema": 1,
            "required_independent_roots": 2,
            "registry": {
                "ui_label": {"family": "ui_cache", "approved": True},
                "console_log": {"family": "ui_cache", "approved": True},
            },
            "observations": [
                {"id": "toast", "producer": "ui_label", "origin": "cache7", "parents": []},
                {"id": "debug_log", "producer": "console_log", "origin": "cache7", "parents": []},
            ],
        })
        self.assertEqual(empty_parents["independent_roots"], 1)
        self.assertEqual(empty_parents["outcome"], "failed")

        # Declared origin unreachable from explicit parents must be rejected.
        with self.assertRaisesRegex(ValueError, "not reachable"):
            evaluate({
                "schema": 1,
                "registry": {"p": {"family": "f", "approved": True}},
                "lineage_edges": {"other": []},
                "observations": [
                    {"id": "o1", "producer": "p", "origin": "cache7", "parents": ["other"]},
                ],
            })

        # Approved observation descending from an unapproved observation is quarantined.
        tainted = evaluate({
            "schema": 1,
            "required_independent_roots": 2,
            "registry": {
                "ui_label": {"family": "ui_cache", "approved": True},
                "store_reader": {"family": "persisted_db", "approved": True},
            },
            "observations": [
                {"id": "toast", "producer": "ui_label", "origin": "cache7"},
                {"id": "rogue_obs", "producer": "rogue", "origin": "rogue_cache"},
                {"id": "derived_db", "producer": "store_reader", "origin": "rogue_cache", "parents": ["rogue_obs"]},
            ],
        })
        self.assertEqual(tainted["independent_roots"], 1)
        self.assertEqual(tainted["unresolved_provenance"], ["derived_db", "rogue_obs"])
        self.assertEqual(tainted["outcome"], "inconclusive")

        # Multi-parent composite witness does not collapse two disjoint independent roots.
        composite = evaluate({
            "schema": 1,
            "required_independent_roots": 2,
            "registry": {
                "ui_label": {"family": "ui_cache", "approved": True},
                "store_reader": {"family": "persisted_db", "approved": True},
                "correlator": {"family": "composite", "approved": True},
            },
            "observations": [
                {"id": "toast", "producer": "ui_label", "origin": "cache7"},
                {"id": "db_read", "producer": "store_reader", "origin": "store_ro"},
                {"id": "joined", "producer": "correlator", "origin": "store_ro", "parents": ["toast", "db_read"]},
            ],
        })
        self.assertEqual(composite["independent_roots"], 2)
        self.assertEqual(composite["outcome"], "passed")

        # Deep 1200-hop lineage chain succeeds iteratively without RecursionError.
        edges = {f"n{i}": [f"n{i - 1}"] for i in range(1, 1200)}
        edges["n0"] = []
        deep = evaluate({
            "schema": 1,
            "required_independent_roots": 1,
            "registry": {"p": {"family": "f", "approved": True}},
            "lineage_edges": edges,
            "observations": [{"id": "leaf", "producer": "p", "origin": "n0", "parents": ["n1199"]}],
        })
        self.assertEqual(deep["independent_roots"], 1)
        self.assertEqual(deep["outcome"], "passed")

        # 1200 independent singleton roots count cleanly in O(n) without RecursionError.
        wide = evaluate({
            "schema": 1,
            "required_independent_roots": 1200,
            "registry": {"p": {"family": "f", "approved": True}},
            "observations": [
                {"id": f"obs_{i}", "producer": "p", "origin": f"root_{i}"}
                for i in range(1200)
            ],
        })
        self.assertEqual(wide["independent_roots"], 1200)
        self.assertEqual(wide["outcome"], "passed")
