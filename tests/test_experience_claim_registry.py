"""Tests for M01 claim registry qualification, expiration, suspension, and routing."""

from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main as experience_main
from scripts.experience.claim_registry import evaluate, load_registry, write_registry
from scripts.suite_io import MIB, encode

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples/runtimes/claim-registry.json"
HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64


def _entry(
    entry_id: str,
    claim_id: str,
    *,
    app_id: str = "com.example.app",
    build_fingerprint: str = "build-1",
    backend_id: str = "runtime1",
    runtime_version: str = "1.0.0",
    device_class: str = "guest",
    observation_method: str = "real_ui_and_storage",
    dependencies: dict[str, str] | None = None,
    candidate_status: str = "passed",
    reference_status: str = "passed",
    matched: bool = True,
    comparison_id: str | None = "cmp-1",
    receipts: list[dict[str, str]] | None = None,
    reset_complete: bool = True,
) -> dict:
    item: dict = {
        "entry_id": entry_id,
        "claim_id": claim_id,
        "app_id": app_id,
        "build_fingerprint": build_fingerprint,
        "backend_id": backend_id,
        "runtime_version": runtime_version,
        "device_class": device_class,
        "observation_method": observation_method,
        "candidate_status": candidate_status,
        "reference_status": reference_status,
        "matched": matched,
        "receipts": (
            [{"path": f"receipts/{entry_id}.json", "sha256": HEX_A}]
            if receipts is None
            else receipts
        ),
        "reset_complete": reset_complete,
    }
    if dependencies is not None:
        item["dependencies"] = dependencies
    if comparison_id is not None:
        item["comparison_id"] = comparison_id
    return item


def _request(
    entries: list[dict],
    requests: list[dict],
    *,
    current_runtimes: dict[str, str] | None = None,
) -> dict:
    payload: dict = {
        "schema": 1,
        "registry": {
            "registry_version": 1,
            "entries": entries,
        },
        "requests": requests,
    }
    if current_runtimes is not None:
        payload["current_runtimes"] = current_runtimes
    return payload


