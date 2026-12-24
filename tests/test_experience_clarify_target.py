"""Unit tests for offline clarification and target disambiguation (F02)."""

from __future__ import annotations

import copy
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience.clarify_target import evaluate, load_request, write_report_atomic

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "agents" / "clarify-target.json"


def _ana_candidates() -> list[dict]:
    return [
        {
            "id": 3,
            "label": "Ana",
            "available": True,
            "enabled": True,
            "row_key": "cust-row-3",
            "attributes": {
                "city": "Porto",
                "account_ref": "ACC-003",
                "tax_code": {"value": "TAX-PRIVATE-333", "sensitive": True},
            },
        },
        {
            "id": 8,
            "label": "Ana",
            "available": True,
            "enabled": True,
            "row_key": "cust-row-8",
            "attributes": {
                "city": "Lisbon",
                "account_ref": "ACC-008",
                "tax_code": {"value": "TAX-PRIVATE-888", "sensitive": True},
            },
        },
    ]


class ClarifyTargetTests(unittest.TestCase):
    def test_worked_example_ambiguous_then_answered(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": "snap-1",
            "generation": 1,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
        }
        snapshot_copy = copy.deepcopy(base_request)
        first = evaluate(base_request)
        self.assertEqual(base_request, snapshot_copy)
        self.assertEqual(first["decision"], "clarify")
        self.assertEqual(first["questions"], 1)
        self.assertIsNone(first["resolved_id"])
        self.assertFalse(first["authorized"])
        self.assertEqual(first["live_execution"], "not_performed")

        # Supply reply selecting ID 8 bound to the exact snapshot and generation.
        second_request = {
            **base_request,
            "reply": {
                "question_id": first["question_id"],
                "snapshot_id": "snap-1",
                "generation": 1,
                "selected_id": 8,
                "choice_kind": "non_secret",
            },
        }
        second = evaluate(second_request)
        self.assertEqual(second["decision"], "resolve")
        self.assertEqual(second["questions"], 1)
        self.assertEqual(second["resolved_id"], 8)
        self.assertTrue(second["authorized"])
        self.assertFalse(second["reply_discarded"])
        self.assertEqual(second["live_execution"], "not_performed")

    def test_worked_example_explicit_id_zero_questions(self) -> None:
        request = {
            "schema": 1,
            "snapshot_id": "snap-1",
            "generation": 1,
            "goal": {"target_id": 8},
            "candidates": _ana_candidates(),
        }
        result = evaluate(request)
        self.assertEqual(result["decision"], "resolve")
        self.assertEqual(result["questions"], 0)
        self.assertEqual(result["resolved_id"], 8)
        self.assertTrue(result["authorized"])
        self.assertEqual(result["live_execution"], "not_performed")

    def test_acceptance_fixture_scenarios_and_no_sensitive_disclosure(self) -> None:
        payload = load_request(EXAMPLE_FIXTURE)
        report = evaluate(payload)
        self.assertEqual(report["live_execution"], "not_performed")
        by_id = {row["id"]: row["result"] for row in report["results"]}

        # Two customers named Ana -> 1 question, sensitive values omitted.
        ana = by_id["duplicate-ana-clarify"]
        self.assertEqual(ana["decision"], "clarify")
        self.assertEqual(ana["questions"], 1)
        self.assertIsNone(ana["resolved_id"])
        self.assertNotEqual(ana["discriminator_field"], "tax_code")
        serialized = json.dumps(ana)
        self.assertNotIn("TAX-SECRET-333", serialized)
        self.assertNotIn("TAX-SECRET-888", serialized)
        self.assertNotIn("tax_code", serialized)

        # Unique account reference -> 0 questions.
        unique = by_id["unique-account-ref"]
        self.assertEqual(unique["decision"], "resolve")
        self.assertEqual(unique["questions"], 0)
        self.assertEqual(unique["resolved_id"], 8)
        self.assertTrue(unique["authorized"])

        # Unavailable account -> refusal.
        unavailable = by_id["unavailable-account"]
        self.assertEqual(unavailable["decision"], "refuse")
        self.assertEqual(unavailable["questions"], 0)
        self.assertIsNone(unavailable["resolved_id"])
        self.assertFalse(unavailable["authorized"])
        self.assertEqual(unavailable["reason"], "target_unavailable")

    def test_missing_required_date_slot_asks_one_bounded_question(self) -> None:
        request = {
            "schema": 1,
            "snapshot_id": "snap-date",
            "generation": 1,
            "goal": {
                "target_id": 8,
                "required_slots": ["date"],
                "slots": {},
            },
            "candidates": _ana_candidates(),
        }
        result = evaluate(request)
        self.assertEqual(result["decision"], "clarify")
        self.assertEqual(result["questions"], 1)
        self.assertIsNone(result["resolved_id"])
        self.assertEqual(result["missing_slot"], "date")
        self.assertIn("date", result["question"].lower())

        # Answering the missing date slot resolves the unique target.
        answered = evaluate(
            {
                **request,
                "reply": {
                    "question_id": result["question_id"],
                    "snapshot_id": "snap-date",
                    "generation": 1,
                    "slot": "date",
                    "slot_value": "2026-12-24",
                    "choice_kind": "non_secret",
                },
            }
        )
        self.assertEqual(answered["decision"], "resolve")
        self.assertEqual(answered["questions"], 1)
        self.assertEqual(answered["resolved_id"], 8)
        self.assertTrue(answered["authorized"])

    def test_constraints_applied_before_counting_candidates(self) -> None:
        request = {
            "schema": 1,
            "snapshot_id": "snap-c",
            "generation": 1,
            "goal": {"label": "Ana", "constraints": {"city": "Porto"}},
            "candidates": _ana_candidates(),
        }
        result = evaluate(request)
        self.assertEqual(result["decision"], "resolve")
        self.assertEqual(result["questions"], 0)
        self.assertEqual(result["resolved_id"], 3)

    def test_failure_case_reply_for_removed_or_replaced_row_cannot_authorize(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": "snap-2",
            "generation": 4,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
        }
        prompt = evaluate(base_request)
        self.assertEqual(prompt["decision"], "clarify")

        # Case A: Row 8 was removed during handoff.
        removed_result = evaluate(
            {
                **base_request,
                "reply": {
                    "question_id": prompt["question_id"],
                    "snapshot_id": "snap-2",
                    "generation": 4,
                    "selected_id": 8,
                    "choice_kind": "non_secret",
                },
                "post_reply_snapshot_id": "snap-3",
                "post_reply_generation": 5,
                "post_reply_candidates": [_ana_candidates()[0]],
            }
        )
        self.assertEqual(removed_result["decision"], "refuse")
        self.assertIsNone(removed_result["resolved_id"])
        self.assertFalse(removed_result["authorized"])
        self.assertTrue(removed_result["reply_discarded"])
        self.assertEqual(removed_result["reason"], "candidate_removed_or_replaced")

        # Case B: A different row replaced ID 8 at the same slot and same label.
        replacement_candidates = [
            _ana_candidates()[0],
            {
                "id": 8,
                "label": "Ana",
                "available": True,
                "enabled": True,
                "row_key": "cust-row-999-replacement",
                "attributes": {
                    "city": "Lisbon",
                    "account_ref": "ACC-999",
                    "tax_code": {"value": "TAX-PRIVATE-999", "sensitive": True},
                },
            },
        ]
        replaced_result = evaluate(
            {
                **base_request,
                "reply": {
                    "question_id": prompt["question_id"],
                    "snapshot_id": "snap-2",
                    "generation": 4,
                    "selected_id": 8,
                    "choice_kind": "non_secret",
                },
                "post_reply_snapshot_id": "snap-3",
                "post_reply_generation": 5,
                "post_reply_candidates": replacement_candidates,
            }
        )
        self.assertEqual(replaced_result["decision"], "refuse")
        self.assertIsNone(replaced_result["resolved_id"])
        self.assertFalse(replaced_result["authorized"])
        self.assertTrue(replaced_result["reply_discarded"])
        self.assertEqual(replaced_result["reason"], "candidate_removed_or_replaced")

    def test_stale_snapshot_or_generation_reply_is_discarded(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": "snap-10",
            "generation": 2,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
        }
        prompt = evaluate(base_request)

        for override in (
            {"snapshot_id": "snap-9"},
            {"generation": 1},
            {"question_id": "wrong-question-id"},
        ):
            reply = {
                "question_id": prompt["question_id"],
                "snapshot_id": "snap-10",
                "generation": 2,
                "selected_id": 8,
                "choice_kind": "non_secret",
                **override,
            }
            result = evaluate({**base_request, "reply": reply})
            self.assertEqual(result["decision"], "refuse")
            self.assertIsNone(result["resolved_id"])
            self.assertFalse(result["authorized"])
            self.assertTrue(result["reply_discarded"])
            self.assertEqual(result["reason"], "stale_reply")

    def test_expired_handoff_reply_is_discarded(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": "snap-10",
            "generation": 2,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
            "handoff": {
                "snapshot_id": "snap-10",
                "generation": 2,
                "choice_kind": "non_secret",
                "expires_at": 100,
            },
        }
        prompt = evaluate(base_request)
        result = evaluate(
            {
                **base_request,
                "reply": {
                    "question_id": prompt["question_id"],
                    "snapshot_id": "snap-10",
                    "generation": 2,
                    "selected_id": 8,
                    "choice_kind": "non_secret",
                    "timestamp": 101,
                },
            }
        )
        self.assertEqual(result["decision"], "refuse")
        self.assertEqual(result["reason"], "stale_reply")
        self.assertTrue(result["reply_discarded"])
        self.assertFalse(result["authorized"])

    def test_selected_id_cannot_bypass_missing_required_slot(self) -> None:
        for candidates in (_ana_candidates(), [_ana_candidates()[1]]):
            with self.subTest(candidate_count=len(candidates)):
                base_request = {
                    "schema": 1,
                    "snapshot_id": 10,
                    "generation": 2,
                    "goal": {"label": "Ana", "required_slots": ["date"], "slots": {}},
                    "candidates": candidates,
                }
                result = evaluate(
                    {
                        **base_request,
                        "reply": {
                            "snapshot_id": 10,
                            "generation": 2,
                            "selected_id": 8,
                        },
                    }
                )
                self.assertEqual(result["decision"], "refuse")
                self.assertEqual(result["reason"], "invalid_reply_slot")
                self.assertIsNone(result["resolved_id"])
                self.assertFalse(result["authorized"])
                self.assertTrue(result["reply_discarded"])

    def test_filling_first_missing_slot_asks_for_next_missing_slot(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": "snap-multi-slot",
            "generation": 1,
            "goal": {
                "target_id": 8,
                "required_slots": ["date", "time"],
                "slots": {},
            },
            "candidates": _ana_candidates(),
        }
        prompt = evaluate(base_request)
        self.assertEqual(prompt["decision"], "clarify")
        self.assertEqual(prompt["missing_slot"], "date")

        after_first = evaluate(
            {
                **base_request,
                "reply": {
                    "question_id": prompt["question_id"],
                    "snapshot_id": "snap-multi-slot",
                    "generation": 1,
                    "slot": "date",
                    "slot_value": "2026-12-24",
                    "choice_kind": "non_secret",
                },
            }
        )
        self.assertEqual(after_first["decision"], "clarify")
        self.assertEqual(after_first["reason"], "missing_required_slot")
        self.assertEqual(after_first["missing_slot"], "time")
        self.assertIsNone(after_first["resolved_id"])
        self.assertFalse(after_first["authorized"])

    def test_omitted_reply_timestamp_with_expiring_handoff_is_discarded(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": 10,
            "generation": 2,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
            "handoff": {
                "snapshot_id": 10,
                "generation": 2,
                "expires_at": 100,
            },
        }
        result = evaluate(
            {
                **base_request,
                "reply": {
                    "snapshot_id": 10,
                    "generation": 2,
                    "selected_id": 8,
                },
            }
        )
        self.assertEqual(result["decision"], "refuse")
        self.assertEqual(result["reason"], "stale_reply")
        self.assertIsNone(result["resolved_id"])
        self.assertFalse(result["authorized"])
        self.assertTrue(result["reply_discarded"])

    def test_omitted_reply_snapshot_or_generation_is_discarded(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": 10,
            "generation": 2,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
        }
        for reply in (
            {"selected_id": 8},
            {"snapshot_id": 10, "selected_id": 8},
            {"generation": 2, "selected_id": 8},
        ):
            with self.subTest(reply=reply):
                result = evaluate({**base_request, "reply": reply})
                self.assertEqual(result["decision"], "refuse")
                self.assertEqual(result["reason"], "stale_reply")
                self.assertIsNone(result["resolved_id"])
                self.assertFalse(result["authorized"])
                self.assertTrue(result["reply_discarded"])

    def test_omitted_reply_question_id_with_handoff_question_id_is_discarded(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": 10,
            "generation": 2,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
        }
        prompt = evaluate(base_request)
        for handoff_qid in ("clarify-wrongid0000000", prompt["question_id"]):
            with self.subTest(handoff_question_id=handoff_qid):
                result = evaluate(
                    {
                        **base_request,
                        "handoff": {
                            "question_id": handoff_qid,
                            "snapshot_id": 10,
                            "generation": 2,
                        },
                        "reply": {
                            "snapshot_id": 10,
                            "generation": 2,
                            "selected_id": 8,
                        },
                    }
                )
                self.assertEqual(result["decision"], "refuse")
                self.assertEqual(result["reason"], "stale_reply")
                self.assertIsNone(result["resolved_id"])
                self.assertFalse(result["authorized"])
                self.assertTrue(result["reply_discarded"])

    def test_handoff_acknowledgment_rejects_sensitive_or_credential_choices(self) -> None:
        base_request = {
            "schema": 1,
            "snapshot_id": "snap-10",
            "generation": 2,
            "goal": {"label": "Ana"},
            "candidates": _ana_candidates(),
        }
        with self.assertRaises(ValueError):
            evaluate({**base_request, "handoff": {"choice_kind": "sensitive"}})
        with self.assertRaises(ValueError):
            evaluate(
                {
                    **base_request,
                    "reply": {"selected_id": 8, "choice_kind": "credential"},
                }
            )

    def test_project_independence_warehouse_skus(self) -> None:
        request = {
            "schema": 1,
            "id_field": "sku",
            "label_field": "model",
            "snapshot_id": "inv-42",
            "generation": 7,
            "goal": {"label": "Valve-X"},
            "candidates": [
                {
                    "sku": "WH-A-100",
                    "model": "Valve-X",
                    "available": True,
                    "enabled": True,
                    "attributes": {"bay": "north-2", "calibration_key": {"value": "CAL-999", "sensitive": True}},
                },
                {
                    "sku": "WH-B-200",
                    "model": "Valve-X",
                    "available": True,
                    "enabled": True,
                    "attributes": {"bay": "south-5", "calibration_key": {"value": "CAL-111", "sensitive": True}},
                },
            ],
        }
        ambiguous = evaluate(request)
        self.assertEqual(ambiguous["decision"], "clarify")
        self.assertEqual(ambiguous["questions"], 1)
        self.assertEqual(ambiguous["discriminator_field"], "bay")
        self.assertNotIn("CAL-999", json.dumps(ambiguous))

        unique = evaluate({**request, "goal": {"target_id": "WH-B-200"}})
        self.assertEqual(unique["decision"], "resolve")
        self.assertEqual(unique["questions"], 0)
        self.assertEqual(unique["resolved_id"], "WH-B-200")

    def test_determinism_and_no_network_or_subprocess(self) -> None:
        raw_bytes = EXAMPLE_FIXTURE.read_bytes()
        outputs = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                in_path = Path(tmp) / "input.json"
                out_path = Path(tmp) / "report.json"
                in_path.write_bytes(raw_bytes)
                with (
                    mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")),
                    mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
                ):
                    loaded = load_request(in_path)
                    report = evaluate(loaded)
                write_report_atomic(out_path, report)
                self.assertEqual(in_path.read_bytes(), raw_bytes)
                mode = stat.S_IMODE(out_path.stat().st_mode)
                self.assertEqual(mode, 0o600)
                outputs.append(json.loads(out_path.read_text(encoding="utf-8")))
        self.assertEqual(outputs[0], outputs[1])

    def test_validation_rejects_unknown_keys_and_secrets(self) -> None:
        with self.assertRaises(ValueError):
            evaluate({"schema": True, "candidates": []})
        with self.assertRaises(ValueError):
            evaluate({"schema": 1, "extra_field": 1, "candidates": []})
        with self.assertRaises(ValueError):
            evaluate({"schema": 1, "api_key": "value", "candidates": []})
        with self.assertRaises(ValueError):
            evaluate(
                {
                    "schema": 1,
                    "candidates": [
                        {
                            "id": 1,
                            "label": "ghp_1234567890abcdefghij",
                        }
                    ],
                }
            )
        with self.assertRaises(ValueError):
            evaluate(
                {
                    "schema": 1,
                    "candidates": [
                        {
                            "id": 1,
                            "label": "password=supersecretvalue",
                        }
                    ],
                }
            )

    def test_io_rejects_symlinks_nan_and_oversized_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_file = root / "real.json"
            real_file.write_text('{"schema": 1, "candidates": []}', encoding="utf-8")
            link = root / "link.json"
            os.symlink(real_file, link)
            with self.assertRaises(ValueError):
                load_request(link)

            real_dir = root / "real_dir"
            real_dir.mkdir()
            nested = real_dir / "req.json"
            nested.write_text('{"schema": 1, "candidates": []}', encoding="utf-8")
            dir_link = root / "dir_link"
            os.symlink(real_dir, dir_link)
            with self.assertRaises(ValueError):
                load_request(dir_link / "req.json")

            nan_file = root / "nan.json"
            nan_file.write_text('{"schema": 1, "generation": NaN, "candidates": []}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_request(nan_file)

            big_file = root / "big.json"
            big_file.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                load_request(big_file)

            out_link = root / "out_link.json"
            os.symlink(real_file, out_link)
            with self.assertRaises(ValueError):
                write_report_atomic(out_link, {"schema": 1})

            with self.assertRaises(ValueError):
                write_report_atomic(real_dir, {"schema": 1})

    def test_token_prefix_allows_ordinary_hyphenated_words(self) -> None:
        result = evaluate(
            {
                "schema": 1,
                "goal": {"label": "task-completed"},
                "candidates": [{"id": 1, "label": "task-completed"}],
            }
        )
        self.assertEqual(result["decision"], "resolve")
        self.assertEqual(result["resolved_id"], 1)
        with self.assertRaises(ValueError):
            evaluate(
                {
                    "schema": 1,
                    "candidates": [{"id": 1, "label": "sk-1234567890abcdef"}],
                }
            )

    def test_missing_slot_followup_to_ambiguous_target_includes_handoff_binding(self) -> None:
        result = evaluate(
            {
                "schema": 1,
                "snapshot_id": "snap-10",
                "generation": 2,
                "goal": {"label": "Ana", "required_slots": ["date"], "slots": {}},
                "candidates": [
                    {"id": 3, "label": "Ana", "attributes": {"city": "Lisbon"}},
                    {"id": 8, "label": "Ana", "attributes": {"city": "Porto"}},
                ],
                "post_reply_snapshot_id": "snap-11",
                "post_reply_generation": 3,
                "reply": {
                    "snapshot_id": "snap-10",
                    "generation": 2,
                    "slot": "date",
                    "slot_value": "2026-12-25",
                },
            }
        )
        self.assertEqual(result["decision"], "clarify")
        self.assertEqual(result["reason"], "ambiguous_target")
        self.assertIn("handoff_binding", result)
        self.assertEqual(
            result["handoff_binding"],
            {
                "question_id": result["question_id"],
                "snapshot_id": "snap-11",
                "generation": 3,
                "choice_kind": "non_secret",
            },
        )


if __name__ == "__main__":
    unittest.main()
