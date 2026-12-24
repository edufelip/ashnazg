"""Tests for scripts.upgrade_rehearsal (A05)."""

from __future__ import annotations

import copy
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from scripts import upgrade_rehearsal

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = REPO_ROOT / "examples" / "adoption" / "upgrade-rehearsal.json"


def _base_manifest(host: int = 1, schema: int = 1) -> dict[str, int]:
    return {
        "host": host,
        "helper": host,
        "protocol": 1,
        "guest_catalog": host,
        "session_schema": schema,
    }


def _base_request(
    *,
    host: int = 1,
    schema: int = 1,
    target_host: int = 2,
    target_schema: int = 2,
    fault: str | None = "after_staging",
    rollback_after_switch: bool = False,
    prefix: str = "/disposable/install-a",
    home: str = "/disposable/home-a",
    previous_manifest: dict[str, int] | None = None,
    include_previous: bool = True,
    active_leases: list[dict[str, object]] | None = None,
    migration_rules: list[dict[str, object]] | None = None,
    allow_live: bool = False,
) -> dict[str, object]:
    installed = _base_manifest(host=host, schema=schema)
    candidate = _base_manifest(host=target_host, schema=target_schema)
    req: dict[str, object] = {
        "schema": 1,
        "run_id": "test-rehearsal-1",
        "allow_live": allow_live,
        "prefix": prefix,
        "home": home,
        "installed": installed,
        "candidate": candidate,
        "active_leases": active_leases if active_leases is not None else [],
        "fault": fault,
        "rollback_after_switch": rollback_after_switch,
    }
    if include_previous:
        req["previous_manifest"] = (
            copy.deepcopy(previous_manifest)
            if previous_manifest is not None
            else copy.deepcopy(installed)
        )
    if migration_rules is not None:
        req["migration_rules"] = migration_rules
    return req


