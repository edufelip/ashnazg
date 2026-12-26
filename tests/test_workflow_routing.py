from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from scripts.workflows import routing
from scripts.workflows.routing import (
    X86SimTools,
    main,
    paired_shadow_check,
    run_ios,
    select_runtime,
    summarize_reliability,
    verify_ios_recovery,
)
from unittest.mock import patch


SHA_A = "a" * 64
SHA_B = "b" * 64


def _shadow(*, backend_id="test-backend", reference_status="passed", candidate_status="passed", **overrides):
    reference = {
        "backend_id": backend_id,
        "comparison_id": "comparison-1",
        "controls_digest": SHA_A,
        "status": reference_status,
        "assertions": {"ready": reference_status},
        "semantics_sha256": SHA_A,
        "pixel_sha256": SHA_B,
        "recorded_effects": ["ready:home"],
        "cleanup": "verified",
    }
    candidate = {
        "backend_id": backend_id,
        "comparison_id": "comparison-1",
        "controls_digest": SHA_A,
        "status": candidate_status,
        "assertions": {"ready": candidate_status},
        "semantics_sha256": SHA_A,
        "pixel_sha256": SHA_B,
        "recorded_effects": ["ready:home"],
        "cleanup": "verified",
    }
    reference.update(overrides.pop("reference", {}))
    candidate.update(overrides.pop("candidate", {}))
    return {"reference": reference, "candidate": candidate}


def _candidate(backend_id, cost_ms, *, shadow=None, **extra):
    return {
        "backend_id": backend_id,
        "cost_ms": cost_ms,
        "trusted": True,
        "shadow": shadow if shadow is not None else _shadow(backend_id=backend_id),
        "reset_verified": True,
        **extra,
    }


def _ios_receipt(*, bad_recovery=False, two=False):
    one_run = {
        "reacquired": True,
        "stale_handle_absent": not bad_recovery,
        "marker_erased": True,
        "cleanup": "verified",
    }
    receipt = {
        "schema": 1,
        "one": {
            "attempts": 1,
            "runs": [one_run],
            "reacquired": True,
            "cleanup": "verified",
        },
    }
    if two:
        receipt["two"] = {
            "attempts": 1,
            "runs": [{
                "distinct": True,
                "remaining_ready": not bad_recovery,
                "cleanup": "verified",
            }],
            "distinct": True,
            "remaining_ready": not bad_recovery,
            "cleanup": "verified",
        }
    return receipt


class FakeIosTools:
    def __init__(self, receipt=None, error=None):
        self.receipt = receipt if receipt is not None else _ios_receipt()
        self.error = error
        self.calls = []

    def provision(self, config):
        self.calls.append(dict(config))
        if self.error is not None:
            raise self.error
        return self.receipt


