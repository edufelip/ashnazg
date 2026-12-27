import json
from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PIL import Image
except ImportError:
    Image = None

from scripts import android_viewer_probe as probe
from tests.fixtures.experience.support import FakeClock


if Image is not None:
    _png = BytesIO()
    Image.new("RGB", (32, 32), (0, 0, 0)).save(_png, format="PNG")
    PNG = _png.getvalue()


class FakeActionMcp:
    def __init__(self, worker):
        self.worker = worker
        self.calls = []

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name != "ui_act":
            raise AssertionError("the action channel only receives the tested tap")
        self.worker.count += 1
        return {"structuredContent": {
            "settled": True,
            "dispatch": {"outcome": "accepted"},
            "snapshot": self.worker._snapshot(),
        }}


class FakeWorker:
    instances = []

    def __init__(self, binary, serial, paths, inputs):
        self.binary = binary
        self.serial = serial
        self.paths = paths
        self.inputs = inputs
        self.count = 0
        self.snapshot_sequence = 0
        self.device = object()
        self.boot_id = "boot"
        self.teardown = None
        self.mcp = FakeActionMcp(self)
        self.acquired = False
        self.released = False
        self.__class__.instances.append(self)

    def acquire(self, index, case):
        self.acquired = (index, case)

    def _start(self):
        return None

    def _check(self, message="check"):
        return None

    def _boot_id(self):
        return self.boot_id

    def _snapshot(self):
        self.snapshot_sequence += 1
        return {"snapshotId": self.snapshot_sequence, "truncated": False, "nodes": [
            {"id": 7, "testId": probe.COUNTER, "text": f"Count: {self.count}"},
        ]}

    def release(self):
        self.released = True
        self.teardown = {"forward": "removed", "stopped": ["dev.ashnazg.agent", probe.PACKAGE]}
        return True


class FakeViewer:
    instances = []

    def __init__(self, binary, device):
        self.binary = binary
        self.device = device
        self.screenshot_calls = 0
        self.closed = False
        self.__class__.instances.append(self)

    def screenshot(self, fmt):
        self.screenshot_calls += 1
        self.last_format = fmt
        return PNG

    def close(self):
        self.closed = True


