"""Unit tests for B08 action reconciliation (scripts.experience.action_reconcile)."""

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

from scripts.experience.action_reconcile import (
    ReadOnlyObserver,
    evaluate,
    load_request,
    write_report_atomic,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKED_EXAMPLE = REPO_ROOT / "examples" / "outcomes" / "action-reconcile.json"


def _rich_request(
    *,
    operation_id: str = "op9",
    persisted_before_attempt: bool = True,
    actor: str = "actor-a",
    app: str = "fixture-app",
    case_id: str = "case-1",
    ack_status: str = "lost",
    dispatch_status: str = "unknown",
    mutation_calls: int = 1,
    dispatched_at_ms: int = 1000,
    observer_available: bool = True,
    window_complete: bool = True,
    max_records: int = 20,
    now_ms: int = 1500,
    max_staleness_ms: int = 1000,
    expires_at_ms: int = 3000,
    trusted_observer_id: str = "obs-1",
    receipts: list[dict] | None = None,
) -> dict:
    return {
        "schema": 1,
        "dispatch_record": {
            "operation_id": operation_id,
            "persisted_before_attempt": persisted_before_attempt,
            "actor": actor,
            "app": app,
            "case_id": case_id,
            "ack_status": ack_status,
            "dispatch_status": dispatch_status,
            "mutation_calls": mutation_calls,
            "dispatched_at_ms": dispatched_at_ms,
        },
        "observer_query": {
            "max_records": max_records,
            "now_ms": now_ms,
            "max_staleness_ms": max_staleness_ms,
            "expires_at_ms": expires_at_ms,
            "trusted_observer_id": trusted_observer_id,
            "observer_available": observer_available,
            "window_complete": window_complete,
        },
        "observer_receipts": [] if receipts is None else receipts,
    }


def _receipt(
    *,
    receipt_id: str = "rcpt-1",
    observer_id: str = "obs-1",
    trusted: bool = True,
    actor: str = "actor-a",
    app: str = "fixture-app",
    case_id: str = "case-1",
    operation_id: str = "op9",
    commit_id: str | None = "commit-1",
    observed_at_ms: int = 1400,
    expires_at_ms: int = 3000,
    ledger_fresh: bool = True,
    status: str = "committed",
) -> dict:
    item: dict = {
        "receipt_id": receipt_id,
        "observer_id": observer_id,
        "trusted": trusted,
        "actor": actor,
        "app": app,
        "case_id": case_id,
        "operation_id": operation_id,
        "observed_at_ms": observed_at_ms,
        "expires_at_ms": expires_at_ms,
        "ledger_fresh": ledger_fresh,
        "status": status,
    }
    if commit_id is not None:
        item["commit_id"] = commit_id
    return item


class _GuardedFakeClient:
    """Fake client exposing a read-only lookup and rejecting any 2nd mutation."""

    def __init__(self, receipts: list[dict], *, available: bool = True) -> None:
        self._receipts = receipts
        self._available = available
        self.lookup_calls = 0
        self.mutation_calls = 1

    def lookup_operation(self, actor, app, case_id, operation_id, *, max_records):
        self.lookup_calls += 1
        if not self._available:
            return None
        return {
            "available": True,
            "window_complete": True,
            "receipts": self._receipts[:max_records],
        }

    def dispatch(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("reconciliation must never dispatch a second mutation")

    def mutate(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("reconciliation must never mutate state")

    def tap(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("reconciliation must never issue an additional tap")


class TestActionReconcile(unittest.TestCase):
    def test_protocol_exposes_only_read_only_lookup(self) -> None:
        for forbidden in ("write", "mutate", "tap", "dispatch", "retry", "send", "delete"):
            self.assertFalse(hasattr(ReadOnlyObserver, forbidden))
        self.assertTrue(hasattr(ReadOnlyObserver, "lookup_operation"))

    def test_compact_worked_example(self) -> None:
        request = {
            "schema": 1,
            "operation": "op9",
            "ack": "lost",
            "confirmed_commits": 1,
        }
        snapshot = copy.deepcopy(request)
        report = evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(report["operation"], "op9")
        self.assertEqual(report["dispatch"], "unknown")
        self.assertEqual(report["effect"], "once")
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["mutation_calls"], 1)
        self.assertEqual(report["reconciliation_mutations"], 0)
        self.assertEqual(report["additional_taps"], 0)
        self.assertEqual(report["live_execution"], "not_performed")

    def test_acceptance_unavailable_observer_then_recovery_zero_new_taps(self) -> None:
        req_unavailable = _rich_request(observer_available=False, receipts=[])
        first = evaluate(req_unavailable)

        self.assertEqual(first["dispatch"], "unknown")
        self.assertEqual(first["effect"], "unresolved")
        self.assertEqual(first["outcome"], "inconclusive")
        self.assertEqual(first["reason"], "observer_unavailable")
        self.assertEqual(first["mutation_calls"], 1)
        self.assertEqual(first["additional_taps"], 0)
        self.assertEqual(first["reconciliation_mutations"], 0)

        client = _GuardedFakeClient([_receipt(operation_id="op9", commit_id="c-1")])
        req_recovered = _rich_request(observer_available=True, receipts=[])
        second = evaluate(req_recovered, observer=client)

        self.assertEqual(client.lookup_calls, 1)
        self.assertEqual(client.mutation_calls, 1)
        self.assertEqual(second["dispatch"], "unknown")
        self.assertEqual(second["effect"], "once")
        self.assertEqual(second["outcome"], "passed")
        self.assertEqual(second["mutation_calls"], 1)
        self.assertEqual(second["additional_taps"], 0)
        self.assertEqual(second["reconciliation_mutations"], 0)

    def test_unrelated_operation_cannot_resolve(self) -> None:
        req = _rich_request(
            receipts=[
                _receipt(receipt_id="r-op", operation_id="op-other", commit_id="c-1"),
                _receipt(receipt_id="r-actor", actor="actor-b", commit_id="c-2"),
                _receipt(receipt_id="r-app", app="other-app", commit_id="c-3"),
                _receipt(receipt_id="r-case", case_id="case-other", commit_id="c-4"),
                _receipt(receipt_id="r-untrusted", trusted=False, commit_id="c-5"),
                _receipt(receipt_id="r-obs", observer_id="obs-evil", commit_id="c-6"),
            ]
        )
        report = evaluate(req)
        self.assertEqual(report["dispatch"], "unknown")
        self.assertEqual(report["effect"], "unresolved")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["matched_commit_ids"], [])
        self.assertEqual(len(report["ignored_receipts"]), 6)
        self.assertEqual(report["additional_taps"], 0)

    def test_stale_and_expired_ledger_cannot_resolve(self) -> None:
        req = _rich_request(
            now_ms=5000,
            max_staleness_ms=500,
            receipts=[
                _receipt(receipt_id="r-stale", ledger_fresh=False, observed_at_ms=4900, expires_at_ms=9000),
                _receipt(receipt_id="r-old", observed_at_ms=4000, expires_at_ms=9000),
                _receipt(receipt_id="r-expired", observed_at_ms=4800, expires_at_ms=4900),
            ],
        )
        report = evaluate(req)
        self.assertEqual(report["dispatch"], "unknown")
        self.assertEqual(report["effect"], "unresolved")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(len(report["ignored_receipts"]), 3)

    def test_timeout_never_converted_to_failed_write(self) -> None:
        req = _rich_request(ack_status="timeout", dispatch_status="unknown", receipts=[])
        report = evaluate(req)
        self.assertEqual(report["dispatch"], "unknown")
        self.assertEqual(report["effect"], "unresolved")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["linked_observation"]["dispatch_preserved"], "unknown")

    def test_unpersisted_operation_key_fails_closed(self) -> None:
        req = _rich_request(
            persisted_before_attempt=False,
            receipts=[_receipt(operation_id="op9", commit_id="c-1")],
        )
        report = evaluate(req)
        self.assertEqual(report["dispatch"], "unknown")
        self.assertEqual(report["effect"], "unresolved")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "operation_key_not_persisted")
        self.assertEqual(report["additional_taps"], 0)

    def test_all_four_outcomes_with_timestamps(self) -> None:
        once = evaluate(_rich_request(receipts=[_receipt(commit_id="c-1")]))
        self.assertEqual(once["effect"], "once")
        self.assertEqual(once["outcome"], "passed")
        self.assertEqual(once["observed_at_ms"], 1400)
        self.assertEqual(once["expires_at_ms"], 3000)
        self.assertEqual(once["linked_observation"]["effect"], "once")

        dup = evaluate(
            _rich_request(
                receipts=[
                    _receipt(receipt_id="r-1", commit_id="c-1"),
                    _receipt(receipt_id="r-2", commit_id="c-2"),
                ]
            )
        )
        self.assertEqual(dup["effect"], "duplicate")
        self.assertEqual(dup["outcome"], "failed")
        self.assertEqual(dup["matched_commit_ids"], ["c-1", "c-2"])

        absent = evaluate(
            _rich_request(
                receipts=[
                    _receipt(receipt_id="r-abs", commit_id=None, status="absent"),
                ]
            )
        )
        self.assertEqual(absent["effect"], "absent")
        self.assertEqual(absent["outcome"], "failed")
        self.assertEqual(absent["dispatch"], "unknown")

        unresolved = evaluate(_rich_request(window_complete=False, receipts=[]))
        self.assertEqual(unresolved["effect"], "unresolved")
        self.assertEqual(unresolved["outcome"], "inconclusive")

    def test_project_independence_custom_observer_adapter(self) -> None:
        class _CustomBillingObserver:
            def __init__(self) -> None:
                self.seen: list[tuple] = []

            def lookup_operation(self, actor, app, case_id, operation_id, *, max_records):
                self.seen.append((actor, app, case_id, operation_id, max_records))
                return [
                    _receipt(
                        receipt_id="bill-rcpt-1",
                        observer_id="billing-ledger",
                        actor=actor,
                        app=app,
                        case_id=case_id,
                        operation_id=operation_id,
                        commit_id="invoice-77",
                        observed_at_ms=2200,
                        expires_at_ms=5000,
                    )
                ]

        observer = _CustomBillingObserver()
        req = _rich_request(
            operation_id="task-1",
            actor="tenant-eu",
            app="billing-portal",
            case_id="disk-full-retry",
            dispatched_at_ms=2000,
            now_ms=2300,
            max_staleness_ms=1000,
            expires_at_ms=5000,
            trusted_observer_id="billing-ledger",
            max_records=10,
            receipts=[],
        )
        report = evaluate(req, observer=observer)
        self.assertEqual(
            observer.seen,
            [("tenant-eu", "billing-portal", "disk-full-retry", "task-1", 10)],
        )
        self.assertEqual(report["effect"], "once")
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["matched_commit_ids"], ["invoice-77"])
        self.assertEqual(report["additional_taps"], 0)

    def test_determinism_immutability_and_no_network_or_subprocess(self) -> None:
        original_bytes = WORKED_EXAMPLE.read_bytes()
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("no network")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("no subprocess")),
        ):
            with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
                in_a = Path(dir_a) / "req.json"
                in_b = Path(dir_b) / "req.json"
                in_a.write_bytes(original_bytes)
                in_b.write_bytes(original_bytes)

                req_a = load_request(in_a)
                req_b = load_request(in_b)
                rep_a = evaluate(req_a)
                rep_b = evaluate(req_b)

                self.assertEqual(rep_a, rep_b)
                self.assertEqual(rep_a["dispatch"], "unknown")
                self.assertEqual(rep_a["effect"], "once")
                self.assertEqual(rep_a["outcome"], "passed")
                self.assertEqual(rep_a["mutation_calls"], 1)
                self.assertEqual(rep_a["additional_taps"], 0)
                self.assertEqual(len(rep_a["ignored_receipts"]), 1)

                out_a = write_report_atomic(Path(dir_a) / "out.json", rep_a)
                out_b = write_report_atomic(Path(dir_b) / "out.json", rep_b)
                self.assertEqual(out_a.read_bytes(), out_b.read_bytes())
                self.assertEqual(in_a.read_bytes(), original_bytes)
                self.assertEqual(in_b.read_bytes(), original_bytes)
                self.assertEqual(os.stat(out_a).st_mode & 0o777, 0o600)

    def test_validation_and_secret_rejection(self) -> None:
        bad_unknown = _rich_request()
        bad_unknown["extra"] = True
        with self.assertRaises(ValueError):
            evaluate(bad_unknown)

        bad_secret_key = _rich_request()
        bad_secret_key["dispatch_record"]["api_token"] = "not-allowed"
        with self.assertRaises(ValueError) as ctx:
            evaluate(bad_secret_key)
        self.assertNotIn("not-allowed", str(ctx.exception))

        for token in (
            "ghp_1234567890abcdef",
            "sk-1234567890abcdef",
            "AKIA1234567890AB",
        ):
            bad_tok = _rich_request(case_id=token)
            with self.assertRaises(ValueError) as ctx:
                evaluate(bad_tok)
            self.assertNotIn(token, str(ctx.exception))

        # Hyphenated ordinary words are allowed.
        ok = _rich_request(
            operation_id="task-1",
            case_id="disk-full",
            receipts=[_receipt(operation_id="task-1", case_id="disk-full")],
        )
        self.assertEqual(evaluate(ok)["effect"], "once")

    def test_io_security_rejects_symlinks_dirs_and_oversized_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.json"
            real.write_text(json.dumps({"schema": 1}), encoding="utf-8")

            link = root / "link.json"
            link.symlink_to(real)
            with self.assertRaises(ValueError):
                load_request(link)

            dangling = root / "dangling.json"
            dangling.symlink_to(root / "missing.json")
            with self.assertRaises(ValueError):
                write_report_atomic(dangling, {"schema": 1})

            sub_dir = root / "subdir"
            sub_dir.mkdir()
            with self.assertRaises(ValueError):
                write_report_atomic(sub_dir, {"schema": 1})

            link_dir = root / "linkdir"
            link_dir.symlink_to(sub_dir)
            with self.assertRaises(ValueError):
                write_report_atomic(link_dir / "out.json", {"schema": 1})

            big = root / "big.json"
            big.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                load_request(big)

    def test_expiry_boundary_rejects_exact_expiry_instant(self) -> None:
        req = _rich_request(
            now_ms=3000,
            max_staleness_ms=2000,
            receipts=[
                _receipt(
                    receipt_id="r-exact-expiry",
                    observed_at_ms=2500,
                    expires_at_ms=3000,
                )
            ],
        )
        report = evaluate(req)
        self.assertEqual(report["effect"], "unresolved")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(
            report["ignored_receipts"],
            [{"receipt_id": "r-exact-expiry", "reason": "receipt_expired"}],
        )

    def test_contradictory_status_and_committed_raise_value_error(self) -> None:
        contradictory_cases = [
            ("committed", False, "commit-1"),
            ("absent", True, None),
            ("failed", True, None),
            ("pending", True, None),
        ]
        for status, committed, commit_id in contradictory_cases:
            with self.subTest(status=status, committed=committed):
                rcpt = _receipt(commit_id=commit_id, status=status)
                rcpt["committed"] = committed
                req = _rich_request(receipts=[rcpt])
                with self.assertRaises(ValueError):
                    evaluate(req)

    def test_compact_timeout_zero_commits_requires_explicit_absence_confirmation(self) -> None:
        for ack in ("timeout", "lost", "unknown"):
            with self.subTest(ack=ack):
                unresolved = evaluate(
                    {
                        "schema": 1,
                        "operation": "op9",
                        "ack": ack,
                        "confirmed_commits": 0,
                    }
                )
                self.assertEqual(unresolved["effect"], "unresolved")
                self.assertEqual(unresolved["outcome"], "inconclusive")
                self.assertEqual(unresolved["reason"], "no_matching_receipt")
                self.assertEqual(unresolved["dispatch"], "unknown")

                confirmed_absent = evaluate(
                    {
                        "schema": 1,
                        "operation": "op9",
                        "ack": ack,
                        "confirmed_commits": 0,
                        "absence_confirmed": True,
                    }
                )
                self.assertEqual(confirmed_absent["effect"], "absent")

        with self.assertRaises(ValueError):
            evaluate(
                {
                    "schema": 1,
                    "operation": "op9",
                    "ack": "timeout",
                    "confirmed_commits": 0,
                    "absence_confirmed": "yes",
                }
            )

    def test_future_and_missing_observed_at_are_ignored(self) -> None:
        missing_rcpt = _receipt(receipt_id="r-missing-obs", expires_at_ms=9000)
        missing_rcpt["observed_at_ms"] = None
        req = _rich_request(
            now_ms=5000,
            max_staleness_ms=500,
            receipts=[
                _receipt(
                    receipt_id="r-future",
                    observed_at_ms=5001,
                    expires_at_ms=9000,
                ),
                missing_rcpt,
            ],
        )
        report = evaluate(req)
        self.assertEqual(report["effect"], "unresolved")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(
            report["ignored_receipts"],
            [
                {"receipt_id": "r-future", "reason": "future_observation"},
                {"receipt_id": "r-missing-obs", "reason": "missing_observed_at"},
            ],
        )


if __name__ == "__main__":
    unittest.main()
