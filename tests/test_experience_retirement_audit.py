"""Tests for N08 retirement readiness audit across live branches."""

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

REPO_ROOT = Path(__file__).resolve().parent.parent
KEEP_FIXTURE = REPO_ROOT / "examples" / "ci" / "retirement-audit-keep.json"
ELIGIBLE_FIXTURE = REPO_ROOT / "examples" / "ci" / "retirement-audit-eligible.json"

REV_NEXT = "a" * 40
REV_STABLE = "b" * 40
REV_THIRD = "c" * 40


def _base_request() -> dict:
    return {
        "schema": 1,
        "refs": {
            "next": {
                "revision": REV_NEXT,
                "files": {
                    "android.yml": (
                        "name: Android\n"
                        "on:\n"
                        "  push:\n"
                        "jobs:\n"
                        "  smoke_android:\n"
                        "    runs-on: ubuntu-latest\n"
                        "    steps:\n"
                        "      - run: echo running ashnazg\n"
                    ),
                    "docs/migration.md": "We previously used avd and android-emulator-runner.\n",
                },
            },
            "stable": {
                "revision": REV_STABLE,
                "files": {
                    "android.yml": (
                        "name: Android\n"
                        "on:\n"
                        "  workflow_dispatch:\n"
                        "jobs:\n"
                        "  manual_android:\n"
                        "    runs-on: ubuntu-latest\n"
                        "    steps:\n"
                        "      - run: avdmanager create avd -n api35\n"
                    ),
                },
            },
        },
        "assets": [
            {
                "asset_id": "avd_api35",
                "kind": "avd",
                "owner": "platform-ci",
                "patterns": ["avdmanager", "avd", "android-emulator-runner"],
                "depends_on": ["shared_android_sdk"],
                "observable": True,
                "confirmed_inactive": True,
                "rollback_documented": True,
                "rollback_doc": "docs/rollback.md",
            },
            {
                "asset_id": "shared_android_sdk",
                "kind": "sdk",
                "owner": "platform-ci",
                "patterns": ["shared_android_sdk_legacy"],
                "depends_on": [],
                "observable": True,
                "confirmed_inactive": True,
                "rollback_documented": True,
                "rollback_doc": "docs/rollback.md",
            },
        ],
        "policies": {
            "next": {
                "required_jobs": ["smoke_android"],
                "full_suite_required": True,
                "protected": True,
            },
            "stable": {
                "required_jobs": ["manual_android"],
                "full_suite_required": True,
                "protected": True,
            },
        },
        "receipts": [
            {
                "ref": "next",
                "revision": REV_NEXT,
                "job": "smoke_android",
                "suite_kind": "full",
                "status": "passed",
            },
            {
                "ref": "stable",
                "revision": REV_STABLE,
                "job": "manual_android",
                "suite_kind": "full",
                "status": "passed",
            },
        ],
    }


def _clean_request() -> dict:
    req = _base_request()
    req["refs"]["stable"]["files"]["android.yml"] = (
        "name: Android\n"
        "on:\n"
        "  push:\n"
        "jobs:\n"
        "  manual_android:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo running ashnazg\n"
    )
    return req