class ClaimRegistryTests(unittest.TestCase):
    def test_m01_worked_example_login_on_runtime1_does_not_qualify_camera_on_runtime2(self):
        req = _request(
            entries=[
                _entry("e1", "login", backend_id="runtime1", runtime_version="1.0.0"),
            ],
            requests=[
                {
                    "claim_id": "camera",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime2",
                    "target_runtime_version": "2.0.0",
                    "required_observation_method": "optical_sensor",
                }
            ],
        )
        result = evaluate(req)
        self.assertEqual(result["outcome"], "failed")
        self.assertFalse(result["qualified"])
        self.assertEqual(result["missing_claims"], ["camera"])
        decision = result["decisions"][0]
        self.assertFalse(decision["qualified"])
        self.assertEqual(decision["status"], "missing")
        self.assertEqual(decision["missing_claim"], "camera")
        self.assertEqual(decision["route_recommendation"], "blocked")
        self.assertIsNone(decision["recommended_backend"])

    def test_acceptance_guest_login_and_physical_camera_and_integrity(self):
        req = _request(
            entries=[
                _entry(
                    "g-login",
                    "login",
                    backend_id="guest-android",
                    runtime_version="1.0",
                    device_class="guest",
                    observation_method="real_ui_and_storage",
                ),
                _entry(
                    "g-cam-sim",
                    "optical_camera",
                    backend_id="guest-android",
                    runtime_version="1.0",
                    device_class="guest",
                    observation_method="simulated_camera",
                ),
                _entry(
                    "p-cam",
                    "optical_camera",
                    backend_id="physical-android",
                    runtime_version="1.0",
                    device_class="physical_device",
                    observation_method="optical_sensor",
                ),
                _entry(
                    "p-int",
                    "device_integrity",
                    backend_id="physical-android",
                    runtime_version="1.0",
                    device_class="physical_device",
                    observation_method="hardware_attestation",
                ),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "guest-android",
                    "target_runtime_version": "1.0",
                    "target_device_class": "guest",
                    "required_observation_method": "real_ui_and_storage",
                },
                {
                    "claim_id": "optical_camera",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "guest-android",
                    "target_runtime_version": "1.0",
                    "required_observation_method": "optical_sensor",
                    "fallback_device_class": "physical_device",
                },
                {
                    "claim_id": "device_integrity",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "guest-android",
                    "target_runtime_version": "1.0",
                    "required_observation_method": "hardware_attestation",
                    "fallback_device_class": "physical_device",
                },
            ],
            current_runtimes={"guest-android": "1.0", "physical-android": "1.0"},
        )
        result = evaluate(req)
        self.assertTrue(result["read_only"])
        self.assertTrue(result["default_router_unchanged"])
        self.assertEqual(result["live_execution"], "not_performed")

        by_claim = {item["claim_id"]: item for item in result["decisions"]}
        self.assertTrue(by_claim["login"]["qualified"])
        self.assertEqual(by_claim["login"]["route_recommendation"], "use_target")
        self.assertEqual(by_claim["login"]["recommended_backend"], "guest-android")

        self.assertFalse(by_claim["optical_camera"]["qualified"])
        self.assertEqual(by_claim["optical_camera"]["status"], "expired")
        self.assertIn("observation_method_mismatch", by_claim["optical_camera"]["expiration_reasons"])
        self.assertEqual(by_claim["optical_camera"]["route_recommendation"], "route_elsewhere")
        self.assertEqual(by_claim["optical_camera"]["recommended_backend"], "physical-android")

        self.assertFalse(by_claim["device_integrity"]["qualified"])
        self.assertEqual(by_claim["device_integrity"]["status"], "missing")
        self.assertEqual(by_claim["device_integrity"]["route_recommendation"], "route_elsewhere")
        self.assertEqual(by_claim["device_integrity"]["recommended_backend"], "physical-android")

    def test_selective_expiration_dependency_runtime_and_build(self):
        req = _request(
            entries=[
                _entry(
                    "login-ok",
                    "login",
                    dependencies={"sdk": "35"},
                ),
                _entry(
                    "map-old-sdk",
                    "native_map_updates",
                    dependencies={"sdk": "35", "map_sdk": "2.1.0"},
                ),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                    "current_dependencies": {"sdk": "35", "map_sdk": "2.2.0"},
                },
                {
                    "claim_id": "native_map_updates",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                    "current_dependencies": {"sdk": "35", "map_sdk": "2.2.0"},
                },
            ],
        )
        result = evaluate(req)
        by_claim = {item["claim_id"]: item for item in result["decisions"]}
        self.assertTrue(by_claim["login"]["qualified"])
        self.assertFalse(by_claim["native_map_updates"]["qualified"])
        self.assertEqual(by_claim["native_map_updates"]["status"], "expired")
        self.assertEqual(
            by_claim["native_map_updates"]["expiration_reasons"],
            ["dependency_changed:map_sdk"],
        )
        self.assertEqual(result["expired_claims"], ["native_map_updates"])

        # Runtime version change expires only that runtime mismatch.
        rt_req = _request(
            entries=[
                _entry("e-rt", "login", runtime_version="1.0.0"),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "2.0.0",
                    "required_observation_method": "real_ui_and_storage",
                }
            ],
        )
        rt_res = evaluate(rt_req)
        self.assertEqual(rt_res["decisions"][0]["status"], "expired")
        self.assertIn("runtime_version_changed", rt_res["decisions"][0]["expiration_reasons"])

        # Build fingerprint change expires only that build mismatch.
        bf_req = _request(
            entries=[
                _entry("e-bf", "login", build_fingerprint="build-old"),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-new",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                }
            ],
        )
        bf_res = evaluate(bf_req)
        self.assertEqual(bf_res["decisions"][0]["status"], "expired")
        self.assertIn("build_fingerprint_changed", bf_res["decisions"][0]["expiration_reasons"])

    def test_suspension_on_contradictory_reference_and_incomplete_reset(self):
        # Contradictory reference overrides earlier valid passing entry.
        false_pass = _request(
            entries=[
                _entry("pass-1", "login", candidate_status="passed", reference_status="passed"),
                _entry("contra-2", "login", candidate_status="passed", reference_status="failed", matched=True),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                }
            ],
        )
        res = evaluate(false_pass)
        self.assertEqual(res["outcome"], "failed")
        self.assertEqual(res["suspended_claims"], ["login"])
        d = res["decisions"][0]
        self.assertFalse(d["qualified"])
        self.assertEqual(d["status"], "suspended")
        self.assertIn("contradictory_reference_false_pass", d["suspension_reasons"])

        # Incomplete reset overrides earlier valid passing entry.
        incomplete = _request(
            entries=[
                _entry("pass-1", "login", reset_complete=True),
                _entry("bad-reset-2", "login", reset_complete=False),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                }
            ],
        )
        res2 = evaluate(incomplete)
        self.assertEqual(res2["suspended_claims"], ["login"])
        d2 = res2["decisions"][0]
        self.assertEqual(d2["status"], "suspended")
        self.assertIn("incomplete_reset", d2["suspension_reasons"])

    def test_partial_rows_never_combine_into_global_support(self):
        req = _request(
            entries=[
                _entry("e-login", "login", backend_id="runtime1"),
                _entry("e-search", "search", backend_id="runtime1"),
            ],
            requests=[
                {
                    "claim_id": "checkout",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                },
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime2",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                },
            ],
        )
        result = evaluate(req)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["missing_claims"], ["checkout", "login"])

    def test_project_independence_different_app_build_backend_and_claims(self):
        base_entries = [
            _entry(
                "parcel-scan",
                "barcode_scan",
                app_id="org.acme.parceltracker",
                build_fingerprint="fp-parcel-99",
                backend_id="bench-arm64-lab",
                runtime_version="lab-3.2",
                device_class="lab_handset",
                observation_method="laser_scanner",
                receipts=[{"path": "receipts/parcel-scan.json", "sha256": HEX_B}],
            ),
            _entry(
                "parcel-queue",
                "offline_queue",
                app_id="org.acme.parceltracker",
                build_fingerprint="fp-parcel-99",
                backend_id="bench-arm64-lab",
                runtime_version="lab-3.2",
                device_class="lab_handset",
                observation_method="local_sqlite",
                receipts=[{"path": "receipts/parcel-queue.json", "sha256": HEX_C}],
            ),
        ]
        ok_res = evaluate(
            _request(
                base_entries,
                [
                    {
                        "claim_id": "barcode_scan",
                        "app_id": "org.acme.parceltracker",
                        "build_fingerprint": "fp-parcel-99",
                        "target_backend_id": "bench-arm64-lab",
                        "target_runtime_version": "lab-3.2",
                        "target_device_class": "lab_handset",
                        "required_observation_method": "laser_scanner",
                    },
                    {
                        "claim_id": "offline_queue",
                        "app_id": "org.acme.parceltracker",
                        "build_fingerprint": "fp-parcel-99",
                        "target_backend_id": "bench-arm64-lab",
                        "target_runtime_version": "lab-3.2",
                        "target_device_class": "lab_handset",
                        "required_observation_method": "local_sqlite",
                    },
                ],
            )
        )
        self.assertEqual(ok_res["outcome"], "passed")
        self.assertTrue(ok_res["qualified"])

        # Changing app_id, build_fingerprint, or backend_id invalidates qualification.
        for override in (
            {"app_id": "org.acme.otherapp"},
            {"build_fingerprint": "fp-parcel-100"},
            {"target_backend_id": "bench-other"},
        ):
            bad_req = {
                "claim_id": "barcode_scan",
                "app_id": "org.acme.parceltracker",
                "build_fingerprint": "fp-parcel-99",
                "target_backend_id": "bench-arm64-lab",
                "target_runtime_version": "lab-3.2",
                "required_observation_method": "laser_scanner",
                **override,
            }
            res = evaluate(_request(base_entries, [bad_req]))
            self.assertFalse(res["qualified"], f"Should fail for override {override}")

    def test_offline_determinism_and_no_mutation(self):
        payload = load_registry(EXAMPLE_PATH)
        snapshot = copy.deepcopy(payload)
        original_bytes = encode(payload)

        outputs = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "registry.json"
                write_registry(path, payload)
                disk_before = path.read_bytes()
                with (
                    patch("socket.socket", side_effect=AssertionError("network forbidden")),
                    patch("subprocess.run", side_effect=AssertionError("subprocess forbidden")),
                    patch("subprocess.Popen", side_effect=AssertionError("subprocess forbidden")),
                ):
                    loaded = load_registry(path)
                    out = evaluate(loaded)
                self.assertEqual(path.read_bytes(), disk_before)
                outputs.append(json.dumps(out, sort_keys=True))

        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(payload, snapshot)
        self.assertEqual(encode(payload), original_bytes)

    def test_strict_validation_and_missing_comparison_or_receipts(self):
        valid = _request(
            [_entry("e1", "login")],
            [
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "target_backend_id": "runtime1",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                }
            ],
        )

        # Invalid schema / bool as int
        for bad_schema in (2, True, "1", None):
            bad = copy.deepcopy(valid)
            bad["schema"] = bad_schema
            with self.assertRaises(ValueError):
                evaluate(bad)

        # Unknown key
        bad_key = copy.deepcopy(valid)
        bad_key["extra"] = 1
        with self.assertRaises(ValueError):
            evaluate(bad_key)

        # Bad SHA-256 receipt
        bad_sha = copy.deepcopy(valid)
        bad_sha["registry"]["entries"][0]["receipts"] = [{"path": "r/a.json", "sha256": "NOT_HEX"}]
        with self.assertRaises(ValueError):
            evaluate(bad_sha)

        # Absolute and parent-traversal receipt paths
        for bad_path in ("/etc/passwd", "../secret.json"):
            bad_p = copy.deepcopy(valid)
            bad_p["registry"]["entries"][0]["receipts"] = [{"path": bad_path, "sha256": HEX_A}]
            with self.assertRaises(ValueError):
                evaluate(bad_p)

        # Credential literal rejected
        bad_cred = copy.deepcopy(valid)
        bad_cred["registry"]["entries"][0]["entry_id"] = "token:abc123"
        with self.assertRaisesRegex(ValueError, "credential-like"):
            evaluate(bad_cred)

        # Missing comparison_id blocks qualification
        no_cmp = copy.deepcopy(valid)
        del no_cmp["registry"]["entries"][0]["comparison_id"]
        res_no_cmp = evaluate(no_cmp)
        self.assertFalse(res_no_cmp["qualified"])
        self.assertEqual(res_no_cmp["decisions"][0]["status"], "ineligible")

        # Empty receipts blocks qualification
        no_rcpt = copy.deepcopy(valid)
        no_rcpt["registry"]["entries"][0]["receipts"] = []
        res_no_rcpt = evaluate(no_rcpt)
        self.assertFalse(res_no_rcpt["qualified"])
        self.assertEqual(res_no_rcpt["decisions"][0]["status"], "ineligible")

        # Input dict not mutated
        before = copy.deepcopy(valid)
        evaluate(valid)
        self.assertEqual(valid, before)

    def test_example_fixture_evaluates_cleanly(self):
        payload = load_registry(EXAMPLE_PATH)
        result = evaluate(payload)
        self.assertEqual(result["outcome"], "passed")
        self.assertTrue(result["qualified"])
        self.assertTrue(result["read_only"])
        self.assertTrue(result["default_router_unchanged"])
        self.assertEqual(result["missing_claims"], [])
        self.assertEqual(result["expired_claims"], [])
        self.assertEqual(result["suspended_claims"], [])

        by_claim = {item["claim_id"]: item for item in result["decisions"]}
        self.assertEqual(by_claim["login"]["recommended_backend"], "guest-android")
        self.assertEqual(by_claim["optical_camera"]["recommended_backend"], "physical-android")
        self.assertEqual(by_claim["device_integrity"]["recommended_backend"], "physical-android")

    def test_missing_current_runtime_fails_closed_for_untargeted_and_fallback_backends(self):
        # Untargeted request (target_backend_id=None) where the backend has a stale
        # runtime_version and is omitted from current_runtimes must fail closed.
        req = _request(
            entries=[
                _entry(
                    "stale-fallback",
                    "login",
                    backend_id="fallback-android",
                    runtime_version="0.9.0",
                    device_class="physical_device",
                ),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-1",
                    "required_observation_method": "real_ui_and_storage",
                }
            ],
        )
        res = evaluate(req)
        self.assertEqual(res["outcome"], "failed")
        self.assertFalse(res["qualified"])
        decision = res["decisions"][0]
        self.assertFalse(decision["qualified"])
        self.assertEqual(decision["status"], "ineligible")
        self.assertEqual(decision["eligible_backends"], [])
        self.assertEqual(decision["route_recommendation"], "blocked")
        self.assertIsNone(decision["recommended_backend"])
        self.assertEqual(
            decision["ineligible_backends"],
            [
                {
                    "backend_id": "fallback-android",
                    "status": "ineligible",
                    "reasons": ["missing_current_runtime"],
                }
            ],
        )

        # Fallback backend omitted from current_runtimes must not be recommended
        # when target backend does not qualify.
        fb_req = _request(
            entries=[
                _entry(
                    "target-expired",
                    "login",
                    backend_id="guest-android",
                    runtime_version="1.0.0",
                    build_fingerprint="build-old",
                ),
                _entry(
                    "fallback-no-rt",
                    "login",
                    backend_id="physical-android",
                    runtime_version="1.0.0",
                    device_class="physical_device",
                ),
            ],
            requests=[
                {
                    "claim_id": "login",
                    "app_id": "com.example.app",
                    "build_fingerprint": "build-new",
                    "target_backend_id": "guest-android",
                    "target_runtime_version": "1.0.0",
                    "required_observation_method": "real_ui_and_storage",
                    "fallback_device_class": "physical_device",
                }
            ],
            current_runtimes={"guest-android": "1.0.0"},
        )
        fb_res = evaluate(fb_req)
        fb_dec = fb_res["decisions"][0]
        self.assertFalse(fb_dec["qualified"])
        self.assertEqual(fb_dec["eligible_backends"], [])
        self.assertEqual(fb_dec["route_recommendation"], "blocked")
        self.assertIsNone(fb_dec["recommended_backend"])
        inel_by_backend = {item["backend_id"]: item for item in fb_dec["ineligible_backends"]}
        self.assertEqual(inel_by_backend["physical-android"]["status"], "ineligible")
        self.assertEqual(inel_by_backend["physical-android"]["reasons"], ["missing_current_runtime"])

    def test_suspension_scoped_to_build_fingerprint_and_runtime_version(self):
        entries = [
            _entry(
                "old-false-pass",
                "login",
                build_fingerprint="build-old",
                runtime_version="1.0.0",
                candidate_status="passed",
                reference_status="failed",
                matched=True,
            ),
            _entry(
                "old-incomplete-reset",
                "login",
                build_fingerprint="build-old",
                runtime_version="1.0.0",
                reset_complete=False,
            ),
            _entry(
                "new-pass",
                "login",
                build_fingerprint="build-new",
                runtime_version="2.0.0",
            ),
        ]

        # Old build/runtime stays suspended.
        old_res = evaluate(
            _request(
                entries,
                [
                    {
                        "claim_id": "login",
                        "app_id": "com.example.app",
                        "build_fingerprint": "build-old",
                        "target_backend_id": "runtime1",
                        "target_runtime_version": "1.0.0",
                        "required_observation_method": "real_ui_and_storage",
                    }
                ],
            )
        )
        self.assertEqual(old_res["outcome"], "failed")
        self.assertEqual(old_res["suspended_claims"], ["login"])
        self.assertEqual(
            old_res["decisions"][0]["suspension_reasons"],
            ["contradictory_reference_false_pass", "incomplete_reset"],
        )

        # New fixed build/runtime qualifies cleanly despite old suspended entries.
        new_res = evaluate(
            _request(
                entries,
                [
                    {
                        "claim_id": "login",
                        "app_id": "com.example.app",
                        "build_fingerprint": "build-new",
                        "target_backend_id": "runtime1",
                        "target_runtime_version": "2.0.0",
                        "required_observation_method": "real_ui_and_storage",
                    }
                ],
            )
        )
        self.assertEqual(new_res["outcome"], "passed")
        self.assertTrue(new_res["qualified"])
        self.assertEqual(new_res["suspended_claims"], [])
        self.assertEqual(new_res["decisions"][0]["status"], "qualified")

        # False pass on the same build-new / 2.0.0 suspends it immediately.
        same_build_contra = entries + [
            _entry(
                "new-false-pass",
                "login",
                build_fingerprint="build-new",
                runtime_version="2.0.0",
                candidate_status="passed",
                reference_status="failed",
                matched=True,
            )
        ]
        contra_res = evaluate(
            _request(
                same_build_contra,
                [
                    {
                        "claim_id": "login",
                        "app_id": "com.example.app",
                        "build_fingerprint": "build-new",
                        "target_backend_id": "runtime1",
                        "target_runtime_version": "2.0.0",
                        "required_observation_method": "real_ui_and_storage",
                    }
                ],
            )
        )
        self.assertEqual(contra_res["outcome"], "failed")
        self.assertEqual(contra_res["suspended_claims"], ["login"])
        self.assertEqual(contra_res["decisions"][0]["status"], "suspended")
        self.assertEqual(
            contra_res["decisions"][0]["suspension_reasons"],
            ["contradictory_reference_false_pass"],
        )

    def test_load_registry_rejects_symlinks_and_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target = tmp_dir / "real-registry.json"
            target.write_bytes(EXAMPLE_PATH.read_bytes())

            link = tmp_dir / "link-registry.json"
            link.symlink_to(target)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                load_registry(link)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                load_registry(tmp_dir)

    def test_load_registry_enforces_size_bound_and_strict_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            oversized = tmp_dir / "oversized.json"
            oversized.write_bytes(b" " * (MIB + 1))
            with self.assertRaisesRegex(ValueError, "bounded regular file"):
                load_registry(oversized)

            dup_keys = tmp_dir / "dup.json"
            dup_keys.write_text('{"schema": 1, "schema": 1}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid JSON input"):
                load_registry(dup_keys)

    def test_false_pass_scoped_to_observation_method_and_dependencies(self):
        # Simulated camera false pass must NOT suspend optical_sensor on the same build/runtime,
        # while an optical_sensor false pass on the same build/runtime DOES suspend it.
        cam_entries = [
            _entry(
                "sim-false-pass",
                "optical_camera",
                observation_method="simulated_camera",
                candidate_status="passed",
                reference_status="failed",
                matched=True,
            ),
            _entry(
                "opt-pass",
                "optical_camera",
                observation_method="optical_sensor",
                candidate_status="passed",
                reference_status="passed",
                matched=True,
            ),
        ]
        cam_req = [
            {
                "claim_id": "optical_camera",
                "app_id": "com.example.app",
                "build_fingerprint": "build-1",
                "target_backend_id": "runtime1",
                "target_runtime_version": "1.0.0",
                "required_observation_method": "optical_sensor",
            }
        ]
        ok_cam = evaluate(_request(cam_entries, cam_req))
        self.assertEqual(ok_cam["outcome"], "passed")
        self.assertTrue(ok_cam["qualified"])
        self.assertEqual(ok_cam["suspended_claims"], [])
        self.assertEqual(ok_cam["decisions"][0]["status"], "qualified")

        bad_cam = evaluate(
            _request(
                cam_entries
                + [
                    _entry(
                        "opt-false-pass",
                        "optical_camera",
                        observation_method="optical_sensor",
                        candidate_status="passed",
                        reference_status="failed",
                        matched=True,
                    )
                ],
                cam_req,
            )
        )
        self.assertEqual(bad_cam["outcome"], "failed")
        self.assertEqual(bad_cam["suspended_claims"], ["optical_camera"])
        self.assertEqual(
            bad_cam["decisions"][0]["suspension_reasons"],
            ["contradictory_reference_false_pass"],
        )

        # Older map_sdk 2.1.0 false pass must NOT suspend fixed map_sdk 2.2.0 on the same build/runtime,
        # while a map_sdk 2.2.0 false pass DOES suspend it.
        dep_entries = [
            _entry(
                "dep-old-false-pass",
                "native_map_updates",
                dependencies={"sdk": "35", "map_sdk": "2.1.0"},
                candidate_status="passed",
                reference_status="failed",
                matched=True,
            ),
            _entry(
                "dep-new-pass",
                "native_map_updates",
                dependencies={"sdk": "35", "map_sdk": "2.2.0"},
                candidate_status="passed",
                reference_status="passed",
                matched=True,
            ),
        ]
        dep_req = [
            {
                "claim_id": "native_map_updates",
                "app_id": "com.example.app",
                "build_fingerprint": "build-1",
                "target_backend_id": "runtime1",
                "target_runtime_version": "1.0.0",
                "required_observation_method": "real_ui_and_storage",
                "current_dependencies": {"sdk": "35", "map_sdk": "2.2.0"},
            }
        ]
        ok_dep = evaluate(_request(dep_entries, dep_req))
        self.assertEqual(ok_dep["outcome"], "passed")
        self.assertTrue(ok_dep["qualified"])
        self.assertEqual(ok_dep["suspended_claims"], [])
        self.assertEqual(ok_dep["decisions"][0]["status"], "qualified")

        bad_dep = evaluate(
            _request(
                dep_entries
                + [
                    _entry(
                        "dep-new-false-pass",
                        "native_map_updates",
                        dependencies={"sdk": "35", "map_sdk": "2.2.0"},
                        candidate_status="passed",
                        reference_status="failed",
                        matched=True,
                    )
                ],
                dep_req,
            )
        )
        self.assertEqual(bad_dep["outcome"], "failed")
        self.assertEqual(bad_dep["suspended_claims"], ["native_map_updates"])
        self.assertEqual(
            bad_dep["decisions"][0]["suspension_reasons"],
            ["contradictory_reference_false_pass"],
        )

    def test_dependencies_null_accepted_symmetrically(self):
        entry = _entry("e-null-deps", "login")
        entry["dependencies"] = None
        res = evaluate(
            _request(
                [entry],
                [
                    {
                        "claim_id": "login",
                        "app_id": "com.example.app",
                        "build_fingerprint": "build-1",
                        "target_backend_id": "runtime1",
                        "target_runtime_version": "1.0.0",
                        "required_observation_method": "real_ui_and_storage",
                        "current_dependencies": None,
                    }
                ],
            )
        )
        self.assertEqual(res["outcome"], "passed")
        self.assertTrue(res["qualified"])
        self.assertEqual(res["decisions"][0]["status"], "qualified")

    def test_cli_exit_codes(self):
        # Exit 0 on valid passing fixture
        out_ok = io.StringIO()
        err_ok = io.StringIO()
        with redirect_stdout(out_ok), redirect_stderr(err_ok):
            code_ok = experience_main(["claim-registry", str(EXAMPLE_PATH)])
        self.assertEqual(code_ok, 0)
        self.assertEqual(json.loads(out_ok.getvalue())["outcome"], "passed")
        self.assertEqual(err_ok.getvalue(), "")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Exit 1 on valid request whose outcome is "failed"
            failed_path = tmp_dir / "failed.json"
            failed_payload = _request(
                entries=[_entry("e1", "login", backend_id="runtime1")],
                requests=[
                    {
                        "claim_id": "camera",
                        "app_id": "com.example.app",
                        "build_fingerprint": "build-1",
                        "target_backend_id": "runtime2",
                        "target_runtime_version": "2.0.0",
                        "required_observation_method": "optical_sensor",
                    }
                ],
            )
            write_registry(failed_path, failed_payload)
            out_fail = io.StringIO()
            err_fail = io.StringIO()
            with redirect_stdout(out_fail), redirect_stderr(err_fail):
                code_fail = experience_main(["claim-registry", str(failed_path)])
            self.assertEqual(code_fail, 1)
            self.assertEqual(json.loads(out_fail.getvalue())["outcome"], "failed")
            self.assertEqual(err_fail.getvalue(), "")

            # Exit 2 on invalid JSON/schema
            bad_path = tmp_dir / "bad.json"
            bad_path.write_text('{"schema": 999}', encoding="utf-8")
            out_bad = io.StringIO()
            err_bad = io.StringIO()
            with redirect_stdout(out_bad), redirect_stderr(err_bad):
                code_bad = experience_main(["claim-registry", str(bad_path)])
            self.assertEqual(code_bad, 2)
            self.assertEqual(out_bad.getvalue(), "")
            self.assertEqual(json.loads(err_bad.getvalue())["status"], "failed")


if __name__ == "__main__":
    unittest.main()
