"""Unit tests for H02 reverse response order verification."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "resilience" / "search-order.json"


class RecordingSearchAdapter:
    """Offline recording adapter simulating controlled search barriers."""

    def __init__(
        self,
        *,
        offline_only: bool = True,
        apply_all_replies: bool = False,
        cancel_older: bool = False,
        stale_map_overwrite: bool = False,
        override_final_results: dict[str, list[int | str]] | None = None,
        fail_on: str | None = None,
        fail_exc: Exception | None = None,
        cleanup_result: Any = True,
        cleanup_exc: Exception | None = None,
        session_dir: Path | None = None,
        corrupt_setup_run_id: str | None = None,
    ) -> None:
        self.offline_only = offline_only
        self.apply_all_replies = apply_all_replies
        self.cancel_older = cancel_older
        self.stale_map_overwrite = stale_map_overwrite
        self.override_final_results = override_final_results or {}
        self.fail_on = fail_on
        self.fail_exc = fail_exc or RuntimeError("injected adapter failure")
        self.cleanup_result = cleanup_result
        self.cleanup_exc = cleanup_exc
        self.session_dir = session_dir
        self.corrupt_setup_run_id = corrupt_setup_run_id

        self.calls: list[str] = []
        self.issued_queries: dict[str, dict[str, Any]] = {}
        self.selected_generation = 0
        self.surface_state: dict[str, dict[str, Any]] = {}
        self.max_generation_issued = 0
        self.released_count = 0
        self.final_read_pending = False

    def _maybe_fail(self, hook: str) -> None:
        if self.fail_on == hook:
            raise self.fail_exc

    def setup_session(self, run_id: str, surfaces: list[str]) -> dict[str, Any]:
        self.calls.append("setup_session")
        self._maybe_fail("setup_session")
        if self.session_dir is not None:
            self.session_dir.mkdir(parents=True, exist_ok=True)
            (self.session_dir / "state.json").write_text('{"active": true}\n', encoding="utf-8")
        self.surface_state = {surface: {"result_ids": []} for surface in surfaces}
        return {
            "session_id": f"sess-{run_id}",
            "run_id": self.corrupt_setup_run_id if self.corrupt_setup_run_id is not None else run_id,
            "surfaces": list(surfaces),
        }

    def issue_search(self, session: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
        self.calls.append("issue_search")
        self._maybe_fail("issue_search")
        qid = query["query_id"]
        gen = query["generation"]
        self.issued_queries[qid] = copy.deepcopy(query)
        if gen > self.max_generation_issued:
            self.max_generation_issued = gen
        return {
            "query_id": qid,
            "generation": gen,
            "receipt_id": f"rcpt-{qid}-{gen}",
            "received": True,
        }

    def release_response(
        self,
        session: dict[str, Any],
        query_id: str,
        result_ids: list[int | str],
        *,
        viewport_bounds: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        self.calls.append("release_response")
        self._maybe_fail("release_response")
        query = self.issued_queries[query_id]
        gen = query["generation"]
        self.released_count += 1

        if self.cancel_older and gen < self.max_generation_issued:
            return {
                "query_id": query_id,
                "status": "canceled",
                "delivered": False,
                "canceled": True,
            }

        apply_general = self.apply_all_replies or gen >= self.selected_generation
        if apply_general:
            self.selected_generation = gen
            for surface in session["surfaces"]:
                entry: dict[str, Any] = {"result_ids": list(result_ids)}
                if surface == "map" and viewport_bounds is not None:
                    entry["viewport_bounds"] = copy.deepcopy(viewport_bounds)
                self.surface_state[surface] = entry
        elif self.stale_map_overwrite and "map" in session["surfaces"]:
            entry = {"result_ids": list(result_ids)}
            if viewport_bounds is not None:
                entry["viewport_bounds"] = copy.deepcopy(viewport_bounds)
            self.surface_state["map"] = entry

        return {
            "query_id": query_id,
            "status": "delivered",
            "delivered": True,
            "canceled": False,
        }

    def wait_render_interval(self, session: dict[str, Any], interval_ms: int) -> bool:
        self.calls.append("wait_render_interval")
        self._maybe_fail("wait_render_interval")
        self.final_read_pending = True
        return True

    def read_surfaces(self, session: dict[str, Any], surfaces: list[str]) -> dict[str, Any]:
        self.calls.append("read_surfaces")
        self._maybe_fail("read_surfaces")
        snapshot = {surface: copy.deepcopy(self.surface_state[surface]) for surface in surfaces}
        if self.final_read_pending:
            for surface, ids in self.override_final_results.items():
                if surface in snapshot:
                    snapshot[surface]["result_ids"] = list(ids)
        return {
            "selected_generation": self.selected_generation,
            "surfaces": snapshot,
        }

    def cleanup_session(self, session: dict[str, Any]) -> bool:
        self.calls.append("cleanup_session")
        if self.session_dir is not None and self.session_dir.exists():
            shutil.rmtree(self.session_dir)
        if self.cleanup_exc is not None:
            raise self.cleanup_exc
        return self.cleanup_result


def _base_list_request(
    *,
    run_id: str = "run-h02-list",
    completion_order: list[str] | None = None,
    mode: str = "reverse",
    allow_live_execution: bool = False,
) -> dict[str, Any]:
    return {
        "schema": 1,
        "run_id": run_id,
        "allow_live_execution": allow_live_execution,
        "mode": mode,
        "render_interval_ms": 150,
        "surfaces": ["list"],
        "queries": [
            {"query_id": "A", "generation": 1, "result_ids": [1, 2]},
            {"query_id": "B", "generation": 2, "result_ids": [7, 8]},
        ],
        "completion_order": completion_order if completion_order is not None else ["B", "A"],
    }


def _map_request(*, run_id: str = "run-h02-map") -> dict[str, Any]:
    return {
        "schema": 1,
        "run_id": run_id,
        "mode": "reverse",
        "render_interval_ms": 100,
        "surfaces": ["list", "map"],
        "queries": [
            {
                "query_id": "A",
                "generation": 1,
                "result_ids": [1, 2],
                "viewport_bounds": {"north": 40.0, "south": 39.0, "east": -73.0, "west": -74.0},
            },
            {
                "query_id": "B",
                "generation": 2,
                "result_ids": [7, 8],
                "viewport_bounds": {"north": 38.0, "south": 37.0, "east": -122.0, "west": -123.0},
            },
        ],
        "completion_order": ["B", "A"],
    }


class SearchOrderTest(unittest.TestCase):
    def test_worked_example_passes_and_ignores_stale_response(self) -> None:
        from scripts.search_order import run

        request = _base_list_request()
        adapter = RecordingSearchAdapter()
        report = run(request, adapter)

        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["run_id"], "run-h02-list")
        self.assertEqual(report["mode"], "reverse")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["execution_mode"], "synthetic_adapter")
        self.assertEqual(report["outcome"], "passed")
        self.assertIsNone(report["reason"])
        self.assertEqual(report["search_order"], ["A", "B"])
        self.assertEqual(report["completion_order"], ["B", "A"])
        self.assertEqual(report["expected_generation"], 2)
        self.assertEqual(report["selected_generation"], 2)
        self.assertEqual(report["visible"], [7, 8])
        self.assertEqual(report["stale_ignored"], ["A"])
        self.assertEqual(report["canceled_before_delivery"], [])
        self.assertTrue(report["coverage"]["stale_response_handling_verified"])
        self.assertEqual(report["coverage"]["delivered_stale_queries"], ["A"])
        self.assertEqual(report["coverage"]["canceled_before_delivery"], [])
        self.assertTrue(report["cleanup_verified"])
        self.assertEqual(report["surface_verdicts"]["list"]["status"], "passed")
        self.assertIsNone(report["surface_verdicts"]["list"]["viewport_matched"])
        self.assertEqual(
            adapter.calls,
            [
                "setup_session",
                "issue_search",
                "issue_search",
                "release_response",
                "read_surfaces",
                "release_response",
                "wait_render_interval",
                "read_surfaces",
                "cleanup_session",
            ],
        )

    def test_list_only_requires_no_map_and_linked_map_checks_independently(self) -> None:
        from scripts.search_order import run

        # (a) List-only fixture needs no viewport_bounds or map selectors.
        list_report = run(_base_list_request(), RecordingSearchAdapter())
        self.assertEqual(list_report["outcome"], "passed")
        self.assertEqual(list(list_report["surface_verdicts"].keys()), ["list"])

        # (b) Linked map passes when both list and map retain query B.
        map_pass = run(_map_request(), RecordingSearchAdapter())
        self.assertEqual(map_pass["outcome"], "passed")
        self.assertEqual(map_pass["surface_verdicts"]["list"]["status"], "passed")
        self.assertEqual(map_pass["surface_verdicts"]["map"]["status"], "passed")
        self.assertTrue(map_pass["surface_verdicts"]["map"]["viewport_matched"])

        # (c) Linked map fails when ONLY map reverts to stale query A.
        map_fail = run(_map_request(run_id="run-h02-map-bug"), RecordingSearchAdapter(stale_map_overwrite=True))
        self.assertEqual(map_fail["outcome"], "failed")
        self.assertEqual(map_fail["surface_verdicts"]["list"]["status"], "passed")
        self.assertEqual(map_fail["surface_verdicts"]["list"]["visible_result_ids"], [7, 8])
        self.assertEqual(map_fail["surface_verdicts"]["map"]["status"], "failed")
        self.assertEqual(map_fail["surface_verdicts"]["map"]["reason"], "stale_overwrite")
        self.assertFalse(map_fail["surface_verdicts"]["map"]["viewport_matched"])
        self.assertEqual(map_fail["stale_ignored"], [])
        self.assertFalse(map_fail["coverage"]["stale_response_handling_verified"])

    def test_faulty_client_fails_reverse_order_but_passes_normal_order(self) -> None:
        from scripts.search_order import run

        reverse_report = run(
            _base_list_request(run_id="run-faulty-rev", completion_order=["B", "A"], mode="reverse"),
            RecordingSearchAdapter(apply_all_replies=True),
        )
        self.assertEqual(reverse_report["outcome"], "failed")
        self.assertEqual(reverse_report["visible"], [1, 2])
        self.assertEqual(reverse_report["surface_verdicts"]["list"]["reason"], "stale_overwrite")
        self.assertEqual(reverse_report["stale_ignored"], [])
        self.assertFalse(reverse_report["coverage"]["stale_response_handling_verified"])

        normal_report = run(
            _base_list_request(run_id="run-faulty-norm", completion_order=["A", "B"], mode="normal"),
            RecordingSearchAdapter(apply_all_replies=True),
        )
        self.assertEqual(normal_report["outcome"], "passed")
        self.assertEqual(normal_report["visible"], [7, 8])
        self.assertEqual(normal_report["stale_ignored"], [])
        self.assertFalse(normal_report["coverage"]["stale_response_handling_verified"])
        phases = {
            rec["query_id"]: rec["phase"]
            for rec in normal_report["ordering_evidence"]["delivery_records"]
        }
        self.assertEqual(phases["A"], "delivered_before_latest")
        self.assertEqual(phases["B"], "latest")

    def test_canceled_older_request_reported_separately_from_stale_handling(self) -> None:
        from scripts.search_order import run

        report = run(_base_list_request(run_id="run-cancel"), RecordingSearchAdapter(cancel_older=True))
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["visible"], [7, 8])
        self.assertEqual(report["canceled_before_delivery"], ["A"])
        self.assertEqual(report["stale_ignored"], [])
        self.assertFalse(report["coverage"]["stale_response_handling_verified"])
        self.assertEqual(report["coverage"]["delivered_stale_queries"], [])
        self.assertEqual(report["coverage"]["canceled_before_delivery"], ["A"])

    def test_order_mismatch_fails_equal_element_set(self) -> None:
        from scripts.search_order import run

        report = run(
            _base_list_request(run_id="run-order-mismatch"),
            RecordingSearchAdapter(override_final_results={"list": [8, 7]}),
        )
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["visible"], [8, 7])
        self.assertEqual(report["surface_verdicts"]["list"]["reason"], "order_mismatch")

    def test_adapter_failure_after_setup_cleans_up_and_preserves_sentinel(self) -> None:
        from scripts.search_order import run

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sentinel = root / "sentinel.txt"
            sentinel.write_text("keep-me\n", encoding="utf-8")
            session_dir = root / "session-1"

            adapter = RecordingSearchAdapter(
                fail_on="release_response",
                fail_exc=RuntimeError("boom"),
                session_dir=session_dir,
            )
            report = run(_base_list_request(run_id="run-fail-release"), adapter)

            self.assertEqual(report["outcome"], "inconclusive")
            self.assertEqual(report["reason"], "adapter_error")
            self.assertIsNone(report["visible"])
            self.assertTrue(report["cleanup_verified"])
            self.assertEqual(
                adapter.calls,
                ["setup_session", "issue_search", "issue_search", "release_response", "cleanup_session"],
            )
            self.assertFalse(session_dir.exists())
            self.assertTrue(sentinel.exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me\n")

            # Also verify cleanup returning False marks run inconclusive.
            session_dir_2 = root / "session-2"
            cleanup_false_adapter = RecordingSearchAdapter(
                cleanup_result=False,
                session_dir=session_dir_2,
            )
            report2 = run(_base_list_request(run_id="run-fail-cleanup"), cleanup_false_adapter)
            self.assertEqual(report2["outcome"], "inconclusive")
            self.assertFalse(report2["cleanup_verified"])
            self.assertEqual(report2["cleanup_error"], "cleanup_failed")
            self.assertTrue(sentinel.exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me\n")

    def test_project_independent_synthetic_domain_with_string_ids(self) -> None:
        from scripts.search_order import run

        request = {
            "schema": 1,
            "run_id": "run-catalog-domain",
            "mode": "reverse",
            "render_interval_ms": 50,
            "surfaces": ["catalog"],
            "queries": [
                {"query_id": "q1", "generation": 10, "result_ids": ["sku-10", "sku-11"]},
                {"query_id": "q2", "generation": 20, "result_ids": ["sku-90", "sku-91"]},
            ],
            "completion_order": ["q2", "q1"],
        }
        report = run(request, RecordingSearchAdapter())
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["visible"], ["sku-90", "sku-91"])
        self.assertEqual(report["stale_ignored"], ["q1"])
        self.assertTrue(report["coverage"]["stale_response_handling_verified"])

    def test_live_offline_separation_and_strict_validation(self) -> None:
        from scripts.search_order import run

        req = _base_list_request()
        snapshot = copy.deepcopy(req)
        run(req, RecordingSearchAdapter())
        self.assertEqual(req, snapshot)

        with self.assertRaises(ValueError):
            run(req, RecordingSearchAdapter(offline_only=False), live=False)
        with self.assertRaises(ValueError):
            run(req, RecordingSearchAdapter(offline_only=True), live=True)
        with self.assertRaises(ValueError):
            run(req, RecordingSearchAdapter(offline_only=False), live=True)

        live_ok = run(
            _base_list_request(allow_live_execution=True),
            RecordingSearchAdapter(offline_only=False),
            live=True,
        )
        self.assertEqual(live_ok["live_execution"], "performed")
        self.assertEqual(live_ok["execution_mode"], "live_adapter")

        # Unknown key rejected
        bad_unknown = _base_list_request()
        bad_unknown["extra"] = 1
        with self.assertRaises(ValueError):
            run(bad_unknown, RecordingSearchAdapter())

        # Credential literal rejected
        bad_cred = _base_list_request(run_id="token:abc")
        with self.assertRaises(ValueError):
            run(bad_cred, RecordingSearchAdapter())

        # Non-increasing generation rejected
        bad_gen = _base_list_request()
        bad_gen["queries"][1]["generation"] = 1
        with self.assertRaises(ValueError):
            run(bad_gen, RecordingSearchAdapter())

        # Invalid completion_order rejected
        bad_order = _base_list_request(completion_order=["B", "B"])
        with self.assertRaises(ValueError):
            run(bad_order, RecordingSearchAdapter())

        # Map surface without viewport_bounds rejected
        bad_map = _map_request()
        del bad_map["queries"][0]["viewport_bounds"]
        with self.assertRaises(ValueError):
            run(bad_map, RecordingSearchAdapter())

        # Bool schema rejected
        bad_schema = _base_list_request()
        bad_schema["schema"] = True
        with self.assertRaises(ValueError):
            run(bad_schema, RecordingSearchAdapter())

        # Invalid setup run_id does not trigger cleanup
        bad_setup = RecordingSearchAdapter(corrupt_setup_run_id="wrong-run")
        bad_setup_report = run(_base_list_request(), bad_setup)
        self.assertEqual(bad_setup_report["outcome"], "inconclusive")
        self.assertEqual(bad_setup_report["reason"], "invalid_adapter_response")
        self.assertIsNone(bad_setup_report["cleanup_verified"])
        self.assertEqual(bad_setup.calls, ["setup_session"])

    def test_example_fixture_loads_and_runs_cleanly(self) -> None:
        from scripts.search_order import run

        fixture = json.loads(EXAMPLE_FIXTURE.read_text(encoding="utf-8"))
        report = run(fixture, RecordingSearchAdapter())
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["visible"], [7, 8])
        self.assertEqual(report["stale_ignored"], ["A"])
        self.assertTrue(report["coverage"]["stale_response_handling_verified"])

    def test_mode_completion_order_validation(self) -> None:
        from scripts.search_order import run

        with self.assertRaises(ValueError):
            run(
                _base_list_request(mode="reverse", completion_order=["A", "B"]),
                RecordingSearchAdapter(),
            )

        with self.assertRaises(ValueError):
            run(
                _base_list_request(mode="normal", completion_order=["B", "A"]),
                RecordingSearchAdapter(),
            )

    def test_adapter_value_error_reported_as_adapter_error(self) -> None:
        from scripts.search_order import run

        adapter = RecordingSearchAdapter(
            fail_on="release_response",
            fail_exc=ValueError("socket closed"),
        )
        report = run(_base_list_request(run_id="run-value-err"), adapter)

        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertTrue(report["cleanup_verified"])

    def test_product_failure_preserved_when_cleanup_fails(self) -> None:
        from scripts.search_order import run

        adapter = RecordingSearchAdapter(
            apply_all_replies=True,
            cleanup_result=False,
        )
        report = run(_base_list_request(run_id="run-fail-and-cleanup-fail"), adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "stale_overwrite")
        self.assertFalse(report["cleanup_verified"])
        self.assertEqual(report["cleanup_error"], "cleanup_failed")

    def test_cleanup_exception_marks_inconclusive(self) -> None:
        from scripts.search_order import run

        adapter = RecordingSearchAdapter(cleanup_exc=OSError("busy"))
        report = run(_base_list_request(run_id="run-cleanup-exc"), adapter)

        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "cleanup_failed")
        self.assertFalse(report["cleanup_verified"])
        self.assertEqual(report["cleanup_error"], "cleanup_failed")

    def test_latest_query_canceled_fails_and_cleans_up(self) -> None:
        from scripts.search_order import run

        class CancelLatestAdapter(RecordingSearchAdapter):
            def release_response(
                self,
                session: dict[str, Any],
                query_id: str,
                result_ids: list[int | str],
                *,
                viewport_bounds: dict[str, float] | None = None,
            ) -> dict[str, Any]:
                self.calls.append("release_response")
                query = self.issued_queries[query_id]
                if query["generation"] == self.max_generation_issued:
                    return {
                        "query_id": query_id,
                        "status": "canceled",
                        "delivered": False,
                        "canceled": True,
                    }
                return super().release_response(
                    session, query_id, result_ids, viewport_bounds=viewport_bounds
                )

        adapter = CancelLatestAdapter()
        report = run(_base_list_request(run_id="run-latest-canceled"), adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "latest_query_canceled")
        self.assertTrue(report["cleanup_verified"])

    def test_intermediate_observation_failure_fails_and_cleans_up(self) -> None:
        from scripts.search_order import run

        class DropLatestAdapter(RecordingSearchAdapter):
            def release_response(
                self,
                session: dict[str, Any],
                query_id: str,
                result_ids: list[int | str],
                *,
                viewport_bounds: dict[str, float] | None = None,
            ) -> dict[str, Any]:
                self.calls.append("release_response")
                return {
                    "query_id": query_id,
                    "status": "delivered",
                    "delivered": True,
                    "canceled": False,
                }

        adapter = DropLatestAdapter()
        report = run(_base_list_request(run_id="run-mid-fail"), adapter)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "latest_selection_not_applied")
        self.assertTrue(report["cleanup_verified"])
        self.assertIn("cleanup_session", adapter.calls)


if __name__ == "__main__":
    unittest.main()
