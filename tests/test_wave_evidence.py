"""Cross-check the published projections without assuming access to private runs.

These checks detect documentation drift. Only the original private bundles
and independent verifier establish the execution verdicts.
"""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/evidence/2026-12-21-waves"
PLAN = ROOT / "docs/superpowers/plans/2026-12-21-ashnazg"
STATES = ("Live", "Checked", "Partial", "Blocked", "Deferred")


def receipt(key):
    return json.loads((REPORT / (key + ".json")).read_bytes())


class WaveEvidenceTests(unittest.TestCase):
    def test_cold_boot_checked_the_full_scope_budget_before_startup(self):
        report = receipt("startup-capacity")
        self.assertEqual(report["policy"], "scope-v1")
        self.assertEqual(report["binary_sha256"], receipt("isolation-quality")["sha256"]["binary"])
        self.assertEqual(report["system_image_sha256"],
                         receipt("avd-trials")["profile"]["system_image_sha256"])
        self.assertTrue(report["template_unchanged"])
        case = report["case"]
        self.assertTrue(case["verified"])
        self.assertEqual((case["mode"], case["instance_count"]), ("cold", 1))
        sample, = case["footprints"]
        self.assertEqual(sample["scope_limit_bytes"], 4608 << 20)
        self.assertGreaterEqual(sample["startup_headroom_bytes"], sample["scope_limit_bytes"])
        for key in ("ready_instances", "stopped_instances", "leak_free_instances",
                    "admitted_instances", "released_instances"):
            self.assertEqual(case["counts"][key], 1)

    def test_worker_matrix_distinguishes_planning_from_verified_work(self):
        report = receipt("worker-matrix")
        live = receipt("isolation-quality")
        self.assertEqual(report["sha256"], live["sha256"])
        self.assertEqual(report["workload_sha256"], live["suites"][0]["workload_sha256"])
        self.assertFalse(report["matched_cost_comparison"])
        self.assertFalse(report["host_attributable"])
        self.assertIsNone(report["refill_ns"])
        rows = report["rows"]
        self.assertEqual([row["workers"] for row in rows], [1, 2, 4, 8])
        self.assertEqual(rows[1]["elapsed_ns"], live["suites"][0]["elapsed_ns"])
        timeline = report["additional_single_worker_measurements"]
        phases = ("boot_ns", "boot_to_first_request_ns", "first_request_through_last_release_ns",
                  "last_release_through_verification_ns", "shutdown_ns")
        self.assertTrue(all(timeline[key] > 0 for key in phases))
        self.assertEqual(timeline["total_through_shutdown_ns"], sum(timeline[key] for key in phases))
        self.assertGreater(timeline["total_through_shutdown_ns"], rows[0]["elapsed_ns"])
        self.assertLessEqual(timeline["first_request_through_last_release_ns"], rows[0]["elapsed_ns"])
        self.assertGreaterEqual(timeline["port_recheck_ns"], 0)
        for row in rows:
            self.assertEqual(row["planned"], 8)
            if row["workers"] <= 2:
                self.assertEqual(row["status"], "passed")
                self.assertEqual(row["observed_workers"], row["workers"])
                self.assertEqual((row["verified"], row["releases"]), (8, 8))
            else:
                self.assertEqual(row["status"], "not_run")
                self.assertGreater(row["scope_ceiling_sum_bytes"],
                                   report["headroom_before_single_boot_bytes"])
                self.assertTrue(row["reason"])
                self.assertIsNone(row["verified"])
                self.assertIsNone(row["elapsed_ns"])

    def test_avd_leakage_and_footprints_match_the_restoration_matrix(self):
        report = receipt('avd-trials')
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['verified_cases'], 4)
        cases = {(row['mode'], row['instance_count']) for row in report['cases']}
        self.assertEqual(cases, {(mode, n) for mode in ('cold', 'quick_boot') for n in (1, 4)})
        for case in report['cases']:
            self.assertTrue(case['verified'])
            count = case['instance_count']
            for key in ('ready_instances', 'admitted_instances', 'released_instances',
                        'stopped_instances', 'leak_free_instances'):
                self.assertEqual(case['counts'][key], count)
            for key in ('rss_samples', 'cgroup_samples'):
                self.assertEqual(case['counts'][key], 2 * count)
            self.assertEqual(len(case['instance_timings']), count)
        self.assertEqual(report['profile']['unchanged_template_file_sets'], 4)
        failure = report['prior_attempts']['larger_profile']
        self.assertEqual(failure['outcome'], 'blocked')
        self.assertEqual(failure['independently_reconciled'], failure['oom_stops'])

    def test_register_covers_each_public_id_in_the_planned_wave_once(self):
        planned = re.findall(r"^\| \[(I\d\d)\]\(([^)]+)\) \| (\d) \|", (PLAN / "backlog.md").read_text(), re.M)
        # IDs stay stable when a workstream leaves the public register.
        public_ids = {f"I{n:02d}" for n in range(1, 81)} - {"I66", "I68", "I70"}
        self.assertCountEqual([row[0] for row in planned], public_ids)
        audit = (REPORT / "audit.md").read_text()
        observed = {}
        for number in range(7):
            section = audit.split(f"## Wave {number}\n")[1].split("## Wave ")[0]
            counts = Counter()
            for line in section.splitlines():
                if not line.startswith("| [I"):
                    continue
                _, ref, _, status, _, check, _ = [value.strip() for value in line.split("|")]
                item, href = ref[1:-1].split("](")
                self.assertNotIn(item, observed)
                self.assertIn(status, STATES)
                counts[status] += 1
                link, anchor = href.split("#")
                chapter = (REPORT / link).resolve()
                self.assertIn(f'id="{anchor}"', chapter.read_text())
                observed[item] = (f"{os.path.relpath(chapter, PLAN)}#{anchor}", str(number))
                test = re.fullmatch(r"\[Check\]\(([^)]+)\)", check)
                self.assertIsNotNone(test)
                self.assertTrue((REPORT / test[1]).is_file(), check)
            totals, = [line for line in audit.splitlines() if line.startswith(f"| [Wave {number}]")]
            self.assertEqual([int(x) for x in totals.split("|")[2:-1]],
                             [sum(counts.values()), *(counts[k] for k in STATES)])
        self.assertEqual(observed, {item: (link, wave) for item, link, wave in planned})

    def test_staggered_start_records_inner_window_progress(self):
        trial = receipt("startup-overlap")
        self.assertEqual(trial["status"], "passed")
        self.assertEqual(trial["verified_taps"], 100)
        self.assertGreater(trial["startup_ms"], 2000)
        self.assertGreater(trial["first_count_during"], 1)
        self.assertLess(trial["last_count_during"], trial["verified_taps"])
        self.assertGreaterEqual(trial["guarded_overlap_taps"], 2)
        self.assertEqual(trial["guarded_overlap_taps"],
                         trial["last_count_during"] - trial["first_count_during"] + 1)

    def test_mock_branches_start_from_the_checked_in_seed(self):
        copied = receipt("checkpoint")
        seed = (ROOT / "tests/fixtures/experience/seed-state/checkpoint.json").read_bytes()
        self.assertEqual(copied["live_execution"], "not_performed")
        self.assertEqual(copied["parent_sha256"], hashlib.sha256(seed).hexdigest())
        self.assertEqual(copied["state_sha256"], json.loads(seed)["state_sha256"])
        self.assertEqual(len(set(copied["branch_sha256"])), 2)
        self.assertEqual(copied["starting_assertion"]["status"], "passed")
        self.assertEqual(copied["counts_after_independent_writes"], {"original": 0, "left": 1, "right": 2})
        self.assertIs(copied["published_invalid_generation"], False)

    def test_isolation_suites_and_framework_share_the_same_inputs(self):
        guest = receipt("guest-isolation")
        metro = receipt("metro-pair")
        quality = receipt("isolation-quality")
        self.assertEqual(set(guest["sha256"]), {"agent", "fixture", "binary"})
        self.assertEqual(guest["sha256"], quality["sha256"])
        for name, value in guest["sha256"].items():
            self.assertRegex(value, r"^[0-9a-f]{64}$")
            self.assertEqual(metro["sha256"][name], value)
        self.assertEqual(set(guest["channels"]), {
            "private_file", "preferences", "synthetic_account", "mock_token", "clipboard"})
        self.assertEqual(guest["verified_releases"], 2)
        self.assertEqual(guest["foreign_clear_refused"], 2)
        self.assertEqual(guest["own_markers_cleared"], 2)
        self.assertEqual(len(guest["actions"]), 13)
        self.assertEqual(metro["verified_releases"], metro["verified_uninstalls"])
        self.assertEqual(metro["verified_releases"], 2)
        self.assertGreater(metro["launch_overlap_ns"], 0)
        self.assertEqual(metro["negative_controls"], {
            "wrong_branch": "digest_rejected", "stale_asset": "digest_rejected",
            "absent_metro": "unavailable", "unexpected_user_requests": 0})
        check = metro["independent_verification"]
        self.assertEqual(check["marker_actions"], len(guest["actions"]))
        self.assertEqual(check["matched_bundles"], 2)
        self.assertEqual(check["distinct_synthetic_users"], 2)
        self.assertEqual(check["distinct_ports"], 4)
        self.assertEqual(check["retained_frame_checks"], 4)
        self.assertEqual(check["observed_accounting_samples"], 11)
        self.assertEqual(metro["accounting"]["status"], "observed")
        self.assertGreaterEqual(metro["accounting"]["minimum_duplicate_memberships_removed"], 2)
        framework = quality["framework"]
        self.assertEqual((framework["rpc_checks"], framework["mcp_checks"]), (38, 21))
        self.assertEqual(len(framework["screenshots"]), 8)
        self.assertEqual(set(framework["standalone"]), {"expo", "hermes"})
        for name, bundle in framework["standalone"].items():
            self.assertEqual(bundle["sentinel"], f"ashnazg.{name}.v1")
            self.assertRegex(bundle["sha256"], r"^[0-9a-f]{64}$")
            self.assertLess(bundle["ready_snapshot_id"], bundle["counter_snapshot_id"])
            self.assertIn(name + ".png", framework["screenshots"])
        self.assertEqual([r["strategy"] for r in quality["suites"]], ["split", "repeat"])
        self.assertEqual(len({r["workload_sha256"] for r in quality["suites"]}), 1)
        interrupted = quality["prior_repeat"]
        self.assertEqual((interrupted["status"], interrupted["exit_code"]), ("incomplete", 2))
        self.assertEqual((interrupted["passed"], interrupted["expected"]), (15, 16))
        self.assertEqual(interrupted["incomplete_case"], "fixture.unicode#1")
        for key in ("targeted_reconciliation", "endpoints_closed", "distinct_rerun"):
            self.assertIs(interrupted[key], True)
        queued = quality["queued_interruption"]
        self.assertEqual((queued["status"], queued["exit_code"]), ("incomplete", 2))
        self.assertEqual((queued["passed"], queued["expected"]), (6, 16))
        for key in ("targeted_reconciliation", "grant_unassigned", "distinct_rerun"):
            self.assertIs(queued[key], True)
        self.assertRegex(quality["interrupted_binary_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(quality["interrupted_binary_sha256"], quality["sha256"]["binary"])
        for run, count in zip(quality["suites"], (8, 16)):
            self.assertEqual(run["peak_workers"], 2)
            self.assertEqual(run["verified_cases"], count)
            self.assertEqual(run["verified_releases"], count)
            self.assertGreater(run["largest_cross_worker_overlap_ns"], 0)
            self.assertLess(run["largest_cross_worker_overlap_ns"], run["elapsed_ns"])
            self.assertGreater(run["first_result_ns"], 0)
            self.assertLessEqual(run["first_result_ns"], run["elapsed_ns"])
            self.assertIsNone(run["refill_ns"])

    def test_two_guest_repeat_uses_the_launch_checked_build(self):
        report = receipt("two-guest-repeat")
        launch = receipt("launch-quality")
        self.assertEqual(report["sha256"], launch["sha256"])
        self.assertEqual(launch["not_repeated_on_this_binary"], ["AVD startup matrix"])
        guest, metro = report["guest_isolation"], report["metro_pair"]
        for name, value in report["sha256"].items():
            self.assertEqual(metro["sha256"][name], value)
        self.assertEqual(len(guest["actions"]), 13)
        self.assertEqual((guest["foreign_clear_refused"], guest["own_markers_cleared"],
                          guest["verified_releases"]), (2, 2, 2))
        self.assertGreater(metro["launch_overlap_ns"], 0)
        self.assertEqual(metro["negative_controls"]["unexpected_user_requests"], 0)
        self.assertEqual(metro["independent_verification"]["matched_bundles"], 2)
        self.assertEqual([row["strategy"] for row in report["suites"]], ["split", "repeat"])
        self.assertEqual(len({row["workload_sha256"] for row in report["suites"]}), 1)
        for row, count in zip(report["suites"], (8, 16)):
            self.assertEqual((row["verified_cases"], row["verified_releases"], row["peak_workers"]),
                             (count, count, 2))
            self.assertGreater(row["largest_cross_worker_overlap_ns"], 0)

    def test_checks_after_the_review_fixes_repeat_both_guest_sets(self):
        report = receipt("review-fixes")
        before = receipt("launch-quality")["sha256"]
        pins = report["sha256"]
        self.assertEqual(report["previous_binary_sha256"], before["binary"])
        self.assertNotEqual(pins["binary"], before["binary"])
        self.assertEqual((pins["agent"], pins["fixture"]), (before["agent"], before["fixture"]))
        one, two = report["one_guest"], report["two_guests"]
        self.assertEqual((one["framework"]["rpc_checks"], one["framework"]["mcp_checks"]), (38, 21))
        launches = one["held_launches"]
        self.assertEqual({row["scenario"]: row["status"] for row in launches["results"]}, {
            "continue": "passed", "stale": "inconclusive", "release": "canceled",
            "disconnect": "inconclusive", "eight": "passed"})
        self.assertEqual(launches["distinct_sessions"], sum(row["assignments"] for row in launches["results"]))
        for row in launches["results"]:
            self.assertEqual(bool(row["actions"]), row["status"] == "passed", row["scenario"])
        for name, value in pins.items():
            self.assertEqual(two["metro_pair"]["sha256"][name], value)
        self.assertEqual(len(two["guest_isolation"]["actions"]), 13)
        self.assertEqual([(row["strategy"], row["verified_cases"], row["verified_releases"])
                          for row in two["suites"]], [("split", 8, 8), ("repeat", 16, 16)])

    def test_final_android_probes_use_the_verified_build(self):
        quality = receipt("quality")
        pins = {"agent": quality["android"]["agent_sha256"], "fixture": quality["android"]["fixture_sha256"],
                "binary": quality["cli_sha256"]}
        for digest in pins.values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        for key in ("android-controls", "android-profiles", "branch-comparison", "handoff",
                    "generation", "final-android"):
            self.assertEqual(receipt(key)["sha256"], pins, key)
        suite = receipt("final-android")["suite"]
        plan = quality["plans"]["split"]
        self.assertEqual(suite["workload_sha256"], plan["workload_sha256"])
        result = suite["independent_verification"]
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["expected"], plan["distinct_case_replicas"])
        self.assertEqual(len(result["cases"]), result["expected"])
        self.assertEqual(set(result["cases"].values()), {"passed"})
        for key in ("verified_teardowns", "distinct_sessions"):
            self.assertEqual(suite[key], result["expected"])

    def test_negative_controls_and_recovery_keep_their_original_outcomes(self):
        lost = receipt("android-controls")["lost_reply"]
        self.assertEqual((lost["requests"], lost["android"], lost["client"]), (1, "accepted", "unknown"))
        self.assertEqual(lost["counter_after"] - lost["counter_before"], 1)
        self.assertEqual(receipt("generation")["old_client"], "stale_generation")
        self.assertEqual(receipt("handoff")["acknowledgement"], "simulated_cli")
        pair = receipt("branch-comparison")
        self.assertEqual([trial["status"] for trial in pair["trials"]], ["passed", "failed"])
        self.assertEqual(pair["first_divergence"][-1], pair["trials"][1]["step"])
        self.assertEqual(pair["frame_comparison"]["different_pixels"], 0)
        self.assertEqual(pair["trials"][0]["sha256"], pair["trials"][1]["sha256"])
        audit = receipt("coverage-recovery")
        before, after = audit["miss"], audit["corrected_map_recheck"]
        for key in ("run_id", "manifest_sha256", "workload_sha256"):
            self.assertEqual(before[key], after[key])
        self.assertTrue(before["missed"] and before["require_full"])
        self.assertFalse(after["missed"])
        self.assertTrue(set(before["missed"]) <= set(after["selected"]))
        self.assertTrue(before["full_suite_ran"] and after["full_suite_ran"])

    def test_shareable_projections_omit_private_device_and_owner_fields(self):
        private = re.compile(r'/home/|/Users/|/mnt/|/tmp/|emulator-\d+|'
                             r'"(?:token|serial|secret|owner_id|session_id|pid|device_id|authorization|proof|'
                             r'password|account|email|access_token)"\s*:', re.I)
        for file in REPORT.glob("*.json"):
            text = file.read_text()
            self.assertIsInstance(json.loads(text), (dict, list))
            self.assertFalse(private.search(text), file.name)
