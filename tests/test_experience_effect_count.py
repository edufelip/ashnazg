import os
import tempfile
import unittest
from pathlib import Path

from scripts.experience.effect_count import (
    append_event,
    evaluate,
    normalize_events,
    read_event_log,
)
from scripts.suite_io import decode, read
from tests.fixtures.experience.checks import repeat

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class EffectCountTests(unittest.TestCase):
    def test_worked_example_two_distinct_commits_fail_despite_single_row(self):
        report = evaluate({
            "schema": 1,
            "operation": "op9",
            "events": ["commit1", "commit1", "commit2"],
            "rows": 1,
        })
        self.assertEqual(report["distinct_effects"], 2)
        self.assertEqual(report["replayed_deliveries"], 1)
        self.assertEqual(report["final_rows"], 1)
        self.assertEqual(report["classification"], "duplicate")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["live_execution"], "not_performed")

    def test_replayed_delivery_of_single_commit_counts_once_after_lost_reply(self):
        report = evaluate({
            "schema": 1,
            "actor": "A",
            "operation": "op9",
            "reply_status": "lost",
            "events": ["commit1", "commit1"],
            "rows": 1,
        })
        self.assertEqual(report["distinct_effects"], 1)
        self.assertEqual(report["replayed_deliveries"], 1)
        self.assertEqual(report["classification"], "once")
        self.assertEqual(report["outcome"], "passed")

    def test_healthy_zero_incomplete_window_and_unavailable_observer_variants(self):
        healthy = evaluate({
            "schema": 1,
            "operation": "op1",
            "reply_status": "acknowledged",
            "events": ["c1"],
            "rows": 1,
        })
        self.assertEqual((healthy["classification"], healthy["outcome"]), ("once", "passed"))

        zero_complete = evaluate({
            "schema": 1,
            "operation": "op2",
            "reply_status": "lost",
            "window_complete": True,
            "events": [],
            "rows": 0,
        })
        self.assertEqual((zero_complete["classification"], zero_complete["outcome"]), ("zero", "failed"))

        zero_incomplete = evaluate({
            "schema": 1,
            "operation": "op3",
            "reply_status": "lost",
            "window_complete": False,
            "events": [],
            "rows": 0,
        })
        self.assertEqual((zero_incomplete["classification"], zero_incomplete["outcome"]), ("unknown", "inconclusive"))

        unavailable = evaluate({
            "schema": 1,
            "operation": "op4",
            "reply_status": "lost",
            "observer_available": False,
            "events": [],
            "rows": 1,
        })
        self.assertIsNone(unavailable["distinct_effects"])
        self.assertEqual((unavailable["classification"], unavailable["outcome"]), ("unknown", "inconclusive"))

    def test_append_only_file_log_and_second_schema_adapter_project_independence(self):
        # Second event schema using completely different field names.
        raw_ledger = [
            {"tx_uuid": "tx-100", "command": "transfer-7", "principal": "acct-1", "applied": True},
            {"tx_uuid": "tx-100", "command": "transfer-7", "principal": "acct-1", "applied": True},
            {"tx_uuid": "tx-999", "command": "transfer-7", "principal": "acct-2", "applied": True},
        ]
        normalized = normalize_events(
            raw_ledger,
            id_field="tx_uuid",
            op_field="command",
            actor_field="principal",
            committed_field="applied",
        )
        single = evaluate({
            "schema": 1,
            "actor": "acct-1",
            "operation": "transfer-7",
            "events": normalized,
            "rows": 1,
        })
        self.assertEqual((single["distinct_effects"], single["classification"], single["outcome"]), (1, "once", "passed"))

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp).resolve() / "commits.jsonl"
            for entry in normalized:
                append_event(log_path, entry)
            append_event(
                log_path,
                {"commit_id": "tx-101", "operation": "transfer-7", "actor": "acct-1", "committed": True},
            )
            loaded = read_event_log(log_path)
            dup = evaluate({
                "schema": 1,
                "actor": "acct-1",
                "operation": "transfer-7",
                "events": loaded,
                "rows": 1,
            })
            self.assertEqual((dup["distinct_effects"], dup["classification"], dup["outcome"]), (2, "duplicate", "failed"))

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self):
        fixture = decode(read(EXAMPLES / "outcomes" / "effect-count-duplicate.json"))
        repeat(self, "effect-count", fixture, evaluate, 1)

        passing = dict(fixture, events=["commit1", "commit1"])
        repeat(self, "effect-count", passing, evaluate, 0)

    def test_rejects_unattributed_events_unused_service_credentials_symlinks_and_fifos(self):
        # Structured event without actor cannot be attributed when request specifies actor.
        with self.assertRaisesRegex(ValueError, "actor"):
            evaluate({
                "schema": 1,
                "actor": "acct-1",
                "operation": "transfer-7",
                "events": [{"commit_id": "tx-anon", "operation": "transfer-7", "committed": True}],
                "rows": 1,
            })

        # Unused service key is rejected at the boundary.
        with self.assertRaises(ValueError):
            evaluate({
                "schema": 1,
                "operation": "op9",
                "service": {"password": "super-secret-password"},
                "events": ["commit1"],
            })

        # Credential-like identifiers are rejected.
        with self.assertRaises(ValueError):
            evaluate({
                "schema": 1,
                "actor": "bearer:secret",
                "operation": "op9",
                "events": ["commit1"],
            })

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real_log = root / "real.jsonl"
            sym_log = root / "link.jsonl"
            sym_log.symlink_to(real_log)
            with self.assertRaises(ValueError):
                append_event(sym_log, {"commit_id": "c1", "operation": "op9"})
            real_log.write_bytes(b'{"commit_id":"c1","operation":"op9"}\n')
            with self.assertRaises(OSError):
                read_event_log(sym_log)

            if hasattr(os, "mkfifo"):
                fifo = root / "pipe.jsonl"
                os.mkfifo(fifo)
                with self.assertRaises((OSError, ValueError)):
                    append_event(fifo, {"commit_id": "c1", "operation": "op9"})
                with self.assertRaises((OSError, ValueError)):
                    read_event_log(fifo)
