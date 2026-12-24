"""Tests for F04 offline cost-per-correct-task accounting."""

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

from scripts.experience.cost_per_goal import (
    evaluate,
    load_request,
    write_report_atomic,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "agents" / "cost-per-goal.json"


class CostPerGoalTests(unittest.TestCase):
    def test_worked_example_compact_form(self) -> None:
        request = {
            "schema": 1,
            "attempts": [
                {"tokens": 100, "verified": True},
                {"tokens": 40, "verified": False},
            ],
        }
        snapshot = copy.deepcopy(request)
        report = evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(report["observed_tokens"], 140)
        self.assertEqual(report["verified_goals"], 1)
        self.assertEqual(report["tokens_per_goal"], 140)
        self.assertTrue(report["per_goal_defined"])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_example_fixture_compares_policies_and_deduplicates(self) -> None:
        request = load_request(EXAMPLE_FIXTURE)
        report = evaluate(request)

        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["duplicate_receipts_ignored"], 1)
        self.assertTrue(report["same_frozen_seeds"])

        policies = report["policies"]
        self.assertEqual(set(policies), {"semantic_only", "image_assisted"})

        sem = policies["semantic_only"]
        # call-sem-1 (1500) deduplicated + call-sem-2 (1150) + call-sem-3 (1000) = 3650
        self.assertEqual(sem["observed_tokens"], 3650)
        self.assertEqual(sem["verified_goals"], 2)
        self.assertEqual(sem["tokens_per_goal"], 1825)
        self.assertEqual(sem["total_calls"], 3)
        self.assertEqual(sem["duplicate_receipts_ignored"], 1)
        self.assertEqual(sem["failed_attempts"], 1)
        self.assertEqual(sem["serialized_bytes"], 45400)
        self.assertEqual(sem["device_time_ms"], 10900)
        self.assertEqual(sem["token_coverage"], 1.0)
        self.assertEqual(sem["price_coverage"], 1.0)
        self.assertEqual(sem["cost_status"], "complete")
        # input: 1200+900+800 = 2900 @ $0.50/1M = 0.00145; output: 300+250+200 = 750 @ $1.50/1M = 0.001125
        self.assertAlmostEqual(sem["known_cost_usd"], 0.002575, places=8)
        self.assertAlmostEqual(sem["total_cost_usd"], 0.002575, places=8)

        img = policies["image_assisted"]
        # call-img-1 (2800) + call-img-2 (2450) = 5250
        self.assertEqual(img["observed_tokens"], 5250)
        self.assertEqual(img["verified_goals"], 2)
        self.assertEqual(img["tokens_per_goal"], 2625)
        self.assertEqual(img["total_calls"], 2)
        self.assertEqual(img["serialized_bytes"], 460000)
        self.assertEqual(img["device_time_ms"], 9700)
        self.assertEqual(img["cost_status"], "complete")
        # input: 2400+2100 = 4500 @ $2.0/1M = 0.009; output: 400+350 = 750 @ $6.0/1M = 0.0045
        self.assertAlmostEqual(img["known_cost_usd"], 0.0135, places=8)
        self.assertAlmostEqual(img["total_cost_usd"], 0.0135, places=8)

        cmp = report["policy_comparison"]
        self.assertTrue(cmp["same_frozen_seeds"])
        self.assertEqual(cmp["lowest_tokens_per_goal_policy"], "semantic_only")
        self.assertEqual(cmp["lowest_cost_per_goal_policy"], "semantic_only")

    def test_unknown_token_usage_never_produces_zero_dollar_estimate(self) -> None:
        request = {
            "schema": 1,
            "pricing_version": "v1",
            "pricing": {
                "m1": {"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 3.0},
            },
            "attempts": [
                {
                    "attempt_id": "a1",
                    "policy": "semantic_only",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "verified",
                    "verified": True,
                }
            ],
            "calls": [
                {
                    "call_id": "c1",
                    "attempt_id": "a1",
                    "model_revision": "m1",
                    "serialized_bytes": 512,
                    "input_tokens": None,
                    "output_tokens": None,
                }
            ],
        }
        report = evaluate(request)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertTrue(report["partial_usage"])
        self.assertEqual(report["calls_with_unknown_tokens"], 1)
        self.assertEqual(report["token_coverage"], 0.0)
        self.assertIsNone(report["total_cost_usd"])
        self.assertIsNone(report["known_cost_usd"])
        self.assertNotEqual(report["cost_status"], "complete")
        self.assertEqual(report["policies"]["semantic_only"]["cost_status"], "unknown")

    def test_conflicting_duplicate_call_id_raises(self) -> None:
        request = {
            "schema": 1,
            "attempts": [
                {
                    "attempt_id": "a1",
                    "policy": "p1",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "verified",
                    "verified": True,
                }
            ],
            "calls": [
                {
                    "call_id": "dup-1",
                    "attempt_id": "a1",
                    "model_revision": "m1",
                    "input_tokens": 100,
                    "output_tokens": 20,
                },
                {
                    "call_id": "dup-1",
                    "attempt_id": "a1",
                    "model_revision": "m1",
                    "input_tokens": 999,
                    "output_tokens": 20,
                },
            ],
        }
        with self.assertRaisesRegex(ValueError, "conflicting"):
            evaluate(request)

    def test_zero_verified_goals_marks_ratio_undefined(self) -> None:
        request = {
            "schema": 1,
            "attempts": [
                {"tokens": 100, "verified": False},
                {"tokens": 50, "verified": False},
            ],
        }
        report = evaluate(request)
        self.assertEqual(report["observed_tokens"], 150)
        self.assertEqual(report["verified_goals"], 0)
        self.assertFalse(report["per_goal_defined"])
        self.assertIsNone(report["tokens_per_goal"])
        self.assertEqual(report["outcome"], "inconclusive")

    def test_missing_model_price_keeps_total_cost_none(self) -> None:
        request = {
            "schema": 1,
            "pricing_version": "partial-rates",
            "pricing": {
                "priced-model": {"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 2.0},
            },
            "attempts": [
                {
                    "attempt_id": "a1",
                    "policy": "p1",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "verified",
                    "verified": True,
                }
            ],
            "calls": [
                {
                    "call_id": "c1",
                    "attempt_id": "a1",
                    "model_revision": "priced-model",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                },
                {
                    "call_id": "c2",
                    "attempt_id": "a1",
                    "model_revision": "unpriced-model",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                },
            ],
        }
        report = evaluate(request)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["missing_price_calls"], 1)
        self.assertEqual(report["missing_price_models"], ["unpriced-model"])
        self.assertEqual(report["price_coverage"], 0.5)
        self.assertEqual(report["cost_status"], "partial")
        self.assertAlmostEqual(report["known_cost_usd"], 0.002, places=8)
        self.assertIsNone(report["total_cost_usd"])

    def test_distinct_verified_goals_deduplicated_in_denominator(self) -> None:
        request = {
            "schema": 1,
            "attempts": [
                {
                    "attempt_id": "a1",
                    "policy": "p1",
                    "goal_id": "task-1",
                    "seed": 7,
                    "status": "verified",
                    "verified": True,
                },
                {
                    "attempt_id": "a2",
                    "policy": "p1",
                    "goal_id": "task-1",
                    "seed": 7,
                    "status": "verified",
                    "verified": True,
                },
                {
                    "attempt_id": "a3",
                    "policy": "p1",
                    "goal_id": "task-1",
                    "seed": 7,
                    "status": "abandoned",
                    "verified": False,
                },
            ],
            "calls": [
                {
                    "call_id": "c1",
                    "attempt_id": "a1",
                    "model_revision": "m1",
                    "tokens": 100,
                },
                {
                    "call_id": "c2",
                    "attempt_id": "a2",
                    "model_revision": "m1",
                    "tokens": 120,
                },
                {
                    "call_id": "c3",
                    "attempt_id": "a3",
                    "model_revision": "m1",
                    "tokens": 80,
                },
            ],
        }
        report = evaluate(request)
        self.assertEqual(report["verified_goals"], 1)
        self.assertEqual(report["observed_tokens"], 300)
        self.assertEqual(report["tokens_per_goal"], 300)

    def test_project_independence_two_catalogs_and_pricing_tables(self) -> None:
        catalog_alpha = {
            "schema": 1,
            "pricing_version": "alpha-v1",
            "pricing": {
                "alpha-m": {"input_per_1m_tokens": 10.0, "output_per_1m_tokens": 20.0},
            },
            "attempts": [
                {
                    "attempt_id": "alpha-1",
                    "policy": "alpha_pol",
                    "goal_id": "invoice-export",
                    "seed": 11,
                    "status": "verified",
                    "verified": True,
                }
            ],
            "calls": [
                {
                    "call_id": "ac-1",
                    "attempt_id": "alpha-1",
                    "model_revision": "alpha-m",
                    "input_tokens": 1000,
                    "output_tokens": 1000,
                }
            ],
        }
        catalog_beta = {
            "schema": 1,
            "pricing_version": "beta-v1",
            "pricing": {
                "beta-m": {"input_per_1m_tokens": 0.25, "output_per_1m_tokens": 0.75},
            },
            "attempts": [
                {
                    "attempt_id": "beta-1",
                    "policy": "beta_pol",
                    "goal_id": "workout-log",
                    "seed": 42,
                    "status": "verified",
                    "verified": True,
                }
            ],
            "calls": [
                {
                    "call_id": "bc-1",
                    "attempt_id": "beta-1",
                    "model_revision": "beta-m",
                    "input_tokens": 1000,
                    "output_tokens": 1000,
                }
            ],
        }
        rep_a = evaluate(catalog_alpha)
        rep_b = evaluate(catalog_beta)
        self.assertAlmostEqual(rep_a["total_cost_usd"], 0.03, places=8)
        self.assertAlmostEqual(rep_b["total_cost_usd"], 0.001, places=8)

    def test_determinism_and_no_network_or_subprocess(self) -> None:
        raw = EXAMPLE_FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            p1 = Path(d1) / "req.json"
            p2 = Path(d2) / "req.json"
            p1.write_bytes(raw)
            p2.write_bytes(raw)
            with mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")), \
                 mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")):
                r1 = evaluate(load_request(p1))
                r2 = evaluate(load_request(p2))
            self.assertEqual(r1, r2)
            self.assertEqual(p1.read_bytes(), raw)
            self.assertEqual(p2.read_bytes(), raw)
            out = Path(d1) / "report.json"
            write_report_atomic(out, r1)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), r1)

    def test_validation_rejects_prompt_secrets_and_unknown_keys(self) -> None:
        for bad in (
            {"schema": 1, "attempts": [], "prompt": "secret user prompt"},
            {"schema": 1, "attempts": [], "screen_text": "hello"},
            {"schema": 1, "attempts": [], "auth_token": "abc"},
            {"schema": 1, "attempts": [], "api_key": "abc"},
            {"schema": 1, "attempts": [], "password": "abc"},
            {
                "schema": 1,
                "attempts": [
                    {
                        "attempt_id": "a1",
                        "policy": "p1",
                        "goal_id": "ghp_1234567890abcdef",
                        "seed": 1,
                        "status": "verified",
                        "verified": True,
                    }
                ],
            },
            {
                "schema": 1,
                "attempts": [
                    {
                        "attempt_id": "a1",
                        "policy": "p1",
                        "goal_id": "g1",
                        "seed": 1,
                        "status": "verified",
                        "verified": True,
                        "tokens": -1,
                    }
                ],
            },
            {
                "schema": 2,
                "attempts": [],
            },
        ):
            with self.assertRaises(ValueError):
                evaluate(bad)

        # Ordinary hyphenated identifiers remain valid.
        ok = evaluate(
            {
                "schema": 1,
                "attempts": [
                    {
                        "attempt_id": "task-1",
                        "policy": "disk-full",
                        "goal_id": "goal-alpha",
                        "seed": 1,
                        "status": "verified",
                        "verified": True,
                        "tokens": 10,
                    }
                ],
            }
        )
        self.assertEqual(ok["verified_goals"], 1)

    def test_unlinked_failed_attempt_with_unknown_tokens_marks_inconclusive(self) -> None:
        request = {
            "schema": 1,
            "pricing_version": "v1",
            "pricing": {
                "m1": {"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 3.0},
            },
            "attempts": [
                {
                    "attempt_id": "a1",
                    "policy": "semantic_only",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "verified",
                    "verified": True,
                },
                {
                    "attempt_id": "a2",
                    "policy": "semantic_only",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "failed",
                    "verified": False,
                    "tokens": None,
                },
            ],
            "calls": [
                {
                    "call_id": "c1",
                    "attempt_id": "a1",
                    "model_revision": "m1",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                }
            ],
        }
        report = evaluate(request)
        pol = report["policies"]["semantic_only"]

        self.assertEqual(report["outcome"], "inconclusive")
        self.assertTrue(report["partial_usage"])
        self.assertTrue(pol["partial_usage"])
        self.assertLess(report["token_coverage"], 1.0)
        self.assertLess(pol["token_coverage"], 1.0)
        self.assertLess(report["price_coverage"], 1.0)
        self.assertLess(pol["price_coverage"], 1.0)
        self.assertEqual(report["token_coverage"], 0.5)
        self.assertEqual(pol["token_coverage"], 0.5)
        self.assertEqual(report["price_coverage"], 0.5)
        self.assertEqual(pol["price_coverage"], 0.5)
        self.assertIsNone(report["total_cost_usd"])
        self.assertIsNone(pol["total_cost_usd"])
        self.assertEqual(report["cost_status"], "partial")
        self.assertEqual(pol["cost_status"], "partial")

    def test_unlinked_failed_attempt_with_known_tokens_marks_inconclusive(self) -> None:
        request = {
            "schema": 1,
            "pricing_version": "v1",
            "pricing": {
                "m1": {"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 3.0},
            },
            "attempts": [
                {
                    "attempt_id": "a1",
                    "policy": "semantic_only",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "verified",
                    "verified": True,
                },
                {
                    "attempt_id": "a2",
                    "policy": "semantic_only",
                    "goal_id": "g1",
                    "seed": 1,
                    "status": "failed",
                    "verified": False,
                    "tokens": 400,
                },
            ],
            "calls": [
                {
                    "call_id": "c1",
                    "attempt_id": "a1",
                    "model_revision": "m1",
                    "input_tokens": 1000,
                    "output_tokens": 500,
                }
            ],
        }
        report = evaluate(request)
        pol = report["policies"]["semantic_only"]

        self.assertEqual(report["observed_tokens"], 1900)
        self.assertEqual(pol["observed_tokens"], 1900)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertLess(report["price_coverage"], 1.0)
        self.assertLess(pol["price_coverage"], 1.0)
        self.assertEqual(report["price_coverage"], 0.5)
        self.assertEqual(pol["price_coverage"], 0.5)
        self.assertIsNone(report["total_cost_usd"])
        self.assertIsNone(pol["total_cost_usd"])
        self.assertEqual(report["cost_status"], "partial")
        self.assertEqual(pol["cost_status"], "partial")

    def test_partial_split_mismatch_raises(self) -> None:
        for call_override in (
            {"input_tokens": 100, "output_tokens": None, "tokens": 50},
            {"input_tokens": None, "output_tokens": 100, "tokens": 50},
        ):
            with self.subTest(call_override=call_override):
                request = {
                    "schema": 1,
                    "attempts": [
                        {
                            "attempt_id": "a1",
                            "policy": "p1",
                            "goal_id": "g1",
                            "seed": 1,
                            "status": "verified",
                            "verified": True,
                        }
                    ],
                    "calls": [
                        {
                            "call_id": "c1",
                            "attempt_id": "a1",
                            "model_revision": "m1",
                            **call_override,
                        }
                    ],
                }
                with self.assertRaises(ValueError):
                    evaluate(request)

    def test_io_rejects_symlinks_dirs_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.json"
            real.write_text('{"schema": 1, "attempts": []}', encoding="utf-8")

            link = root / "link.json"
            link.symlink_to(real)
            with self.assertRaises(ValueError):
                load_request(link)

            dangling = root / "dangling.json"
            dangling.symlink_to(root / "missing.json")
            with self.assertRaises(ValueError):
                write_report_atomic(dangling, {"schema": 1})

            target_dir = root / "dir"
            target_dir.mkdir()
            with self.assertRaises(ValueError):
                write_report_atomic(target_dir, {"schema": 1})

            sub = root / "sub"
            sub.mkdir()
            ancestor_link = root / "ancestor"
            ancestor_link.symlink_to(sub)
            with self.assertRaises(ValueError):
                load_request(ancestor_link / "real.json")

            big = root / "big.json"
            big.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                load_request(big)

            # Writing through a symlinked ancestor must not create subdirectories inside target.
            with self.assertRaises(ValueError):
                write_report_atomic(ancestor_link / "new_sub" / "report.json", {"schema": 1})
            self.assertFalse((sub / "new_sub").exists())

            # Symlinked ancestor followed by '..' must also be rejected before mkdir/write.
            victim_deep = root / "victim" / "deep"
            victim_deep.mkdir(parents=True)
            deep_link = root / "deep_link"
            deep_link.symlink_to(victim_deep)
            with self.assertRaises(ValueError):
                write_report_atomic(deep_link / ".." / "escaped_sub" / "report.json", {"schema": 1})
            self.assertFalse((root / "victim" / "escaped_sub").exists())
            with self.assertRaises(ValueError):
                write_report_atomic(deep_link / ".." / "report.json", {"schema": 1})
            self.assertFalse((root / "victim" / "report.json").exists())

    def test_additive_cached_tokens_preserved_in_observed_tokens(self) -> None:
        report = evaluate(
            {
                "schema": 1,
                "pricing": {"m1": {"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 2.0}},
                "attempts": [
                    {
                        "attempt_id": "a1",
                        "policy": "p1",
                        "goal_id": "g1",
                        "seed": 1,
                        "status": "verified",
                        "verified": True,
                    }
                ],
                "calls": [
                    {
                        "call_id": "c1",
                        "attempt_id": "a1",
                        "model_revision": "m1",
                        "input_tokens": 1000,
                        "output_tokens": 200,
                        "cached_tokens": 500,
                        "tokens": 1700,
                    }
                ],
            }
        )
        self.assertEqual(report["observed_tokens"], 1700)
        self.assertEqual(report["policies"]["p1"]["observed_tokens"], 1700)


if __name__ == "__main__":
    unittest.main()