@unittest.skipIf(Image is None, "Pillow is required for viewer frame pixels")
class AndroidViewerProbeTests(unittest.TestCase):
    def tearDown(self):
        FakeWorker.instances.clear()
        FakeViewer.instances.clear()

    def test_orders_are_position_balanced(self):
        orders = probe.balanced_orders((0, 5, 30), blocks=3)
        self.assertEqual(orders, [(0, 5, 30), (5, 30, 0), (30, 0, 5)])
        for position in range(3):
            self.assertEqual({order[position] for order in orders}, {0, 5, 30})

    def test_distribution_contains_only_bounded_summary(self):
        summary = probe._distribution([1.0, 3.0, 2.0])
        self.assertEqual(summary["count"], 3)
        self.assertEqual(summary["p50_ms"], 2.0)
        self.assertEqual(summary["p95_ms"], 3.0)
        self.assertNotIn("samples_ms", summary)

    def test_semantic_observation_requires_complete_stable_snapshot(self):
        snapshot = {"snapshotId": 4, "truncated": False, "nodes": [
            {"id": 7, "testId": probe.COUNTER, "text": "Count: 3"},
        ]}
        observed = probe._semantic_observation(snapshot, 3, "test")
        self.assertEqual(observed, {"snapshot_id": 4, "counter_id": 7, "count": 3})
        for changed in (
                {**snapshot, "truncated": True},
                {key: value for key, value in snapshot.items() if key != "snapshotId"},
                {**snapshot, "nodes": []},
                {**snapshot, "nodes": [{"id": 8, "testId": probe.COUNTER, "text": "Count: 4"}]},
        ):
            with self.assertRaises(probe.ViewerProbeError):
                probe._semantic_observation(changed, 3, "test")

    def test_aggregate_runs_requires_all_matched_semantic_groups_and_uses_actual_traffic(self):
        def group(rate, *, traffic=100, samples=2, actions=2, status="passed"):
            return {
                "status": status,
                "claimable": status == "passed",
                "viewer": {
                    "status": "disabled" if rate == 0 else "passed",
                    "claimable": True,
                    "hz": rate,
                    "sample_count": 0 if rate == 0 else samples,
                    "screenshot_successes": 0 if rate == 0 else samples,
                    "requests": 0 if rate == 0 else samples,
                    "late_frames": 0,
                    "traffic_bytes": 0 if rate == 0 else traffic,
                    "valid_bytes": 0 if rate == 0 else traffic,
                    "elapsed_seconds": 1.0,
                    "errors": [],
                },
                "actions": {
                    "count": actions,
                    "semantic_latency_samples_ms": [10.0] * actions,
                    "timing": {"count": actions, "mean_ms": 10.0},
                },
                "semantic": {"complete": True, "changed": False},
                "counter": {"final_pixels_confirmed": True},
                "errors": [],
            }

        runs = []
        for run_index in range(2):
            blocks = []
            for block_index, order in enumerate(probe.balanced_orders((0, 5, 30), 3)):
                blocks.append({"index": block_index, "order_hz": list(order), "groups": [
                    group(rate) for rate in order
                ]})
            runs.append({"index": run_index, "status": "passed", "claimable": True,
                         "blocks": blocks, "cleanup": {"clean": True}, "clean": True})
        aggregate = probe.aggregate_runs(runs, (0, 5, 30), runs=2, blocks=3,
                                         actions_per_group=2)
        self.assertTrue(aggregate["claimable"])
        self.assertEqual(aggregate["by_rate"]["5"]["actions"], 12)
        self.assertEqual(aggregate["by_rate"]["5"]["traffic_bytes"], 600)
        self.assertEqual(aggregate["by_rate"]["5"]["screenshots"], 12)

        # One capture may finish after the deadline. Its bytes were transferred,
        # but it was never shown, so the receipt must account for it explicitly.
        late = runs[1]["blocks"][2]["groups"][0]["viewer"]
        late.update(screenshot_successes=3, requests=3, late_frames=1)
        accepted = probe.aggregate_runs(runs, (0, 5, 30), runs=2, blocks=3, actions_per_group=2)
        self.assertTrue(accepted["claimable"])
        self.assertEqual(accepted["by_rate"]["30"]["late_frames"], 1)
        for wrong in ({"late_frames": 0}, {"late_frames": None}, {"late_frames": True},
                      {"late_frames": 2, "screenshot_successes": 4, "requests": 4}):
            original = dict(late)
            late.update(wrong)
            self.assertFalse(probe.aggregate_runs(runs, (0, 5, 30), runs=2, blocks=3,
                                                  actions_per_group=2)["claimable"], wrong)
            late.update(original)

        late["sample_count"] = 0
        rejected = probe.aggregate_runs(runs, (0, 5, 30), runs=2, blocks=3,
                                        actions_per_group=2)
        self.assertFalse(rejected["claimable"])
        self.assertEqual(rejected["status"], "inconclusive")
        self.assertEqual(rejected["by_rate"]["5"]["status"], "passed")
        self.assertIsNone(rejected["by_rate"]["30"]["traffic_bytes"])

    def test_viewer_source_rejects_short_png_and_keeps_actual_bytes(self):
        class ShortViewer:
            def screenshot(self, _format):
                return b"\x89PNG\r\n\x1a\nshort"

        source = probe._ViewerFrameSource(ShortViewer())
        self.assertIsNone(source.latest(now=1.0))
        self.assertEqual(source.traffic_bytes, 13)
        self.assertEqual(source.screenshot_successes, 0)
        self.assertTrue(source.errors)

    def test_viewer_source_is_screenshot_only_and_does_not_keep_bytes(self):
        viewer = FakeViewer("binary", object())
        source = probe._ViewerFrameSource(viewer)
        frame = source.latest(now=1.0)
        self.assertEqual(frame.seq, 1)
        self.assertEqual(source.screenshot_successes, 1)
        self.assertEqual(source.bytes, len(PNG))
        self.assertEqual(viewer.screenshot_calls, 1)
        self.assertFalse(hasattr(frame, "payload") and frame.payload)

    def test_slow_capture_past_the_deadline_is_counted_as_late_not_shown(self):
        clock = FakeClock()

        class SlowViewer:
            def screenshot(self, _format):
                clock.sleep(.06)
                return PNG

        with patch.object(probe, "_MonotonicClock", return_value=clock):
            block = probe._viewer_block(SlowViewer(), 30, .1)
        self.assertEqual(block["status"], "passed")
        self.assertEqual((block["sample_count"], block["late_frames"]), (1, 1))
        self.assertEqual(block["screenshot_successes"], 2)

    def test_zero_rate_group_never_calls_viewer_while_action_runs(self):
        worker = FakeWorker("binary", "emulator-5554", [], {"api": "35", "abi": "x86_64"})
        viewer = FakeViewer("binary", object())
        with patch.object(probe, "_confirm_pixels", return_value={"success": True}):
            group, final_count = probe._run_group(worker, viewer, 0, 0.01, 0, 2)
        self.assertEqual(group["status"], "passed")
        self.assertEqual(final_count, 2)
        self.assertEqual(viewer.screenshot_calls, 0)
        self.assertEqual(len(worker.mcp.calls), 2)

    def test_run_uses_independent_sessions_and_emits_aggregated_metadata_only_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            paths = [root / name for name in ("ashnazg", "agent.apk", "fixture.apk")]
            for path in paths:
                path.write_bytes(b"pinned")
            with patch.object(probe, "AndroidWorker", FakeWorker), \
                    patch.object(probe, "McpProcess", FakeViewer), \
                    patch.object(probe, "sha", return_value="a" * 64), \
                    patch.object(probe, "_confirm_pixels",
                                 side_effect=lambda viewer, worker, expected, **kwargs: {
                                     "success": True, "counter": expected,
                                 }):
                report = probe.run(paths[0], "emulator-5554", paths[1], paths[2],
                                   rates=(0, 5, 30), blocks=3, runs=2,
                                   block_seconds=0.1, actions_per_group=1)
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["claimable"])
        self.assertTrue(report["clean"])
        self.assertEqual(len(report["runs"]), 2)
        self.assertEqual(len(report["blocks"]), 6)
        self.assertEqual(sum(len(block["groups"]) for block in report["blocks"]), 18)
        self.assertIsNone(report["final_count"])
        self.assertEqual(report["final_counts"], [9, 9])
        self.assertEqual(report["by_rate"]["5"]["actions"], 6)
        encoded = json.dumps(report)
        self.assertNotIn('"data"', encoded)
        self.assertNotIn('"nodes"', encoded)
        self.assertTrue(FakeWorker.instances[0].released)
        self.assertTrue(all(viewer.closed for viewer in FakeViewer.instances))

    def test_invalid_rate_or_unbalanced_budget_fails_closed(self):
        with self.assertRaises(probe.ViewerProbeError):
            probe.balanced_orders((0, 5, 5), blocks=3)
        with self.assertRaises(probe.ViewerProbeError):
            probe.run(Path("/tmp/ashnazg"), "emulator-5554", Path("/tmp/a"), Path("/tmp/f"),
                      rates=(0, 5, 30), blocks=6, block_seconds=4.0)


if __name__ == "__main__":
    unittest.main()
