"""Unit tests for U04 localization clipping detection."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

from scripts import clipping

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "accessibility" / "clipping.json"


class RecordingClippingAdapter:
    """Test double that records every adapter invocation and supports fault injection."""

    offline_only: bool = True

    def __init__(
        self,
        measurements: dict[str, list[dict]],
        *,
        fail_after: str | None = None,
        fail_exc: Exception | None = None,
        settle_on_pass2: bool = True,
        release_return: object = True,
        crop_ref_override: object = None,
        live_capable: bool = False,
    ) -> None:
        self.offline_only = not live_capable
        self._measurements = copy.deepcopy(measurements)
        self._fail_after = fail_after
        self._fail_exc = fail_exc or RuntimeError("injected adapter failure")
        self._settle_on_pass2 = settle_on_pass2
        self._release_return = release_return
        self._crop_ref_override = crop_ref_override
        self.calls: list[tuple] = []
        self.released_handles: list[dict] = []

    def acquire_session(self, config: dict) -> dict:
        self.calls.append(("acquire_session", config["run_id"]))
        if self._fail_after == "acquire_session":
            raise self._fail_exc
        return {"run_id": config["run_id"], "session": f"rec-{config['run_id']}"}

    def configure_viewport(self, handle: dict, config: dict) -> dict:
        self.calls.append(("configure_viewport", config["id"]))
        if self._fail_after == "configure_viewport":
            raise self._fail_exc
        return {"configured": True, "id": config["id"]}

    def render_and_measure(self, handle: dict, config: dict, pass_index: int) -> dict:
        self.calls.append(("render_and_measure", config["id"], pass_index))
        if self._fail_after == f"render_and_measure_{pass_index}":
            raise self._fail_exc
        settled = (pass_index == 2 and self._settle_on_pass2)
        return {
            "settled": settled,
            "pass_index": pass_index,
            "unit": config.get("unit", "dp"),
            "density": config.get("density", 1.0),
            "controls": copy.deepcopy(self._measurements[config["id"]]),
        }

    def capture_crop_ref(
        self, handle: dict, config: dict, control_id: str, bounds: dict
    ) -> str | dict | None:
        self.calls.append(("capture_crop_ref", config["id"], control_id))
        if self._fail_after == "capture_crop_ref":
            raise self._fail_exc
        if self._crop_ref_override is not None:
            return self._crop_ref_override
        return f"crops/{config['id']}/{control_id}.png"

    def release_session(self, handle: dict) -> bool:
        self.calls.append(("release_session", handle.get("run_id")))
        self.released_handles.append(copy.deepcopy(handle))
        if self._fail_after == "release_session":
            raise self._fail_exc
        return self._release_return  # type: ignore[return-value]


def _base_request(
    *,
    run_id: str = "clip-test",
    configurations: list[dict] | None = None,
    controls: list[dict] | None = None,
    unit: str = "dp",
    allow_live: bool = False,
) -> dict:
    return {
        "schema": 1,
        "run_id": run_id,
        "allow_live": allow_live,
        "unit": unit,
        "configurations": configurations
        or [
            {
                "locale": "en-US",
                "font_scale": 1.0,
                "width": 320,
                "height": 640,
                "density": 1.0,
            }
        ],
        "controls": controls
        or [
            {
                "control_id": "primary_action",
                "role": "primary_action",
                "expected_text": "Save and continue",
                "accessibility_label": "Save and continue",
                "allowed_truncation": False,
                "wrap": False,
                "max_lines": 1,
            }
        ],
    }


class TestClipping(unittest.TestCase):
    def test_worked_example_clipped_and_overflow(self) -> None:
        given = {
            "label_width": 180,
            "available_width": 150,
            "allowed_truncation": False,
            "wrap": False,
        }
        request = _base_request(
            run_id="worked-example",
            controls=[
                {
                    "control_id": "action_label",
                    "expected_text": "Proceed to confirmation",
                    "accessibility_label": "Proceed to confirmation",
                    "allowed_truncation": given["allowed_truncation"],
                    "wrap": given["wrap"],
                    "max_lines": 1,
                }
            ],
        )
        cfg_id = "en-US-1.0-320x640"
        adapter = RecordingClippingAdapter(
            {
                cfg_id: [
                    {
                        "control_id": "action_label",
                        "label_width": given["label_width"],
                        "available_width": given["available_width"],
                        "line_count": 1,
                        "ellipsized": False,
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "clipping_detected")
        self.assertIs(report["clipped"], True)
        self.assertEqual(report["overflow"], 30)
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(len(report["findings"]), 1)
        finding = report["findings"][0]
        self.assertEqual(finding["control_id"], "action_label")
        self.assertEqual(finding["clipped_edges"], ["right"])
        self.assertEqual(finding["overflow"], 30)

    def test_portuguese_clips_narrow_passes_wide_and_two_render_passes(self) -> None:
        request = _base_request(
            run_id="pt-br-matrix",
            configurations=[
                {
                    "locale": "pt-BR",
                    "font_scale": 1.0,
                    "width": 320,
                    "height": 640,
                    "density": 2.0,
                },
                {
                    "locale": "pt-BR",
                    "font_scale": 1.0,
                    "width": 480,
                    "height": 800,
                    "density": 2.0,
                },
            ],
            controls=[
                {
                    "control_id": "cta_checkout",
                    "role": "primary_action",
                    "expected_text": {"pt-BR": "Finalizar compra agora"},
                    "accessibility_label": {"pt-BR": "Finalizar compra agora"},
                    "allowed_truncation": False,
                    "wrap": False,
                    "max_lines": 1,
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "pt-BR-1.0-320x640": [
                    {
                        "control_id": "cta_checkout",
                        "rendered_text": "Finalizar compr...",
                        "line_count": 1,
                        "ellipsized": True,
                        "bounds": {"x": 16, "y": 500, "width": 190, "height": 24, "unit": "dp"},
                        "ancestors": [
                            {
                                "id": "cta_container",
                                "clips_children": True,
                                "bounds": {"x": 16, "y": 492, "width": 150, "height": 40, "unit": "dp"},
                            }
                        ],
                    }
                ],
                "pt-BR-1.0-480x800": [
                    {
                        "control_id": "cta_checkout",
                        "rendered_text": "Finalizar compra agora",
                        "line_count": 1,
                        "ellipsized": False,
                        "bounds": {"x": 24, "y": 600, "width": 190, "height": 24, "unit": "dp"},
                        "ancestors": [
                            {
                                "id": "cta_container",
                                "clips_children": True,
                                "bounds": {"x": 24, "y": 592, "width": 432, "height": 40, "unit": "dp"},
                            }
                        ],
                    }
                ],
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(len(report["findings"]), 1)
        finding = report["findings"][0]
        self.assertEqual(finding["locale"], "pt-BR")
        self.assertEqual(finding["width"], 320)
        self.assertEqual(finding["font_scale"], 1.0)
        self.assertEqual(finding["control_id"], "cta_checkout")
        self.assertEqual(finding["clipped_edges"], ["right"])
        self.assertEqual(finding["overflow"], 40)
        self.assertEqual(finding["crop_ref"], "crops/pt-BR-1.0-320x640/cta_checkout.png")

        # Verify 2 render passes per configuration (initial + post-settle).
        render_calls = [c for c in adapter.calls if c[0] == "render_and_measure"]
        self.assertEqual(
            render_calls,
            [
                ("render_and_measure", "pt-BR-1.0-320x640", 1),
                ("render_and_measure", "pt-BR-1.0-320x640", 2),
                ("render_and_measure", "pt-BR-1.0-480x800", 1),
                ("render_and_measure", "pt-BR-1.0-480x800", 2),
            ],
        )

    def test_full_accessibility_label_does_not_mask_ellipsized_primary_action(self) -> None:
        request = _base_request(
            run_id="a11y-no-mask",
            controls=[
                {
                    "control_id": "primary_save",
                    "role": "primary_action",
                    "expected_text": "Save changes immediately",
                    "accessibility_label": "Save changes immediately",
                    "allowed_truncation": False,
                    "wrap": False,
                    "max_lines": 1,
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-320x640": [
                    {
                        "control_id": "primary_save",
                        "rendered_text": "Save changes...",
                        "accessibility_label": "Save changes immediately",
                        "line_count": 1,
                        "ellipsized": True,
                        "bounds": {"x": 16, "y": 40, "width": 120, "height": 20, "unit": "dp"},
                        "ancestors": [
                            {
                                "id": "button",
                                "clips_children": True,
                                "bounds": {"x": 16, "y": 32, "width": 150, "height": 36, "unit": "dp"},
                            }
                        ],
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "clipping_detected")
        self.assertEqual(len(report["findings"]), 1)
        finding = report["findings"][0]
        self.assertEqual(finding["status"], "failed")
        self.assertIs(finding["ellipsized"], True)
        self.assertEqual(finding["accessibility_label"], "Save changes immediately")
        self.assertEqual(finding["rendered_text"], "Save changes...")

    def test_exempt_secondary_label_stays_visible_and_does_not_fail(self) -> None:
        request = _base_request(
            run_id="exempt-secondary",
            controls=[
                {
                    "control_id": "secondary_caption",
                    "role": "secondary_label",
                    "expected_text": "Optional shipping details",
                    "accessibility_label": "Optional shipping details",
                    "allowed_truncation": True,
                    "wrap": False,
                    "max_lines": 1,
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-320x640": [
                    {
                        "control_id": "secondary_caption",
                        "rendered_text": "Optional ship...",
                        "line_count": 1,
                        "ellipsized": True,
                        "bounds": {"x": 16, "y": 80, "width": 180, "height": 20, "unit": "dp"},
                        "ancestors": [
                            {
                                "id": "caption_box",
                                "clips_children": True,
                                "bounds": {"x": 16, "y": 76, "width": 120, "height": 28, "unit": "dp"},
                            }
                        ],
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "passed")
        self.assertIsNone(report["reason"])
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["findings"], [])
        self.assertEqual(len(report["exemptions"]), 1)
        exempt = report["exemptions"][0]
        self.assertEqual(exempt["control_id"], "secondary_caption")
        self.assertEqual(exempt["status"], "exempt")
        self.assertIs(exempt["clipped"], True)
        self.assertEqual(exempt["overflow"], 60)

    def test_unit_conversion_px_and_dp_plus_multi_ancestor_clipping(self) -> None:
        # Config density = 2.0 px/dp.
        # Child in px: x=20px (10dp), y=40px (20dp), w=360px (180dp), h=80px (40dp) -> right=190dp, bottom=60dp.
        # Ancestor 1 (clips_children=False): should be ignored.
        # Ancestor 2 (clips_children=True, dp): x=16dp, y=20dp, w=200dp, h=30dp -> left=16dp, right=216dp, bottom=50dp.
        # Ancestor 3 (clips_children=True, px): x=0px (0dp), y=0px (0dp), w=320px (160dp), h=200px (100dp) -> right=160dp.
        # Expected clipped edges: left (6dp), right (30dp), bottom (10dp). Max overflow = 30dp.
        request = _base_request(
            run_id="unit-multi-ancestor",
            configurations=[
                {
                    "locale": "en-US",
                    "font_scale": 1.0,
                    "width": 360,
                    "height": 640,
                    "density": 2.0,
                }
            ],
            unit="dp",
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-360x640": [
                    {
                        "control_id": "primary_action",
                        "line_count": 1,
                        "ellipsized": False,
                        "bounds": {"x": 20, "y": 40, "width": 360, "height": 80, "unit": "px"},
                        "ancestors": [
                            {
                                "id": "non_clipping_wrapper",
                                "clips_children": False,
                                "bounds": {"x": 50, "y": 50, "width": 10, "height": 10, "unit": "dp"},
                            },
                            {
                                "id": "scroll_card",
                                "clips_children": True,
                                "bounds": {"x": 16, "y": 20, "width": 200, "height": 30, "unit": "dp"},
                            },
                            {
                                "id": "screen_root",
                                "clips_children": True,
                                "bounds": {"x": 0, "y": 0, "width": 320, "height": 200, "unit": "px"},
                            },
                        ],
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        finding = report["findings"][0]
        self.assertEqual(finding["clipped_edges"], ["bottom", "left", "right"])
        self.assertAlmostEqual(finding["overflow_by_edge"]["left"], 6.0)
        self.assertAlmostEqual(finding["overflow_by_edge"]["right"], 30.0)
        self.assertAlmostEqual(finding["overflow_by_edge"]["bottom"], 10.0)
        self.assertAlmostEqual(finding["overflow_by_edge"]["top"], 0.0)
        self.assertAlmostEqual(finding["overflow"], 30.0)

    def test_unsettled_second_render_fails_closed(self) -> None:
        request = _base_request(run_id="unsettled-pass")
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-320x640": [
                    {
                        "control_id": "primary_action",
                        "label_width": 100,
                        "available_width": 150,
                        "line_count": 1,
                        "ellipsized": False,
                    }
                ]
            },
            settle_on_pass2=False,
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "layout_not_settled")
        self.assertEqual(report["cleanup"], "ok")

    def test_adapter_failure_cleans_up_acquired_handle_only_and_preserves_sentinel(self) -> None:
        sentinel = {"run_id": "unrelated-sentinel", "alive": True}
        request = _base_request(run_id="fault-injection")
        adapter = RecordingClippingAdapter(
            {"en-US-1.0-320x640": []},
            fail_after="render_and_measure_2",
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(
            adapter.calls,
            [
                ("acquire_session", "fault-injection"),
                ("configure_viewport", "en-US-1.0-320x640"),
                ("render_and_measure", "en-US-1.0-320x640", 1),
                ("render_and_measure", "en-US-1.0-320x640", 2),
                ("release_session", "fault-injection"),
            ],
        )
        self.assertEqual(
            [h["run_id"] for h in adapter.released_handles],
            ["fault-injection"],
        )
        self.assertTrue(sentinel["alive"])

    def test_acquire_failure_skips_cleanup(self) -> None:
        request = _base_request(run_id="acquire-fail")
        adapter = RecordingClippingAdapter({}, fail_after="acquire_session")
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["cleanup"], "skipped")
        self.assertEqual(adapter.calls, [("acquire_session", "acquire-fail")])
        self.assertEqual(adapter.released_handles, [])

    def test_live_and_offline_guardrails_block_before_any_adapter_call(self) -> None:
        request_no_live = _base_request(run_id="guard-1", allow_live=False)
        live_adapter = RecordingClippingAdapter({}, live_capable=True)
        with self.assertRaises(ValueError):
            clipping.run(request_no_live, live_adapter, live=True)
        self.assertEqual(live_adapter.calls, [])

        request_allow_live = _base_request(run_id="guard-2", allow_live=True)
        offline_adapter = RecordingClippingAdapter({}, live_capable=False)
        with self.assertRaises(ValueError):
            clipping.run(request_allow_live, offline_adapter, live=True)
        self.assertEqual(offline_adapter.calls, [])

        with self.assertRaises(ValueError):
            clipping.run(request_no_live, live_adapter, live=False)
        self.assertEqual(live_adapter.calls, [])

    def test_project_independence_arbitrary_locales_and_controls(self) -> None:
        request = _base_request(
            run_id="other-product",
            configurations=[
                {
                    "locale": "de-DE",
                    "font_scale": 1.25,
                    "width": 320,
                    "height": 640,
                    "density": 1.0,
                },
                {
                    "locale": "ja-JP",
                    "font_scale": 1.0,
                    "width": 320,
                    "height": 640,
                    "density": 1.0,
                },
            ],
            controls=[
                {
                    "control_id": "widget_submit_order",
                    "expected_text": {
                        "de-DE": "Zahlungspflichtig bestellen",
                        "ja-JP": "注文を確定する",
                    },
                    "allowed_truncation": False,
                    "wrap": True,
                    "max_lines": 1,
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "de-DE-1.25-320x640": [
                    {
                        "control_id": "widget_submit_order",
                        "rendered_text": "Zahlungspflichtig bestellen",
                        "line_count": 2,
                        "max_lines": 1,
                        "ellipsized": False,
                        "label_width": 120,
                        "available_width": 160,
                    }
                ],
                "ja-JP-1.0-320x640": [
                    {
                        "control_id": "widget_submit_order",
                        "rendered_text": "注文を確定する",
                        "line_count": 1,
                        "max_lines": 1,
                        "ellipsized": False,
                        "label_width": 110,
                        "available_width": 160,
                    }
                ],
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(len(report["findings"]), 1)
        self.assertEqual(report["findings"][0]["locale"], "de-DE")
        self.assertEqual(report["findings"][0]["control_id"], "widget_submit_order")
        self.assertEqual(report["findings"][0]["line_count"], 2)

    def test_secret_and_token_prefix_rejection(self) -> None:
        bad_secret_key = _base_request(run_id="secret-key")
        bad_secret_key["api_key"] = "placeholder"
        adapter = clipping.InMemoryClippingAdapter({})
        with self.assertRaises(ValueError):
            clipping.run(bad_secret_key, adapter)

        fake_tok = "gh" + "p_" + "A" * 24
        bad_token = _base_request(run_id="token-prefix")
        bad_token["controls"][0]["expected_text"] = fake_tok
        with self.assertRaises(ValueError) as ctx:
            clipping.run(bad_token, adapter)
        self.assertNotIn(fake_tok, str(ctx.exception))

    def test_cli_example_fixture_determinism_and_atomic_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_a = Path(tmp) / "report_a.json"
            out_b = Path(tmp) / "report_b.json"

            stdout_a = io.StringIO()
            with contextlib.redirect_stdout(stdout_a):
                code_a = clipping.main(["--request", str(EXAMPLE_FIXTURE), "--out", str(out_a)])
            stdout_b = io.StringIO()
            with contextlib.redirect_stdout(stdout_b):
                code_b = clipping.main(["--request", str(EXAMPLE_FIXTURE), "--out", str(out_b)])

            self.assertEqual(code_a, 1)
            self.assertEqual(code_b, 1)
            self.assertEqual(out_a.read_text(encoding="utf-8"), out_b.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(os.lstat(out_a).st_mode), 0o600)

            report = json.loads(out_a.read_text(encoding="utf-8"))
            self.assertEqual(report["schema"], 1)
            self.assertEqual(report["live_execution"], "not_performed")
            self.assertEqual(report["outcome"], "failed")
            self.assertEqual(report["summary"]["configurations"], 5)
            self.assertGreaterEqual(report["summary"]["failed"], 3)
            self.assertGreaterEqual(report["summary"]["exempt"], 3)

    def test_cli_rejects_symlink_and_oversized_and_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "real.json"
            target.write_text(EXAMPLE_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
            link = tmp_path / "link.json"
            link.symlink_to(target)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = clipping.main(["--request", str(link)])
            self.assertEqual(code, 2)
            self.assertEqual(
                json.loads(stderr.getvalue()),
                {"schema": 1, "status": "failed", "error": "invalid clipping request"},
            )

            # Non-standard JSON constant (NaN).
            bad_json = tmp_path / "nan.json"
            bad_json.write_text('{"schema": 1, "x": NaN}', encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = clipping.main(["--request", str(bad_json)])
            self.assertEqual(code, 2)

            # Oversized file (> 1 MiB).
            big_file = tmp_path / "big.json"
            big_file.write_bytes(b" " * (1024 * 1024 + 1))
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = clipping.main(["--request", str(big_file)])
            self.assertEqual(code, 2)

            # Symlinked ancestor directory.
            real_dir = tmp_path / "real_dir"
            real_dir.mkdir()
            nested = real_dir / "req.json"
            nested.write_text(EXAMPLE_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
            dir_link = tmp_path / "dir_link"
            dir_link.symlink_to(real_dir)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = clipping.main(["--request", str(dir_link / "req.json")])
            self.assertEqual(code, 2)

    def test_control_spec_px_bounds_uses_config_density(self) -> None:
        request = _base_request(
            run_id="control-px-density",
            unit="dp",
            configurations=[
                {
                    "locale": "en-US",
                    "font_scale": 1.0,
                    "width": 360,
                    "height": 640,
                    "density": 2.0,
                }
            ],
            controls=[
                {
                    "control_id": "btn",
                    "expected_text": "Save",
                    "bounds": {"x": 0, "y": 0, "width": 300, "height": 40, "unit": "px"},
                    "ancestors": [
                        {
                            "id": "box",
                            "clips_children": True,
                            "bounds": {"x": 0, "y": 0, "width": 160, "height": 40, "unit": "dp"},
                        }
                    ],
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-360x640": [
                    {
                        "control_id": "btn",
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["overflow"], 0.0)
        self.assertEqual(report["findings"], [])
        self.assertAlmostEqual(
            report["configurations"][0]["controls"][0]["bounds"]["width"], 150.0
        )

    def test_control_spec_px_ancestor_uses_config_density(self) -> None:
        request = _base_request(
            run_id="control-px-ancestor-density",
            unit="dp",
            configurations=[
                {
                    "locale": "en-US",
                    "font_scale": 1.0,
                    "width": 360,
                    "height": 640,
                    "density": 2.0,
                }
            ],
            controls=[
                {
                    "control_id": "btn",
                    "expected_text": "Save",
                    "bounds": {"x": 0, "y": 0, "width": 150, "height": 20, "unit": "dp"},
                    "ancestors": [
                        {
                            "id": "box",
                            "clips_children": True,
                            "bounds": {"x": 0, "y": 0, "width": 240, "height": 40, "unit": "px"},
                        }
                    ],
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-360x640": [
                    {
                        "control_id": "btn",
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertAlmostEqual(report["overflow"], 30.0)

    def test_measurement_omitting_ancestors_preserves_control_spec_ancestors(self) -> None:
        request = _base_request(
            run_id="preserve-control-ancestors",
            unit="dp",
            controls=[
                {
                    "control_id": "btn",
                    "expected_text": "Save",
                    "ancestors": [
                        {
                            "id": "box",
                            "clips_children": True,
                            "bounds": {"x": 0, "y": 0, "width": 150, "height": 40},
                        }
                    ],
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-320x640": [
                    {
                        "control_id": "btn",
                        "bounds": {"x": 0, "y": 0, "width": 180, "height": 20},
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "clipping_detected")
        self.assertAlmostEqual(report["overflow"], 30.0)
        self.assertEqual(report["findings"][0]["clipped_edges"], ["right"])

    def test_write_json_atomic_rejects_dangling_symlink_and_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            missing_target = tmp_path / "does_not_exist.json"
            dangling = tmp_path / "dangling.json"
            dangling.symlink_to(missing_target)

            with self.assertRaises(ValueError):
                clipping._write_json_atomic(dangling, {"schema": 1})
            self.assertTrue(dangling.is_symlink())
            self.assertFalse(missing_target.exists())

            out_dir = tmp_path / "a_dir"
            out_dir.mkdir()
            with self.assertRaises(ValueError):
                clipping._write_json_atomic(out_dir, {"schema": 1})

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = clipping.main(
                    ["--request", str(EXAMPLE_FIXTURE), "--out", str(dangling)]
                )
            self.assertEqual(code, 2)
            self.assertTrue(dangling.is_symlink())

    def test_token_prefix_allows_ordinary_hyphenated_words(self) -> None:
        request = _base_request(
            run_id="task-check",
            controls=[
                {
                    "control_id": "disk-btn",
                    "expected_text": "Open task-list",
                    "allowed_truncation": False,
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-320x640": [
                    {
                        "control_id": "disk-btn",
                        "rendered_text": "Open task-list",
                        "label_width": 100,
                        "available_width": 150,
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "passed")
        with self.assertRaises(ValueError):
            clipping.run(
                _base_request(
                    run_id="secret-check",
                    controls=[
                        {
                            "control_id": "btn",
                            "expected_text": "sk-1234567890abcdef",
                            "allowed_truncation": False,
                        }
                    ],
                ),
                adapter,
            )

    def test_measurement_cannot_override_control_spec_allowed_truncation_false(self) -> None:
        request = _base_request(
            run_id="override-test",
            controls=[
                {
                    "control_id": "primary_cta",
                    "expected_text": "Save changes",
                    "allowed_truncation": False,
                }
            ],
        )
        adapter = RecordingClippingAdapter(
            {
                "en-US-1.0-320x640": [
                    {
                        "control_id": "primary_cta",
                        "rendered_text": "Save...",
                        "ellipsized": True,
                        "allowed_truncation": True,
                        "label_width": 180,
                        "available_width": 150,
                    }
                ]
            }
        )
        report = clipping.run(request, adapter)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "clipping_detected")
        self.assertEqual(report["summary"]["exempt"], 0)
        self.assertEqual(report["summary"]["failed"], 1)
        self.assertEqual(report["findings"][0]["status"], "failed")

    def test_write_json_atomic_fsyncs_and_closes_fd_on_fchmod_error(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.json"
            with mock.patch("scripts.clipping.os.fsync", wraps=os.fsync) as fsync_spy:
                clipping._write_json_atomic(target, {"schema": 1})
            self.assertEqual(fsync_spy.call_count, 1)

            leaked_fds: list[int] = []
            real_mkstemp = clipping.tempfile.mkstemp

            def track_mkstemp(*args, **kwargs):
                fd, name = real_mkstemp(*args, **kwargs)
                leaked_fds.append(fd)
                return fd, name

            target2 = Path(tmp) / "out2.json"
            with mock.patch("scripts.clipping.tempfile.mkstemp", side_effect=track_mkstemp), mock.patch(
                "scripts.clipping.os.fchmod", side_effect=OSError("chmod failed")
            ):
                with self.assertRaises(OSError):
                    clipping._write_json_atomic(target2, {"schema": 1})
            self.assertEqual(len(leaked_fds), 1)
            with self.assertRaises(OSError):
                os.fstat(leaked_fds[0])


if __name__ == "__main__":
    unittest.main()
