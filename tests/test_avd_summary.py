import copy
import tempfile
from pathlib import Path
import unittest

from scripts.avd_summary import _load_files, summarize
from tests.fixtures.avd_receipt import receipt


def _matrix() -> list[dict]:
    return [
        receipt("cold", 1, base_port=5500, base_ns=1_000_000_000),
        receipt("cold", 4, base_port=5600, base_ns=2_000_000_000),
        receipt("quick_boot", 1, base_port=5700, base_ns=3_000_000_000),
        receipt("quick_boot", 4, base_port=5800, base_ns=4_000_000_000),
    ]


class AvdSummaryTests(unittest.TestCase):
    def test_new_admission_evidence_covers_the_whole_emulator_budget(self):
        receipts = _matrix()
        limit = 4608 << 20
        trial = receipts[0]
        trial["startup_capacity_policy"] = "scope-v1"
        slot = trial["admission"][0]
        self.assertIn("startup_headroom_invalid", summarize(receipts)["errors"])
        slot.update(scope_limit_bytes=limit, startup_headroom_bytes=limit)
        checked = summarize(receipts)
        self.assertEqual(checked["status"], "passed")
        self.assertEqual(checked["cases"][0]["footprints"][0]["startup_headroom_bytes"], limit)
        for sample in (limit - 1, True, None, "unknown", 1 << 65):
            slot["startup_headroom_bytes"] = sample
            self.assertIn("startup_headroom_invalid", summarize(receipts)["errors"])
        slot.update(scope_limit_bytes=1, startup_headroom_bytes=limit)
        self.assertIn("startup_headroom_invalid", summarize(receipts)["errors"])
        slot.update(scope_limit_bytes=limit)
        trial["startup_capacity_policy"] = "unknown"
        self.assertIn("startup_headroom_invalid", summarize(receipts)["errors"])

    def test_rejects_serial_runs_or_parallel_boot_bursts_as_a_staggered_group(self):
        receipts = _matrix()
        slots = receipts[1]["admission"]
        slots[0]["all_ready"]["at_ns"] = slots[0]["ready"]["at_ns"] + 1
        slots[2]["admitted_ns"] = slots[1]["ready"]["at_ns"] - 1
        slots[2]["requested_ns"] = slots[2]["admitted_ns"] - 1
        result = summarize(receipts)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("group_window_missing", result["errors"])
        self.assertIn("startup_not_staggered", result["errors"])

    def test_rejects_inconsistent_source_and_telemetry(self):
        receipts = _matrix()
        receipts[0]["source_after"]["path"] = "/other"
        receipts[1]["resource_telemetry"][0]["ready"]["rss_kb"] = "9 kB"
        for key in ("source", "source_after"):
            receipts[2][key]["config_sha256"] = "c" * 64
            receipts[3][key]["system_image"]["sha256"] = "d" * 64
        result = summarize(receipts)
        self.assertEqual(result["status"], "blocked")
        for code in ("source_identity_mismatch", "telemetry_mismatch",
                     "mixed_template_configuration", "mixed_system_images"):
            self.assertIn(code, result["errors"])

    def test_invalid_snapshot_or_serial_is_blocked_without_disclosure(self):
        receipts = _matrix()
        receipts[3]["instance_results"][0]["snapshot"] = "/home/private"
        receipts[3]["instance_results"][1]["serial"] = "other"
        receipts[3]["commands"][2].append("-no-snapshot-load")
        result = summarize(receipts)
        self.assertEqual(result["status"], "blocked")
        self.assertNotIn("/home/private", repr(result))
        for code in ("snapshot_name_invalid", "serial_mismatch", "quick_boot_snapshot_command_mismatch"):
            self.assertIn(code, result["errors"])

    def test_rejects_duplicate_json_keys_and_non_regular_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "baseline.json"
            receipt.write_text('{"mode":"quick_boot","mode":"cold"}')
            self.assertIsNone(_load_files([receipt]))
            receipt.write_text('{}')
            link = Path(tmp) / "alias"
            link.symlink_to(receipt)
            self.assertIsNone(_load_files([link]))

    def test_projects_verified_matrix_without_private_fields(self):
        summary = summarize(_matrix())
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["verified_cases"], 4)
        self.assertEqual(summary["counts"]["instances"], 10)
        self.assertEqual(summary["counts"]["rss_samples"], 20)
        self.assertEqual([case["mode"] for case in summary["cases"]],
                         ["cold", "cold", "quick_boot", "quick_boot"])
        self.assertEqual(summary["cases"][2]["snapshot_names"], ["default_boot"])
        rendered = repr(summary)
        self.assertNotIn("/home/private", rendered)
        self.assertNotIn("/opt/android", rendered)
        self.assertNotIn("emulator-", rendered)
        self.assertNotIn("/user.slice", rendered)
        self.assertNotIn("pid", rendered)

    def test_rejects_duplicate_or_missing_case_matrix(self):
        receipts = _matrix()
        receipts[-1] = copy.deepcopy(receipts[2])
        summary = summarize(receipts)
        self.assertEqual(summary["status"], "blocked")
        self.assertIn("duplicate_case", summary["errors"])
        self.assertIn("missing_case", summary["errors"])

    def test_rejects_readiness_leakage_and_source_mutation(self):
        receipts = _matrix()
        receipts[0]["instance_results"][0]["readiness"]["package_manager_ready"] = False
        receipts[1]["post_stop_leakage"][0]["adb_port_in_use"] = True
        receipts[2]["source_mutated"] = True
        summary = summarize(receipts)
        self.assertEqual(summary["status"], "blocked")
        self.assertIn("readiness_incomplete", summary["errors"])
        self.assertIn("post_stop_leakage", summary["errors"])
        self.assertIn("source_mutated", summary["errors"])

    def test_rejects_quick_boot_without_matching_marker(self):
        receipts = _matrix()
        quick = receipts[2]
        quick["instance_results"][0]["snapshot_log_lines"] = []
        quick["instance_results"][0]["snapshot_loaded_snapshots"] = []
        summary = summarize(receipts)
        self.assertEqual(summary["status"], "blocked")
        self.assertIn("quick_boot_marker_missing", summary["errors"])

    def test_rejects_duplicate_ports_cgroups_and_missing_admission_sample(self):
        receipts = _matrix()
        cold_four = receipts[1]
        cold_four["instance_results"][1]["ports"]["console_port"] = \
            cold_four["instance_results"][0]["ports"]["console_port"]
        cold_four["instance_results"][1]["resources_ready"]["cgroup"] = \
            cold_four["instance_results"][0]["resources_ready"]["cgroup"]
        receipts[3]["admission"][0].pop("all_ready")
        summary = summarize(receipts)
        self.assertEqual(summary["status"], "blocked")
        self.assertIn("ports_not_distinct_across_instances", summary["errors"])
        self.assertIn("cgroups_not_distinct_across_instances", summary["errors"])
        self.assertIn("admission_samples_incomplete", summary["errors"])


if __name__ == "__main__":
    unittest.main()
