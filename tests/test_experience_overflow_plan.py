"""Tests for N06 explicitly budgeted overflow planner."""

from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import overflow_plan


REPO_ROOT = Path(__file__).resolve().parent.parent


def _base_rich_scenario(
    *,
    scenario_id: str = "public-smoke",
    as_of_date: str = "2026-12-24",
    local_queue_wait_s: float = 900.0,
    local_execution_s: float = 300.0,
    local_uncertainty_s: float = 60.0,
    provider_id: str = "synthetic-cloud-a",
    eligible: bool = True,
    available: bool = True,
    setup_overhead_s: float = 30.0,
    remote_queue_wait_s: float = 15.0,
    remote_execution_s: float = 120.0,
    remote_uncertainty_s: float = 20.0,
    provider_currency: str = "USD",
    unit_price_per_minute: float | None = 0.5,
    billing_increment_s: int = 60,
    minimum_billable_s: int = 60,
    rate_card_reviewed_date: str = "2026-12-10",
    rate_card_max_age_days: int = 30,
    budget_currency: str = "USD",
    approved_limit: float | None = 2.0,
    visibility: str = "public",
    export_permitted: bool = True,
    consent_active: bool = True,
    allowlist_reviewed: bool = True,
    artifacts: list[str] | None = None,
    allowlist: list[str] | None = None,
) -> dict:
    if artifacts is None:
        artifacts = ["fixtures/public-smoke.apk"]
    if allowlist is None:
        allowlist = ["fixtures/public-smoke.apk"]
    return {
        "schema": 1,
        "scenario_id": scenario_id,
        "as_of_date": as_of_date,
        "local": {
            "queue_wait_s": local_queue_wait_s,
            "execution_s": local_execution_s,
            "uncertainty_s": local_uncertainty_s,
        },
        "provider": {
            "provider_id": provider_id,
            "eligible": eligible,
            "available": available,
            "setup_overhead_s": setup_overhead_s,
            "remote_queue_wait_s": remote_queue_wait_s,
            "execution_s": remote_execution_s,
            "uncertainty_s": remote_uncertainty_s,
            "currency": provider_currency,
            "unit_price_per_minute": unit_price_per_minute,
            "billing_increment_s": billing_increment_s,
            "minimum_billable_s": minimum_billable_s,
            "rate_card_reviewed_date": rate_card_reviewed_date,
            "rate_card_max_age_days": rate_card_max_age_days,
        },
        "budget": {
            "currency": budget_currency,
            "approved_limit": approved_limit,
        },
        "artifact_policy": {
            "visibility": visibility,
            "export_permitted": export_permitted,
            "consent_active": consent_active,
            "allowlist_reviewed": allowlist_reviewed,
            "artifacts": artifacts,
            "allowlist": allowlist,
        },
    }