class _RecordingAdapter:
    """Custom recording fake adapter for verifying exact calls and fault handling."""

    offline_only: bool = True

    def __init__(
        self,
        *,
        installed_host: int = 1,
        installed_schema: int = 1,
        fail_on: str | None = None,
        return_non_bool_release: bool = False,
        malformed_on: str | None = None,
        sentinel: dict[str, str] | None = None,
    ) -> None:
        self.installed_host = installed_host
        self.installed_schema = installed_schema
        self.active_host = installed_host
        self.active_schema = installed_schema
        self.state_dirs: set[int] = {installed_schema}
        self.fail_on = fail_on
        self.return_non_bool_release = return_non_bool_release
        self.malformed_on = malformed_on
        self.sentinel = sentinel if sentinel is not None else {"keep": "untouched"}
        self.calls: list[tuple[object, ...]] = []
        self.released_handles: list[dict[str, object]] = []

    def _maybe_fail(self, name: str) -> None:
        if self.fail_on == name:
            raise RuntimeError(f"injected failure in {name}")

    def acquire_workspace(self, prefix: str, home: str) -> dict[str, object]:
        self.calls.append(("acquire_workspace", prefix, home))
        self._maybe_fail("acquire_workspace")
        if self.malformed_on == "acquire_workspace":
            return "not-a-dict"  # type: ignore[return-value]
        return {"prefix": prefix, "home": home, "workspace_id": "ws-1"}

    def stage_candidate(
        self, handle: dict[str, object], candidate_manifest: dict[str, object]
    ) -> dict[str, object]:
        self.calls.append(("stage_candidate", candidate_manifest["host"], candidate_manifest["session_schema"]))
        self._maybe_fail("stage_candidate")
        if self.malformed_on == "stage_candidate":
            return {"staged": "yes"}
        return {"staged": True, "host": candidate_manifest["host"], "schema": candidate_manifest["session_schema"]}

    def validate_candidate(
        self, handle: dict[str, object], candidate_manifest: dict[str, object]
    ) -> dict[str, object]:
        self.calls.append(("validate_candidate", candidate_manifest["host"], candidate_manifest["session_schema"]))
        self._maybe_fail("validate_candidate")
        if self.malformed_on == "validate_candidate":
            return {"valid": 1}
        return {"valid": True}

    def migrate_schema(self, handle: dict[str, object], from_schema: int, to_schema: int) -> dict[str, object]:
        self.calls.append(("migrate_schema", from_schema, to_schema))
        self._maybe_fail("migrate_schema")
        if self.malformed_on == "migrate_schema":
            return {"migrated": True, "isolated": "nope"}
        self.state_dirs.add(to_schema)
        return {"migrated": True, "from_schema": from_schema, "to_schema": to_schema, "isolated": True}

    def switch_pointer(
        self, handle: dict[str, object], target_version: str, target_schema: int
    ) -> dict[str, object]:
        self.calls.append(("switch_pointer", target_version, target_schema))
        self._maybe_fail("switch_pointer")
        if self.malformed_on == "switch_pointer":
            return {"switched": False}
        self.active_host = int(target_version.lstrip("v"))
        self.active_schema = target_schema
        return {"switched": True, "target_version": target_version, "target_schema": target_schema}

    def read_active_state(self, handle: dict[str, object]) -> dict[str, object]:
        self.calls.append(("read_active_state",))
        self._maybe_fail("read_active_state")
        if self.malformed_on == "read_active_state":
            return {"active_host": "one"}
        return {
            "active_host": self.active_host,
            "active_schema": self.active_schema,
            "state_isolated": True,
            "newer_state_consumed": False,
            "last_verified_pointer": {"host": self.active_host, "schema": self.active_schema},
        }

    def rollback_pointer(
        self, handle: dict[str, object], previous_manifest: dict[str, object]
    ) -> dict[str, object]:
        self.calls.append(("rollback_pointer", previous_manifest["host"], previous_manifest["session_schema"]))
        self._maybe_fail("rollback_pointer")
        self.active_host = int(previous_manifest["host"])
        self.active_schema = int(previous_manifest["session_schema"])
        return {"rolled_back": True, "host": self.active_host, "schema": self.active_schema}

    def release_workspace(self, handle: dict[str, object]) -> bool:
        self.calls.append(("release_workspace", handle.get("workspace_id")))
        self.released_handles.append(copy.deepcopy(handle))
        if self.fail_on == "release_workspace":
            raise RuntimeError("cleanup boom")
        if self.return_non_bool_release:
            return 1  # type: ignore[return-value]
        return True


class _LiveCapableAdapter(_RecordingAdapter):
    offline_only: bool = False


