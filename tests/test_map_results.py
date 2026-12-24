"""Unit tests for scripts.map_results (J01)."""

from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import map_evidence, map_results

REPO_ROOT = Path(__file__).resolve().parent.parent


def _base_dataset() -> list[dict[str, object]]:
    return [
        {"id": 11, "lat": 12.0, "lon": 12.0},
        {"id": 12, "lat": 18.0, "lon": 18.0},
        {"id": 15, "lat": 15.0, "lon": 20.0},
        {"id": 21, "lat": 12.0, "lon": 22.0},
        {"id": 22, "lat": 18.0, "lon": 28.0},
    ]


def _region_a() -> dict[str, float]:
    return {"south": 10.0, "north": 20.0, "west": 10.0, "east": 20.0}


def _region_b() -> dict[str, float]:
    return {"south": 10.0, "north": 20.0, "west": 20.0, "east": 30.0}


def _solid_image(width: int, height: int, rgb: tuple[int, int, int]) -> map_evidence.Image:
    return map_evidence.Image(width, height, bytes(rgb) * (width * height))


def _base_request(**overrides: object) -> dict[str, object]:
    req: dict[str, object] = {
        "schema": 1,
        "run_id": "test-map-results",
        "allow_live_execution": False,
        "dataset": _base_dataset(),
        "edge_inclusion": {
            "south": "inclusive",
            "north": "exclusive",
            "west": "exclusive",
            "east": "exclusive",
        },
        "initial_viewport": _region_a(),
        "target_viewport": _region_b(),
        "refresh_mode": "auto",
        "selected_result_id": 21,
    }
    req.update(overrides)
    return req


class RecordingMapAdapter:
    """Strict recording fake for testing MapResultsAdapter interactions."""

    def __init__(
        self,
        *,
        offline_only: bool = True,
        initial_viewport: dict[str, float] | None = None,
        moved: bool = True,
        post_pan_viewport: dict[str, float] | None = None,
        initial_gen: int = 1,
        post_pan_gen: int = 2,
        after_observe_gen: int | None = None,
        pages: list[dict[str, object]] | None = None,
        detail_map: dict[object, object] | None = None,
        tiles_sequence: list[dict[str, object] | None] | None = None,
        refresh_response: dict[str, object] | None = None,
        fail_on: str | None = None,
        close_return: object = True,
    ) -> None:
        self.offline_only = offline_only
        self._initial_viewport = copy.deepcopy(initial_viewport or _region_a())
        self._moved = moved
        self._post_pan_viewport = copy.deepcopy(post_pan_viewport or _region_b())
        self._initial_gen = initial_gen
        self._post_pan_gen = post_pan_gen
        self._after_observe_gen = after_observe_gen
        self._panned = False
        self._pages = copy.deepcopy(
            pages
            if pages is not None
            else [
                {
                    "page": 1,
                    "items": [21, 22],
                    "total_count": 2,
                    "next_page": None,
                    "query_generation": post_pan_gen,
                }
            ]
        )
        self._detail_map = dict(detail_map or {11: 11, 12: 12, 21: 21, 22: 22})
        self._tiles_sequence = list(tiles_sequence) if tiles_sequence is not None else []
        self._refresh_response = copy.deepcopy(refresh_response) if refresh_response is not None else None
        self._fail_on = fail_on
        self._close_return = close_return
        self.calls: list[tuple[str, ...]] = []
        self.closed_handles: list[str] = []
        self.sentinel_alive = True

    def _maybe_fail(self, name: str) -> None:
        if self._fail_on == name:
            raise RuntimeError(f"injected failure in {name}")

    def open_session(self, run_id: str, config: dict[str, object]) -> dict[str, object]:
        self.calls.append(("open_session", run_id))
        self._maybe_fail("open_session")
        return {"run_id": run_id, "session": f"sess-{run_id}"}

    def observe_viewport(self, handle: dict[str, object]) -> dict[str, object]:
        self.calls.append(("observe_viewport", str(handle["run_id"])))
        self._maybe_fail("observe_viewport")
        vp = self._post_pan_viewport if self._panned else self._initial_viewport
        if self._panned:
            gen = self._post_pan_gen if self._after_observe_gen is None else self._after_observe_gen
        else:
            gen = self._initial_gen
        return {**copy.deepcopy(vp), "query_generation": gen}

    def pan_to(self, handle: dict[str, object], target_viewport: dict[str, object]) -> dict[str, object]:
        self.calls.append(("pan_to", str(handle["run_id"])))
        self._maybe_fail("pan_to")
        self._panned = True
        return {
            "moved": self._moved,
            "viewport": copy.deepcopy(self._post_pan_viewport),
            "query_generation": self._post_pan_gen,
        }

    def trigger_refresh(self, handle: dict[str, object], control_id: str) -> dict[str, object]:
        self.calls.append(("trigger_refresh", control_id))
        self._maybe_fail("trigger_refresh")
        if self._refresh_response is not None:
            return copy.deepcopy(self._refresh_response)
        return {
            "refreshed": True,
            "control_id": control_id,
            "query_generation": self._post_pan_gen,
        }

    def list_results(self, handle: dict[str, object], page: int) -> dict[str, object]:
        self.calls.append(("list_results", str(page)))
        self._maybe_fail("list_results")
        for entry in self._pages:
            if entry["page"] == page:
                return copy.deepcopy(entry)
        raise ValueError(f"unexpected page {page}")

    def select_result(self, handle: dict[str, object], result_id: int | str) -> dict[str, object]:
        self.calls.append(("select_result", repr(result_id)))
        self._maybe_fail("select_result")
        return {"detail_id": self._detail_map.get(result_id, "wrong-detail")}

    def capture_tiles(self, handle: dict[str, object]) -> dict[str, object] | None:
        self.calls.append(("capture_tiles", str(handle["run_id"])))
        self._maybe_fail("capture_tiles")
        if not self._tiles_sequence:
            return None
        return self._tiles_sequence.pop(0)

    def close_session(self, handle: dict[str, object]) -> object:
        run_id = str(handle.get("run_id", ""))
        self.calls.append(("close_session", run_id))
        if run_id == "unrelated-sentinel":
            self.sentinel_alive = False
        self.closed_handles.append(run_id)
        if self._fail_on == "close_session":
            raise RuntimeError("injected close failure")
        return self._close_return


