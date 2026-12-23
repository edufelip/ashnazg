"""Offline contract tests for scripts.lightweight_shadow (M03)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from scripts import lightweight_shadow


REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "runtimes" / "lightweight-shadow.json"

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64
HASH_D = "d" * 64
HASH_E = "e" * 64
HASH_F = "f" * 64


class RecordingShadowAdapter:
    """Offline recording fake implementing LightweightShadowAdapter."""

    def __init__(
        self,
        *,
        offline_only: bool = True,
        probes: dict[str, dict[str, Any] | Exception] | None = None,
        observations: dict[str, dict[str, Any] | Exception] | None = None,
        root_dir: Path | None = None,
        cleanup_result: bool | Exception = True,
        invalid_root: dict[str, Any] | None = None,
        setup_error: Exception | None = None,
    ) -> None:
        self.offline_only = offline_only
        self.probes = probes or {}
        self.observations = observations or {}
        self.root_dir = root_dir
        self.cleanup_result = cleanup_result
        self.invalid_root = invalid_root
        self.setup_error = setup_error
        self.calls: list[tuple[str, Any]] = []
        self._root_counter = 0

    def probe_engine(self, engine: dict[str, Any]) -> dict[str, Any]:
        engine_id = engine["engine_id"]
        self.calls.append(("probe_engine", engine_id))
        outcome = self.probes.get(engine_id)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None:
            return copy.deepcopy(outcome)
        return {
            "engine_id": engine_id,
            "available": True,
            "version": engine["pinned_version"],
            "host_supported": engine["host_supported"],
            "license_approved": engine["license_approved"],
            "reason": None,
        }

    def setup_clean_root(self, engine_id: str, run_id: str) -> dict[str, Any]:
        self.calls.append(("setup_clean_root", (engine_id, run_id)))
        if self.setup_error is not None:
            raise self.setup_error
        if self.invalid_root is not None:
            return copy.deepcopy(self.invalid_root)
        self._root_counter += 1
        root_id = f"root-{engine_id}-{self._root_counter}"
        root: dict[str, Any] = {
            "root_id": root_id,
            "engine_id": engine_id,
            "run_id": run_id,
        }
        if self.root_dir is not None:
            created = self.root_dir / root_id
            created.mkdir(parents=True, exist_ok=True)
            (created / "scratch.tmp").write_text("ephemeral", encoding="utf-8")
            root["path"] = str(created)
        return root

    def run_shadow(
        self,
        root: dict[str, Any],
        engine: dict[str, Any],
        fixture: dict[str, Any],
        reference: dict[str, Any],
    ) -> dict[str, Any]:
        engine_id = engine["engine_id"]
        self.calls.append(("run_shadow", (engine_id, root["root_id"])))
        outcome = self.observations.get(engine_id)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None:
            return copy.deepcopy(outcome)
        return {
            "launch_ms": reference["launch_ms"] + 10.0,
            "assertions": dict(reference["assertions"]),
            "semantics_sha256": reference.get("semantics_sha256"),
            "pixel_sha256": reference.get("pixel_sha256"),
            "pixel_diff_ratio": 0.0,
            "recorded_effects": list(reference.get("recorded_effects", [])),
            "unsupported_operations": [],
            "setup_cost_ms": 25.0,
            "maintenance_cost_notes": "synthetic offline fixture",
        }

    def cleanup_root(self, root: dict[str, Any]) -> bool:
        self.calls.append(("cleanup_root", (root.get("engine_id"), root.get("root_id"))))
        if isinstance(self.cleanup_result, Exception):
            raise self.cleanup_result
        path = root.get("path")
        if self.cleanup_result is True and path is not None:
            target = Path(path)
            if target.exists():
                for child in target.iterdir():
                    child.unlink()
                target.rmdir()
        return self.cleanup_result


def _base_request(**overrides: Any) -> dict[str, Any]:
    req: dict[str, Any] = {
        "schema": 1,
        "run_id": "shadow-test-001",
        "fixture": {
            "package": "dev.ashnazg.fixture",
            "apk_sha256": HASH_A,
            "trusted": True,
            "abi": "arm64-v8a",
            "requires": ["single_process"],
            "required_services": [],
            "splits": ["base"],
        },
        "reference": {
            "backend_id": "avd-api35",
            "status": "passed",
            "launch_ms": 1000.0,
            "assertions": {
                "counter_visible": "passed",
            },
            "semantics_sha256": HASH_B,
            "pixel_sha256": HASH_C,
            "recorded_effects": ["file:counter.state"],
        },
        "engines": [
            {
                "engine_id": "aglose-apksim",
                "engine_family": "aglose-apksim",
                "pinned_version": "ecef6887e70aec5956236e31c6fa78b61a5208f5",
                "license": "Apache-2.0",
                "license_approved": True,
                "host_supported": True,
                "config_digest": HASH_D,
                "supported_abis": ["arm64-v8a"],
                "supported_capabilities": ["single_process"],
                "supported_services": [],
                "supported_splits": ["base"],
            },
            {
                "engine_id": "google-apksim",
                "engine_family": "google-apksim",
                "pinned_version": "android apksim 0.1.0",
                "license": "Android-SDK-Preview",
                "license_approved": True,
                "host_supported": True,
                "config_digest": HASH_E,
                "supported_abis": ["arm64-v8a"],
                "supported_capabilities": ["single_process", "secondary_process"],
                "supported_services": ["play_services"],
                "supported_splits": ["base", "config.xxhdpi"],
            },
        ],
    }
    req.update(overrides)
    return req


class LightweightShadowTest(unittest.TestCase):
    def test_worked_example_secondary_process_unsupported(self) -> None:
        req = _base_request()
        req["fixture"]["requires"] = ["secondary_process"]
        req["engines"] = [
            {
                **req["engines"][0],
                "supported_capabilities": ["single_process"],
            }
        ]
        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(req, adapter)

        row = report["engines"][0]
        self.assertEqual(row["status"], "unsupported")
        self.assertEqual(row["missing"], ["secondary_process"])
        self.assertIs(row["executed"], False)
        self.assertEqual(row["reason"], "unsupported_capability_gap")
        self.assertEqual(adapter.calls, [])

    def test_acceptance_distinct_engines_no_inheritance_and_shadow_only(self) -> None:
        req = _base_request()
        req["fixture"]["requires"] = ["single_process", "secondary_process"]
        req["fixture"]["required_services"] = ["play_services"]
        req["fixture"]["splits"] = ["base", "config.xxhdpi"]

        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(req, adapter)

        self.assertEqual(report["outcome"], "passed")
        self.assertIs(report["shadow_only"], True)
        self.assertIs(report["release_gate_authority"], False)
        self.assertIs(report["excluded_from_release_gates"], True)
        self.assertEqual(report["live_execution"], "not_performed")

        by_id = {row["engine_id"]: row for row in report["engines"]}
        self.assertEqual(set(by_id.keys()), {"aglose-apksim", "google-apksim"})

        aglose = by_id["aglose-apksim"]
        self.assertEqual(aglose["status"], "unsupported")
        self.assertIs(aglose["executed"], False)
        self.assertEqual(
            aglose["missing"],
            ["secondary_process", "service:play_services", "split:config.xxhdpi"],
        )
        self.assertIs(aglose["excluded_from_release_gates"], True)
        self.assertIs(aglose["release_gate_authority"], False)

        google = by_id["google-apksim"]
        self.assertEqual(google["status"], "matched")
        self.assertIs(google["executed"], True)
        self.assertIs(google["cleanup_verified"], True)
        self.assertEqual(google["launch"]["delta_ms"], 10.0)
        self.assertIs(google["assertions"]["matched"], True)
        self.assertIs(google["semantics"]["matched"], True)
        self.assertIs(google["pixels"]["matched"], True)
        self.assertIs(google["effects"]["matched"], True)
        self.assertIs(google["excluded_from_release_gates"], True)
        self.assertIs(google["release_gate_authority"], False)

        self.assertEqual(
            [c[0] for c in adapter.calls],
            ["probe_engine", "setup_clean_root", "run_shadow", "cleanup_root"],
        )
        self.assertIn("live_host_verification_not_performed", report["decision_summary"]["missing_evidence"])

    def test_failure_case_secondary_process_blocks_only_unsupported_engine(self) -> None:
        req = _base_request()
        req["fixture"]["requires"] = ["secondary_process"]
        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(req, adapter)

        by_id = {row["engine_id"]: row for row in report["engines"]}
        self.assertEqual(by_id["aglose-apksim"]["status"], "unsupported")
        self.assertIs(by_id["aglose-apksim"]["executed"], False)
        self.assertEqual(by_id["aglose-apksim"]["missing"], ["secondary_process"])

        self.assertEqual(by_id["google-apksim"]["status"], "matched")
        self.assertIs(by_id["google-apksim"]["executed"], True)
        self.assertEqual(by_id["google-apksim"]["divergences"], [])

    def test_untrusted_apk_refused_with_zero_adapter_calls(self) -> None:
        req = _base_request()
        req["fixture"]["trusted"] = False
        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(req, adapter)

        self.assertEqual(report["outcome"], "blocked")
        self.assertEqual(report["reason"], "untrusted_apk_refused")
        self.assertEqual(adapter.calls, [])
        for row in report["engines"]:
            self.assertEqual(row["status"], "blocked")
            self.assertEqual(row["reason"], "untrusted_apk_refused")
            self.assertIs(row["executed"], False)
            self.assertIs(row["excluded_from_release_gates"], True)
            self.assertIs(row["release_gate_authority"], False)

    def test_distinct_probes_host_license_version_drift_no_fallback(self) -> None:
        req = _base_request()
        req["engines"][0]["host_supported"] = False
        adapter = RecordingShadowAdapter(
            probes={
                "google-apksim": {
                    "engine_id": "google-apksim",
                    "available": True,
                    "version": "android apksim 0.9.9",
                    "host_supported": True,
                    "license_approved": True,
                    "reason": None,
                }
            }
        )
        report = lightweight_shadow.run(req, adapter)
        by_id = {row["engine_id"]: row for row in report["engines"]}
        self.assertEqual(by_id["aglose-apksim"]["status"], "blocked")
        self.assertEqual(by_id["aglose-apksim"]["reason"], "host_unsupported")
        self.assertIs(by_id["aglose-apksim"]["executed"], False)
        self.assertEqual(by_id["google-apksim"]["status"], "blocked")
        self.assertEqual(by_id["google-apksim"]["reason"], "version_probe_mismatch")
        self.assertIs(by_id["google-apksim"]["executed"], False)
        self.assertEqual(report["outcome"], "blocked")

        # License unapproved descriptor gate & probe engine mismatch
        req2 = _base_request()
        req2["engines"][0]["license_approved"] = False
        adapter2 = RecordingShadowAdapter(
            probes={
                "google-apksim": {
                    "engine_id": "aglose-apksim",
                    "available": True,
                    "version": req2["engines"][1]["pinned_version"],
                    "host_supported": True,
                    "license_approved": True,
                    "reason": None,
                }
            }
        )
        report2 = lightweight_shadow.run(req2, adapter2)
        by_id2 = {row["engine_id"]: row for row in report2["engines"]}
        self.assertEqual(by_id2["aglose-apksim"]["status"], "blocked")
        self.assertEqual(by_id2["aglose-apksim"]["reason"], "license_unapproved")
        self.assertEqual(by_id2["google-apksim"]["status"], "blocked")
        self.assertEqual(by_id2["google-apksim"]["reason"], "probe_engine_mismatch")

    def test_divergences_false_pass_and_unsupported_operations_preserved(self) -> None:
        req = _base_request()
        req["reference"]["assertions"] = {
            "a_fail": "failed",
            "b_pass": "passed",
        }
        adapter = RecordingShadowAdapter(
            observations={
                "aglose-apksim": {
                    "launch_ms": 1100.0,
                    "assertions": {
                        "a_fail": "passed",
                        "b_pass": "failed",
                    },
                    "semantics_sha256": HASH_F,
                    "pixel_sha256": HASH_E,
                    "pixel_diff_ratio": 0.125,
                    "recorded_effects": ["file:other.state"],
                    "unsupported_operations": ["binder_call"],
                    "setup_cost_ms": 12.0,
                    "maintenance_cost_notes": "custom jvm harness",
                }
            }
        )
        report = lightweight_shadow.run(req, adapter)
        by_id = {row["engine_id"]: row for row in report["engines"]}
        aglose = by_id["aglose-apksim"]
        self.assertEqual(aglose["status"], "diverged")
        self.assertEqual(aglose["assertions"]["false_passes"], ["a_fail"])
        self.assertEqual(aglose["assertions"]["shadow_failures"], ["b_pass"])
        self.assertIs(aglose["semantics"]["matched"], False)
        self.assertIs(aglose["pixels"]["matched"], False)
        self.assertEqual(aglose["pixels"]["diff_ratio"], 0.125)
        self.assertIs(aglose["effects"]["matched"], False)
        self.assertEqual(aglose["unsupported_operations"], ["binder_call"])
        self.assertEqual(
            aglose["divergences"],
            [
                "assertion_mismatch",
                "effect_divergence",
                "false_pass",
                "pixel_divergence",
                "semantic_divergence",
                "unsupported_operation",
            ],
        )
        self.assertEqual(by_id["google-apksim"]["status"], "matched")

    def test_adapter_failure_after_setup_cleans_root_and_preserves_sentinel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp)
            sentinel = root_dir / "sentinel.txt"
            sentinel.write_text("keep-me-intact", encoding="utf-8")

            req = _base_request()
            req["engines"] = [req["engines"][0]]
            adapter = RecordingShadowAdapter(
                root_dir=root_dir,
                observations={"aglose-apksim": RuntimeError("boom during shadow run")},
            )
            report = lightweight_shadow.run(req, adapter)

            row = report["engines"][0]
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertEqual(row["status"], "inconclusive")
            self.assertEqual(row["reason"], "adapter_error")
            self.assertIs(row["executed"], True)
            self.assertIs(row["cleanup_verified"], True)
            self.assertEqual(
                [c[0] for c in adapter.calls],
                ["probe_engine", "setup_clean_root", "run_shadow", "cleanup_root"],
            )
            self.assertTrue(sentinel.exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me-intact")
            # Acquired root dir should be removed; only sentinel remains.
            self.assertEqual([p.name for p in root_dir.iterdir()], ["sentinel.txt"])

    def test_cleanup_failure_marks_unverified(self) -> None:
        req = _base_request()
        req["engines"] = [req["engines"][0]]
        adapter_false = RecordingShadowAdapter(cleanup_result=False)
        report_false = lightweight_shadow.run(req, adapter_false)
        self.assertEqual(report_false["outcome"], "inconclusive")
        self.assertIs(report_false["engines"][0]["cleanup_verified"], False)
        self.assertEqual(report_false["engines"][0]["cleanup_error"], "cleanup_failed")

        adapter_raise = RecordingShadowAdapter(cleanup_result=OSError("disk busy"))
        report_raise = lightweight_shadow.run(req, adapter_raise)
        self.assertEqual(report_raise["outcome"], "inconclusive")
        self.assertIs(report_raise["engines"][0]["cleanup_verified"], False)
        self.assertEqual(report_raise["engines"][0]["cleanup_error"], "cleanup_failed")

    def test_project_independence_second_package(self) -> None:
        req = _base_request(run_id="parceltracker-shadow-01")
        req["fixture"] = {
            "package": "org.acme.parceltracker",
            "apk_sha256": HASH_F,
            "trusted": True,
            "abi": "x86_64",
            "requires": ["single_process"],
            "required_services": ["nfc_reader"],
            "splits": ["base"],
        }
        req["engines"] = [
            {
                "engine_id": "engine-alpha",
                "engine_family": "aglose-apksim",
                "pinned_version": "1.0.0",
                "license": "Apache-2.0",
                "license_approved": True,
                "host_supported": True,
                "config_digest": HASH_D,
                "supported_abis": ["arm64-v8a"],
                "supported_capabilities": ["single_process"],
                "supported_services": [],
                "supported_splits": ["base"],
            }
        ]
        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(req, adapter)

        row = report["engines"][0]
        self.assertEqual(row["status"], "unsupported")
        self.assertEqual(row["missing"], ["abi:x86_64", "service:nfc_reader"])
        self.assertIs(row["executed"], False)
        self.assertEqual(report["fixture"]["package"], "org.acme.parceltracker")
        self.assertEqual(adapter.calls, [])

    def test_live_vs_fake_separation_and_strict_validation(self) -> None:
        req = _base_request()
        snapshot = copy.deepcopy(req)
        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(req, adapter)
        self.assertEqual(req, snapshot)
        self.assertEqual(report["execution_mode"], "synthetic_adapter")
        self.assertEqual(report["live_execution"], "not_performed")

        with self.assertRaises(ValueError):
            lightweight_shadow.run(req, RecordingShadowAdapter(offline_only=False), live=False)

        with self.assertRaises(ValueError):
            lightweight_shadow.run(req, RecordingShadowAdapter(offline_only=False), live=True)

        req_live = _base_request(allow_live_execution=True)
        live_report = lightweight_shadow.run(
            req_live,
            RecordingShadowAdapter(offline_only=False),
            live=True,
        )
        self.assertEqual(live_report["live_execution"], "performed")
        self.assertEqual(live_report["execution_mode"], "live_adapter")

        bad_unknown = _base_request(extra_field=True)
        with self.assertRaises(ValueError):
            lightweight_shadow.run(bad_unknown, adapter)

        bad_cred = _base_request(run_id="token:supersecret123")
        with self.assertRaisesRegex(ValueError, "credential-like"):
            lightweight_shadow.run(bad_cred, adapter)

        bad_schema = _base_request(schema=True)
        with self.assertRaises(ValueError):
            lightweight_shadow.run(bad_schema, adapter)

    def test_duplicate_recorded_effects_preserves_multiplicity(self) -> None:
        req = _base_request()
        req["engines"] = [req["engines"][0]]
        req["reference"]["recorded_effects"] = ["http:POST:/pay"]
        adapter = RecordingShadowAdapter(
            observations={
                "aglose-apksim": {
                    "launch_ms": 1005.0,
                    "assertions": dict(req["reference"]["assertions"]),
                    "semantics_sha256": req["reference"]["semantics_sha256"],
                    "pixel_sha256": req["reference"]["pixel_sha256"],
                    "pixel_diff_ratio": 0.0,
                    "recorded_effects": ["http:POST:/pay", "http:POST:/pay"],
                    "unsupported_operations": [],
                    "setup_cost_ms": 10.0,
                    "maintenance_cost_notes": "duplicate effect regression",
                }
            }
        )
        report = lightweight_shadow.run(req, adapter)
        row = report["engines"][0]
        self.assertEqual(row["status"], "diverged")
        self.assertIs(row["effects"]["matched"], False)
        self.assertEqual(row["effects"]["shadow_only"], ["http:POST:/pay"])
        self.assertIn("effect_divergence", row["divergences"])
        self.assertEqual(report["decision_summary"]["recommendation"], "stop")

    def test_invalid_probe_payload_returns_inconclusive_invalid_probe(self) -> None:
        req = _base_request()
        req["engines"] = [req["engines"][0]]
        adapter = RecordingShadowAdapter(
            probes={
                "aglose-apksim": {
                    "engine_id": "aglose-apksim",
                    "available": "yes",  # invalid bool type
                    "version": req["engines"][0]["pinned_version"],
                    "host_supported": True,
                    "license_approved": True,
                    "reason": None,
                }
            }
        )
        report = lightweight_shadow.run(req, adapter)
        row = report["engines"][0]
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(row["status"], "inconclusive")
        self.assertEqual(row["reason"], "invalid_probe")
        self.assertIs(row["executed"], False)

    def test_missing_shadow_digests_fail_closed(self) -> None:
        req = _base_request()
        req["engines"] = [req["engines"][0]]
        adapter = RecordingShadowAdapter(
            observations={
                "aglose-apksim": {
                    "launch_ms": 1005.0,
                    "assertions": dict(req["reference"]["assertions"]),
                    "semantics_sha256": None,
                    "pixel_sha256": None,
                    "pixel_diff_ratio": 0.0,
                    "recorded_effects": list(req["reference"]["recorded_effects"]),
                    "unsupported_operations": [],
                    "setup_cost_ms": 10.0,
                    "maintenance_cost_notes": "missing digest regression",
                }
            }
        )
        report = lightweight_shadow.run(req, adapter)
        row = report["engines"][0]
        self.assertEqual(row["status"], "diverged")
        self.assertIs(row["semantics"]["matched"], False)
        self.assertIs(row["pixels"]["matched"], False)
        self.assertIn("semantic_divergence", row["divergences"])
        self.assertIn("pixel_divergence", row["divergences"])

    def test_live_rejects_offline_adapter(self) -> None:
        req_live = _base_request(allow_live_execution=True)
        with self.assertRaisesRegex(ValueError, "offline adapter rejected when live=True"):
            lightweight_shadow.run(req_live, RecordingShadowAdapter(offline_only=True), live=True)

    def test_live_execution_not_performed_when_zero_engines_execute(self) -> None:
        req_untrusted = _base_request(allow_live_execution=True)
        req_untrusted["fixture"]["trusted"] = False
        untrusted_adapter = RecordingShadowAdapter(offline_only=False)
        untrusted_report = lightweight_shadow.run(req_untrusted, untrusted_adapter, live=True)
        self.assertEqual(untrusted_report["live_execution"], "not_performed")
        self.assertIn(
            "live_host_verification_not_performed",
            untrusted_report["decision_summary"]["missing_evidence"],
        )
        self.assertEqual(untrusted_adapter.calls, [])

        req_blocked = _base_request(allow_live_execution=True)
        for engine in req_blocked["engines"]:
            engine["host_supported"] = False
        blocked_adapter = RecordingShadowAdapter(offline_only=False)
        blocked_report = lightweight_shadow.run(req_blocked, blocked_adapter, live=True)
        self.assertEqual(blocked_report["outcome"], "blocked")
        self.assertEqual(blocked_report["live_execution"], "not_performed")
        self.assertIn(
            "live_host_verification_not_performed",
            blocked_report["decision_summary"]["missing_evidence"],
        )
        self.assertEqual(blocked_adapter.calls, [])

    def test_example_fixture_loads_and_runs_cleanly(self) -> None:
        data = json.loads(EXAMPLE_FIXTURE.read_text(encoding="utf-8"))
        adapter = RecordingShadowAdapter()
        report = lightweight_shadow.run(data, adapter)

        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["fixture"]["package"], "dev.ashnazg.fixture")
        by_id = {row["engine_id"]: row for row in report["engines"]}
        self.assertEqual(by_id["aglose-apksim"]["status"], "unsupported")
        self.assertEqual(by_id["aglose-apksim"]["missing"], ["secondary_process"])
        self.assertEqual(by_id["google-apksim"]["status"], "matched")
        self.assertIs(by_id["google-apksim"]["cleanup_verified"], True)


if __name__ == "__main__":
    unittest.main()