class UpgradeRehearsalTests(unittest.TestCase):
    def test_worked_example_after_staging_recovers_cleanly(self) -> None:
        request = _base_request(host=1, schema=1, target_host=2, target_schema=2, fault="after_staging")
        adapter = upgrade_rehearsal.InMemoryUpgradeRehearsalAdapter(installed=request["installed"])
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(report["active_host"], 1)
        self.assertEqual(report["active_schema"], 1)
        self.assertIs(report["partial_activation"], False)
        self.assertIs(report["schema_state_isolated"], True)
        self.assertIs(report["newer_state_consumed"], False)
        self.assertEqual(report["last_verified_pointer"], {"host": 1, "schema": 1})
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(report["fault"], "after_staging")
        self.assertIs(report["recovered"], True)
        phases = [entry["phase"] for entry in report["journal"]]
        self.assertIn("preflight", phases)
        self.assertIn("staged", phases)
        self.assertIn("restarted", phases)
        self.assertNotIn("switched", phases)

    def test_interrupt_before_validation_stays_on_previous(self) -> None:
        request = _base_request(fault="before_validation")
        adapter = _RecordingAdapter(installed_host=1, installed_schema=1)
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["active_host"], 1)
        self.assertEqual(report["active_schema"], 1)
        self.assertIs(report["partial_activation"], False)
        self.assertIs(report["newer_state_consumed"], False)
        names = [c[0] for c in adapter.calls]
        self.assertIn("stage_candidate", names)
        self.assertNotIn("validate_candidate", names)
        self.assertNotIn("migrate_schema", names)
        self.assertNotIn("switch_pointer", names)

    def test_interrupt_after_validation_stays_on_previous(self) -> None:
        request = _base_request(fault="after_validation")
        adapter = _RecordingAdapter(installed_host=1, installed_schema=1)
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["active_host"], 1)
        self.assertEqual(report["active_schema"], 1)
        self.assertIs(report["partial_activation"], False)
        self.assertIs(report["newer_state_consumed"], False)
        names = [c[0] for c in adapter.calls]
        self.assertIn("stage_candidate", names)
        self.assertIn("validate_candidate", names)
        self.assertNotIn("migrate_schema", names)
        self.assertNotIn("switch_pointer", names)

    def test_interrupt_after_switch_and_explicit_rollback(self) -> None:
        request_no_rb = _base_request(fault="after_switch", rollback_after_switch=False)
        adapter1 = _RecordingAdapter(installed_host=1, installed_schema=1)
        report1 = upgrade_rehearsal.run(request_no_rb, adapter1, live=False)

        self.assertEqual(report1["outcome"], "passed")
        self.assertEqual(report1["active_host"], 2)
        self.assertEqual(report1["active_schema"], 2)
        self.assertIs(report1["partial_activation"], False)
        self.assertIs(report1["schema_state_isolated"], True)
        self.assertIs(report1["rollback_performed"], False)

        request_rb = _base_request(fault="after_switch", rollback_after_switch=True)
        adapter2 = _RecordingAdapter(installed_host=1, installed_schema=1)
        report2 = upgrade_rehearsal.run(request_rb, adapter2, live=False)

        self.assertEqual(report2["outcome"], "passed")
        self.assertEqual(report2["active_host"], 1)
        self.assertEqual(report2["active_schema"], 1)
        self.assertIs(report2["partial_activation"], False)
        self.assertIs(report2["schema_state_isolated"], True)
        self.assertIs(report2["newer_state_consumed"], False)
        self.assertIs(report2["rollback_performed"], True)
        self.assertIn("rolled_back", [e["phase"] for e in report2["journal"]])
        self.assertEqual(report2["last_verified_pointer"], {"host": 1, "schema": 1})

    def test_active_affected_lease_refuses_before_staging(self) -> None:
        request = _base_request(
            active_leases=[{"id": "lease-1", "component": "session_schema", "affected": True}]
        )
        adapter = _RecordingAdapter()
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["reason"], "active_affected_lease")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(adapter.calls, [])
        self.assertEqual(report["cleanup"], "skipped")

    def test_active_lease_matching_changed_component_refuses(self) -> None:
        request = _base_request(
            active_leases=[{"id": "lease-2", "component": "guest"}]
        )
        adapter = _RecordingAdapter()
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["reason"], "active_affected_lease")
        self.assertEqual(adapter.calls, [])

    def test_unknown_migration_direction_refuses(self) -> None:
        # Downgrade 2 -> 1 without explicit rule
        request = _base_request(host=2, schema=2, target_host=1, target_schema=1, fault=None)
        adapter = _RecordingAdapter(installed_host=2, installed_schema=2)
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["reason"], "unknown_migration_direction")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(adapter.calls, [])

        # Jump 1 -> 3 with explicit empty rules
        request2 = _base_request(
            host=1, schema=1, target_host=3, target_schema=3, fault=None, migration_rules=[]
        )
        adapter2 = _RecordingAdapter(installed_host=1, installed_schema=1)
        report2 = upgrade_rehearsal.run(request2, adapter2, live=False)
        self.assertEqual(report2["outcome"], "blocked")
        self.assertEqual(report2["reason"], "unknown_migration_direction")
        self.assertEqual(adapter2.calls, [])

    def test_missing_previous_manifest_disables_rollback_with_reason(self) -> None:
        request = _base_request(
            include_previous=False, fault="after_switch", rollback_after_switch=True
        )
        adapter = _RecordingAdapter()
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertIs(report["rollback_available"], False)
        self.assertEqual(report["rollback_disabled_reason"], "missing_previous_manifest")
        self.assertIs(report["rollback_performed"], False)
        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["reason"], "missing_previous_manifest")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["active_host"], 1)
        self.assertEqual(report["active_schema"], 1)
        self.assertEqual(adapter.calls, [])
        self.assertEqual(report["cleanup"], "skipped")
        self.assertNotIn("rollback_pointer", [c[0] for c in adapter.calls])

    def test_new_schema_file_unreadable_by_old_binary_stays_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sentinel = root / "unrelated.txt"
            sentinel.write_text("keep-me", encoding="utf-8")

            request = _base_request(
                prefix="prefix-iso",
                home="home-iso",
                fault="after_switch",
                rollback_after_switch=True,
            )
            adapter = upgrade_rehearsal.LocalDisposableRehearsalAdapter(
                root,
                installed=request["installed"],
                previous_manifest=request["previous_manifest"],
            )
            report = upgrade_rehearsal.run(request, adapter, live=False)

            self.assertEqual(report["outcome"], "passed")
            self.assertEqual(report["active_host"], 1)
            self.assertEqual(report["active_schema"], 1)
            self.assertIs(report["schema_state_isolated"], True)
            self.assertIs(report["newer_state_consumed"], False)

            schema1_file = root / "home-iso" / "state" / "schema-1" / "state.json"
            schema2_file = root / "home-iso" / "state" / "schema-2" / "state.json"
            self.assertTrue(schema1_file.is_file())
            self.assertTrue(schema2_file.is_file())
            s1 = json.loads(schema1_file.read_text(encoding="utf-8"))
            s2 = json.loads(schema2_file.read_text(encoding="utf-8"))
            self.assertEqual(s1["schema"], 1)
            self.assertEqual(s2["schema"], 2)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me")

    def test_adapter_failure_after_setup_cleans_up_acquired_handle_only(self) -> None:
        sentinel = {"keep": "still-here"}
        adapter = _RecordingAdapter(fail_on="validate_candidate", sentinel=sentinel)
        request = _base_request(fault=None)
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(len(adapter.released_handles), 1)
        self.assertEqual(adapter.sentinel, {"keep": "still-here"})
        self.assertEqual(
            [c[0] for c in adapter.calls],
            ["acquire_workspace", "stage_candidate", "validate_candidate", "release_workspace"],
        )

    def test_acquire_failure_skips_cleanup(self) -> None:
        adapter = _RecordingAdapter(fail_on="acquire_workspace")
        request = _base_request(fault=None)
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["cleanup"], "skipped")
        self.assertEqual(adapter.released_handles, [])
        self.assertEqual([c[0] for c in adapter.calls], ["acquire_workspace"])

    def test_non_bool_release_counts_as_cleanup_failed(self) -> None:
        adapter = _RecordingAdapter(return_non_bool_release=True)
        request = _base_request(fault="before_validation")
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["cleanup"], "failed")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "cleanup_failed")

    def test_malformed_adapter_payload_fails_cleanly(self) -> None:
        adapter = _RecordingAdapter(malformed_on="migrate_schema")
        request = _base_request(fault=None)
        report = upgrade_rehearsal.run(request, adapter, live=False)

        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["reason"], "adapter_error")
        self.assertEqual(report["cleanup"], "ok")
        self.assertEqual(len(adapter.released_handles), 1)

    def test_live_offline_guardrails_checked_before_adapter_call(self) -> None:
        offline_adapter = _RecordingAdapter()
        live_adapter = _LiveCapableAdapter()

        with self.assertRaises(ValueError):
            upgrade_rehearsal.run(_base_request(allow_live=True), offline_adapter, live=True)
        self.assertEqual(offline_adapter.calls, [])

        with self.assertRaises(ValueError):
            upgrade_rehearsal.run(_base_request(allow_live=False), live_adapter, live=True)
        self.assertEqual(live_adapter.calls, [])

        with self.assertRaises(ValueError):
            upgrade_rehearsal.run(_base_request(allow_live=False), live_adapter, live=False)
        self.assertEqual(live_adapter.calls, [])

        report = upgrade_rehearsal.run(_base_request(allow_live=True), live_adapter, live=True)
        self.assertEqual(report["live_execution"], "performed")
        self.assertEqual(report["outcome"], "passed")

    def test_project_independence_two_prefixes_and_homes(self) -> None:
        for label, host, schema, target_host, target_schema in (
            ("alpha", 1, 1, 2, 2),
            ("beta", 3, 2, 4, 3),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                prefix = f"opt-{label}/ashnazg"
                home = f"homes/{label}"
                sentinel = root / f"sentinel-{label}"
                sentinel.write_text(label, encoding="utf-8")

                request = _base_request(
                    host=host,
                    schema=schema,
                    target_host=target_host,
                    target_schema=target_schema,
                    prefix=prefix,
                    home=home,
                    fault="after_switch",
                    rollback_after_switch=True,
                )
                adapter = upgrade_rehearsal.LocalDisposableRehearsalAdapter(
                    root,
                    installed=request["installed"],
                    previous_manifest=request["previous_manifest"],
                )
                report = upgrade_rehearsal.run(request, adapter, live=False)

                self.assertEqual(report["outcome"], "passed")
                self.assertEqual(report["active_host"], host)
                self.assertEqual(report["active_schema"], schema)
                self.assertIs(report["rollback_performed"], True)
                self.assertEqual(report["prefix"], prefix)
                self.assertEqual(report["home"], home)
                self.assertEqual(sentinel.read_text(encoding="utf-8"), label)

                pointer_path = root / prefix / "active_pointer.json"
                pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
                self.assertEqual(pointer["host"], host)
                self.assertEqual(pointer["schema"], schema)

    def test_secret_and_token_prefix_validation(self) -> None:
        bad_key = _base_request()
        bad_key["api_key"] = "not-allowed"
        with self.assertRaises(ValueError):
            upgrade_rehearsal.run(
                bad_key, upgrade_rehearsal.InMemoryUpgradeRehearsalAdapter(), live=False
            )

        bad_token = _base_request()
        bad_token["run_id"] = "ghp_1234567890abcdef"
        with self.assertRaises(ValueError):
            upgrade_rehearsal.run(
                bad_token, upgrade_rehearsal.InMemoryUpgradeRehearsalAdapter(), live=False
            )

        # Non-secret identifiers like task-1 and disk-full are allowed.
        ok_req = _base_request(prefix="task-1/disk-full", home="home-task-1")
        ok_req["run_id"] = "task-1"
        report = upgrade_rehearsal.run(
            ok_req, upgrade_rehearsal.InMemoryUpgradeRehearsalAdapter(), live=False
        )
        self.assertEqual(report["outcome"], "passed")

    def test_cli_worked_example_and_atomic_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp).resolve() / "report.json"
            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                rc = upgrade_rehearsal.main(["--request", str(EXAMPLE_PATH), "--out", str(out_path)])
            self.assertEqual(rc, 0)
            self.assertEqual(stderr.getvalue(), "")
            parsed = json.loads(stdout.getvalue())
            written = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed, written)
            self.assertEqual(written["active_host"], 1)
            self.assertEqual(written["active_schema"], 1)
            self.assertIs(written["partial_activation"], False)
            self.assertEqual(stat.S_IMODE(out_path.stat().st_mode), 0o600)

    def test_cli_rejects_symlink_dangling_oversized_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real_req = root / "req.json"
            real_req.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")

            # Symlink input rejected
            sym_req = root / "sym.json"
            sym_req.symlink_to(real_req)
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(sym_req)])
            self.assertEqual(rc, 2)
            self.assertEqual(
                json.loads(err.getvalue()),
                {"schema": 1, "status": "failed", "error": "invalid upgrade-rehearsal request"},
            )

            # Dangling symlink output rejected
            dangling = root / "dangling.json"
            dangling.symlink_to(root / "nonexistent.json")
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(real_req), "--out", str(dangling)])
            self.assertEqual(rc, 2)

            # Directory output rejected
            out_dir = root / "outdir"
            out_dir.mkdir()
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(real_req), "--out", str(out_dir)])
            self.assertEqual(rc, 2)

            # Duplicate JSON key rejected
            dup_req = root / "dup.json"
            dup_req.write_text('{"schema": 1, "schema": 1}', encoding="utf-8")
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(dup_req)])
            self.assertEqual(rc, 2)

            # Oversized input rejected
            big_req = root / "big.json"
            big_req.write_bytes(b" " * (upgrade_rehearsal.MAX_CONFIG_BYTES + 1))
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(big_req)])
            self.assertEqual(rc, 2)

            # Symlinked ancestor directory rejected
            real_sub = root / "real_sub"
            real_sub.mkdir()
            sub_req = real_sub / "req.json"
            sub_req.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
            sym_dir = root / "sym_dir"
            sym_dir.symlink_to(real_sub)
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(sym_dir / "req.json")])
            self.assertEqual(rc, 2)

    def test_cli_rejects_empty_installed_manifest_with_sanitized_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp).resolve() / "empty-installed.json"
            req_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "run_id": "r1",
                        "prefix": "p",
                        "home": "h",
                        "installed": {},
                        "candidate": {},
                    }
                ),
                encoding="utf-8",
            )
            err = io.StringIO()
            with patch("sys.stderr", err):
                rc = upgrade_rehearsal.main(["--request", str(req_path)])
            self.assertEqual(rc, 2)
            self.assertEqual(
                json.loads(err.getvalue()),
                {"schema": 1, "status": "failed", "error": "invalid upgrade-rehearsal request"},
            )
            self.assertNotIn("Traceback", err.getvalue())

    def test_newer_state_consumed_fails_and_sets_partial_activation(self) -> None:
        class LeakyStateAdapter(upgrade_rehearsal.InMemoryUpgradeRehearsalAdapter):
            def read_active_state(self, handle: dict) -> dict:
                base = super().read_active_state(handle)
                base["state_isolated"] = True
                base["newer_state_consumed"] = True
                return base

        for fault in ("after_staging", "before_validation", "after_validation", "after_switch"):
            with self.subTest(fault=fault):
                req = _base_request(fault=fault, rollback_after_switch=(fault == "after_switch"))
                adapter = LeakyStateAdapter(
                    installed=req["installed"], previous_manifest=req["previous_manifest"]
                )
                report = upgrade_rehearsal.run(req, adapter)
                self.assertEqual(report["outcome"], "failed")
                self.assertTrue(report["partial_activation"])
                self.assertFalse(report["recovered"])
                self.assertTrue(report["newer_state_consumed"])

        # after_switch without rollback
        req_no_rb = _base_request(fault="after_switch", rollback_after_switch=False)
        report_no_rb = upgrade_rehearsal.run(
            req_no_rb,
            LeakyStateAdapter(
                installed=req_no_rb["installed"],
                previous_manifest=req_no_rb["previous_manifest"],
            ),
        )
        self.assertEqual(report_no_rb["outcome"], "failed")
        self.assertTrue(report_no_rb["partial_activation"])
        self.assertFalse(report_no_rb["recovered"])
        self.assertTrue(report_no_rb["newer_state_consumed"])

        # Switch checkpoint leaks, rollback checkpoint is clean -> leak must not be erased.
        class LeakOnCallAdapter(upgrade_rehearsal.InMemoryUpgradeRehearsalAdapter):
            def __init__(self, leak_call: int, **kwargs):
                super().__init__(**kwargs)
                self._leak_call = leak_call
                self._read_count = 0

            def read_active_state(self, handle: dict) -> dict:
                self._read_count += 1
                base = super().read_active_state(handle)
                base["state_isolated"] = True
                base["newer_state_consumed"] = self._read_count == self._leak_call
                return base

        for leak_call in (1, 2):
            with self.subTest(leak_call=leak_call):
                req_rb = _base_request(fault="after_switch", rollback_after_switch=True)
                report_rb = upgrade_rehearsal.run(
                    req_rb,
                    LeakOnCallAdapter(
                        leak_call=leak_call,
                        installed=req_rb["installed"],
                        previous_manifest=req_rb["previous_manifest"],
                    ),
                )
                self.assertEqual(report_rb["outcome"], "failed")
                self.assertTrue(report_rb["partial_activation"])
                self.assertFalse(report_rb["recovered"])
                self.assertTrue(report_rb["newer_state_consumed"])


if __name__ == "__main__":
    unittest.main()
