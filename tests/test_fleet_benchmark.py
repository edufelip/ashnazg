import unittest
from scripts.fleet_benchmark import metrics

class FleetTests(unittest.TestCase):
    def test_shared_cost_and_incomplete_samples(self):
        self.assertEqual(metrics(8, 60, 1000, [1500, 1900]), (480.0, 900))
        self.assertEqual(metrics(8, 60, 1000, [None, 1900]), (480.0, None))
        self.assertEqual(metrics(8, 60, None, [1500, 1900]), (480.0, None))
        with self.assertRaises(ValueError):
            metrics(0, 0, 1000, [])

    def test_whole_host_accounting_is_not_worker_additive(self):
        from scripts.fleet_benchmark import aggregate
        samples = [dict(at_ns=i*1_000_000_000, memory_bytes=v,
                        cpu_ns=i*2_000_000_000, swap_bytes=0, psi_full_us=0)
                   for i,v in enumerate((100, 130, 120))]
        result = aggregate(samples, 2)
        self.assertEqual(result["peak_incremental_bytes"], 30)
        self.assertEqual(result["cpu_seconds_per_journey"], 2.0)
        self.assertEqual(result["scope"], "whole_host")
        self.assertFalse(result["attributable"])
        samples[1]["memory_bytes"] = None
        self.assertIsNone(aggregate(samples,2)["peak_incremental_bytes"])

    def test_no_false_zero_for_missing_or_unordered_telemetry(self):
        from scripts.fleet_benchmark import aggregate
        for rows in ([], [None], [None, None], [dict(at_ns=1), dict(at_ns=0)]):
            summary = aggregate(rows, 0)
            self.assertIsNone(summary["peak_incremental_bytes"])
            self.assertIsNone(summary["cpu_seconds_per_journey"])
            self.assertFalse(summary["complete"])

    def test_optional_cgroup_streams_and_effective_concurrency_remain_observed(self):
        from scripts.fleet_benchmark import aggregate
        samples = [dict(at_ns=i * 1_000_000_000, memory_bytes=100 + i,
                        cpu_ns=i * 2_000_000_000, swap_bytes=0, psi_full_us=i,
                        effective_concurrency=value, cgroup_current_bytes=80 + i,
                        cgroup_peak_bytes=120 + i, cpu_throttled_ns=i * 1000)
                   for i, value in enumerate((4, 2, 3))]
        result = aggregate(samples, 1)
        self.assertEqual(result["effective_concurrency"], 2)
        self.assertEqual(result["cgroup_peak_bytes"], 122)
        self.assertEqual(result["cgroup_current_delta_bytes"], 2)
        self.assertEqual(result["cpu_throttled_delta_ns"], 2000)

        samples[1]["effective_concurrency"] = None
        result = aggregate(samples, 1)
        self.assertIsNone(result["effective_concurrency"])

    def test_ancestor_quota_and_missing_cpu_controller(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from scripts import fleet_benchmark as fleet
        with TemporaryDirectory() as tmp, patch.object(fleet, "CGROUP_MOUNT", Path(tmp)), \
                patch.object(fleet.os, "sched_getaffinity", return_value=set(range(8)), create=True):
            leaf = Path(tmp) / "parent" / "child"
            leaf.mkdir(parents=True)
            (leaf / "cpu.max").write_text("max 100000")
            self.assertIsNone(fleet._effective_concurrency(leaf))
            (leaf.parent / "cpu.max").write_text("200000 100000")
            self.assertEqual(fleet._effective_concurrency(leaf), 2)
            (leaf / "cpu.max").write_text("50000 100000")
            self.assertEqual(fleet._effective_concurrency(leaf), 1)