class TestOverflowPlan(unittest.TestCase):
    def test_worked_example_top_level_compact_local_only(self) -> None:
        request = {"schema": 1, "estimate": 3, "approved_limit": 2, "queue": 0}
        snapshot = copy.deepcopy(request)
        result = overflow_plan.evaluate(request)
        self.assertEqual(request, snapshot)
        self.assertEqual(result["route"], "local_only")
        self.assertEqual(result["cloud_submissions"], 0)
        self.assertEqual(result["uploads_performed"], 0)
        self.assertEqual(result["billing_requests"], 0)
        self.assertEqual(result["live_reservations"], 0)
        self.assertTrue(result["advisory_only"])
        self.assertFalse(result["booking_performed"])
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertIn("over_budget", result["blocking_reasons"])

    def test_worked_example_given_wrapper(self) -> None:
        request = {
            "schema": 1,
            "given": {"estimate": 3, "approved_limit": 2, "queue": 0},
        }
        result = overflow_plan.evaluate(request)
        self.assertEqual(result["route"], "local_only")
        self.assertEqual(result["cloud_submissions"], 0)
        self.assertIn("over_budget", result["blocking_reasons"])

    def test_permitted_public_fixture_proposes_overflow_without_dispatch(self) -> None:
        provider = overflow_plan.DisabledOverflowProvider()
        request = _base_rich_scenario()
        result = overflow_plan.evaluate(request)
        self.assertEqual(result["route"], "proposed_overflow")
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["blocking_reasons"], [])
        self.assertEqual(result["cloud_submissions"], 0)
        self.assertEqual(result["uploads_performed"], 0)
        self.assertEqual(result["billing_requests"], 0)
        self.assertEqual(result["live_reservations"], 0)
        self.assertTrue(result["advisory_only"])
        self.assertFalse(result["booking_performed"])
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(result["billable_seconds"], 180)
        self.assertEqual(result["estimated_cost"], 1.5)
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["local_total_s"], 1200.0)
        self.assertEqual(result["remote_total_s"], 165.0)
        self.assertEqual(result["time_saved_s"], 1035.0)
        for call in (provider.submit, provider.upload, provider.reserve, provider.bill):
            with self.assertRaises(RuntimeError):
                call(result)

    def test_acceptance_absent_budget_cap_or_private_apk_forces_local_only(self) -> None:
        huge_queue_missing_cap = _base_rich_scenario(
            local_queue_wait_s=7200.0,
            approved_limit=None,
        )
        res_cap = overflow_plan.evaluate(huge_queue_missing_cap)
        self.assertEqual(res_cap["route"], "local_only")
        self.assertIn("missing_budget_cap", res_cap["blocking_reasons"])
        self.assertEqual(res_cap["cloud_submissions"], 0)

        huge_queue_private = _base_rich_scenario(
            local_queue_wait_s=7200.0,
            visibility="private",
            export_permitted=False,
            artifacts=["builds/private-app.apk"],
            allowlist=["builds/private-app.apk"],
        )
        res_private = overflow_plan.evaluate(huge_queue_private)
        self.assertEqual(res_private["route"], "local_only")
        self.assertIn("private_export_not_permitted", res_private["blocking_reasons"])
        self.assertEqual(res_private["cloud_submissions"], 0)

    def test_all_fail_closed_gates_regardless_of_queue_length(self) -> None:
        cases = [
            ("unknown_cost", dict(unit_price_per_minute=None), "unknown_cost"),
            ("missing_cap", dict(approved_limit=None), "missing_budget_cap"),
            ("stale_rate_card", dict(rate_card_reviewed_date="2026-10-01", rate_card_max_age_days=30), "stale_rate_card"),
            ("future_rate_card", dict(rate_card_reviewed_date="2027-01-05"), "future_rate_card"),
            ("currency_mismatch", dict(provider_currency="EUR", budget_currency="USD"), "currency_mismatch"),
            ("not_eligible", dict(eligible=False), "provider_not_eligible"),
            ("unavailable", dict(available=False), "provider_unavailable"),
            ("private_denied", dict(visibility="private", export_permitted=False), "private_export_not_permitted"),
            ("consent_revoked", dict(consent_active=False), "consent_revoked"),
            ("allowlist_unreviewed", dict(allowlist_reviewed=False), "allowlist_not_reviewed"),
            ("artifact_not_allowed", dict(artifacts=["builds/extra.apk"]), "artifact_not_in_allowlist"),
            ("over_budget", dict(unit_price_per_minute=1.0, approved_limit=2.0), "over_budget"),
            ("local_faster", dict(local_queue_wait_s=0.0, local_execution_s=100.0), "local_faster_or_equal"),
        ]
        for name, overrides, expected_reason in cases:
            with self.subTest(name=name):
                kwargs = dict(local_queue_wait_s=7200.0)
                kwargs.update(overrides)
                result = overflow_plan.evaluate(_base_rich_scenario(**kwargs))
                self.assertEqual(result["route"], "local_only")
                self.assertEqual(result["outcome"], "blocked")
                self.assertIn(expected_reason, result["blocking_reasons"])
                self.assertEqual(result["cloud_submissions"], 0)
                self.assertEqual(result["uploads_performed"], 0)
                self.assertEqual(result["billing_requests"], 0)
                self.assertEqual(result["live_reservations"], 0)

    def test_billable_rounding_increment_minimum_and_setup_overhead(self) -> None:
        # setup=35s + execution=30s = 65s; ceil to 60s increment -> 120s.
        req_ceil = _base_rich_scenario(
            setup_overhead_s=35.0,
            remote_execution_s=30.0,
            billing_increment_s=60,
            minimum_billable_s=60,
            unit_price_per_minute=0.75,
            approved_limit=5.0,
        )
        res_ceil = overflow_plan.evaluate(req_ceil)
        self.assertEqual(res_ceil["billable_seconds"], 120)
        self.assertEqual(res_ceil["estimated_cost"], 1.5)

        # setup=10s + execution=15s = 25s; ceil to 15s -> 30s; minimum=180s wins.
        req_min = _base_rich_scenario(
            setup_overhead_s=10.0,
            remote_execution_s=15.0,
            billing_increment_s=15,
            minimum_billable_s=180,
            unit_price_per_minute=0.40,
            approved_limit=5.0,
        )
        res_min = overflow_plan.evaluate(req_min)
        self.assertEqual(res_min["billable_seconds"], 180)
        self.assertEqual(res_min["estimated_cost"], 1.2)

    def test_project_independence_across_currencies_and_policies(self) -> None:
        eu_policy = _base_rich_scenario(
            scenario_id="project-eu",
            provider_id="eu-lab",
            provider_currency="EUR",
            budget_currency="EUR",
            unit_price_per_minute=0.5,
            approved_limit=2.0,
            artifacts=["eu/fixture.apk"],
            allowlist=["eu/fixture.apk"],
        )
        br_policy = _base_rich_scenario(
            scenario_id="project-br",
            provider_id="br-lab",
            provider_currency="BRL",
            budget_currency="BRL",
            unit_price_per_minute=3.0,
            approved_limit=5.0,
            artifacts=["br/fixture.apk"],
            allowlist=["br/fixture.apk"],
        )
        eu_res = overflow_plan.evaluate(eu_policy)
        br_res = overflow_plan.evaluate(br_policy)
        self.assertEqual(eu_res["route"], "proposed_overflow")
        self.assertEqual(eu_res["currency"], "EUR")
        self.assertEqual(br_res["route"], "local_only")
        self.assertEqual(br_res["currency"], "BRL")
        self.assertIn("over_budget", br_res["blocking_reasons"])

    def test_example_fixture_determinism_and_no_network_or_subprocess(self) -> None:
        example_path = REPO_ROOT / "examples" / "ci" / "overflow-plan.json"
        original_bytes = example_path.read_bytes()

        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
        ):
            with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
                in_a = Path(dir_a) / "overflow-plan.json"
                in_b = Path(dir_b) / "overflow-plan.json"
                in_a.write_bytes(original_bytes)
                in_b.write_bytes(original_bytes)

                res_a = overflow_plan.evaluate(overflow_plan.load_request(in_a))
                res_b = overflow_plan.evaluate(overflow_plan.load_request(in_b))

                out_a = overflow_plan.write_report_atomic(Path(dir_a) / "report.json", res_a)
                out_b = overflow_plan.write_report_atomic(Path(dir_b) / "report.json", res_b)

                self.assertEqual(res_a, res_b)
                self.assertEqual(out_a.read_bytes(), out_b.read_bytes())
                self.assertEqual(in_a.read_bytes(), original_bytes)
                self.assertEqual(in_b.read_bytes(), original_bytes)
                self.assertEqual(os.stat(out_a).st_mode & 0o777, 0o600)

        self.assertEqual(res_a["mode"], "scenarios")
        self.assertEqual(res_a["scenario_count"], 3)
        self.assertEqual(res_a["cloud_submissions"], 0)
        by_id = {item["scenario_id"]: item for item in res_a["scenarios"]}
        self.assertEqual(by_id["permitted-public-fixture"]["route"], "proposed_overflow")
        self.assertEqual(by_id["private-build-denied"]["route"], "local_only")
        self.assertIn("private_export_not_permitted", by_id["private-build-denied"]["blocking_reasons"])
        self.assertEqual(by_id["stale-rate-card"]["route"], "local_only")
        self.assertIn("stale_rate_card", by_id["stale-rate-card"]["blocking_reasons"])

    def test_explicit_export_denial_blocks_public_artifacts_too(self) -> None:
        result = overflow_plan.evaluate(_base_rich_scenario(export_permitted=False))
        self.assertEqual(result["route"], "local_only")
        self.assertIn("export_not_permitted", result["blocking_reasons"])

    def test_undeclared_artifacts_cannot_be_treated_as_reviewed(self) -> None:
        result = overflow_plan.evaluate(_base_rich_scenario(artifacts=[]))
        self.assertEqual(result["route"], "local_only")
        self.assertIn("artifacts_not_declared", result["blocking_reasons"])

    def test_cap_is_compared_before_display_rounding(self) -> None:
        # 3 billable minutes * 0.6666668 = 2.0000004, which displays as 2.0.
        result = overflow_plan.evaluate(
            _base_rich_scenario(unit_price_per_minute=0.6666668, approved_limit=2.0)
        )
        self.assertEqual(result["route"], "local_only")
        self.assertIn("over_budget", result["blocking_reasons"])

    def test_upper_cost_is_compared_before_display_rounding(self) -> None:
        # 4 billable minutes in the worst case * 0.5000001 = 2.0000004.
        result = overflow_plan.evaluate(
            _base_rich_scenario(
                unit_price_per_minute=0.5000001, approved_limit=2.0, remote_uncertainty_s=60.0
            )
        )
        self.assertEqual(result["estimated_cost_upper"], 2.0)
        self.assertEqual(result["blocking_reasons"], ["over_budget_within_uncertainty"])

    def test_cost_equal_to_cap_is_allowed_despite_binary_float_noise(self) -> None:
        # 3 * 0.1 == 0.30000000000000004 in binary floating point.
        result = overflow_plan.evaluate(
            _base_rich_scenario(unit_price_per_minute=0.1, approved_limit=0.3)
        )
        self.assertEqual(result["route"], "proposed_overflow")

    def test_declared_uncertainty_can_block_the_proposal(self) -> None:
        # Saves 5s nominally, but the local estimate alone is +/- 600s.
        savings = overflow_plan.evaluate(
            _base_rich_scenario(
                local_queue_wait_s=0.0, local_execution_s=170.0, local_uncertainty_s=600.0
            )
        )
        self.assertEqual(savings["route"], "local_only")
        self.assertEqual(savings["blocking_reasons"], ["savings_within_uncertainty"])

        # Nominal cost 1.5 fits a cap of 2, but 900s of slack would bill 18 minutes.
        cost = overflow_plan.evaluate(
            _base_rich_scenario(local_queue_wait_s=7200.0, remote_uncertainty_s=900.0)
        )
        self.assertEqual(cost["route"], "local_only")
        self.assertEqual(cost["estimated_cost"], 1.5)
        self.assertEqual(cost["estimated_cost_upper"], 9.0)
        self.assertEqual(cost["blocking_reasons"], ["over_budget_within_uncertainty"])

    def test_remote_uncertainty_counts_against_the_saving(self) -> None:
        # Saves 35s with no local uncertainty; only the remote side can cancel it.
        kwargs = dict(
            local_queue_wait_s=0.0,
            local_execution_s=200.0,
            local_uncertainty_s=0.0,
            approved_limit=50.0,
        )
        for remote_uncertainty_s, reasons in ((34.0, []), (35.0, ["savings_within_uncertainty"])):
            with self.subTest(remote_uncertainty_s=remote_uncertainty_s):
                result = overflow_plan.evaluate(
                    _base_rich_scenario(remote_uncertainty_s=remote_uncertainty_s, **kwargs)
                )
                self.assertEqual(result["blocking_reasons"], reasons)

    def test_rate_card_expires_after_its_maximum_age(self) -> None:
        for reviewed, age, reasons in (
            ("2026-12-24", 0, []),
            ("2026-11-24", 30, []),
            ("2026-11-23", 31, ["stale_rate_card"]),
        ):
            with self.subTest(reviewed=reviewed):
                result = overflow_plan.evaluate(
                    _base_rich_scenario(rate_card_reviewed_date=reviewed, rate_card_max_age_days=30)
                )
                self.assertEqual(result["blocking_reasons"], reasons)
                self.assertEqual(result["rate_card_age_days"], age)

    def test_minimum_charge_is_rounded_up_to_whole_increments(self) -> None:
        result = overflow_plan.evaluate(
            _base_rich_scenario(
                setup_overhead_s=0.0,
                remote_execution_s=30.0,
                remote_uncertainty_s=0.0,
                billing_increment_s=60,
                minimum_billable_s=90,
                unit_price_per_minute=1.0,
                approved_limit=1.5,
            )
        )
        self.assertEqual(result["billable_seconds"], 120)
        self.assertEqual(result["blocking_reasons"], ["over_budget"])

    def test_amounts_in_different_currencies_are_never_compared(self) -> None:
        # 150 JPY is far less than 2 USD, so calling it over budget would be wrong.
        result = overflow_plan.evaluate(
            _base_rich_scenario(provider_currency="JPY", unit_price_per_minute=50.0)
        )
        self.assertEqual(result["route"], "local_only")
        self.assertEqual(result["blocking_reasons"], ["currency_mismatch"])
        self.assertEqual(result["estimated_cost"], 150.0)
        self.assertEqual(result["currency"], "JPY")
        self.assertEqual(result["budget_currency"], "USD")

    def test_saving_is_compared_before_display_rounding(self) -> None:
        # Saves 0.0000002s with 0.0000004s of uncertainty; both round to zero.
        result = overflow_plan.evaluate(
            _base_rich_scenario(
                local_queue_wait_s=0.0,
                local_execution_s=165.0000006,
                local_uncertainty_s=0.0000004,
                remote_execution_s=120.0000004,
                remote_uncertainty_s=0.0,
                approved_limit=50.0,
            )
        )
        self.assertEqual(result["blocking_reasons"], ["savings_within_uncertainty"])

    def test_equal_times_stay_local_because_nothing_is_saved(self) -> None:
        result = overflow_plan.evaluate(
            _base_rich_scenario(local_queue_wait_s=0.0, local_execution_s=165.0)
        )
        self.assertEqual(result["time_saved_s"], 0.0)
        self.assertEqual(result["blocking_reasons"], ["local_faster_or_equal"])

    def test_omitted_uncertainty_counts_as_zero(self) -> None:
        request = _base_rich_scenario(local_queue_wait_s=0.0, local_execution_s=166.0)
        del request["local"]["uncertainty_s"], request["provider"]["uncertainty_s"]
        result = overflow_plan.evaluate(request)
        self.assertEqual(result["route"], "proposed_overflow")
        self.assertEqual(
            result["uncertainty"], {"local_s": 0.0, "remote_s": 0.0, "combined_s": 0.0}
        )
        self.assertEqual(result["billable_seconds_upper"], result["billable_seconds"])

    def test_undated_batch_rejects_scenarios_with_different_dates(self) -> None:
        current = _base_rich_scenario(scenario_id="current")
        older = _base_rich_scenario(
            scenario_id="older", as_of_date="2026-10-05", rate_card_reviewed_date="2026-10-01"
        )
        del current["schema"], older["schema"]
        with self.assertRaises(ValueError):
            overflow_plan.evaluate({"schema": 1, "scenarios": [current, older]})
        older["as_of_date"] = "2026-12-24"
        batch = overflow_plan.evaluate({"schema": 1, "scenarios": [current, older]})
        self.assertEqual(batch["as_of_date"], "2026-12-24")
        self.assertEqual(batch["outcome"], "blocked")
        self.assertEqual(batch["scenarios"][1]["blocking_reasons"], ["stale_rate_card"])

    def test_batch_scenarios_share_the_batch_date(self) -> None:
        scenario = _base_rich_scenario(
            as_of_date="2026-01-02", rate_card_reviewed_date="2026-01-01"
        )
        del scenario["schema"]
        with self.assertRaises(ValueError):
            overflow_plan.evaluate(
                {"schema": 1, "as_of_date": "2026-12-24", "scenarios": [scenario]}
            )
        same_date = _base_rich_scenario()
        del same_date["schema"]
        batch = overflow_plan.evaluate(
            {"schema": 1, "as_of_date": "2026-12-24", "scenarios": [same_date]}
        )
        self.assertEqual(batch["outcome"], "passed")
        self.assertEqual(batch["proposed_overflow_count"], 1)
        self.assertEqual(batch["local_only_count"], 0)

    def test_compact_form_never_reports_an_unexplained_local_route(self) -> None:
        result = overflow_plan.evaluate(
            {"schema": 1, "estimate": 1, "approved_limit": 2, "queue": 0}
        )
        self.assertEqual(result["route"], "local_only")
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(result["blocking_reasons"], ["artifact_policy_not_supplied"])
        unknown = overflow_plan.evaluate(
            {"schema": 1, "estimate": None, "approved_limit": None, "queue": 0}
        )
        self.assertEqual(unknown["blocking_reasons"], ["missing_budget_cap", "unknown_cost"])

    def test_extreme_numbers_are_invalid_input_not_a_crash(self) -> None:
        for overrides in (
            {"approved_limit": 10**400},
            {"setup_overhead_s": 1.7e308, "remote_execution_s": 1.7e308},
            {"billing_increment_s": 10**400},
            {"rate_card_max_age_days": 10**400},
        ):
            with self.subTest(overrides=list(overrides)):
                with self.assertRaises(ValueError):
                    overflow_plan.evaluate(_base_rich_scenario(**overrides))

    def test_duplicate_scenario_ids_are_rejected(self) -> None:
        first = _base_rich_scenario()
        del first["schema"]
        with self.assertRaises(ValueError):
            overflow_plan.evaluate({"schema": 1, "scenarios": [first, copy.deepcopy(first)]})

    def test_green_and_broken_consumer_fixtures_disagree_only_on_policy(self) -> None:
        green = _base_rich_scenario(scenario_id="consumer-green")
        broken = _base_rich_scenario(
            scenario_id="consumer-broken",
            visibility="private",
            export_permitted=False,
            approved_limit=None,
        )
        green_result = overflow_plan.evaluate(green)
        broken_result = overflow_plan.evaluate(broken)
        self.assertEqual(green_result["route"], "proposed_overflow")
        self.assertEqual(broken_result["route"], "local_only")
        self.assertEqual(
            broken_result["blocking_reasons"],
            ["missing_budget_cap", "private_export_not_permitted"],
        )
        for field in ("local_total_s", "remote_total_s", "billable_seconds", "estimated_cost"):
            self.assertEqual(green_result[field], broken_result[field])
        for result in (green_result, broken_result):
            self.assertFalse(result["ci_required_checks_changed"])
            self.assertEqual(result["cloud_submissions"], 0)

    def test_validation_rejects_unknown_keys_and_bad_types(self) -> None:
        bad = _base_rich_scenario()
        bad["extra"] = 1
        with self.assertRaises(ValueError):
            overflow_plan.evaluate(bad)

        bad_bool = _base_rich_scenario()
        bad_bool["provider"]["eligible"] = 1
        with self.assertRaises(ValueError):
            overflow_plan.evaluate(bad_bool)

        bad_nan = _base_rich_scenario(approved_limit=float("nan"))
        with self.assertRaises(ValueError):
            overflow_plan.evaluate(bad_nan)

        bad_schema = {"schema": 2, "estimate": 1, "approved_limit": 2, "queue": 0}
        with self.assertRaises(ValueError):
            overflow_plan.evaluate(bad_schema)

    def test_secret_rejection_allows_ordinary_hyphenated_words(self) -> None:
        allowed = _base_rich_scenario(
            scenario_id="task-1",
            provider_id="disk-full-pool",
        )
        res = overflow_plan.evaluate(allowed)
        self.assertEqual(res["scenario_id"], "task-1")

        secret_key = _base_rich_scenario()
        secret_key["provider"]["api_key"] = "harmless-value"
        with self.assertRaises(ValueError) as ctx:
            overflow_plan.evaluate(secret_key)
        self.assertNotIn("harmless-value", str(ctx.exception))

        secret_token = _base_rich_scenario(provider_id="ghp_AbCdEf1234567890")
        with self.assertRaises(ValueError) as ctx:
            overflow_plan.evaluate(secret_token)
        self.assertNotIn("ghp_AbCdEf1234567890", str(ctx.exception))

    def test_io_rejects_symlinks_traversal_dangling_dir_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_dir = root / "real"
            real_dir.mkdir()
            valid = real_dir / "req.json"
            valid.write_text(json.dumps({"schema": 1, "estimate": 3, "approved_limit": 2, "queue": 0}))

            link_dir = root / "linkdir"
            link_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                overflow_plan.load_request(link_dir / "req.json")
            with self.assertRaises(ValueError):
                overflow_plan.load_request(link_dir / ".." / "real" / "req.json")
            with self.assertRaises(ValueError):
                overflow_plan.write_report_atomic(link_dir / ".." / "out.json", {"ok": True})

            dangling = root / "dangling.json"
            dangling.symlink_to(root / "missing.json")
            with self.assertRaises(ValueError):
                overflow_plan.load_request(dangling)
            with self.assertRaises(ValueError):
                overflow_plan.write_report_atomic(dangling, {"ok": True})

            with self.assertRaises(ValueError):
                overflow_plan.load_request(real_dir)
            with self.assertRaises(ValueError):
                overflow_plan.write_report_atomic(real_dir, {"ok": True})

            huge = root / "huge.json"
            huge.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                overflow_plan.load_request(huge)

            dup = root / "dup.json"
            dup.write_text('{"schema": 1, "schema": 1, "estimate": 3, "approved_limit": 2, "queue": 0}')
            with self.assertRaises(ValueError):
                overflow_plan.load_request(dup)


if __name__ == "__main__":
    unittest.main()
