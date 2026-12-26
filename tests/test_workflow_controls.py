"""Offline selector repair and source lookup workflow tests."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from scripts.workflows import controls


def _repair_snapshot(*, operation: str = "assert_visible") -> dict:
    return {
        "schema": 1,
        "snapshotId": "snap-1",
        "build": {"build_digest": "build-1"},
        "operation": operation,
        "target": {
            "testId": "saveButton", "role": "button", "label": "Save", "ancestor": "editor",
            "nearby_labels": ["Title", "Description"],
            "visual_context": {"region": "footer", "icon": "check"},
        },
        "assertions": ["editor-visible", "save-result"],
        "nodes": [
            {"testId": "confirmSave", "role": "button", "text": "Save", "ancestry": ["editor"],
             "nearby_labels": ["Title", "Description"],
             "visual_context": {"region": "footer", "icon": "check"}, "visible": True},
            {"testId": "cancelEdit", "role": "button", "text": "Cancel", "ancestry": ["editor"],
             "visual_context": {"region": "footer", "icon": "close"}, "visible": True},
        ],
    }


class WorkflowControlsTests(unittest.TestCase):
    def test_unique_semantic_drift_auto_recovers_only_low_risk(self) -> None:
        report = controls.evaluate_repair(_repair_snapshot())
        self.assertEqual(report["status"], "auto_recovered")
        self.assertTrue(report["auto_applied"])
        self.assertFalse(report["requires_review"])
        self.assertEqual(report["proposed_selector"]["testId"], "confirmSave")
        self.assertEqual(report["candidate_count"], 1)
        self.assertTrue(report["assertions_preserved"])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_replacement_id_must_be_unique_even_with_different_labels(self):
        snapshot = _repair_snapshot()
        snapshot["nodes"][1]["testId"] = snapshot["nodes"][0]["testId"]
        result = controls.evaluate_repair(snapshot)
        self.assertFalse(result["auto_applied"])
        self.assertIsNone(result["proposed_selector"])

    def test_repair_rejects_stale_request_and_disabled_action(self):
        for request in ({"build_digest": "older"}, {"snapshotId": "snap-old"}):
            result = controls.evaluate_repair(_repair_snapshot(), request)
            self.assertFalse(result["auto_applied"])
        snapshot = _repair_snapshot(operation="tap")
        snapshot["nodes"][0]["enabled"] = False
        result = controls.evaluate_repair(snapshot, {
            "allow_interaction_recovery": True, "risk": "low", "side_effects": False,
        })
        self.assertFalse(result["auto_applied"])

    def test_same_parent_drift_is_ambiguous_and_never_recovers(self) -> None:
        snapshot = _repair_snapshot()
        snapshot["nodes"] = [
            {"testId": "savePrimary", "role": "button", "text": "Save", "ancestry": ["editor"], "visible": True,
             "nearby_labels": ["Title", "Description"], "visual_context": {"region": "footer", "icon": "check"}},
            {"testId": "saveSecondary", "role": "button", "text": "Save", "ancestry": ["editor"], "visible": True,
             "nearby_labels": ["Title", "Description"], "visual_context": {"region": "footer", "icon": "check"}},
        ]
        report = controls.evaluate_repair(snapshot)
        self.assertEqual(report["status"], "review")
        self.assertTrue(report["requires_review"])
        self.assertFalse(report["auto_applied"])
        self.assertEqual(report["candidate_count"], 2)
        self.assertIsNone(report["proposed_selector"])

    def test_consequential_operation_never_auto_recovers(self) -> None:
        report = controls.evaluate_repair(_repair_snapshot(operation="tap"))
        self.assertEqual(report["status"], "review")
        self.assertEqual(report["reason"], "consequential_operation")
        self.assertFalse(report["auto_applied"])
        self.assertTrue(report["requires_review"])

    def test_interaction_recovery_requires_trusted_explicit_low_risk_opt_in(self) -> None:
        snapshot = _repair_snapshot(operation="tap")
        # A snapshot cannot self-authorize an interaction substitution.
        snapshot.update({"allow_interaction_recovery": True, "risk": "low", "side_effects": False})
        self.assertFalse(controls.evaluate_repair(snapshot)["auto_applied"])
        report = controls.evaluate_repair(snapshot, {
            "allow_interaction_recovery": True, "risk": "low", "side_effects": False,
        })
        self.assertTrue(report["auto_applied"])
        self.assertTrue(report["interaction_opt_in"])

    def test_destructive_interactions_and_incomplete_snapshots_are_blocked(self) -> None:
        request = {"allow_interaction_recovery": True, "risk": "low", "side_effects": False}
        for operation in ("save", "delete", "purchase", "submit", "input"):
            with self.subTest(operation=operation):
                report = controls.evaluate_repair(_repair_snapshot(operation=operation), request)
                self.assertFalse(report["auto_applied"])
                self.assertEqual(report["status"], "review")
        incomplete = _repair_snapshot()
        incomplete["truncated"] = True
        report = controls.evaluate_repair(incomplete)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["auto_applied"])
        locate = controls.evaluate_locate({**incomplete, "target": {"testId": "confirmSave"}}, {})
        self.assertEqual(locate["status"], "blocked")

    def test_stale_build_cannot_authorize_source_location(self) -> None:
        snapshot = {
            "schema": 1, "snapshotId": "snap-stale", "build": {"build_digest": "new-build"},
            "target": {"testId": "save-button"},
            "nodes": [{"testId": "save-button", "role": "button", "text": "Save", "visible": True}],
        }
        index = {
            "schema": 1, "build_digest": "old-build",
            "entries": [{"testId": "save-button", "source": "src/Editor.tsx", "line": 10}],
        }
        report = controls.evaluate_locate(snapshot, index)
        self.assertEqual(report["status"], "stale_build")
        self.assertIsNone(report["location"])

    def test_missing_index_source_is_stale_source_not_a_guess(self) -> None:
        snapshot = {
            "schema": 1, "target": {"testId": "save-button"},
            "nodes": [{"testId": "save-button", "role": "button", "text": "Save", "visible": True}],
        }
        with tempfile.TemporaryDirectory() as temporary:
            index = {"schema": 1, "entries": [{"testId": "save-button", "source": "src/removed.tsx", "line": 10}]}
            report = controls.evaluate_locate(snapshot, index, repo=temporary)
        self.assertEqual(report["status"], "stale_source")
        self.assertIsNone(report["location"])

    def test_ambiguous_source_entries_cannot_authorize_location(self) -> None:
        snapshot = {
            "schema": 1, "target": {"testId": "save-button"},
            "nodes": [{"testId": "save-button", "role": "button", "text": "Save", "visible": True}],
        }
        index = {"schema": 1, "entries": [
            {"testId": "save-button", "source": "src/one.tsx", "line": 10, "role": "button", "label": "Save"},
            {"testId": "save-button", "source": "src/two.tsx", "line": 20, "role": "button", "label": "Save"},
        ]}
        report = controls.evaluate_locate(snapshot, index)
        self.assertEqual(report["status"], "ambiguous")
        self.assertIsNone(report["location"])
        self.assertEqual(len(report["candidates"]), 2)

    def test_duplicate_visible_ids_cannot_authorize_repair(self) -> None:
        snapshot = _repair_snapshot()
        snapshot["target"] = {"testId": "confirmSave"}
        snapshot["nodes"].append(dict(snapshot["nodes"][0]))
        report = controls.evaluate_repair(snapshot)
        self.assertEqual(report["status"], "review")
        self.assertFalse(report["auto_applied"])
        self.assertEqual(report["candidate_count"], 2)

    def test_locates_control_with_component_route_handler_and_commits(self) -> None:
        snapshot = {
            "schema": 1, "snapshotId": "snap-current", "build": {"build_digest": "dev-1"},
            "target": {"testId": "save-button"},
            "nodes": [{"testId": "save-button", "role": "button", "text": "Save", "ancestry": ["EditorForm"],
                        "route": "Editor", "handler": "handleSave", "visible": True}],
        }
        index = {"schema": 1, "build_digest": "dev-1", "entries": [{
            "testId": "save-button", "role": "button", "label": "Save", "component": "EditorForm",
            "source": "src/EditorForm.tsx", "line": 42, "column": 11, "route": "Editor", "handler": "handleSave",
            "ancestry": ["EditorForm"], "recent_commits": [{"sha": "a" * 40, "subject": "keep save stable"}],
        }]}
        report = controls.evaluate_locate(snapshot, index)
        self.assertEqual(report["status"], "located")
        self.assertEqual(report["location"]["component"], "EditorForm")
        self.assertEqual(report["location"]["source"], {"source": "src/EditorForm.tsx", "line": 42, "column": 11})
        self.assertEqual(report["location"]["route"], "Editor")
        self.assertEqual(report["location"]["handler"], "handleSave")
        self.assertEqual(report["location"]["recent_commits"][0]["sha"], "a" * 40)

    def test_snapshot_cannot_override_checkout_instrumentation_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "View.tsx").write_text("export default View;")
            instrument = {"build": {"digest": "older"}, "entries": [
                {"source": "View.tsx", "line": 1, "testId": "confirmSave"}
            ]}
            (root / "instrumentation.json").write_text(json.dumps(instrument))
            snapshot = _repair_snapshot()
            snapshot["target"] = {"testId": "confirmSave"}
            result = controls.evaluate_locate(snapshot, repo=root)
            self.assertEqual(result["status"], "stale_build")
            self.assertIsNone(result["location"])
            snapshot_path = root / "input.json"
            snapshot_path.write_text(json.dumps(snapshot))
            output = root / "out.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(controls.main(["locate", "--snapshot", str(snapshot_path),
                                               "--repo", tmp, "--write-index", str(output)]), 1)
            self.assertEqual(json.loads(output.read_text())["build_digest"], "older")
            with self.assertRaises(controls.ControlsError):
                controls.build_source_index(root, build_digest="newer")
            (root / "source-index.json").write_text(json.dumps({**instrument, "build": {"digest": "other"}}))
            with self.assertRaises(controls.ControlsError):
                controls.build_source_index(root)

    def test_build_source_index_scans_checkout_and_keeps_paths_relative(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "src" / "Editor.tsx"
            source.parent.mkdir()
            source.write_text(
                "const EditorForm = () => {\n"
                "  return <Button testID=\"save-button\" role=\"button\" label=\"Save\" "
                "route=\"Editor\" onPress={handleSave} />;\n"
                "};\n", encoding="utf-8")
            # A production/build copy is intentionally ignored by the scanner.
            generated = root / "node_modules" / "pkg" / "index.tsx"
            generated.parent.mkdir(parents=True)
            generated.write_text('<Button testID="save-button" />\n', encoding="utf-8")
            index = controls.build_source_index(root, build_digest="dev-1")
            entries = [entry for entry in index["entries"] if entry.get("testId") == "save-button"]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["source"], "src/Editor.tsx")
            self.assertEqual(entries[0]["line"], 2)
            self.assertEqual(entries[0]["component"], "EditorForm")
            self.assertEqual(entries[0]["route"], "Editor")
            self.assertEqual(entries[0]["handler"], "handleSave")
            self.assertNotIn(str(root), json.dumps(index))

    def test_simulated_corpus_has_measurable_recovery_and_review_rates(self) -> None:
        root = Path(__file__).resolve().parents[1]
        corpus = json.loads((root / "examples/workflows/controls-corpus.json").read_text(encoding="utf-8"))
        results = []
        for case in corpus["cases"]:
            fixture = json.loads((root / "examples/workflows" / case["fixture"]).read_text(encoding="utf-8"))
            if case.get("operation"):
                fixture["operation"] = case["operation"]
            if case["id"].startswith("locate"):
                index = json.loads((root / "examples/workflows" / case["index"]).read_text(encoding="utf-8"))
                result = controls.evaluate_locate(fixture, index)
            else:
                result = controls.evaluate_repair(fixture)
            results.append(result["status"])
            self.assertEqual(result["status"], case["expected_status"], case["id"])
        self.assertEqual(results.count("auto_recovered"), 1)
        self.assertEqual(results.count("review"), 2)
        self.assertEqual(results.count("located"), 1)

    def test_cli_help_is_available_for_each_verb(self) -> None:
        for verb in ("repair", "locate"):
            with self.subTest(verb=verb), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(controls.main([verb, "--help"]), 0)

    def test_cli_outputs_private_report_and_index_files(self) -> None:
        root = Path(__file__).resolve().parents[1]
        snapshot = root / "examples/workflows/controls-locate-snapshot.json"
        index = root / "examples/workflows/controls-source-index.json"
        with tempfile.TemporaryDirectory() as temporary:
            temp_root = Path(temporary) / "checkout"
            source = temp_root / "src" / "Editor.tsx"
            source.parent.mkdir(parents=True)
            source.write_text('const Editor = () => <Button testID="save-button" label="Save" />;\n', encoding="utf-8")
            out = Path(temporary) / "report.json"
            index_out = Path(temporary) / "generated-index.json"
            with contextlib.redirect_stdout(io.StringIO()):
                code = controls.main(["locate", "--snapshot", str(snapshot), "--index", str(index),
                                      "--output", str(out)])
            self.assertEqual(code, 0)
            self.assertEqual(stat_mode(out), 0o600)
            self.assertEqual(json.loads(out.read_text())["status"], "located")

            with contextlib.redirect_stdout(io.StringIO()):
                code = controls.main(["locate", "--snapshot", str(snapshot), "--repo", str(temp_root),
                                      "--write-index", str(index_out)])
            self.assertIn(code, (0, 1))
            self.assertEqual(stat_mode(index_out), 0o600)
            self.assertEqual(json.loads(index_out.read_text())["schema"], 1)


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
