"""Exercise the actual changed-file decision and required checks without runners."""
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


class ReadmeScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q")
        self.base = self.commit("README.md", "original")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
            cwd=self.root, text=True, timeout=10,
        ).strip()

    def commit(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        self.git("add", "--", path)
        self.git("commit", "-qm", "test")
        return self.git("rev-parse", "HEAD")

    def scope(self, base, head, event="pull_request"):
        workflow = (WORKFLOWS / "ci-scope.yml").read_text()
        script = workflow.split("      - id: diff\n")[1].split("        run: |\n")[1].split("\n      - ")[0]
        output = self.root / "output"
        output.write_text("")
        env = dict(os.environ, BASE_SHA=base, HEAD_SHA=head, GITHUB_EVENT_NAME=event,
                   GITHUB_OUTPUT=str(output))
        subprocess.run(["bash", "-e", "-c", textwrap.dedent(script)], cwd=self.root,
                       capture_output=True, check=True, timeout=10, env=env)
        return output.read_text().strip()

    def test_readme_pr_uses_branch_point_but_main_still_qualifies_releases(self):
        main = self.commit("src/lib.rs", "unrelated")
        self.git("checkout", "-q", "--detach", self.base)
        head = self.commit("README.md", "new")
        self.assertEqual(self.scope(main, head), "mode=readme")
        self.assertEqual(self.scope(self.base, head, "push"), "mode=full")
        self.assertEqual(self.scope(head, head), "mode=full")

    def test_link_check_sees_file_removed_on_main_since_branch_point(self):
        start = self.commit("guide.md", "# Guide")
        self.git("rm", "guide.md")
        self.git("commit", "-qm", "retire guide")
        base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "--detach", start)
        head = self.commit("README.md", "[Guide](guide.md)")
        self.git("checkout", "-q", "--detach", base)
        self.git("merge", "-q", "--no-edit", head)
        merge = self.git("rev-parse", "HEAD")

        workflow = (WORKFLOWS / "ci-scope.yml").read_text()
        ref = workflow.split("          ref: ", 1)[1].splitlines()[0]
        self.git("checkout", "-q", "--detach", {
            "${{ github.sha }}": merge, "${{ github.event.pull_request.head.sha }}": head,
        }[ref])
        self.assertEqual(self.scope(base, head), "mode=readme")
        self.assertFalse((self.root / "guide.md").exists())

    def test_any_other_path_in_the_pr_requires_full_ci(self):
        for other in ("docs/README.md", ".github/workflows/quality.yml", "src/lib.rs", "a\nb"):
            with self.subTest(path=other):
                self.git("checkout", "-q", "--detach", self.base)
                self.commit(other, "other")
                head = self.commit("README.md", "new")
                self.assertEqual(self.scope(self.base, head), "mode=full")

    def test_rename_does_not_qualify(self):
        self.git("mv", "README.md", "moved.md")
        head = self.commit("README.md", "new")
        self.assertEqual(self.scope(self.base, head), "mode=full")

    def test_missing_comparison_fails(self):
        for base in ("", "f" * 40):
            with self.subTest(base=base), self.assertRaises(subprocess.CalledProcessError):
                self.scope(base, self.base)


class RequiredGateTests(unittest.TestCase):
    def test_only_intended_skips_pass(self):
        for workflow, gate, results in (
            ("quality", "quality-gate", ("RUST", "ANDROID", "INTEGRATION", "MICROVM", "HWC")),
            ("redroid", "redroid", ("INTEGRATION",)),
        ):
            source = (WORKFLOWS / f"{workflow}.yml").read_text()
            gate_body = source.split(f"\n  {gate}:\n")[1]
            self.assertIn("if: always()", gate_body)
            script = textwrap.dedent(gate_body.split("        run: |\n")[1])

            def passes(**env):
                return subprocess.run(["bash", "-e", "-c", script], env=env,
                                      capture_output=True, timeout=5).returncode == 0

            for mode, expected in (("readme", "skipped"), ("full", "success")):
                with self.subTest(workflow=workflow, mode=mode):
                    env = {f"{job}_RESULT": expected for job in results}
                    env.update(SCOPE_RESULT="success", MODE=mode)
                    self.assertTrue(passes(**env))
                    self.assertFalse(passes(**dict(env, MODE="")))
                    self.assertFalse(passes(**dict(env, SCOPE_RESULT="failure")))
                    for job in results:
                        for outcome in ("skipped", "success", "failure", "cancelled"):
                            if outcome != expected:
                                self.assertFalse(passes(**{**env, f"{job}_RESULT": outcome}))
