import json
import unittest

from scripts.phase_benchmark import (
    NativeFixture,
    PhaseBenchmarkError,
    benchmark_phases,
    run_phase_benchmark,
)


PACKAGE = "dev.ashnazg.fixture"
COUNTER = f"{PACKAGE}:id/increment"


def _trace(*names):
    return {"phases": [{"name": name, "durationMs": 1} for name in names]}


class FakeMcpProcess:
    def __init__(self, count=0, *, dispatch="accepted"):
        self.count = count
        self.snapshot_id = 10
        self.dispatch = dispatch
        self.calls = []

    def _snapshot(self, trace=True):
        self.snapshot_id += 1
        result = {
            "snapshotId": self.snapshot_id,
            "nodes": [{"testId": COUNTER, "text": f"Count: {self.count}"}],
            "truncated": False,
        }
        if trace:
            result["trace"] = _trace("snapshot.capture")
        return result

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "ui_snapshot":
            return {"structuredContent": self._snapshot(arguments.get("trace", False))}
        if name == "ui_act":
            self.count += 1
            snapshot = self._snapshot(False)
            return {
                "structuredContent": {
                    "snapshot": snapshot,
                    "settled": True,
                    "dispatch": {"outcome": self.dispatch},
                    "trace": _trace(
                        "target.resolve", "target.geometry", "dispatch",
                        "postcondition", "snapshot.after",
                    ),
                }
            }
        if name == "ui_screenshot":
            metadata = {
                "snapshotId": self.snapshot_id,
                "width": 1,
                "height": 1,
                "trace": _trace("screenshot.capture", "screenshot.encode"),
            }
            return {
                "content": [
                    {"type": "image", "mimeType": "image/png", "data": "RAW-IMAGE"},
                    {"type": "text", "text": json.dumps(metadata)},
                ]
            }
        raise AssertionError(name)


class PhaseBenchmarkTests(unittest.TestCase):
    def test_cross_operation_or_duplicate_phases_do_not_qualify(self):
        for phases in (("dispatch",), ("snapshot.capture", "snapshot.capture")):
            class Broken(FakeMcpProcess):
                def _snapshot(self, trace=True):
                    return dict(super()._snapshot(trace), trace=_trace(*phases))

            client = Broken()
            receipt = benchmark_phases(client, iterations=2)
            self.assertEqual(receipt["status"], "failed")
            self.assertEqual(receipt["errors"][0]["reason"], "incomplete_or_misordered_trace")
            self.assertEqual(client.count, 0)

    def test_receipt_has_host_and_guest_distributions_without_raw_content(self):
        mcp = FakeMcpProcess(count=1)
        receipt = benchmark_phases(mcp, NativeFixture(), iterations=2, initial_count=1)

        self.assertIs(run_phase_benchmark, benchmark_phases)
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["iterations_completed"], 2)
        self.assertEqual(receipt["final_count"], 3)
        self.assertEqual(receipt["host"]["operations"]["ui_act"]["count"], 2)
        self.assertEqual(receipt["guest"]["phases"]["screenshot.encode"]["count"], 2)
        encoded = json.dumps(receipt)
        self.assertNotIn("RAW-IMAGE", encoded)
        self.assertNotIn('"nodes"', encoded)
        self.assertEqual([name for name, _ in mcp.calls],
                         ["ui_snapshot", "ui_act", "ui_screenshot"] * 2)

    def test_native_fixture_mapping_is_supported(self):
        receipt = benchmark_phases(FakeMcpProcess(), {
            "package": PACKAGE,
            "counter_test_id": COUNTER,
        }, iterations=1)
        self.assertEqual(receipt["status"], "passed")

    def test_initial_count_mismatch_returns_bounded_failure_receipt(self):
        receipt = benchmark_phases(FakeMcpProcess(count=1), iterations=2, initial_count=0)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["iterations_completed"], 0)
        self.assertEqual(receipt["errors"], [{"sample": 1, "operation": "phase",
                                              "reason": "IntegrationFailure"}])

    def test_unknown_dispatch_stops_without_sampling_screenshot(self):
        mcp = FakeMcpProcess(dispatch="unknown")
        receipt = benchmark_phases(mcp, iterations=2)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["iterations_completed"], 0)
        self.assertEqual([name for name, _ in mcp.calls], ["ui_snapshot", "ui_act"])
        self.assertEqual(receipt["errors"][0]["reason"], "unconfirmed_dispatch")

    def test_bounds_and_fixture_identity_are_rejected_before_calls(self):
        for iterations in (0, 33):
            with self.subTest(iterations=iterations), self.assertRaises(PhaseBenchmarkError):
                benchmark_phases(FakeMcpProcess(), iterations=iterations)
        with self.assertRaises(PhaseBenchmarkError):
            benchmark_phases(FakeMcpProcess(), {"package": "com.example.other"})


if __name__ == "__main__":
    unittest.main()