class MapResultsTests(unittest.TestCase):
    def test_worked_example_stale_list_matching_count_fails_even_with_tile_diff(self) -> None:
        before_img = _solid_image(40, 40, (10, 20, 30))
        after_img = _solid_image(40, 40, (200, 120, 50))
        adapter = RecordingMapAdapter(
            pages=[
                {
                    "page": 1,
                    "items": [11, 12],
                    "total_count": 2,
                    "next_page": None,
                    "query_generation": 2,
                }
            ],
            tiles_sequence=[
                {"image": before_img},
                {"image": after_img},
            ],
        )
        req = _base_request(
            refresh_mode="button",
            refresh_control_id="search-this-area",
            selected_result_id=11,
        )
        result = map_results.run(req, adapter, live=False)

        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["cleanup"], "ok")
        self.assertEqual(result["expected_before"], [11, 12])
        self.assertEqual(result["expected_after"], [21, 22])
        self.assertEqual(result["displayed"], [11, 12])
        self.assertEqual(result["missing"], [21, 22])
        self.assertEqual(result["stale"], [11, 12])
        self.assertEqual(result["checks"]["movement"], "passed")
        self.assertEqual(result["checks"]["tile_evidence"], "changed")
        self.assertEqual(result["checks"]["list_refresh"], "failed")
        self.assertEqual(result["checks"]["detail_selection"], "passed")
        self.assertEqual(result["tile_changed_ratio"], 1.0)
        self.assertIn(("trigger_refresh", "search-this-area"), adapter.calls)

    def test_shared_boundary_edge_inclusion_inclusive_vs_exclusive(self) -> None:
        dataset = _base_dataset()
        vp_a = _region_a()
        vp_b = _region_b()

        all_inc = {"south": "inclusive", "north": "inclusive", "west": "inclusive", "east": "inclusive"}
        self.assertEqual(map_results.expected_ids_for_viewport(dataset, vp_a, all_inc), [11, 12, 15])
        self.assertEqual(map_results.expected_ids_for_viewport(dataset, vp_b, all_inc), [15, 21, 22])

        half_open = {"south": "inclusive", "north": "exclusive", "west": "inclusive", "east": "exclusive"}
        self.assertEqual(map_results.expected_ids_for_viewport(dataset, vp_a, half_open), [11, 12])
        self.assertEqual(map_results.expected_ids_for_viewport(dataset, vp_b, half_open), [15, 21, 22])

        both_exc = {"south": "inclusive", "north": "exclusive", "west": "exclusive", "east": "exclusive"}
        self.assertEqual(map_results.expected_ids_for_viewport(dataset, vp_a, both_exc), [11, 12])
        self.assertEqual(map_results.expected_ids_for_viewport(dataset, vp_b, both_exc), [21, 22])

    def test_multipage_pagination_reconciliation_passes(self) -> None:
        adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": [21], "total_count": 2, "next_page": 2, "query_generation": 2},
                {"page": 2, "items": [22], "total_count": 2, "next_page": None, "query_generation": 2},
            ]
        )
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["exit_code"], 0)
        self.assertTrue(result["pagination_complete"])
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["stale"], [])
        self.assertEqual(result["checks"]["list_refresh"], "passed")
        self.assertEqual(result["checks"]["tile_evidence"], "not_collected")
        self.assertNotIn("trigger_refresh", [c[0] for c in adapter.calls])

    def test_incomplete_pagination_fails(self) -> None:
        adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": [21], "total_count": 2, "next_page": None, "query_generation": 2},
            ]
        )
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertFalse(result["pagination_complete"])
        self.assertEqual(result["missing"], [22])
        self.assertEqual(result["checks"]["list_refresh"], "failed")

    def test_duplicate_page_number_fails(self) -> None:
        adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": [21], "total_count": 2, "next_page": 1, "query_generation": 2},
            ]
        )
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertFalse(result["pagination_complete"])
        self.assertEqual(result["checks"]["list_refresh"], "failed")

    def test_duplicate_item_id_fails(self) -> None:
        adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": [21, 21, 22], "total_count": 3, "next_page": None, "query_generation": 2},
            ]
        )
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["duplicate_ids"], [21])
        self.assertEqual(result["checks"]["list_refresh"], "failed")

    def test_wrong_detail_selection_fails(self) -> None:
        adapter = RecordingMapAdapter(detail_map={21: 99, 22: 22})
        result = map_results.run(_base_request(selected_result_id=21), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["checks"]["movement"], "passed")
        self.assertEqual(result["checks"]["list_refresh"], "passed")
        self.assertEqual(result["checks"]["detail_selection"], "failed")
        self.assertEqual(result["observed_detail_id"], 99)

    def test_stale_query_generation_fails(self) -> None:
        adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": [21, 22], "total_count": 2, "next_page": None, "query_generation": 1},
            ],
            post_pan_gen=2,
        )
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["checks"]["list_refresh"], "failed")

    def test_project_independence_button_vs_auto_with_string_ids(self) -> None:
        dataset = [
            {"id": "shop-alpha", "lat": 12.0, "lon": 12.0},
            {"id": "shop-beta", "lat": 18.0, "lon": 18.0},
            {"id": "gym-north", "lat": 12.0, "lon": 22.0},
            {"id": "gym-south", "lat": 18.0, "lon": 28.0},
        ]
        # Button-driven with custom control ID.
        btn_adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": ["gym-north", "gym-south"], "total_count": 2, "next_page": None, "query_generation": 2}
            ],
            detail_map={"gym-north": "gym-north"},
        )
        btn_res = map_results.run(
            _base_request(
                dataset=dataset,
                refresh_mode="button",
                refresh_control_id="redo-map-query-v2",
                selected_result_id="gym-north",
            ),
            btn_adapter,
            live=False,
        )
        self.assertEqual(btn_res["outcome"], "passed")
        self.assertIn(("trigger_refresh", "redo-map-query-v2"), btn_adapter.calls)

        # Auto-refreshing with no control ID.
        auto_adapter = RecordingMapAdapter(
            pages=[
                {"page": 1, "items": ["gym-north", "gym-south"], "total_count": 2, "next_page": None, "query_generation": 2}
            ],
            detail_map={"gym-south": "gym-south"},
        )
        auto_res = map_results.run(
            _base_request(
                dataset=dataset,
                refresh_mode="auto",
                selected_result_id="gym-south",
            ),
            auto_adapter,
            live=False,
        )
        self.assertEqual(auto_res["outcome"], "passed")
        self.assertNotIn("trigger_refresh", [c[0] for c in auto_adapter.calls])

    def test_adapter_failure_cleans_up_only_acquired_handle(self) -> None:
        adapter = RecordingMapAdapter(fail_on="list_results")
        result = map_results.run(_base_request(run_id="owned-run"), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "adapter_error")
        self.assertEqual(result["cleanup"], "ok")
        self.assertEqual(adapter.closed_handles, ["owned-run"])
        self.assertTrue(adapter.sentinel_alive)

    def test_non_bool_close_session_fails_cleanup(self) -> None:
        adapter = RecordingMapAdapter(close_return=1)
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["cleanup"], "failed")
        self.assertEqual(result["reason"], "cleanup_failed")

    def test_confirmed_failure_precedes_cleanup_failure(self) -> None:
        adapter = RecordingMapAdapter(fail_on="close_session", detail_map={21: 999})
        result = map_results.run(_base_request(selected_result_id=21), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["cleanup"], "failed")
        self.assertEqual(result["reason"], "detail_selection_failed")

    def test_live_offline_guardrails_block_before_adapter_calls(self) -> None:
        live_adapter = RecordingMapAdapter(offline_only=False)
        with self.assertRaises(ValueError):
            map_results.run(_base_request(allow_live_execution=False), live_adapter, live=False)
        self.assertEqual(live_adapter.calls, [])

        with self.assertRaises(ValueError):
            map_results.run(_base_request(allow_live_execution=False), live_adapter, live=True)
        self.assertEqual(live_adapter.calls, [])

        offline_adapter = RecordingMapAdapter(offline_only=True)
        with self.assertRaises(ValueError):
            map_results.run(_base_request(allow_live_execution=True), offline_adapter, live=True)
        self.assertEqual(offline_adapter.calls, [])

    def test_strict_validation_rejects_bad_inputs(self) -> None:
        adapter = RecordingMapAdapter()

        cases = [
            _base_request(extra_field=True),
            _base_request(schema=True),
            _base_request(schema=2),
            _base_request(refresh_mode="auto", refresh_control_id="should-not-be-here"),
            _base_request(refresh_mode="button"),
            _base_request(target_viewport={"south": 20.0, "north": 10.0, "west": 20.0, "east": 30.0}),
            _base_request(target_viewport={"south": float("nan"), "north": 20.0, "west": 20.0, "east": 30.0}),
            _base_request(dataset=[{"id": True, "lat": 12.0, "lon": 12.0}]),
            _base_request(dataset=[{"id": 11, "lat": 12.0, "lon": 12.0}, {"id": 11, "lat": 13.0, "lon": 13.0}]),
            _base_request(run_id="ghp_1234567890abcdef"),
            _base_request(api_token="sk-secret"),
        ]
        for bad in cases:
            with self.assertRaises(ValueError, msg=f"should reject {bad}"):
                map_results.run(bad, adapter, live=False)
        self.assertEqual(adapter.calls, [])

    def test_cli_exit_codes_and_file_safety(self) -> None:
        pass_fixture = REPO_ROOT / "examples" / "native" / "map-results-pass.json"
        stale_fixture = REPO_ROOT / "examples" / "native" / "map-results-stale.json"

        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network blocked")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess blocked")),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = map_results.main([str(pass_fixture)])
            self.assertEqual(code, 0)
            parsed = json.loads(out.getvalue())
            self.assertEqual(parsed["outcome"], "passed")
            self.assertEqual(parsed["missing"], [])
            self.assertEqual(parsed["stale"], [])

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = map_results.main([str(stale_fixture)])
            self.assertEqual(code, 1)
            parsed = json.loads(out.getvalue())
            self.assertEqual(parsed["outcome"], "failed")
            self.assertEqual(parsed["missing"], [21, 22])
            self.assertEqual(parsed["stale"], [11, 12])

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            real = tmp / "real.json"
            real.write_text(pass_fixture.read_text(encoding="utf-8"), encoding="utf-8")

            # Direct symlink rejected
            link = tmp / "link.json"
            link.symlink_to(real)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(map_results.main([str(link)]), 2)

            # Symlinked ancestor rejected
            real_dir = tmp / "real_dir"
            real_dir.mkdir()
            nested = real_dir / "cfg.json"
            nested.write_text(pass_fixture.read_text(encoding="utf-8"), encoding="utf-8")
            dir_link = tmp / "dir_link"
            dir_link.symlink_to(real_dir)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(map_results.main([str(dir_link / "cfg.json")]), 2)

            # Oversize file rejected
            big = tmp / "big.json"
            big.write_bytes(b" " * (map_results.MAX_CONFIG_BYTES + 1))
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(map_results.main([str(big)]), 2)

            # Secret literal rejected without leaking it to stderr
            secret_file = tmp / "secret.json"
            secret_val = "ghp_SUPERSECRETVALUE1234567890"
            secret_file.write_text(json.dumps({"schema": 1, "run_id": secret_val}), encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(map_results.main([str(secret_file)]), 2)
            self.assertNotIn(secret_val, err.getvalue())

    def test_trigger_refresh_false_missing_or_non_bool_fails_closed(self) -> None:
        req = _base_request(
            refresh_mode="button",
            refresh_control_id="search-this-area",
            selected_result_id=21,
        )

        # refreshed: False -> list_refresh fails, outcome == failed
        false_adapter = RecordingMapAdapter(refresh_response={"refreshed": False, "query_generation": 2})
        false_res = map_results.run(req, false_adapter, live=False)
        self.assertEqual(false_res["outcome"], "failed")
        self.assertEqual(false_res["checks"]["list_refresh"], "failed")
        self.assertIs(false_res["refresh_completed"], False)
        self.assertEqual(false_res["reason"], "list_refresh_failed")

        # missing refreshed -> adapter_error
        missing_adapter = RecordingMapAdapter(refresh_response={})
        missing_res = map_results.run(req, missing_adapter, live=False)
        self.assertEqual(missing_res["outcome"], "failed")
        self.assertEqual(missing_res["reason"], "adapter_error")

        # non-bool refreshed -> adapter_error
        non_bool_adapter = RecordingMapAdapter(refresh_response={"refreshed": "yes"})
        non_bool_res = map_results.run(req, non_bool_adapter, live=False)
        self.assertEqual(non_bool_res["outcome"], "failed")
        self.assertEqual(non_bool_res["reason"], "adapter_error")

    def test_load_json_file_and_cli_reject_nan_and_infinity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            for label, content in [
                ("nan", '{"schema": 1, "x": NaN}'),
                ("inf", '{"schema": 1, "x": Infinity}'),
                ("neginf", '{"schema": 1, "x": -Infinity}'),
            ]:
                cfg = tmp / f"{label}.json"
                cfg.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "invalid JSON input", msg=label):
                    map_results._load_json_file(cfg)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(map_results.main([str(cfg)]), 2, msg=label)

    def test_empty_post_pan_viewport_marks_detail_selection_not_applicable(self) -> None:
        empty_vp = {"south": 30.0, "north": 40.0, "west": 30.0, "east": 40.0}
        adapter = RecordingMapAdapter(
            post_pan_viewport=empty_vp,
            pages=[
                {
                    "page": 1,
                    "items": [],
                    "total_count": 0,
                    "next_page": None,
                    "query_generation": 2,
                }
            ],
        )
        req = _base_request(
            target_viewport=empty_vp,
            selected_result_id=None,
        )
        result = map_results.run(req, adapter, live=False)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["expected_after"], [])
        self.assertEqual(result["displayed"], [])
        self.assertEqual(result["checks"]["detail_selection"], "not_applicable")
        self.assertNotIn("select_result", [c[0] for c in adapter.calls])

    def test_trigger_refresh_regressing_query_generation_fails_closed(self) -> None:
        req = _base_request(
            refresh_mode="button",
            refresh_control_id="search-this-area",
            selected_result_id=21,
        )

        class RegressingRefreshAdapter(RecordingMapAdapter):
            def observe_viewport(self, handle: dict[str, object]) -> dict[str, object]:
                self.calls.append(("observe_viewport", str(handle["run_id"])))
                if not self._panned:
                    return {**copy.deepcopy(self._initial_viewport), "query_generation": 1}
                return {**copy.deepcopy(self._post_pan_viewport), "query_generation": 1}

        adapter = RegressingRefreshAdapter(
            initial_gen=1,
            post_pan_gen=2,
            refresh_response={"refreshed": True, "query_generation": 1},
            pages=[
                {
                    "page": 1,
                    "items": [21, 22],
                    "total_count": 2,
                    "next_page": None,
                    "query_generation": 1,
                }
            ],
        )
        result = map_results.run(req, adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["query_generation"], 2)
        self.assertEqual(result["results_query_generation"], 1)
        self.assertIs(result["refresh_completed"], False)
        self.assertEqual(result["checks"]["list_refresh"], "failed")
        self.assertEqual(result["reason"], "list_refresh_failed")

    def test_trigger_refresh_below_initial_generation_fails_even_when_pan_regressed(self) -> None:
        req = _base_request()
        req["refresh_mode"] = "button"
        req["refresh_control_id"] = "btn_search_area"
        adapter = RecordingMapAdapter(
            initial_gen=5,
            post_pan_gen=3,
            after_observe_gen=5,
            refresh_response={"refreshed": True, "query_generation": 4},
            pages=[
                {
                    "page": 1,
                    "items": [21, 22],
                    "total_count": 2,
                    "next_page": None,
                    "query_generation": 5,
                }
            ],
        )
        result = map_results.run(req, adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertIs(result["refresh_completed"], False)
        self.assertEqual(result["query_generation"], 5)
        self.assertEqual(result["checks"]["list_refresh"], "failed")
        self.assertEqual(result["reason"], "list_refresh_failed")

    def test_non_contiguous_next_page_jump_fails_pagination(self) -> None:
        adapter = RecordingMapAdapter(
            pages=[
                {
                    "page": 1,
                    "items": [21],
                    "total_count": 2,
                    "next_page": 3,
                    "query_generation": 2,
                },
                {
                    "page": 3,
                    "items": [22],
                    "total_count": 2,
                    "next_page": None,
                    "query_generation": 2,
                },
            ]
        )
        result = map_results.run(_base_request(), adapter, live=False)
        self.assertEqual(result["outcome"], "failed")
        self.assertFalse(result["pagination_complete"])
        self.assertEqual(result["checks"]["list_refresh"], "failed")
        self.assertEqual(result["reason"], "list_refresh_failed")
        self.assertNotIn(("list_results", "3"), adapter.calls)

    def test_cli_sanitizes_unknown_keys_and_errors_to_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            unknown_key = "PRIVATE_LEAKED_KEY_98765"
            cfg = tmp / "unknown.json"
            cfg.write_text(json.dumps({"schema": 1, unknown_key: "val"}), encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = map_results.main([str(cfg)])
            self.assertEqual(code, 2)
            raw_err = err.getvalue()
            self.assertNotIn(unknown_key, raw_err)
            parsed = json.loads(raw_err)
            self.assertEqual(
                parsed,
                {
                    "schema": 1,
                    "status": "failed",
                    "error": "invalid map-results request",
                },
            )


if __name__ == "__main__":
    unittest.main()
