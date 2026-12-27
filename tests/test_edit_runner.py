"""Tests for D08: run one small check for the newest save and keep late results apart."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import queue
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from scripts import edit_runner
from scripts.edit_runner import LocalAdapter, ScriptedAdapter, run

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/development/edit-runner.json"
LABEL = "src/components/label.ts"
WAIT = 10  # Upper bound for a hung child. No test relies on this much time passing.


def workspace(name="notes", **changes):
    return {
        "workspace_id": name, "root": f"/work/{name}", "source_roots": ["src"],
        "build_covers": "restart",
        "build": {"argv": ["build-tool", name], "timeout_seconds": 60},
        "test": {"argv": ["test-tool", name], "timeout_seconds": 60},
        **changes,
    }


def request(*workspaces, **changes):
    return {
        "schema": 1, "run_id": "run-1", "poll_ms": 100, "quiet_ms": 200, "max_seconds": 60,
        "workspaces": list(workspaces) or [workspace()], **changes,
    }


def save(at_ms, content, path=LABEL, name="notes"):
    return {"at_ms": at_ms, "workspace_id": name, "save": {path: content}}


def command(generation, step, duration_ms, exit_code=0, name="notes"):
    return {"workspace_id": name, "generation": generation, "step": step,
            "duration_ms": duration_ms, "exit_code": exit_code}


def receipt(at_ms, generation, step, exit_code=0, name="notes"):
    return {"at_ms": at_ms, "workspace_id": name,
            "receipt": {"generation": generation, "step": step, "exit_code": exit_code}}


def scripted(events, commands=(), end_ms=10_000, files=None):
    return ScriptedAdapter({"files": files or {"notes": {LABEL: "v0"}},
                            "events": list(events), "commands": list(commands), "end_ms": end_ms})


def starts(adapter):
    return [call[1:4] for call in adapter.calls if call[0] == "start"]


class ScriptedRunTests(unittest.TestCase):
    def one(self, report):
        self.assertEqual(len(report["workspaces"]), 1)
        return report["workspaces"][0]

    def test_worked_example_late_build_for_5_leaves_7_pending(self):
        adapter = scripted([save(1000, "v5"), save(2000, "v6"), save(3000, "v7")],
                           [command(5, "build", 4000)], end_ms=6000)
        report = run(request(workspace(first_generation=5)), adapter)
        row = self.one(report)
        self.assertEqual((row["current"], row["status"]), (7, "pending"))
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "pending_at_exit"))
        self.assertEqual([(r["generation"], r["status"]) for r in row["history"]],
                         [(6, "superseded"), (5, "superseded")])
        late = row["history"][1]
        self.assertEqual([(s["step"], s["status"]) for s in late["steps"]], [("build", "passed")])
        self.assertFalse(late["steps"][0]["sources_matched"])
        self.assertEqual(row["history"][0]["steps"], [])
        self.assertEqual(starts(adapter), [("notes", 5, "build"), ("notes", 7, "build")])
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertTrue(report["cleanup_verified"])

    def test_only_the_newest_completed_revision_annotates(self):
        adapter = scripted([save(1000, "v5"), save(2000, "v6"), save(3000, "v7")],
                           [command(5, "build", 4000), command(7, "build", 500), command(7, "test", 500)])
        report = run(request(workspace(first_generation=5)), adapter)
        row = self.one(report)
        self.assertEqual((row["current"], row["status"], report["outcome"]), (7, "passed", "passed"))
        settled = [a for a in adapter.annotations if a["status"] in ("passed", "failed", "inconclusive")]
        self.assertEqual({(a["generation"], a["status"]) for a in settled}, {(7, "passed")})
        generations = [a["generation"] for a in adapter.annotations if a["generation"] is not None]
        self.assertEqual(generations, sorted(generations))
        self.assertFalse(adapter.annotations[-1]["watching"])

    def test_a_burst_of_saves_becomes_one_generation(self):
        adapter = scripted([save(1000, "a"), save(1100, "b"), save(1200, "c")],
                           [command(1, "build", 100), command(1, "test", 100)])
        row = self.one(run(request(), adapter))
        self.assertEqual((row["current"], row["status"], row["history"]), (1, "passed", []))
        self.assertEqual(starts(adapter), [("notes", 1, "build"), ("notes", 1, "test")])

    def test_late_success_for_1_never_clears_the_failure_on_3(self):
        adapter = scripted(
            [save(1000, "a"), save(2000, "b"), save(3000, "c"), receipt(8000, 1, "build")],
            [command(3, "build", 100), command(3, "test", 100, exit_code=1)])
        slow = workspace(build={"argv": ["build-tool"], "timeout_seconds": 3})
        report = run(request(slow), adapter)
        row = self.one(report)
        self.assertEqual((row["current"], row["status"], row["annotation"]["reason"]),
                         (3, "failed", "test_failed"))
        self.assertEqual(report["outcome"], "failed")
        late = row["history"][-1]
        self.assertEqual((late["generation"], late["status"], late["late_outcome"]), (1, "late", "passed"))
        self.assertIn(("stop", "notes", 1, "build"), adapter.calls)

    def test_failed_build_blocks_the_test_and_a_timeout_is_a_failure(self):
        adapter = scripted([save(1000, "a")], [command(1, "build", 100, exit_code=2)])
        row = self.one(run(request(), adapter))
        self.assertEqual((row["status"], row["annotation"]["reason"]), ("failed", "build_failed"))
        self.assertEqual(starts(adapter), [("notes", 1, "build")])
        adapter = scripted([save(1000, "a")])
        slow = workspace(build={"argv": ["build-tool"], "timeout_seconds": 1})
        row = self.one(run(request(slow), adapter))
        self.assertEqual((row["status"], row["annotation"]["reason"]), ("failed", "build_timed_out"))

    def test_a_signal_death_is_not_a_test_verdict(self):
        adapter = scripted([save(1000, "a")], [command(1, "build", 100), command(1, "test", 100, exit_code=-9)])
        report = run(request(), adapter)
        self.assertEqual((self.one(report)["status"], self.one(report)["annotation"]["reason"]),
                         ("inconclusive", "test_killed_by_signal"))
        self.assertEqual(report["outcome"], "inconclusive")

    def test_no_save_is_never_a_pass(self):
        report = run(request(), scripted([], end_ms=500))
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "no_save_observed"))
        self.assertEqual(self.one(report)["status"], "idle")

    def test_edit_plan_covers_every_edit_since_the_last_verified_build(self):
        native = "android/app/build.gradle"
        events = [save(1000, "x", native), save(2000, "copy")]
        spec = workspace(source_roots=["src", "android"])
        adapter = scripted(events, [command(1, "build", 5000)])
        row = self.one(run(request(spec), adapter))
        # The build only covers a restart, so neither edit may run or pass.
        self.assertEqual(starts(adapter), [])
        self.assertEqual((row["current"], row["annotation"]["reason"]), (2, "edit_needs_native_rebuild"))
        self.assertEqual({c["path"] for c in row["annotation"]["changed"]}, {native, LABEL})
        # With a build that covers it, a verified native build lets the next copy edit stay small.
        adapter = scripted(events, [command(n, s, 100) for n in (1, 2) for s in ("build", "test")])
        row = self.one(run(request({**spec, "build_covers": "native_rebuild"}), adapter))
        self.assertEqual([row["history"][0]["edit_mode"], row["annotation"]["edit_mode"]],
                         ["native_rebuild", "refresh"])

    def test_a_failed_native_build_keeps_the_native_requirement_after_a_revert(self):
        native = "android/app/build.gradle"
        adapter = scripted([save(1000, "x", native), {"at_ms": 2000, "workspace_id": "notes", "save": {native: None}},
                            save(3000, "copy")], [command(1, "build", 100, exit_code=1)])
        spec = workspace(source_roots=["src", "android"], build_covers="native_rebuild")
        row = self.one(run(request(spec), adapter))
        self.assertEqual(row["annotation"]["edit_mode"], "native_rebuild")

    def test_content_that_moved_and_came_back_during_a_build_is_rebuilt(self):
        adapter = scripted([save(1000, "a"), save(1500, "b"), save(1550, "a")],
                           [command(1, "build", 1000), command(2, "build", 100), command(2, "test", 100)])
        row = self.one(run(request(), adapter))
        self.assertEqual((row["current"], row["status"]), (2, "passed"))
        self.assertEqual((row["history"][0]["status"], row["history"][0]["reason"]),
                         ("stale", "sources_rewritten_during_build"))

    def test_a_change_that_only_a_poll_saw_makes_the_build_stale(self):
        class NoStamp(ScriptedAdapter):
            def scan(self, workspace_id, *, fresh=False):
                return {**super().scan(workspace_id, fresh=fresh), "stamp": ""}

        extra = "src/extra.ts"
        adapter = NoStamp({"files": {"notes": {LABEL: "v0"}}, "end_ms": 9000, "events": [
            save(1000, "a"), save(1500, "x", extra), save(1650, None, extra)],
            "commands": [command(1, "build", 1000), command(2, "build", 100), command(2, "test", 100)]})
        row = self.one(run(request(), adapter))
        self.assertEqual((row["current"], row["status"]), (2, "passed"))
        self.assertEqual((row["history"][0]["status"], row["history"][0]["steps"][0]["sources_matched"]), ("stale", False))

    def test_commands_that_change_their_own_sources_end_inconclusive_until_the_next_save(self):
        def adapter_for(step, write, duration, end_ms):
            class Writing(ScriptedAdapter):
                def start(self, workspace_id, generation, name, argv):
                    super().start(workspace_id, generation, name, argv)
                    if name == step and self.writing:
                        self.touch(workspace_id)
                        if write:
                            self._files[workspace_id]["src/components/version.ts"] = str(generation)

            adapter = Writing({"files": {"notes": {LABEL: "v0"}}, "events": [save(1000, "a")], "end_ms": end_ms,
                               "commands": [command(n, name, duration) for n in range(1, 99) for name in edit_runner.STEPS]})
            adapter.writing = True
            return adapter

        for step in edit_runner.STEPS:
            for write in (False, True):
                for duration in (100, 900):  # A long command is still running when its own write settles.
                    with self.subTest(step=step, write=write, duration=duration):
                        adapter = adapter_for(step, write, duration, 40_000)
                        row = self.one(run(request(), adapter))
                        self.assertEqual((row["status"], row["annotation"]["reason"]),
                                         ("inconclusive", "sources_changed_during_every_run"))
                        self.assertEqual(sum(call[2] == step for call in starts(adapter)), edit_runner.MAX_DISTURBED_RUNS + 1)
        # The next save starts from a clean count, so one rewrite is not blamed for the earlier ones.
        adapter = adapter_for("build", False, 100, 30_000)
        adapter._events.append(save(20_000, "b"))
        original = adapter.start

        def start(workspace_id, generation, name, argv):
            before = len(starts(adapter))
            adapter.writing = before <= edit_runner.MAX_DISTURBED_RUNS + 1
            original(workspace_id, generation, name, argv)

        adapter.start = start
        row = self.one(run(request(), adapter))
        self.assertEqual((row["status"], len([call for call in starts(adapter) if call[2] == "build"])),
                         ("passed", edit_runner.MAX_DISTURBED_RUNS + 3))

    def test_someone_who_saves_during_every_build_still_gets_a_result_when_they_stop(self):
        saves = [save(1000 + 700 * number, f"edit {number}") for number in range(12)]
        adapter = scripted(saves, [command(n, name, 1000) for n in range(1, 20) for name in edit_runner.STEPS], end_ms=20_000)
        row = self.one(run(request(), adapter))
        self.assertEqual((row["current"], row["status"]), (12, "passed"))
        # After several disturbed runs the runner waits for a pause as long as one run.
        self.assertLess(len(starts(adapter)), edit_runner.MAX_DISTURBED_RUNS + 4)

    def test_time_spent_stopping_leftovers_is_not_charged_to_the_next_command(self):
        class Blocking(ScriptedAdapter):
            blocked = {}

            def collect(self):
                done = super().collect()
                self._clock += sum(self.blocked.get((row["workspace_id"], row["step"]), 0) for row in done)
                return done

            def stop(self, workspace_id, generation, step):
                self._clock += self.blocked.get((workspace_id, "stop"), 0)
                return super().stop(workspace_id, generation, step)

        spec = workspace(test={"argv": ["test-tool"], "timeout_seconds": 3})
        for name in ("notes", "other"):
            with self.subTest(blocked_by=name):
                adapter = Blocking({"files": {"notes": {LABEL: "0"}, "other": {LABEL: "0"}}, "end_ms": 30_000,
                                    "events": [save(1000, "a"), save(1000, "a", name="other")], "commands": [
                                        command(1, step, 1000, name=item) for item in ("notes", "other") for step in ("build", "test")]})
                adapter.blocked = {(name, "build"): 5000}
                report = run(request(spec, {**spec, "workspace_id": "other", "root": "/work/other"}), adapter)
                self.assertEqual(report["outcome"], "passed")
                steps = report["workspaces"][0]["annotation"]["steps"]
                self.assertEqual([step["duration_ms"] for step in steps], [1000, 1000])
        # A command that ended in time while another workspace was being stopped has not timed out.
        adapter = Blocking({"files": {"notes": {LABEL: "0"}, "other": {LABEL: "0"}}, "end_ms": 30_000,
                            "events": [save(1000, "a"), save(1000, "a", name="other")],
                            "commands": [command(1, step, 1500, name="other") for step in ("build", "test")]})
        adapter.blocked = {("notes", "stop"): 5000}
        report = run(request(workspace(build={"argv": ["build-tool"], "timeout_seconds": 1}), workspace(
            "other", build={"argv": ["build-tool"], "timeout_seconds": 3})), adapter)
        self.assertEqual([row["status"] for row in report["workspaces"]], ["failed", "passed"])

    def test_a_save_just_before_stopping_is_not_reported_as_passed(self):
        adapter = scripted([save(100, "a"), save(3050, "b")], [command(1, "build", 100), command(1, "test", 100)], end_ms=3000)
        report = run(request(), adapter)
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "pending_at_exit"))

    def test_sources_that_are_unreadable_after_a_build_are_built_again_later(self):
        class Flaky(ScriptedAdapter):
            failures = 1

            def scan(self, workspace_id, *, fresh=False):
                if fresh and self.failures:
                    self.failures -= 1
                    raise edit_runner.ScanError("source_unreadable")
                return super().scan(workspace_id, fresh=fresh)

        adapter = Flaky({"files": {"notes": {LABEL: "v0"}}, "events": [save(1000, "a")], "end_ms": 6000,
                         "commands": [command(n, step, 100) for n in (1, 2) for step in edit_runner.STEPS]})
        row = self.one(run(request(), adapter))
        self.assertEqual((row["current"], row["status"], row["history"][0]["reason"]),
                         (2, "passed", "sources_unreadable_after_build"))
        self.assertIsNone(row["history"][0]["steps"][0]["sources_matched"])
        self.assertIn("source_unreadable", [note["reason"] for note in adapter.annotations])

    def test_a_slow_test_and_processes_that_survive_are_never_a_pass(self):
        adapter = scripted([save(1000, "a")], [command(1, "build", 100)])
        row = self.one(run(request(workspace(test={"argv": ["test-tool"], "timeout_seconds": 1})), adapter))
        self.assertEqual((row["status"], row["annotation"]["reason"]), ("failed", "test_timed_out"))

        class Surviving(ScriptedAdapter):
            def _receipt(self, key, exit_code):
                return {**ScriptedAdapter._receipt(key, exit_code), "stopped": key[2] != "test"}

        adapter = Surviving({"files": {"notes": {LABEL: "v0"}}, "events": [save(1000, "a")], "end_ms": 5000,
                             "commands": [command(1, "build", 100), command(1, "test", 100)]})
        row = self.one(run(request(), adapter))
        self.assertEqual((row["status"], row["annotation"]["reason"]), ("inconclusive", "test_processes_survived"))

    def test_an_undone_edit_restores_the_result_for_that_content(self):
        adapter = scripted([save(1000, "a"), save(3000, "b"), save(3100, "a")],
                           [command(1, "build", 100), command(1, "test", 100)])
        row = self.one(run(request(), adapter))
        self.assertEqual((row["current"], row["status"]), (1, "passed"))
        self.assertIn("pending", [a["status"] for a in adapter.annotations if a["generation"] == 2])

    def test_unreadable_sources_hide_an_earlier_pass(self):
        class Blind(ScriptedAdapter):
            def scan(self, workspace_id, *, fresh=False):
                if self.now() > 5:
                    raise edit_runner.ScanError("source_root_missing", "src")
                return super().scan(workspace_id, fresh=fresh)

        adapter = Blind({"files": {"notes": {LABEL: "v0"}}, "events": [save(1000, "a")], "end_ms": 8000,
                         "commands": [command(1, "build", 100), command(1, "test", 100)]})
        report = run(request(), adapter)
        self.assertIn("passed", [a["status"] for a in adapter.annotations])
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "source_root_missing"))

    def test_a_save_only_the_fresh_hash_can_see_makes_the_build_stale(self):
        class Sneaky(ScriptedAdapter):
            def scan(self, workspace_id, *, fresh=False):
                if fresh and self.calls[-1][2:4] == (1, "build"):
                    self._files[workspace_id][LABEL] = "saved during the build"
                return super().scan(workspace_id, fresh=fresh)

        adapter = Sneaky({"files": {"notes": {LABEL: "v0"}}, "events": [save(1000, "a")], "end_ms": 9000,
                          "commands": [command(n, s, 100) for n in (1, 2) for s in ("build", "test")]})
        row = self.one(run(request(), adapter))
        self.assertEqual((row["history"][0]["status"], row["history"][0]["reason"]),
                         ("stale", "sources_changed_during_build"))
        self.assertEqual(starts(adapter), [("notes", 1, "build"), ("notes", 2, "build"), ("notes", 2, "test")])

    def test_nothing_starts_while_saves_settle_or_sources_are_unreadable(self):
        events = [save(1000, "a"), save(2000, "b")]
        adapter = scripted([*events, save(3050, "c")], [command(1, "build", 1900)])
        run(request(), adapter)
        self.assertEqual(starts(adapter), [("notes", 1, "build"), ("notes", 3, "build")])

        class Blind(ScriptedAdapter):
            def scan(self, workspace_id, *, fresh=False):
                if self.now() > 2.5:
                    raise edit_runner.ScanError("source_unreadable")
                return super().scan(workspace_id, fresh=fresh)

        adapter = Blind({"files": {"notes": {LABEL: "v0"}}, "events": events, "end_ms": 6000,
                         "commands": [command(1, "build", 1900)]})
        run(request(), adapter)
        self.assertEqual(starts(adapter), [("notes", 1, "build")])

    def test_two_workspaces_stay_isolated(self):
        alpha = workspace("alpha", source_roots=["ui"], layout={"component_roots": ["ui"]},
                          build={"argv": ["alpha-build", "--fast"]}, test={"argv": ["alpha-test"]})
        beta = workspace("beta", source_roots=["lib"], layout={"component_roots": ["lib"]},
                         build={"argv": ["beta-build"]}, test={"argv": ["beta-test"]})
        adapter = scripted(
            [save(1000, "x", "ui/a.ts", "alpha"), save(1000, "y", "lib/b.ts", "beta"),
             save(2000, "z", "ui/a.ts", "alpha")],
            [command(1, "build", 3000, name="alpha"), command(2, "build", 100, name="alpha"),
             command(2, "test", 100, exit_code=1, name="alpha"),
             command(1, "build", 100, name="beta"), command(1, "test", 100, name="beta")],
            files={"alpha": {"ui/a.ts": "0"}, "beta": {"lib/b.ts": "0"}})
        report = run(request(alpha, beta), adapter)
        rows = {row["workspace_id"]: row for row in report["workspaces"]}
        self.assertEqual((rows["alpha"]["current"], rows["alpha"]["status"]), (2, "failed"))
        self.assertEqual((rows["beta"]["current"], rows["beta"]["status"], rows["beta"]["history"]),
                         (1, "passed", []))
        argv = {call[1:4]: call[4] for call in adapter.calls if call[0] == "start"}
        self.assertEqual(argv[("alpha", 1, "build")], ("alpha-build", "--fast"))
        self.assertEqual(argv[("beta", 1, "test")], ("beta-test",))

    def test_a_save_in_one_workspace_schedules_nothing_in_another(self):
        adapter = scripted([save(1000, "x", name="notes")], [command(1, "build", 10), command(1, "test", 10)],
                           files={"notes": {LABEL: "0"}, "other": {LABEL: "0"}})
        report = run(request(workspace(), workspace("other")), adapter)
        self.assertEqual({call[0] for call in starts(adapter)}, {"notes"})
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "no_save_observed"))

    def test_adapter_failure_after_setup_reports_the_reason_and_exact_calls(self):
        class Broken(ScriptedAdapter):
            def start(self, workspace_id, generation, step, argv):
                super().start(workspace_id, generation, step, argv)
                raise RuntimeError("private detail")

        with tempfile.TemporaryDirectory() as directory:
            sentinel = Path(directory, "sentinel")
            sentinel.write_text("mine")
            adapter = Broken({"files": {"notes": {LABEL: "0"}}, "events": [save(100, "a")], "end_ms": 9000,
                              "commands": []})
            report = run(request(), adapter)
            self.assertEqual(sentinel.read_text(), "mine")
        self.assertEqual((report["outcome"], report["reason"], report["error_type"]),
                         ("inconclusive", "adapter_error", "RuntimeError"))
        self.assertNotIn("private detail", json.dumps(report))
        self.assertEqual(adapter.calls, [("open", ("notes",)), ("start", "notes", 1, "build", ("build-tool", "notes")),
                                         ("close",)])

    def test_failed_cleanup_blocks_a_pass(self):
        class Leaky(ScriptedAdapter):
            def close(self):
                super().close()
                return {"verified": False, "detached_children": "survived"}

        adapter = Leaky({"files": {"notes": {LABEL: "0"}}, "events": [save(100, "a")], "end_ms": 5000,
                         "commands": [command(1, "build", 10), command(1, "test", 10)]})
        report = run(request(), adapter)
        self.assertEqual((report["outcome"], report["reason"]), ("inconclusive", "cleanup_failed"))
        self.assertFalse(report["cleanup_verified"])

    def test_live_and_offline_adapters_cannot_be_mixed_up(self):
        with self.assertRaisesRegex(ValueError, "live adapter"):
            run(request(), LocalAdapter())
        with self.assertRaisesRegex(ValueError, "offline adapter"):
            run(request(allow_live_execution=True), scripted([]), live=True)
        with self.assertRaisesRegex(ValueError, "allow_live_execution"):
            run(request(), LocalAdapter(), live=True)

    def test_invalid_requests_are_rejected_without_calls(self):
        bad = [
            request(schema=2), request(extra=1), request(poll_ms=0), request(quiet_ms=True),
            request(workspace(), workspace()), request(workspace(source_roots=["../up"])),
            request(workspace(source_roots=[])), request(workspace(root="relative")),
            request(workspace(root="/work/../etc")),
            request(workspace(build={"argv": "make && rm"})), request(workspace(test={"argv": []})),
            request(workspace(build={"argv": ["a\0b"]})), request(workspace(build_covers="everything")),
            request(workspace(ignore_paths=["src"])), request(workspace(layout={"nope": []})),
            request(workspace(build={"argv": ["tool", "Authorization: Bearer " + "abcdefgh" * 2]})),
            request(workspace("a", root="/w"), workspace("b", root="/w", source_roots=["src/inner"])),
        ]
        missing = workspace()
        del missing["build_covers"]
        bad.append(request(missing))
        for value in bad:
            adapter = scripted([])
            with self.subTest(value=value), self.assertRaises(ValueError):
                run(value, adapter)
            self.assertEqual(adapter.calls, [])

    def test_the_request_is_not_modified_and_runs_repeat(self):
        value = request()
        before = copy.deepcopy(value)
        events = [save(1000, "a")], [command(1, "build", 100), command(1, "test", 100)]
        self.assertEqual(run(value, scripted(*events)), run(value, scripted(*events)))
        self.assertEqual(value, before)

    def test_example_runs_from_the_command_line_without_live_execution(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(edit_runner.main([str(EXAMPLE)]), 1)
        report = json.loads(output.getvalue())
        self.assertEqual((report["workspaces"][0]["current"], report["workspaces"][0]["status"]), (7, "pending"))
        self.assertEqual(report["live_execution"], "not_performed")


BUILD = """
import os, pathlib, sys
text = pathlib.Path('src/components/label.ts').read_text()
with open('sync/events', 'w') as events: events.write('build ' + text + '\\n')
with open('sync/release') as release: release.readline()
pathlib.Path('out').mkdir(exist_ok=True)
pathlib.Path('out/bundle.txt').write_text(text)
"""
CHECK = """
import pathlib, sys
text = pathlib.Path('out/bundle.txt').read_text()
with open('sync/events', 'w') as events: events.write('test ' + text + '\\n')
sys.exit(text.startswith('bad'))
"""
# Only detach a child on hosts that can find it again. Both children hold the pipe open.
CAN_DETACH = Path("/proc/self/environ").exists() and hasattr(os, "pidfd_open")
SPAWN = f"""
import os, signal, subprocess, sys
alive = open('sync/alive', 'w')
hold = [sys.executable, '-ISc', 'import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(flush=True); signal.pause()']
for detach in (False, {CAN_DETACH}):
    child = subprocess.Popen(hold, pass_fds=[alive.fileno()], start_new_session=detach, stdout=subprocess.PIPE)
    child.stdout.readline()