class WorkflowRoutingTests(unittest.TestCase):
    def test_paired_shadow_requires_complete_matching_evidence(self):
        matched = paired_shadow_check(_shadow()["reference"], _shadow()["candidate"])
        self.assertEqual(matched["status"], "matched")
        self.assertEqual(matched["false_passes"], [])

        missing = _shadow()
        del missing["candidate"]["assertions"]["ready"]
        result = paired_shadow_check(missing["reference"], missing["candidate"])
        self.assertEqual(result["status"], "diverged")
        self.assertIn("missing_assertion", result["divergences"])

        false_pass = _shadow(reference_status="failed", candidate_status="passed")
        result = paired_shadow_check(false_pass["reference"], false_pass["candidate"])
        self.assertEqual(result["status"], "diverged")
        self.assertEqual(result["false_passes"], ["ready"])
        self.assertIn("false_pass", result["divergences"])

        unbound = _shadow(candidate={"backend_id": "other-backend", "controls_digest": SHA_B})
        result = paired_shadow_check(unbound["reference"], unbound["candidate"])
        self.assertIn("backend_identity_mismatch", result["divergences"])
        self.assertIn("controls_identity_mismatch", result["divergences"])

    def test_paired_shadow_rejects_digest_effect_and_cleanup_drift(self):
        cases = (
            {"candidate": {"semantics_sha256": SHA_B}},
            {"candidate": {"pixel_sha256": SHA_A}},
            {"candidate": {"recorded_effects": ["ready:other"]}},
            {"candidate": {"cleanup": "pending"}},
            {"candidate": {"semantics_sha256": None}},
        )
        for override in cases:
            with self.subTest(override=override):
                pair = _shadow(**override)
                result = paired_shadow_check(pair["reference"], pair["candidate"])
                self.assertNotEqual(result["status"], "matched")

    def test_paired_shadow_rejects_equal_non_passing_assertions(self):
        pair = _shadow()
        pair["reference"]["assertions"]["ready"] = "inconclusive"
        pair["candidate"]["assertions"]["ready"] = "inconclusive"
        result = paired_shadow_check(pair["reference"], pair["candidate"])
        self.assertNotEqual(result["status"], "matched")
        self.assertIn("non_passing_assertion", result["divergences"])

    def test_selects_cheapest_trusted_qualified_matched_runtime(self):
        candidates = [
            _candidate("safe-vm", 400),
            _candidate("tie-vm", 400),
            _candidate(
                "cheaper-but-false-pass",
                200,
                shadow=_shadow(backend_id="cheaper-but-false-pass", reference_status="failed", candidate_status="passed"),
            ),
        ]
        result = select_runtime(candidates, baseline_cost=1000, qualification={
            "schema": 1,
            "outcome": "passed",
            "qualified": True,
            "decisions": [{"qualified": True, "eligible_backends": ["safe-vm", "tie-vm", "cheaper-but-false-pass"]}],
        })
        self.assertEqual(result["selected_backend"], "safe-vm")
        self.assertTrue(result["cost_target_met"])
        self.assertTrue(result["automatic"])
        self.assertEqual(result["savings_ratio"], 0.6)
        rejected = next(row for row in result["candidates"] if row["backend_id"] == "cheaper-but-false-pass")
        self.assertIn("false_pass", rejected["reasons"])

    def test_route_never_promotes_missing_or_untrusted_evidence(self):
        candidates = [
            _candidate("untrusted", 1, trusted=False),
            _candidate("no-reset", 2, reset_verified=False),
            _candidate("no-shadow", 3, shadow=None),
            _candidate("no-qualification", 4, qualification={"qualified": True, "eligible_backends": ["no-qualification"]}),
        ]
        # Keep the missing-shadow case genuinely missing instead of using the
        # helper's default pair.
        candidates[2]["shadow"] = None
        result = select_runtime(candidates, baseline_cost=100, qualification={
            "schema": 1,
            "outcome": "passed",
            "qualified": True,
            "decisions": [{"qualified": True, "eligible_backends": ["untrusted", "no-reset", "no-shadow"]}],
        })
        self.assertIsNone(result["selected_backend"])
        self.assertFalse(result["automatic"])
        self.assertEqual(result["recommendation"], "defer")
        for row in result["candidates"]:
            self.assertFalse(row["eligible"])

    def test_qualification_must_cover_all_claims_and_shadow_must_be_bound(self):
        qualification = {
            "schema": 1,
            "outcome": "passed",
            "qualified": True,
            "decisions": [
                {"qualified": True, "eligible_backends": ["runtime-a", "runtime-b"]},
                {"qualified": True, "eligible_backends": ["runtime-b"]},
            ],
        }
        result = select_runtime(
            [_candidate("runtime-a", 1), _candidate("runtime-b", 2)],
            baseline_cost=10,
            qualification=qualification,
        )
        self.assertEqual(result["selected_backend"], "runtime-b")

        shorthand = select_runtime(
            [_candidate("runtime-c", 1, shadow={"status": "matched", "false_passes": [], "divergences": []})],
            baseline_cost=10,
            qualification={"qualified": True, "eligible_backends": ["runtime-c"]},
        )
        self.assertIsNone(shorthand["selected_backend"])
        self.assertIn("missing_qualified_claims", shorthand["candidates"][0]["reasons"])

        malformed = select_runtime(
            [_candidate("runtime-c", 1)],
            baseline_cost=10,
            qualification={
                "qualified": True,
                "outcome": "passed",
                "decisions": [{"qualified": True, "eligible_backends": "runtime-c"}],
            },
        )
        self.assertIsNone(malformed["selected_backend"])
        self.assertIn("invalid_qualified_backends", malformed["candidates"][0]["reasons"])

    def test_missing_both_qualification_sources_blocks_automatic_routing(self):
        result = select_runtime([_candidate("runtime-a", 1)], baseline_cost=10)
        self.assertFalse(result["automatic"])
        self.assertIn("missing_backend_qualification", str(result["evidence_limits"]))

    def test_candidate_qualification_cannot_override_workload_intersection(self):
        result = select_runtime(
            [_candidate("runtime-a", 1, qualification={
                "qualified": True,
                "outcome": "passed",
                "decisions": [{"qualified": True, "eligible_backends": ["runtime-a"]}],
            })],
            baseline_cost=10,
            qualification={
                "qualified": False,
                "outcome": "failed",
                "decisions": [{"qualified": False, "eligible_backends": ["runtime-a"]}],
            },
        )
        self.assertIsNone(result["selected_backend"])
        self.assertFalse(result["automatic"])
        self.assertIn("claim_not_qualified", result["candidates"][0]["reasons"])

    def test_raw_claim_registry_qualification_is_evaluated_before_selection(self):
        registry_path = Path(__file__).resolve().parents[1] / "examples/runtimes/claim-registry.json"
        qualification = json.loads(registry_path.read_text(encoding="utf-8"))
        qualification["requests"] = [qualification["requests"][0]]
        result = select_runtime(
            [_candidate("guest-android", 4)],
            baseline_cost=10,
            qualification=qualification,
        )
        self.assertEqual(result["selected_backend"], "guest-android")
        self.assertTrue(result["automatic"])

    def test_sub_fifty_percent_saving_is_diagnostic_only(self):
        result = select_runtime(
            [_candidate("safe-vm", 600)], baseline_cost=1000,
            qualification={"schema": 1, "outcome": "passed", "qualified": True,
                           "decisions": [{"qualified": True, "eligible_backends": ["safe-vm"]}]},
        )
        self.assertEqual(result["selected_backend"], "safe-vm")
        self.assertFalse(result["cost_target_met"])
        self.assertFalse(result["automatic"])
        self.assertEqual(result["recommendation"], "defer")

    def test_reliability_requires_at_least_995_of_1000(self):
        self.assertEqual(
            summarize_reliability(1000, 995),
            {
                "attempts": 1000,
                "successful": 995,
                "success_rate": 0.995,
                "target_attempts": 1000,
                "target_successes": 995,
                "target_met": True,
            },
        )
        self.assertFalse(summarize_reliability(999, 999)["target_met"])
        self.assertFalse(summarize_reliability(2000, 995)["target_met"])
        self.assertTrue(summarize_reliability(2000, 1990)["target_met"])
        with self.assertRaises(ValueError):
            summarize_reliability(2, 3)

    def test_ios_is_blocked_without_explicit_live_opt_in(self):
        tools = FakeIosTools()
        result = run_ios({"allow_live_execution": True}, tools=tools, live=False)
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(tools.calls, [])

        result = run_ios({"allow_live_execution": False}, tools=tools, live=True)
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(tools.calls, [])

    def test_ios_reports_verified_reset_recovery_and_pool_only_scope(self):
        tools = FakeIosTools(_ios_receipt(two=True))
        config = {
            "allow_live_execution": True,
            "cli": "/tmp/x86sim",
            "upstream": "/tmp/x86sim-upstream",
            "root": "/tmp/private-ios",
            "count": 1,
            "count_two": 1,
            "expected_version": "0.13.1",
            "host_reserve": {"admitted": True, "available_bytes": 8 * 1024**3, "required_bytes": 6 * 1024**3},
            "reliability": {"attempts": 1000, "successful": 995},
        }
        result = run_ios(config, tools=tools, live=True, memory_reader=lambda: 8 * 1024**3)
        self.assertEqual(result["live_execution"], "performed")
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["qualification_scope"], "pool_only")
        self.assertTrue(result["recovery"]["verified"])
        self.assertFalse(result["reliability"]["target_met"])
        self.assertEqual(len(tools.calls), 1)

    def test_ios_never_passes_stale_handle_or_unready_sibling(self):
        for receipt in (_ios_receipt(bad_recovery=True), _ios_receipt(two=True, bad_recovery=True)):
            with self.subTest(receipt=receipt):
                result = run_ios(
                    {"allow_live_execution": True, "host_reserve": {"admitted": True, "available_bytes": 8 * 1024**3, "required_bytes": 6 * 1024**3}},
                    tools=FakeIosTools(receipt),
                    live=True,
                    memory_reader=lambda: 8 * 1024**3,
                )
                self.assertFalse(result["recovery"]["verified"])
                self.assertNotEqual(result["outcome"], "passed")

    def test_ios_qualified_scope_still_requires_observed_reliability_target(self):
        qualification = {
            "mode": "fresh",
            "cohort": {"id": "cohort-a", "app_sha256": "c" * 64, "ready_selector": "home-ready"},
            "receipt": {
                "mode": "fresh",
                "cohort": "cohort-a",
                "device": "device-1",
                "app_sha256": "c" * 64,
                "cleanup": "verified",
                "cleanup_device_list_checked": True,
                "device_empty_after": True,
                "lifecycle": [{"event": "install"}, {"event": "ready", "selector": "home-ready"}],
                "device_reused": False,
                "device_existed_before": False,
                "app_present_before": False,
                "app_absent_after": True,
            },
        }
        result = run_ios(
            {
                "allow_live_execution": True,
                "qualification": qualification,
                "host_reserve": {
                    "admitted": True,
                    "available_bytes": 8 * 1024**3,
                    "required_bytes": 6 * 1024**3,
                },
            },
            tools=FakeIosTools(),
            live=True,
            memory_reader=lambda: 8 * 1024**3,
        )
        self.assertEqual(result["qualification_scope"], "fresh_or_warm_qualified")
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertIn("reliability_target_not_met", result["evidence_limits"])

    def test_ios_requires_explicit_host_reserve_before_tool_call(self):
        tools = FakeIosTools()
        result = run_ios({"allow_live_execution": True}, tools=tools, live=True)
        self.assertEqual(result["outcome"], "blocked")
        self.assertIn("host_reserve_not_provided", result["evidence_limits"])
        self.assertEqual(tools.calls, [])

        reserve = {
            "admitted": True,
            "available_bytes": 64 * 1024**3,
            "required_bytes": 6 * 1024**3,
        }
        with patch("scripts.workflows.routing._read_live_available_bytes", return_value=1 * 1024**3) as live_memory:
            result = run_ios(
                {"allow_live_execution": True, "host_reserve": reserve},
                tools=tools,
                live=True,
            )
        live_memory.assert_called_once_with()
        self.assertEqual(result["outcome"], "blocked")
        self.assertIn("live_host_memory_insufficient", result["evidence_limits"])
        self.assertEqual(tools.calls, [])

        result = run_ios(
            {
                "allow_live_execution": True,
                "qualification": {"qualified": True},
                "host_reserve": {
                    "admitted": True,
                    "available_bytes": 8 * 1024**3,
                    "required_bytes": 6 * 1024**3,
                },
            },
            tools=tools,
            live=True,
            memory_reader=lambda: 8 * 1024**3,
        )
        self.assertEqual(result["outcome"], "blocked")
        self.assertIn("qualification_not_verified", result["evidence_limits"])
        self.assertEqual(tools.calls, [])

    def test_cgroup_memory_is_effective_across_ancestors_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            membership = root / "membership"
            membership.write_text("0::/parent/leaf\n")
            parent = root / "parent"
            leaf = parent / "leaf"
            leaf.mkdir(parents=True)
            # Native cgroup v2 omits memory.max at the hierarchy root.
            (parent / "memory.max").write_text("4096")
            (parent / "memory.current").write_text("4000")
            (leaf / "memory.max").write_text("max")
            read = routing._read_cgroup_available_bytes
            self.assertEqual(read(root, membership), (True, 96))
            (leaf / "memory.max").write_text("2048")
            self.assertEqual(read(root, membership), (True, None))
            (leaf / "memory.current").write_text("2049")
            self.assertEqual(read(root, membership), (True, 0))
            (leaf / "memory.current").write_text("bad")
            self.assertEqual(read(root, membership), (True, None))
        with patch.object(routing, "_read_cgroup_available_bytes", return_value=(True, None)):
            self.assertIsNone(routing._read_live_available_bytes())

    def test_x86sim_adapter_reuses_help_attested_run_probe_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli = root / "x86sim"
            cli.write_text("#!/bin/sh\n", encoding="utf-8")
            cli.chmod(0o700)
            upstream = root / "upstream"
            (upstream / "docs").mkdir(parents=True)
            (upstream / "docs" / "USAGE.md").write_text("## Device pool\n", encoding="utf-8")
            private_root = root / "private"
            private_root.mkdir(mode=0o700)
            config = {"cli": str(cli), "upstream": str(upstream), "root": str(private_root),
                      "count": 1, "count_two": 2, "expected_version": "0.13.1"}
            with patch("scripts.x86sim_pool_probe.documented_commands", return_value={"up": ["pool", "up"]}) as documented, \
                 patch("scripts.x86sim_pool_probe.run_probe", return_value={"one": {"runs": []}}) as probe:
                receipt = X86SimTools().provision(config)
        self.assertEqual(receipt, {"schema": 1, "one": {"runs": []}})
        documented.assert_called_once_with(upstream)
        probe.assert_called_once_with(
            cli, private_root, count=1, count_two=2,
            documented={"up": ["pool", "up"]}, upstream=upstream, expected_version="0.13.1",
        )

    def test_recovery_requires_each_requested_probe(self):
        receipt = _ios_receipt(two=True)
        receipt["two"]["runs"][0]["remaining_ready"] = False
        result = verify_ios_recovery(receipt, count=1, count_two=1)
        self.assertFalse(result["verified"])
        self.assertIn("two.remaining_ready", result["reasons"])

    def test_cli_route_is_offline_and_emits_one_json_object(self):
        payload = {
            "schema": 1,
            "baseline_cost": 1000,
            "qualification": {"schema": 1, "outcome": "passed", "qualified": True,
                              "decisions": [{"qualified": True, "eligible_backends": ["safe-vm"]}]},
            "candidates": [_candidate("safe-vm", 400)],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "route.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            stream = StringIO()
            with redirect_stdout(stream):
                code = main(["route", "--input", str(path)])
        self.assertEqual(code, 0)
        output = json.loads(stream.getvalue())
        self.assertEqual(output["selected_backend"], "safe-vm")

    def test_cli_ios_without_live_is_explicitly_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ios.json"
            path.write_text(json.dumps({"allow_live_execution": True}), encoding="utf-8")
            stream = StringIO()
            with redirect_stdout(stream):
                code = main(["ios", "--input", str(path)])
        self.assertNotEqual(code, 0)
        output = json.loads(stream.getvalue())
        self.assertEqual(output["outcome"], "blocked")
        self.assertEqual(output["live_execution"], "not_performed")

    def test_cli_rejects_malformed_input_with_bounded_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "malformed.json"
            path.write_text("{not-json", encoding="utf-8")
            stream = StringIO()
            with redirect_stdout(stream):
                code = main(["route", "--input", str(path)])
        self.assertNotEqual(code, 0)
        output = json.loads(stream.getvalue())
        self.assertIn("error", output)
        self.assertLessEqual(len(output["error"]), 256)


if __name__ == "__main__":
    unittest.main()
