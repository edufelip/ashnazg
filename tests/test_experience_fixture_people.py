"""Tests for O01 versioned synthetic fixture people and relationships."""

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

from scripts.experience import fixture_people


class TestFixturePeople(unittest.TestCase):
    def test_worked_example_and_deterministic_opaque_ids(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "actors": ["W", "A", "B"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "namespace": "sandbox",
        }
        snapshot = copy.deepcopy(request)

        first = fixture_people.evaluate(request)
        second = fixture_people.evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(first["outcome"], "passed")
        self.assertEqual(first["violations"], [])
        self.assertEqual(first["visible"]["A"], ["R"])
        self.assertEqual(first["visible"]["B"], [])
        self.assertEqual(first["visible"]["W"], ["R"])
        self.assertEqual(first, second)
        self.assertTrue(first["synthetic_only"])
        self.assertEqual(first["live_execution"], "not_performed")

        # Opaque IDs are deterministic and namespace-scoped.
        actor_ids = {row["logical_id"]: row["opaque_id"] for row in first["actors"]}
        self.assertTrue(all(oid.startswith("actor-") for oid in actor_ids.values()))
        self.assertEqual(len(set(actor_ids.values())), 3)

        other_ns = copy.deepcopy(request)
        other_ns["namespace"] = "parallel-sandbox"
        other = fixture_people.evaluate(other_ns)
        other_actor_ids = {row["logical_id"]: row["opaque_id"] for row in other["actors"]}
        self.assertNotEqual(actor_ids["W"], other_actor_ids["W"])
        self.assertNotEqual(first["fixture_sha256"], other["fixture_sha256"])

    def test_acceptance_writer_readers_pending_invite_private_resource_and_platforms(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "workspace_id": "ws-alpha",
            "actors": ["W", "A", "B", "C"],
            "roles": {
                "W": "writer",
                "A": "reader",
                "B": "reader",
                "C": "invitee",
            },
            "resources": [
                {"id": "R", "visibility": "shared", "revision": 2},
                {"id": "P", "visibility": "private", "revision": 1},
            ],
            "owners": [["W", "R"], ["W", "P"]],
            "grants": [{"actor": "A", "resource": "R", "relation": "read"}],
            "pending_invites": [
                {"actor": "C", "resource": "R", "invited_by": "W", "status": "pending"}
            ],
            "platform_snapshots": {
                "android": {
                    "device_label": "Pixel-9-API35",
                    "device_id": "emulator-5554",
                    "visible": {"W": ["P", "R"], "A": ["R"], "B": [], "C": []},
                },
                "ios": {
                    "device_label": "iPhone-16-Sim",
                    "device_id": "sim-abc-123",
                    "visible": {"W": ["R", "P"], "A": ["R"], "B": [], "C": []},
                },
            },
            "workspace_roots": {
                "ws-alpha/android": "/tmp/fixture-store/ws-alpha/android",
                "ws-alpha/ios": "/tmp/fixture-store/ws-alpha/ios",
            },
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["visible"], {"A": ["R"], "B": [], "C": [], "W": ["P", "R"]})
        self.assertEqual(report["platform_comparison"]["platforms_agree"], True)
        self.assertEqual(report["platform_comparison"]["ignored_device_labels"], True)

        # Pending invite never grants visibility.
        self.assertEqual(report["visible"]["C"], [])
        self.assertEqual(report["pending_invites"][0]["grants_visibility"], False)

        # Export immutable JSON bundle + hydrate separate platform mock roots with reset.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = fixture_people.export_fixture_bundle(report, root / "bundle")
            self.assertEqual(set(bundle.keys()), {"fixture", "expected_matrix"})
            self.assertEqual(bundle["fixture"].name, "fixture.json")
            self.assertEqual(bundle["expected_matrix"].name, "expected_matrix.json")
            self.assertEqual(bundle["fixture"].stat().st_mode & 0o777, 0o600)
            self.assertEqual(bundle["expected_matrix"].stat().st_mode & 0o777, 0o600)

            fixture_doc = json.loads(bundle["fixture"].read_text(encoding="utf-8"))
            matrix_doc = json.loads(bundle["expected_matrix"].read_text(encoding="utf-8"))
            self.assertEqual(fixture_doc["fixture_sha256"], report["fixture_sha256"])
            self.assertEqual(matrix_doc["matrix_sha256"], report["matrix_sha256"])
            self.assertEqual(matrix_doc["visible"], report["visible"])

            # Hydrate android and ios in separate platform roots.
            android_receipt = fixture_people.hydrate_platform_store(
                report, platform="android", workspace_root=root / "stores"
            )
            ios_receipt = fixture_people.hydrate_platform_store(
                report, platform="ios", workspace_root=root / "stores"
            )
            android_path = Path(android_receipt["store_path"])
            ios_path = Path(ios_receipt["store_path"])
            self.assertNotEqual(android_path, ios_path)
            self.assertEqual(android_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(ios_path.stat().st_mode & 0o777, 0o600)

            # Hydrate a parallel namespace in the same workspace root and verify reset isolation.
            parallel_req = copy.deepcopy(request)
            parallel_req["namespace"] = "sandbox-b"
            parallel_report = fixture_people.evaluate(parallel_req)
            parallel_receipt = fixture_people.hydrate_platform_store(
                parallel_report, platform="android", workspace_root=root / "stores"
            )
            parallel_path = Path(parallel_receipt["store_path"])
            sentinel = parallel_path.read_text(encoding="utf-8")

            reset_receipt = fixture_people.hydrate_platform_store(
                report, platform="android", workspace_root=root / "stores", reset=True
            )
            self.assertTrue(reset_receipt["reset_performed"])
            self.assertEqual(parallel_path.read_text(encoding="utf-8"), sentinel)

    def test_failure_unauthorized_reader_in_platform_snapshot(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A", "B"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "platform_snapshots": {
                "android": {"visible": {"W": ["R"], "A": ["R"], "B": ["R"]}},
                "ios": {"visible": {"W": ["R"], "A": ["R"], "B": []}},
            },
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        codes = {v["code"] for v in report["violations"]}
        self.assertIn("unauthorized_visibility", codes)
        self.assertIn("platform_snapshot_mismatch", codes)

    def test_failure_missing_referenced_actor_and_resource(self) -> None:
        for case_name, mutate in (
            ("grant_actor", lambda r: r["grants"].append(["GHOST", "R"])),
            ("owner_actor", lambda r: r.update({"owner": ["GHOST", "R"]})),
            ("role_actor", lambda r: r.update({"roles": {"GHOST": "reader"}})),
            (
                "invite_actor",
                lambda r: r.update(
                    {"pending_invites": [{"actor": "GHOST", "resource": "R", "invited_by": "W", "status": "pending"}]}
                ),
            ),
            (
                "invite_inviter",
                lambda r: r.update(
                    {"pending_invites": [{"actor": "B", "resource": "R", "invited_by": "GHOST", "status": "pending"}]}
                ),
            ),
        ):
            with self.subTest(case=case_name):
                req = {
                    "schema": 1,
                    "seed": 17,
                    "namespace": "sandbox",
                    "actors": ["W", "A", "B"],
                    "resources": ["R"],
                    "owner": ["W", "R"],
                    "grants": [["A", "R"]],
                }
                mutate(req)
                report = fixture_people.evaluate(req)
                self.assertEqual(report["outcome"], "failed")
                codes = {v["code"] for v in report["violations"]}
                self.assertIn("missing_referenced_actor", codes)

        missing_res_req = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A"],
            "resources": ["R"],
            "owner": ["W", "MISSING_R"],
            "grants": [["A", "R"]],
        }
        report = fixture_people.evaluate(missing_res_req)
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("missing_referenced_resource", {v["code"] for v in report["violations"]})

    def test_failure_storage_root_reused_across_workspaces(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A", "B"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "workspace_roots": {
                "ws-one/android": "/var/tmp/shared-root",
                "ws-two/android": "/var/tmp/shared-root/.",
            },
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("storage_root_reused", {v["code"] for v in report["violations"]})

    def test_failure_storage_root_double_leading_slash(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A", "B"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "workspace_roots": {
                "a": "//tmp/a",
                "b": "/tmp/a",
            },
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("storage_root_reused", {v["code"] for v in report["violations"]})

    def test_failure_platform_snapshot_unknown_actor_empty_visible(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "platform_snapshots": {
                "android": {"visible": {"W": ["R"], "A": ["R"], "ghost": []}},
            },
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("missing_referenced_actor", {v["code"] for v in report["violations"]})

    def test_failure_platform_snapshot_unknown_resource(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "platform_snapshots": {
                "android": {"visible": {"W": ["R", "unknown-doc"], "A": ["R"]}},
            },
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        codes = {v["code"] for v in report["violations"]}
        self.assertIn("missing_referenced_resource", codes)
        self.assertIn("unauthorized_visibility", codes)

    def test_platform_snapshot_duplicate_resource_raises(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
            "platform_snapshots": {
                "android": {"visible": {"W": ["R", "R"], "A": ["R"]}},
            },
        }
        with self.assertRaises(ValueError):
            fixture_people.evaluate(request)

    def test_project_independence_renamed_roles_and_fourth_actor(self) -> None:
        request = {
            "schema": 1,
            "seed": 42,
            "namespace": "custom-app",
            "actors": ["W", "A", "B", "D"],
            "roles": {
                "W": "curator",
                "A": "auditor",
                "B": "guest",
                "D": "observer",
            },
            "resources": ["R", {"id": "P", "visibility": "private", "revision": 3}],
            "owners": [["W", "R"], ["W", "P"]],
            "grants": [["A", "R"], ["D", "R"]],
        }
        report = fixture_people.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["visible"], {"A": ["R"], "B": [], "D": ["R"], "W": ["P", "R"]})
        actor_roles = {row["logical_id"]: row["role"] for row in report["actors"]}
        self.assertEqual(actor_roles, {"W": "curator", "A": "auditor", "B": "guest", "D": "observer"})

    def test_strict_validation_and_secret_rejection(self) -> None:
        base = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
        }
        with self.assertRaises(ValueError):
            bad = dict(base, extra_key="nope")
            fixture_people.evaluate(bad)

        with self.assertRaises(ValueError):
            bad = dict(base, seed=True)
            fixture_people.evaluate(bad)

        with self.assertRaises(ValueError):
            bad = dict(base, owners=[["W", "R"]])
            fixture_people.evaluate(bad)

        # Dynamically construct a token prefix so no secret literal sits in source.
        fake_gh = "gh" + "p_" + ("A1b2" * 6)
        with self.assertRaises(ValueError):
            bad = dict(base, namespace=fake_gh)
            fixture_people.evaluate(bad)

        with self.assertRaises(ValueError):
            bad = dict(base, roles={"W": "secret_value", "apiKey": "nope"})
            fixture_people.evaluate(bad)

    def test_repeatability_and_no_network_or_subprocess(self) -> None:
        request = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A", "B"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
        }
        raw_bytes = json.dumps(request, indent=2).encode("utf-8")

        with mock.patch.object(socket, "socket", side_effect=AssertionError("network blocked")), mock.patch.object(
            subprocess, "Popen", side_effect=AssertionError("subprocess blocked")
        ):
            outputs = []
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    req_path = Path(tmp) / "request.json"
                    out_path = Path(tmp) / "report.json"
                    req_path.write_bytes(raw_bytes)
                    loaded = fixture_people.load_request(req_path)
                    report = fixture_people.evaluate(loaded)
                    fixture_people.write_report_atomic(out_path, report)
                    self.assertEqual(req_path.read_bytes(), raw_bytes)
                    outputs.append(json.loads(out_path.read_text(encoding="utf-8")))
            self.assertEqual(outputs[0], outputs[1])

    def test_file_safety_guards_reject_symlinks_and_directories(self) -> None:
        report = fixture_people.evaluate(
            {
                "schema": 1,
                "seed": 17,
                "namespace": "sandbox",
                "actors": ["W", "A"],
                "resources": ["R"],
                "owner": ["W", "R"],
                "grants": [["A", "R"]],
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_file = root / "real.json"
            real_file.write_text("{}", encoding="utf-8")
            link_file = root / "link.json"
            os.symlink(real_file, link_file)
            real_dir = root / "real_dir"
            real_dir.mkdir()
            link_dir = root / "link_dir"
            os.symlink(real_dir, link_dir)

            with self.assertRaises(ValueError):
                fixture_people.load_request(link_file)
            with self.assertRaises(ValueError):
                fixture_people.load_request(link_dir / "req.json")
            with self.assertRaises(ValueError):
                fixture_people.write_report_atomic(link_file, report)
            with self.assertRaises(ValueError):
                fixture_people.write_report_atomic(link_dir / "report.json", report)
            with self.assertRaises(ValueError):
                fixture_people.write_report_atomic(real_dir, report)
            with self.assertRaises(ValueError):
                fixture_people.export_fixture_bundle(report, link_dir)
            with self.assertRaises(ValueError):
                fixture_people.hydrate_platform_store(report, platform="android", workspace_root=link_dir)

    def test_hydrate_reset_preserves_store_on_atomic_write_failure(self) -> None:
        report = fixture_people.evaluate(
            {
                "schema": 1,
                "seed": 17,
                "namespace": "sandbox",
                "actors": ["W", "A"],
                "resources": ["R"],
                "owner": ["W", "R"],
                "grants": [["A", "R"]],
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "stores"
            receipt = fixture_people.hydrate_platform_store(
                report, platform="android", workspace_root=root
            )
            store_path = Path(receipt["store_path"])
            original = store_path.read_text(encoding="utf-8")

            with mock.patch.object(
                fixture_people,
                "_write_json_private_atomic",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    fixture_people.hydrate_platform_store(
                        report, platform="android", workspace_root=root, reset=True
                    )

            self.assertTrue(store_path.exists())
            self.assertEqual(store_path.read_text(encoding="utf-8"), original)

    def test_substring_secret_key_rejected(self) -> None:
        base = {
            "schema": 1,
            "seed": 17,
            "namespace": "sandbox",
            "actors": ["W", "A"],
            "resources": ["R"],
            "owner": ["W", "R"],
            "grants": [["A", "R"]],
        }
        with self.assertRaises(ValueError):
            fixture_people.evaluate(dict(base, roles={"W": "reader", "my_api_key": "x"}))
        with self.assertRaises(ValueError):
            fixture_people.evaluate(dict(base, roles={"W": "reader", "user_token": "x"}))

    def test_relative_path_inside_symlinked_ancestor_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_dir = root / "real_dir"
            real_dir.mkdir()
            req_file = real_dir / "request.json"
            req_file.write_text("{}", encoding="utf-8")
            link_dir = root / "link_dir"
            os.symlink(real_dir, link_dir)

            prev_cwd = os.getcwd()
            try:
                os.chdir(root)
                with self.assertRaises(ValueError):
                    fixture_people.load_request("link_dir/request.json")
                with mock.patch("os.getcwd", return_value=str(link_dir)):
                    with self.assertRaises(ValueError):
                        fixture_people._reject_symlink_ancestors(Path("request.json"))
                    with self.assertRaises(ValueError):
                        fixture_people.load_request("request.json")
            finally:
                os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main()