class RetirementAuditTest(unittest.TestCase):
    def _mod(self):
        from scripts.experience import retirement_audit

        return retirement_audit

    def test_worked_example_keeps_stable_manual_avd(self) -> None:
        mod = self._mod()
        report = mod.evaluate(_base_request())

        self.assertEqual(report["decision"], "keep")
        self.assertEqual(report["blocking_ref"], "stable")
        self.assertEqual(report["blocking_workflow"], "android.yml")
        self.assertEqual(report["blocking_job"], "manual_android")
        self.assertEqual(report["outcome"], "failed")
        self.assertTrue(report["advisory_only"])
        self.assertEqual(report["devices_deleted"], 0)
        self.assertEqual(report["triggers_modified"], 0)
        self.assertEqual(report["live_execution"], "not_performed")

    def test_green_smoke_on_next_keeps_avd_and_shared_sdk(self) -> None:
        mod = self._mod()
        req = _base_request()
        req["receipts"] = [
            {
                "ref": "next",
                "revision": REV_NEXT,
                "job": "smoke_android",
                "suite_kind": "smoke",
                "status": "passed",
            }
        ]
        report = mod.evaluate(req)
        by_id = {row["asset_id"]: row for row in report["assets"]}

        self.assertEqual(report["decision"], "keep")
        self.assertEqual(by_id["avd_api35"]["verdict"], "keep")
        self.assertEqual(by_id["shared_android_sdk"]["verdict"], "keep")
        self.assertIn("required_by_dependent_asset", by_id["shared_android_sdk"]["blocking_reasons"])

    def test_unobservable_runner_blocks_retirement(self) -> None:
        mod = self._mod()
        req = _clean_request()
        req["assets"].append(
            {
                "asset_id": "self_hosted_mac_01",
                "kind": "runner",
                "owner": "platform-ci",
                "patterns": ["self_hosted_mac_01"],
                "depends_on": [],
                "observable": False,
                "confirmed_inactive": True,
                "rollback_documented": True,
                "rollback_doc": "docs/rollback.md",
            }
        )
        report = mod.evaluate(req)
        by_id = {row["asset_id"]: row for row in report["assets"]}

        self.assertEqual(report["decision"], "keep")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(by_id["self_hosted_mac_01"]["verdict"], "keep")
        self.assertIn("unobservable_runner", by_id["self_hosted_mac_01"]["blocking_reasons"])

    def test_unresolved_local_workflow_and_dynamic_script_block_retirement(self) -> None:
        mod = self._mod()
        req = _clean_request()
        req["refs"]["next"]["files"]["android.yml"] = (
            "name: Android\n"
            "on:\n"
            "  push:\n"
            "jobs:\n"
            "  smoke_android:\n"
            "    uses: ./.github/workflows/missing.yml\n"
        )
        report = mod.evaluate(req)
        self.assertEqual(report["decision"], "keep")
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIn("unresolved_reference", report["blocking_reasons"])
        self.assertTrue(any(r["classification"] == "unknown" for r in report["references"]))

        req2 = _clean_request()
        req2["refs"]["next"]["files"]["android.yml"] = (
            "name: Android\n"
            "on:\n"
            "  push:\n"
            "jobs:\n"
            "  smoke_android:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - run: bash ${{ inputs.script }}\n"
        )
        report2 = mod.evaluate(req2)
        self.assertEqual(report2["decision"], "keep")
        self.assertEqual(report2["outcome"], "inconclusive")
        self.assertIn("unresolved_reference", report2["blocking_reasons"])

    def test_recursive_reusable_workflow_and_script_traversal_and_docs_ignored(self) -> None:
        mod = self._mod()
        req = _clean_request()
        req["refs"]["next"]["files"] = {
            ".github/workflows/android.yml": (
                "name: Android\n"
                "on:\n"
                "  push:\n"
                "jobs:\n"
                "  smoke_android:\n"
                "    uses: ./.github/workflows/reusable-avd.yml\n"
            ),
            ".github/workflows/reusable-avd.yml": (
                "name: Reusable\n"
                "on:\n"
                "  workflow_call:\n"
                "jobs:\n"
                "  run_inner:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - run: ./scripts/boot_helper.sh\n"
            ),
            "scripts/boot_helper.sh": (
                "#!/usr/bin/env bash\n"
                "# docs comment about android\n"
                "avdmanager list avd\n"
            ),
            "docs/migration.md": "Historical mention of avd and avdmanager.\n",
        }
        report = mod.evaluate(req)
        self.assertEqual(report["decision"], "keep")
        self.assertEqual(report["blocking_ref"], "next")
        self.assertEqual(report["blocking_workflow"], ".github/workflows/android.yml")
        self.assertEqual(report["blocking_job"], "smoke_android")
        self.assertEqual(report["blocking_file"], "scripts/boot_helper.sh")
        self.assertTrue(
            any(d["file"] == "docs/migration.md" for d in report["documentation_references"])
        )

    def test_documentation_only_and_comments_do_not_block(self) -> None:
        mod = self._mod()
        req = _clean_request()
        req["refs"]["next"]["files"]["android.yml"] += "      # old command: avdmanager list\n"
        req["refs"]["next"]["files"]["docs/notes.md"] = "Removed avd and android-emulator-runner.\n"
        report = mod.evaluate(req)
        self.assertEqual(report["decision"], "eligible_for_review")
        self.assertEqual(report["outcome"], "passed")
        self.assertGreaterEqual(len(report["documentation_references"]), 2)

    def test_policy_coverage_revision_owner_rollback_block(self) -> None:
        mod = self._mod()

        missing_policy = _clean_request()
        del missing_policy["policies"]["stable"]
        self.assertIn("missing_policy", mod.evaluate(missing_policy)["blocking_reasons"])

        smoke_only = _clean_request()
        smoke_only["receipts"][0]["suite_kind"] = "smoke"
        self.assertIn("incomplete_coverage", mod.evaluate(smoke_only)["blocking_reasons"])

        wrong_rev = _clean_request()
        wrong_rev["receipts"][0]["revision"] = "d" * 40
        self.assertIn("incomplete_coverage", mod.evaluate(wrong_rev)["blocking_reasons"])

        unknown_owner = _clean_request()
        unknown_owner["assets"][0]["owner"] = ""
        self.assertIn("unknown_ownership", mod.evaluate(unknown_owner)["blocking_reasons"])

        missing_rollback = _clean_request()
        missing_rollback["assets"][0]["rollback_documented"] = False
        self.assertIn("missing_rollback_path", mod.evaluate(missing_rollback)["blocking_reasons"])

        unconfirmed_inactive = _clean_request()
        unconfirmed_inactive["assets"][0]["confirmed_inactive"] = False
        self.assertIn("active_or_unconfirmed_inactivity", mod.evaluate(unconfirmed_inactive)["blocking_reasons"])

    def test_git_ref_tree_loader_does_not_switch_branches(self) -> None:
        mod = self._mod()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "Ashnazg Test",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Ashnazg Test",
                "GIT_COMMITTER_EMAIL": "test@example.com",
            }

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    env=env,
                    text=True,
                ).strip()

            git("init", "-b", "next")
            (repo / "android.yml").write_text(
                "name: Android\non:\n  push:\njobs:\n  smoke_android:\n    steps:\n      - run: echo ashnazg\n",
                encoding="utf-8",
            )
            git("add", "android.yml")
            git("commit", "-m", "next uses ashnazg")
            next_sha = git("rev-parse", "HEAD")

            git("checkout", "-b", "stable")
            (repo / "android.yml").write_text(
                "name: Android\non:\n  workflow_dispatch:\njobs:\n  manual_android:\n    steps:\n      - run: avdmanager create avd\n",
                encoding="utf-8",
            )
            git("add", "android.yml")
            git("commit", "-m", "stable keeps manual avd")
            stable_sha = git("rev-parse", "HEAD")

            git("checkout", "next")
            self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD"), "next")

            trees = mod.load_git_ref_trees(repo, ["next", "stable"])
            self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD"), "next")
            self.assertEqual(trees["next"]["revision"], next_sha)
            self.assertEqual(trees["stable"]["revision"], stable_sha)

            req = _base_request()
            req["refs"] = trees
            req["receipts"][0]["revision"] = next_sha
            req["receipts"][1]["revision"] = stable_sha
            report = mod.evaluate(req)
            self.assertEqual(report["decision"], "keep")
            self.assertEqual(report["blocking_ref"], "stable")
            self.assertEqual(report["blocking_workflow"], "android.yml")
            self.assertEqual(report["blocking_job"], "manual_android")

            with self.assertRaises(ValueError):
                mod.load_git_ref_trees(repo, ["--upload-pack=bad"])

    def test_example_fixtures_keep_and_eligible(self) -> None:
        mod = self._mod()
        keep_req = mod.load_request(KEEP_FIXTURE)
        keep_report = mod.evaluate(keep_req)
        self.assertEqual(keep_report["decision"], "keep")
        self.assertEqual(keep_report["blocking_ref"], "stable")
        self.assertEqual(keep_report["blocking_workflow"], "android.yml")
        self.assertEqual(keep_report["blocking_job"], "manual_android")
        by_id = {row["asset_id"]: row for row in keep_report["assets"]}
        self.assertEqual(by_id["avd_api35"]["verdict"], "keep")
        self.assertEqual(by_id["shared_android_sdk"]["verdict"], "keep")

        eligible_req = mod.load_request(ELIGIBLE_FIXTURE)
        eligible_report = mod.evaluate(eligible_req)
        self.assertEqual(eligible_report["decision"], "eligible_for_review")
        self.assertEqual(eligible_report["outcome"], "passed")
        self.assertTrue(eligible_report["advisory_only"])
        self.assertEqual(eligible_report["devices_deleted"], 0)

    def test_project_independence_renamed_branches_jobs_and_assets(self) -> None:
        mod = self._mod()
        req = {
            "schema": 1,
            "refs": {
                "canary": {
                    "revision": REV_NEXT,
                    "files": {
                        "pipeline.yml": "on:\n  push:\njobs:\n  verify_a:\n    steps:\n      - run: echo ok\n"
                    },
                },
                "release-2": {
                    "revision": REV_STABLE,
                    "files": {
                        "pipeline.yml": "on:\n  push:\njobs:\n  verify_b:\n    steps:\n      - run: echo ok\n"
                    },
                },
                "lts": {
                    "revision": REV_THIRD,
                    "files": {
                        "legacy-check.yml": (
                            "on:\n  workflow_dispatch:\njobs:\n  fallback_box:\n"
                            "    steps:\n      - run: custom_farm_cli start\n"
                        )
                    },
                },
            },
            "assets": [
                {
                    "asset_id": "custom_device_pool",
                    "kind": "device",
                    "owner": "release-eng",
                    "patterns": ["custom_farm_cli"],
                    "depends_on": [],
                    "observable": True,
                    "confirmed_inactive": True,
                    "rollback_documented": True,
                }
            ],
            "policies": {
                "canary": {"required_jobs": ["verify_a"], "full_suite_required": True, "protected": True},
                "release-2": {"required_jobs": ["verify_b"], "full_suite_required": True, "protected": True},
                "lts": {"required_jobs": ["fallback_box"], "full_suite_required": True, "protected": True},
            },
            "receipts": [
                {"ref": "canary", "revision": REV_NEXT, "job": "verify_a", "suite_kind": "full", "status": "passed"},
                {"ref": "release-2", "revision": REV_STABLE, "job": "verify_b", "suite_kind": "full", "status": "passed"},
                {"ref": "lts", "revision": REV_THIRD, "job": "fallback_box", "suite_kind": "full", "status": "passed"},
            ],
        }
        report = mod.evaluate(req)
        self.assertEqual(report["decision"], "keep")
        self.assertEqual(report["blocking_ref"], "lts")
        self.assertEqual(report["blocking_workflow"], "legacy-check.yml")
        self.assertEqual(report["blocking_job"], "fallback_box")

    def test_strict_validation_and_safe_loader(self) -> None:
        mod = self._mod()

        bad_key = _clean_request()
        bad_key["extra"] = True
        with self.assertRaises(ValueError):
            mod.evaluate(bad_key)

        bad_sha = _clean_request()
        bad_sha["refs"]["next"]["revision"] = "not-a-sha"
        with self.assertRaises(ValueError):
            mod.evaluate(bad_sha)

        bad_path = _clean_request()
        bad_path["refs"]["next"]["files"]["../escape.yml"] = "jobs:\n"
        with self.assertRaises(ValueError):
            mod.evaluate(bad_path)

        secret_req = _clean_request()
        secret_req["refs"]["next"]["files"]["docs/leak.md"] = "token ghp_0123456789abcdefghijklmnopqrstuvwxyz"
        with self.assertRaises(ValueError):
            mod.evaluate(secret_req)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.json"
            real.write_text(json.dumps(_clean_request()), encoding="utf-8")
            link = root / "link.json"
            link.symlink_to(real)
            with self.assertRaises(ValueError):
                mod.load_request(link)

            sym_dir = root / "sym_dir"
            sym_dir.symlink_to(root)
            with self.assertRaises(ValueError):
                mod.load_request(sym_dir / "real.json")

            huge = root / "huge.json"
            huge.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                mod.load_request(huge)

    def test_repeatability_and_no_network_or_subprocess(self) -> None:
        mod = self._mod()
        raw_bytes = KEEP_FIXTURE.read_bytes()
        req = mod.load_request(KEEP_FIXTURE)
        original = copy.deepcopy(req)

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            p1 = Path(tmp1) / "req.json"
            p2 = Path(tmp2) / "req.json"
            p1.write_bytes(raw_bytes)
            p2.write_bytes(raw_bytes)

            with (
                mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            ):
                r1 = mod.evaluate(mod.load_request(p1))
                r2 = mod.evaluate(mod.load_request(p2))

            self.assertEqual(r1, r2)
            self.assertEqual(p1.read_bytes(), raw_bytes)
            self.assertEqual(p2.read_bytes(), raw_bytes)
            self.assertEqual(req, original)

    def test_contradictory_duplicate_receipts_fail_closed(self) -> None:
        mod = self._mod()
        req = _clean_request()
        req["receipts"].append(
            {
                "ref": "next",
                "revision": REV_NEXT,
                "job": "smoke_android",
                "suite_kind": "full",
                "status": "failed",
            }
        )
        report = mod.evaluate(req)
        self.assertEqual(report["decision"], "keep")
        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["coverage"]["next"]["satisfied"])
        self.assertIn("contradictory_or_failed_receipt", report["blocking_reasons"])

    def test_flow_mapping_uses_and_on_triggers(self) -> None:
        mod = self._mod()

        # Case 1: job flow mapping with missing reusable workflow
        req_missing_job = _clean_request()
        req_missing_job["refs"]["next"]["files"]["android.yml"] = (
            "name: Android\n"
            "on: { push: {} }\n"
            "jobs:\n"
            "  smoke_android: { uses: ./.github/workflows/missing.yml }\n"
        )
        report_missing_job = mod.evaluate(req_missing_job)
        self.assertEqual(report_missing_job["decision"], "keep")
        self.assertIn("unresolved_reference", report_missing_job["blocking_reasons"])
        self.assertTrue(any(r["classification"] == "unknown" for r in report_missing_job["references"]))

        # Case 2: step flow mapping with missing reusable workflow
        req_missing_step = _clean_request()
        req_missing_step["refs"]["next"]["files"]["android.yml"] = (
            "name: Android\n"
            "on: { push: {} }\n"
            "jobs:\n"
            "  smoke_android:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - { name: run, uses: ./.github/workflows/missing.yml }\n"
        )
        report_missing_step = mod.evaluate(req_missing_step)
        self.assertEqual(report_missing_step["decision"], "keep")
        self.assertIn("unresolved_reference", report_missing_step["blocking_reasons"])
        self.assertTrue(any(r["classification"] == "unknown" for r in report_missing_step["references"]))

        # Case 3: job flow mapping pointing to existing reusable workflow with AVD
        # and inline flow-mapping `on: { workflow_dispatch: {} }` classified as manual_fallback
        req_reusable = _clean_request()
        req_reusable["refs"]["next"]["files"] = {
            "android.yml": (
                "name: Android\n"
                "on: { workflow_dispatch: {} }\n"
                "jobs:\n"
                "  smoke_android: { uses: ./ci/reusable.yml }\n"
            ),
            "ci/reusable.yml": (
                "name: Reusable\n"
                "on: { workflow_call: {} }\n"
                "jobs:\n"
                "  run_inner:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - run: avdmanager create avd -n api35\n"
            ),
        }
        report_reusable = mod.evaluate(req_reusable)
        self.assertEqual(report_reusable["decision"], "keep")
        self.assertIn("manual_fallback", report_reusable["blocking_reasons"])
        self.assertTrue(
            any(
                r["classification"] == "manual_fallback" and r["file"] == "ci/reusable.yml"
                for r in report_reusable["references"]
            )
        )

    def test_multiline_flow_mapping_uses_on_continuation_lines(self) -> None:
        mod = self._mod()

        for job_body in (
            "  smoke_android: {\n    name: x, uses: ./ci/reusable.yml\n  }\n",
            "  smoke_android: {\n    uses: ./ci/reusable.yml, name: x\n  }\n",
        ):
            with self.subTest(job_body=job_body):
                req = _clean_request()
                req["refs"]["next"]["files"] = {
                    "android.yml": (
                        "name: Android\n"
                        "on: { push: {} }\n"
                        "jobs:\n"
                        f"{job_body}"
                    ),
                    "ci/reusable.yml": (
                        "name: Reusable\n"
                        "on: { workflow_call: {} }\n"
                        "jobs:\n"
                        "  run_inner:\n"
                        "    runs-on: ubuntu-latest\n"
                        "    steps:\n"
                        "      - run: avdmanager create avd -n api35\n"
                    ),
                }
                report = mod.evaluate(req)
                self.assertEqual(report["decision"], "keep")
                self.assertTrue(
                    any(
                        r["classification"] == "emulator_launch" and r["file"] == "ci/reusable.yml"
                        for r in report["references"]
                    )
                )

    def test_multiline_flow_on_triggers_classify_manual_fallback(self) -> None:
        mod = self._mod()

        for on_block in (
            "on: {\n  workflow_dispatch: {}\n}\n",
            "on: [\n  workflow_dispatch\n]\n",
        ):
            with self.subTest(on_block=on_block):
                req = _clean_request()
                req["refs"]["next"]["files"] = {
                    "android.yml": (
                        "name: Android\n"
                        f"{on_block}"
                        "jobs:\n"
                        "  smoke_android:\n"
                        "    runs-on: ubuntu-latest\n"
                        "    steps:\n"
                        "      - run: avdmanager create avd -n api35\n"
                    ),
                }
                report = mod.evaluate(req)
                self.assertEqual(report["decision"], "keep")
                self.assertTrue(
                    any(
                        r["classification"] == "manual_fallback" and r["file"] == "android.yml"
                        for r in report["references"]
                    )
                )
                self.assertFalse(
                    any(
                        r["classification"] == "emulator_launch" and r["file"] == "android.yml"
                        for r in report["references"]
                    )
                )

    def test_load_git_ref_trees_skips_symlinks_and_oversized_blobs(self) -> None:
        mod = self._mod()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "Ashnazg Test",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Ashnazg Test",
                "GIT_COMMITTER_EMAIL": "test@example.com",
            }

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    env=env,
                    text=True,
                ).strip()

            git("init", "-b", "next")
            (repo / "small.yml").write_text("on:\n  push:\n", encoding="utf-8")
            (repo / "huge.yml").write_text("x" * 2048, encoding="utf-8")
            (repo / "link.yml").symlink_to("small.yml")
            git("add", "small.yml", "huge.yml", "link.yml")
            git("commit", "-m", "add small, huge, and symlink")

            real_run = subprocess.run
            show_targets: list[str] = []

            def spy_run(cmd, *args, **kwargs):
                if isinstance(cmd, (list, tuple)) and "show" in cmd:
                    show_targets.append(cmd[-1])
                return real_run(cmd, *args, **kwargs)

            with mock.patch.object(subprocess, "run", side_effect=spy_run):
                trees = mod.load_git_ref_trees(repo, ["next"], max_file_bytes=1024)

            files = trees["next"]["files"]
            self.assertIn("small.yml", files)
            self.assertNotIn("link.yml", files)
            self.assertNotIn("huge.yml", files)
            self.assertTrue(any(t.endswith(":small.yml") for t in show_targets))
            self.assertFalse(any(t.endswith(":link.yml") for t in show_targets))
            self.assertFalse(any(t.endswith(":huge.yml") for t in show_targets))

    def test_write_report_atomic_rejects_existing_directory(self) -> None:
        mod = self._mod()
        with tempfile.TemporaryDirectory() as tmp:
            existing_dir = Path(tmp) / "out_dir"
            existing_dir.mkdir()
            with self.assertRaises(ValueError):
                mod.write_report_atomic(existing_dir, {"schema": 1})


if __name__ == "__main__":
    unittest.main()