with open('sync/events', 'w') as events: events.write('ready\\n')
if sys.argv[1:] != ['leave']: signal.pause()
"""


class LiveWorkspace:
    """One temporary project whose commands report and wait on named pipes."""

    def __init__(self, test, name="notes"):
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.name = name
        for folder in ("src/components", "sync"):
            (self.root / folder).mkdir(parents=True)
        for script, text in (("build.py", BUILD), ("check.py", CHECK), ("spawn.py", SPAWN)):
            (self.root / script).write_text(text)
        self.save("v0")
        self.fds = {}
        for pipe in ("events", "release", "alive"):
            os.mkfifo(self.root / "sync" / pipe)
            # Read-write keeps both ends open, so neither side blocks on open.
            flags = os.O_RDONLY | os.O_NONBLOCK if pipe == "alive" else os.O_RDWR
            self.fds[pipe] = os.open(self.root / "sync" / pipe, flags)
            test.addCleanup(os.close, self.fds[pipe])

    def save(self, text, path=LABEL):
        temporary = self.root / "save.tmp"  # Outside the watched root, so a save is one atomic step.
        temporary.write_text(text)
        os.replace(temporary, self.root / path)

    def spec(self, build=("build.py",), **changes):
        return workspace(self.name, root=str(self.root), ignore_paths=["src/generated"],
                         build={"argv": [sys.executable, "-IS", *build], "timeout_seconds": WAIT},
                         test={"argv": [sys.executable, "-IS", "check.py"], "timeout_seconds": WAIT}, **changes)

    def event(self):
        data = b""
        while not data.endswith(b"\n"):
            if not select.select([self.fds["events"]], [], [], WAIT)[0]:
                raise AssertionError("no event from the child command")
            data += os.read(self.fds["events"], 1)
        return data.decode().strip()

    def quiet(self):
        return not select.select([self.fds["events"]], [], [], 0)[0]

    def release(self):
        os.write(self.fds["release"], b"go\n")

    def everyone_gone(self):
        """True once no process holds the "alive" pipe, which no zombie can do."""
        if not select.select([self.fds["alive"]], [], [], WAIT)[0]:
            return False
        return os.read(self.fds["alive"], 1) == b""


class LiveRun:
    def __init__(self, test, *specs, **changes):
        self.published = queue.Queue()
        self.adapter = LocalAdapter(on_publish=self.published.put, grace_seconds=0.05)
        self.report = None
        value = request(*specs, allow_live_execution=True, poll_ms=10, quiet_ms=30, **changes)
        self.thread = threading.Thread(target=self._run, args=(value,), daemon=True)
        self.thread.start()
        test.addCleanup(self.finish)

    def _run(self, value):
        self.report = run(value, self.adapter, live=True)

    def until(self, **expected):
        deadline = time.monotonic() + WAIT
        while True:
            row = self.published.get(timeout=max(0.01, deadline - time.monotonic()))
            if all(row[key] == value for key, value in expected.items()):
                return row

    def finish(self):
        self.adapter.request_stop()
        self.thread.join(WAIT)
        if self.thread.is_alive():
            raise AssertionError("runner did not stop")
        return self.report


class LiveRunTests(unittest.TestCase):
    def test_saves_during_a_real_delayed_build(self):
        project = LiveWorkspace(self)
        live = LiveRun(self, project.spec())
        live.until(status="idle")
        project.save("v1")
        self.assertEqual(project.event(), "build v1")
        project.save("v2")
        live.until(generation=2, phase="queued")
        project.save("bad v3")
        live.until(generation=3, phase="queued")
        project.release()
        self.assertEqual(project.event(), "build bad v3")
        project.release()
        self.assertEqual(project.event(), "test bad v3")
        self.assertEqual(live.until(status="failed")["generation"], 3)
        project.save("v4")
        self.assertEqual(project.event(), "build v4")
        # Outside the source root, and inside an ignored build output: neither may schedule a run.
        (project.root / "notes.txt").write_text("unrelated")
        (project.root / "src/generated").mkdir()
        project.save("output", "src/generated/bundle.js")
        project.release()
        self.assertEqual(project.event(), "test v4")
        live.until(generation=4, status="passed")
        report = live.finish()
        row = report["workspaces"][0]
        self.assertEqual((report["outcome"], report["live_execution"], report["stop_reason"]),
                         ("passed", "performed", "stop_requested"))
        self.assertEqual([(r["generation"], r["status"], [s["status"] for s in r["steps"]]) for r in row["history"]],
                         [(2, "superseded", []), (1, "superseded", ["passed"]), (3, "failed", ["passed", "failed"])])
        self.assertEqual((project.root / "out/bundle.txt").read_text(), "v4")
        self.assertTrue(project.quiet())
        self.assertTrue(report["cleanup_verified"])

    def test_a_failed_commands_output_never_shows_a_credential(self):
        for text in ("DB_PASSWORD=" + "hunter2", "NPM_TOKEN=" + "hunter2", "https://me:" + "hunter2@example.org", "gh" + "p_0123456789abcdef"):
            child = edit_runner._Child([sys.executable, "-c", f"print('building'); print({text!r})"], ".", {})
            child.process.wait(30)
            child.reader.join(30)
            with self.subTest(text=text):
                self.assertEqual(child.output(), "building\n[withheld: credential-like text]\n")
        child = edit_runner._Child([sys.executable, "-c", "print('Tests pass: 12')"], ".", {})
        child.process.wait(30)
        child.reader.join(30)
        self.assertEqual(child.output(), "Tests pass: 12\n")

    def test_a_cut_output_never_shows_the_end_of_a_credential(self):
        # Only the end of a long output is kept, so the first line can start in the middle of a password.
        for name, text in (("cut line", "DB_PASSWORD=" + "x" * 7_000 + "hunter" + "2\n" + "token: y" * 900 + "\nlast"),
                           ("line above", "x\n" * 100 + "password:\nhunter" + "2\n" + "y\n" * 990 + "last")):
            child = edit_runner._Child([sys.executable, "-c", f"print({text!r})"], ".", {})
            child.process.wait(30)
            child.reader.join(30)
            with self.subTest(name=name):
                self.assertTrue(child.output().endswith("last\n"))
                self.assertLessEqual(len(child.output()), edit_runner.MAX_OUTPUT_TAIL)
                self.assertNotIn("hunter" + "2", child.output())

    def test_one_line_that_is_too_long_to_check_is_withheld(self):
        for end in ("", "\\n", "\\n\\n", "\\n \\n\\n", "\\n\\x1b[0m", "\\n\\x1b[0;39m\\n", "\\n\\x1b(B\\x1b[m", "\\n\\x1b[K", "\\n\\x1b[?25h",
                    "\\n\\x1b[m\\x0f", "\\n\\x1bc\\x1b[!p", "\\n\\x1b]0;done\\x07", "\\n\\x1bc\\x1b]R"):
            child = edit_runner._Child([sys.executable, "-c", f"print('DB_PASSWORD=' + 'x' * 9_000, end='{end}')"], ".", {})
            child.process.wait(30)
            child.reader.join(30)
            self.assertEqual(child.output(), "[withheld: one line that is too long to check]")

    def test_a_syntax_error_keeps_its_place_and_message(self):
        text = "/work/src/save.js:3\n  return note }\n              ^\n\nSyntaxError: Unexpected token '}'\n    at token (loader.js:1)"
        child = edit_runner._Child([sys.executable, "-c", f"print({text!r})"], ".", {})
        child.process.wait(30)
        child.reader.join(30)
        self.assertIn("save.js:3", child.output())
        self.assertIn("SyntaxError: Unexpected token '}'", child.output())

    def test_two_live_workspaces_do_not_share_results(self):
        left, right = LiveWorkspace(self, "left"), LiveWorkspace(self, "right")
        live = LiveRun(self, left.spec(), right.spec())
        live.until(workspace_id="right", status="idle")
        left.save("slow")
        self.assertEqual(left.event(), "build slow")
        right.save("bad")
        self.assertEqual(right.event(), "build bad")
        right.release()
        live.until(workspace_id="right", status="failed")
        left.release()
        live.until(workspace_id="left", status="passed")
        rows = {row["workspace_id"]: row for row in live.finish()["workspaces"]}
        self.assertEqual({name: (row["current"], row["status"], row["history"]) for name, row in rows.items()},
                         {"left": (1, "passed", []), "right": (1, "failed", [])})

    def test_the_marker_uses_fresh_hashes_even_when_the_metadata_is_unchanged(self):
        project = LiveWorkspace(self)
        adapter = LocalAdapter()
        self.addCleanup(adapter.close)
        adapter.open([edit_runner._parse_request(request(project.spec()))["workspaces"][0]])
        later = time.time_ns() + 60 * 10**9
        with mock.patch.object(edit_runner.time, "time_ns", return_value=later), \
                mock.patch.object(edit_runner, "read", wraps=edit_runner.read) as reads:
            first = adapter.scan("notes")
            self.assertEqual((adapter.scan("notes"), reads.call_count), (first, 1))
            self.assertEqual((adapter.scan("notes", fresh=True), reads.call_count), (first, 2))
        # A file saved a moment ago may be saved again in the same clock tick, so it is always read.
        with mock.patch.object(edit_runner, "read", wraps=edit_runner.read) as reads:
            project.save("v1")
            adapter.scan("notes")
            adapter.scan("notes")
            self.assertEqual(reads.call_count, 2)

    def test_the_stamp_shows_a_change_that_was_undone_between_two_scans(self):
        project = LiveWorkspace(self)
        folder, label, link = project.root / "src/components", project.root / LABEL, project.root / "src/components/link.ts"
        aside, backup = project.root / "aside", project.root / "backup"
        link.symlink_to("label.ts")

        def swap():
            os.rename(label, aside)
            label.write_text("WRONG")
            os.rename(aside, label)

        def copy_back():
            shutil.copy2(label, backup)
            label.write_text("XX")
            shutil.copy2(backup, label)

        def repoint():
            for target in ("other.ts", "label.ts"):
                link.unlink()
                link.symlink_to(target)

        def add_and_delete():
            (folder / "extra.ts").write_text("EXTRA")
            (folder / "extra.ts").unlink()

        def next_tick():
            """File times advance in steps, so wait until a new change gets a new time."""
            probe = project.root / "probe"
            newest = max(os.lstat(path).st_ctime_ns for path in (folder, label, link))
            while True:
                probe.write_text("x")
                if probe.stat().st_ctime_ns > newest:
                    return

        adapter = LocalAdapter()
        self.addCleanup(adapter.close)
        adapter.open([edit_runner._parse_request(request(project.spec()))["workspaces"][0]])
        for change in (swap, copy_back, repoint, add_and_delete):
            with self.subTest(change=change.__name__):
                next_tick()
                before = adapter.scan("notes")
                self.assertEqual(adapter.scan("notes", fresh=True), before)
                change()
                after = adapter.scan("notes", fresh=True)
                self.assertEqual(after["files"], before["files"])
                self.assertNotEqual(after["stamp"], before["stamp"])
        # A folder that holds ignored output changes with every build, so its own time says nothing.
        before = adapter.scan("notes")
        next_tick()
        (project.root / "src/generated").mkdir()
        self.assertEqual(adapter.scan("notes"), before)

    def test_a_file_that_came_and_went_during_a_real_build_makes_it_stale(self):
        project = LiveWorkspace(self)
        live = LiveRun(self, project.spec())
        live.until(status="idle")
        project.save("v1")
        self.assertEqual(project.event(), "build v1")
        project.save("EXTRA", "src/extra.ts")
        live.until(generation=2, status="pending")
        (project.root / "src/extra.ts").unlink()
        project.release()
        self.assertEqual(project.event(), "build v1")
        project.release()
        self.assertEqual(project.event(), "test v1")
        live.until(status="passed")
        row = live.finish()["workspaces"][0]
        self.assertGreater(row["current"], 1)
        self.assertNotIn("passed", [item["status"] for item in row["history"]])

    def test_a_group_that_survives_is_reported_once_and_fails_the_cleanup(self):
        project = LiveWorkspace(self)
        adapter = LocalAdapter(grace_seconds=0.05)
        adapter.open([edit_runner._parse_request(request(project.spec()))["workspaces"][0]])
        adapter.start("notes", 1, "build", [sys.executable, "-ISc", ""])
        with mock.patch.object(edit_runner, "group_alive", return_value=True), \
                mock.patch.object(edit_runner, "poll_until", side_effect=lambda done, seconds: done()):
            deadline = time.monotonic() + WAIT
            receipts = []
            while not receipts and time.monotonic() < deadline:
                receipts = adapter.collect()
            self.assertEqual([row["stopped"] for row in receipts], [False])
            self.assertEqual(adapter.collect(), [])
            self.assertFalse(adapter.close()["verified"])

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs /proc")
    def test_a_dead_group_waiting_to_be_reaped_is_not_alive(self):
        process = subprocess.Popen([sys.executable, "-ISc", ""], start_new_session=True)
        self.addCleanup(process.wait)
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        self.assertTrue(edit_runner.process_group_exists(process.pid))
        self.assertFalse(edit_runner.group_alive(process.pid))

    def test_links_and_unreadable_roots_stay_visible(self):
        project = LiveWorkspace(self)
        outside = project.root / "secret.txt"
        outside.write_text("outside")
        (project.root / "src/link.ts").symlink_to(outside)
        (project.root / "linked").symlink_to(project.root / "src")
        adapter = LocalAdapter()
        self.addCleanup(adapter.close)
        spec = edit_runner._parse_request(request(project.spec()))["workspaces"][0]
        adapter.open([spec, {**spec, "workspace_id": "linked", "source_roots": ["linked"]},
                      {**spec, "workspace_id": "gone", "source_roots": ["absent"]}])
        scan = adapter.scan("notes")
        self.assertEqual(scan["unwatched"], ["src/link.ts"])
        outside.write_text("changed")
        self.assertEqual(adapter.scan("notes")["files"], scan["files"])
        (project.root / "src/link.ts").unlink()
        (project.root / "src/link.ts").symlink_to(project.root / "build.py")
        self.assertNotEqual(adapter.scan("notes")["files"], scan["files"])
        for name, reason in (("linked", "source_root_is_a_link"), ("gone", "source_root_missing")):
            with self.assertRaises(edit_runner.ScanError) as caught:
                adapter.scan(name)
            self.assertEqual(caught.exception.reason, reason)

    def test_source_limits_block_instead_of_skipping_files(self):
        project = LiveWorkspace(self)
        adapter = LocalAdapter()
        self.addCleanup(adapter.close)
        adapter.open([edit_runner._parse_request(request(project.spec()))["workspaces"][0]])
        for limit, reason in (("MAX_ENTRIES", "too_many_source_entries"), ("MAX_TOTAL_BYTES", "sources_too_large"),
                              ("MAX_FILE_BYTES", "sources_too_large")):
            with mock.patch.object(edit_runner, limit, 1), self.assertRaises(edit_runner.ScanError) as caught:
                adapter.scan("notes")
            self.assertEqual(caught.exception.reason, reason)

    def test_children_left_behind_by_a_finished_build_are_stopped(self):
        project = LiveWorkspace(self)
        bystander = subprocess.Popen([sys.executable, "-ISc", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(bystander.communicate, b"\n")
        live = LiveRun(self, project.spec(build=("spawn.py", "leave")))
        live.until(status="idle")
        project.save("v1")
        self.assertEqual(project.event(), "ready")
        row = live.until(status="failed")
        self.assertTrue(row["steps"][0]["leftover_processes_stopped"])
        report = live.finish()
        self.assertTrue(project.everyone_gone())
        expected = "stopped" if CAN_DETACH else "not_checked"
        self.assertEqual(report["cleanup"], {"verified": True, "detached_children": expected})
        self.assertIsNone(bystander.poll())

    def test_a_missing_command_is_visible(self):
        project = LiveWorkspace(self)
        spec = {**project.spec(), "build": {"argv": ["./no-such-tool"]}}
        live = LiveRun(self, spec, stop_when_settled=True)
        live.until(status="idle")
        project.save("v1")
        live.until(status="inconclusive", reason="build_not_started")
        self.assertEqual(live.finish()["live_execution"], "not_performed")

    def test_stop_signals_leave_no_child_behind(self):
        runs = []
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            project = LiveWorkspace(self)
            path = project.root / "request.json"
            path.write_text(json.dumps(request(project.spec(build=("spawn.py",)), allow_live_execution=True,
                                               poll_ms=10, quiet_ms=10)))
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", "scripts.edit_runner", "--live", "--grace-seconds", "0.05", "--annotations",
                 str(project.root / "editor"), str(path)],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.addCleanup(process.communicate)
            self.addCleanup(process.kill)
            runs.append((number, project, process))
        for number, project, process in runs:
            self.assertIn("idle", process.stderr.readline())
            project.save("v1")
            self.assertEqual(project.event(), "ready")
            process.send_signal(number)
        for number, project, process in runs:
            with self.subTest(signal=number):
                output, _ = process.communicate(timeout=WAIT)
                self.assertTrue(project.everyone_gone())
                report = json.loads(output)
                self.assertEqual((process.returncode, report["reason"], report["stop_reason"]),
                                 (1, "pending_at_exit", "stop_requested"))
                self.assertEqual(report["workspaces"][0]["annotation"]["steps"][0]["status"], "canceled")
                note = json.loads((project.root / "editor/notes.json").read_text())
                self.assertEqual((note["status"], note["watching"]), ("pending", False))


class CommandLineTests(unittest.TestCase):
    def call(self, value, *arguments):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "request.json"
            path.write_text(value if isinstance(value, str) else json.dumps(value))
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
                return edit_runner.main([str(path), *arguments]), errors.getvalue()

    def test_invalid_input_exits_2(self):
        self.assertEqual(self.call('{"schema": 1, "schema": 1}')[0], 2)
        self.assertEqual(self.call('{"schema": ' + "[" * 700 + "]" * 700 + "}")[0], 2)
        code, message = self.call(request())
        self.assertEqual(code, 2)
        self.assertIn("--live", message)
        self.assertEqual(self.call(request(), "--live")[0], 2)

    def test_annotations_may_not_land_in_a_watched_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "src").mkdir()
            value = request(workspace(root=str(root)), allow_live_execution=True)
            code, message = self.call(value, "--live", "--annotations", str(root / "src/editor"))
        self.assertEqual(code, 2)
        self.assertIn("watched", message)


if __name__ == "__main__":
    unittest.main()
