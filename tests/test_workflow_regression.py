"""Offline and disposable-repository checks for the regression workflow."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.workflows import regression


class WorkflowRegressionTests(unittest.TestCase):
    def _request(self, revisions, **overrides):
        request = {
            "schema": 1,
            "run_id": "regression-fixture",
            "reviewed": True,
            "revisions": revisions,
            "predicate": "save.count",
            "repetitions": 2,
            "max_builds": 9,
        }
        request.update(overrides)
        return request

    def test_worked_example_finds_first_bad_under_nine_builds(self):
        revisions = list(range(1, 9))
        adapter = regression.RecordingRegressionAdapter(
            {str(revision): "passed" if revision < 5 else "failed" for revision in revisions}
        )

        report = regression.run(self._request(revisions), adapter)

        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["outcome"], "first_bad_found")
        self.assertEqual(report["last_good"], 4)
        self.assertEqual(report["first_bad"], 5)
        self.assertLess(report["builds_used"], 10)
        self.assertEqual(sum(call[0] == "build" for call in adapter.calls), report["builds_used"])
        self.assertTrue(all(row["cleanup"] == "ok" for row in report["evidence"]))
        self.assertTrue(all(len(row["checks"]) == 2 for row in report["evidence"]))

    def test_numeric_gap_leaves_an_interval_without_naming_a_culprit(self):
        revisions = [1, 2, 3, 5, 6, 7, 8]
        adapter = regression.RecordingRegressionAdapter(
            {str(revision): "passed" if revision < 5 else "failed" for revision in revisions}
        )

        report = regression.run(self._request(revisions), adapter)

        self.assertIsNone(report["first_bad"])
        self.assertEqual(report["last_good"], 3)
        self.assertEqual(report["reason"], "revision_gap")
        self.assertEqual(report["unresolved_interval"], {"last_good": 3, "first_bad": 5})

    def test_flake_or_build_failure_never_selects_a_culprit(self):
        revisions = list(range(1, 9))
        adapter = regression.RecordingRegressionAdapter(
            {str(revision): (["passed", "failed"] if revision == 4 else
                             "passed" if revision < 5 else "failed") for revision in revisions},
            build_failures=(4,),
        )

        report = regression.run(self._request(revisions), adapter)

        self.assertIsNone(report["first_bad"])
        self.assertEqual(report["outcome"], "unresolved")
        self.assertTrue(any(row.get("reason") == "build_failed" for row in report["evidence"]))

    def test_missing_required_fixture_provenance_is_inconclusive(self):
        revisions = list(range(1, 9))
        adapter = regression.RecordingRegressionAdapter(
            {str(revision): "passed" if revision < 5 else "failed" for revision in revisions}
        )

        report = regression.run(self._request(revisions, provenance={"fixture_digest": "a" * 64}), adapter)

        self.assertIsNone(report["first_bad"])
        self.assertEqual(report["reason"], "invalid_endpoint_evidence")
        self.assertTrue(all(row.get("reason") == "fixture_digest_missing" for row in report["evidence"]))

    def test_declared_fixture_requires_measured_digest_from_adapter(self):
        revisions = list(range(1, 9))
        adapter = regression.RecordingRegressionAdapter(
            {str(revision): "passed" if revision < 5 else "failed" for revision in revisions}
        )

        report = regression.run(self._request(revisions, fixture={"path": "fixture.txt"}), adapter)

        self.assertIsNone(report["first_bad"])
        self.assertEqual(report["reason"], "invalid_endpoint_evidence")
        self.assertTrue(all(row.get("reason") == "fixture_digest_missing" for row in report["evidence"]))

    def test_invalid_fixture_measurement_is_inconclusive(self):
        reason = regression._provenance_mismatch(
            [{"fixture_digest": "unknown"}], "abc", {}, None, require_fixture_digest=True,
        )
        self.assertEqual(reason, "fixture_digest_invalid")

    def test_missing_declared_fixture_path_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "fixture@example.invalid")
            self._git(repo, "config", "user.name", "Regression Fixture")
            (repo / "marker.txt").write_text("good\n", encoding="utf-8")
            self._git(repo, "add", "marker.txt")
            self._git(repo, "commit", "-qm", "good")
            good = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            (repo / "marker.txt").write_text("bad\n", encoding="utf-8")
            self._git(repo, "commit", "-qam", "bad")
            bad = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            request = self._request(
                [good, bad], repo=str(repo), fixture={"path": "missing-fixture.txt"},
                build={"argv": [sys.executable, "-c", "raise SystemExit(0)"], "timeout_seconds": 10},
                check={"argv": [sys.executable, "-c", "raise SystemExit(0)"], "timeout_seconds": 10},
                repetitions=1,
            )

            report = regression.run(request, regression.LocalGitAdapter(request), execute=True)

            self.assertIsNone(report["first_bad"])
            self.assertEqual(report["reason"], "invalid_endpoint_evidence")
            self.assertTrue(all(row.get("reason") == "fixture_digest_missing" for row in report["evidence"]))

    def test_adapter_failure_after_setup_is_recorded_and_cleanup_runs(self):
        class FailingAdapter(regression.RecordingRegressionAdapter):
            def __init__(self, sentinel: Path):
                super().__init__({"1": "passed", "2": "failed"})
                self.sentinel = sentinel

            def build(self, handle, command, revision):
                self.calls.append(("build", revision))
                raise RuntimeError("fixture failure")

            def cleanup(self, handle):
                self.calls.append(("cleanup", handle.get("revision")))
                self.sentinel.write_text("unrelated", encoding="utf-8")
                return True

        with tempfile.TemporaryDirectory() as directory:
            sentinel = Path(directory) / "sentinel"
            adapter = FailingAdapter(sentinel)
            report = regression.run(self._request([1, 2]), adapter)

            self.assertEqual(report["reason"], "invalid_endpoint_evidence")
            self.assertEqual(report["evidence"][0]["reason"], "adapter_error")
            self.assertEqual(report["evidence"][0]["cleanup"], "ok")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "unrelated")

    def test_review_gate_does_not_call_adapter(self):
        adapter = regression.RecordingRegressionAdapter({"1": "passed", "2": "failed"})
        request = self._request([1, 2], reviewed=False)

        report = regression.run(request, adapter)

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["reason"], "review_required")
        self.assertEqual(adapter.calls, [])

    def test_local_adapter_clones_only_disposable_test_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "fixture@example.invalid")
            self._git(repo, "config", "user.name", "Regression Fixture")
            (repo / "result.txt").write_text("passed\n", encoding="utf-8")
            self._git(repo, "add", "result.txt")
            self._git(repo, "commit", "-qm", "good")
            good = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            (repo / "result.txt").write_text("failed\n", encoding="utf-8")
            self._git(repo, "commit", "-qam", "bad")
            bad = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            request = self._request(
                [good, bad],
                repo=str(repo),
                build={"argv": [sys.executable, "-c", "raise SystemExit(0)"], "timeout_seconds": 10},
                check={"argv": [sys.executable, "-c", "from pathlib import Path; raise SystemExit(0 if Path('result.txt').read_text().strip() == 'passed' else 1)"], "timeout_seconds": 10},
                repetitions=2,
            )
            adapter = regression.LocalGitAdapter(request)

            report = regression.run(request, adapter, execute=True)

            self.assertEqual(report["first_bad"], bad)
            self.assertEqual(report["last_good"], good)
            self.assertEqual(report["live_execution"], "performed")
            self.assertTrue(repo.joinpath(".git").is_dir())
            self.assertTrue(all(row["cleanup"] == "ok" for row in report["evidence"]))
            self._git(repo, "commit", "--allow-empty", "-qm", "another failure")
            request["revisions"] = [good, "HEAD"]
            request["good"], request["bad"] = good, "HEAD"
            request["complete_range"] = True
            gap = regression.run(request, regression.LocalGitAdapter(request), execute=True)
            self.assertIsNone(gap["first_bad"], gap)
            self.assertEqual(gap["reason"], "revision_gap")

    def test_local_adapter_rechecks_fixture_after_build(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "fixture@example.invalid")
            self._git(repo, "config", "user.name", "Regression Fixture")
            (repo / "fixture.txt").write_text("stable\n", encoding="utf-8")
            self._git(repo, "add", "fixture.txt")
            self._git(repo, "commit", "-qm", "good")
            good = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            (repo / "marker.txt").write_text("bad\n", encoding="utf-8")
            self._git(repo, "add", "marker.txt")
            self._git(repo, "commit", "-qm", "bad")
            bad = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            request = self._request(
                [good, bad], repo=str(repo), fixture={"path": "fixture.txt"},
                build={"argv": [sys.executable, "-c", "from pathlib import Path; Path('{fixture}').write_text('changed')"],
                       "timeout_seconds": 10},
                check={"argv": [sys.executable, "-c", "raise SystemExit(0)"], "timeout_seconds": 10},
                repetitions=1,
            )
            adapter = regression.LocalGitAdapter(request)
            adapter.validate_revisions([good, bad])
            handle = adapter.prepare_revision(good)
            try:
                result = adapter.build(handle, request["build"], good)
            finally:
                self.assertTrue(adapter.cleanup(handle))
            self.assertEqual(result["reason"], "fixture_changed")
            self.assertEqual(result["status"], "inconclusive")
            self.assertTrue(result["fixture_changed"])
            self.assertNotEqual(result["fixture_digest_before"], result["fixture_digest_after"])

    def test_local_adapter_rechecks_fixture_after_each_check_and_never_names_bad(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "fixture@example.invalid")
            self._git(repo, "config", "user.name", "Regression Fixture")
            (repo / "fixture.txt").write_text("stable\n", encoding="utf-8")
            self._git(repo, "add", "fixture.txt")
            self._git(repo, "commit", "-qm", "good")
            good = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            (repo / "marker.txt").write_text("bad\n", encoding="utf-8")
            self._git(repo, "add", "marker.txt")
            self._git(repo, "commit", "-qm", "bad")
            bad = self._git(repo, "rev-parse", "HEAD").stdout.strip()
            request = self._request(
                [good, bad], repo=str(repo), fixture={"path": "fixture.txt"},
                build={"argv": [sys.executable, "-c", "raise SystemExit(0)"], "timeout_seconds": 10},
                check={"argv": [sys.executable, "-c", "from pathlib import Path; Path('{fixture}').write_text('changed')"],
                       "timeout_seconds": 10},
                repetitions=2,
            )
            adapter = regression.LocalGitAdapter(request)
            report = regression.run(request, adapter, execute=True)
            self.assertIsNone(report["first_bad"])
            self.assertEqual(report["reason"], "invalid_endpoint_evidence")
            self.assertTrue(all(row.get("reason") == "fixture_changed" for row in report["evidence"]))
            self.assertTrue(all(row["checks"][0]["fixture_changed"] for row in report["evidence"]))

    def test_cli_dry_run_is_review_gated_and_does_not_clone(self):
        with tempfile.TemporaryDirectory() as directory:
            request_path = Path(directory) / "request.json"
            request_path.write_text(json.dumps(self._request([1, 2])), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = regression.main(["regression", str(request_path)])

            self.assertEqual(code, 2)
            report = json.loads(output.getvalue())
            self.assertEqual(report["reason"], "execution_approval_required")
            self.assertEqual(report["live_execution"], "not_performed")

    @staticmethod
    def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                              env={"PATH": str(Path("/usr/bin")), "GIT_TERMINAL_PROMPT": "0"})


if __name__ == "__main__":
    unittest.main()
