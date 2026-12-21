import hashlib
import json
import struct
import tempfile
import threading
import unittest
import zlib
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from scripts.experience.platform_compare import (
    compare_retained,
    compare_runs,
    load_android_retained,
    load_ios_observation,
)
from scripts.experience.__main__ import main as experience_main
from scripts.suite_io import encode, sha
from scripts.suite_runner import run_suite
from tests.fixtures.experience.support import make_android_run, make_ios_run_without_tree


FLOW = {
    "schema": 1,
    "case_id": "guest.home",
    "requires": ["ui.tree"],
    "steps": [
        {"id": "ready", "op": "assert_visible", "target": {"testId": "home-feed"}},
        {"id": "marker", "op": "assert_visible", "target": {"testId": "frame-marker"}},
    ],
}
FLOW_SHA = sha(encode(FLOW))


def _tree(bounds=(0, 0, 402, 874), label="Home"):
    return {"schema": 1, "nodes": [{
        "testId": "home-feed", "role": "list", "visible": True, "enabled": True,
        "bounds": list(bounds), "label": label,
    }]}


def _retained(platform, *, bounds=(0, 0, 402, 874), label="Home", frame_sha=None,
             assertions=None, tree=True, source_kind=None):
    return {
        "platform": platform,
        "source_kind": source_kind or ("android_suite_artifact" if platform == "android"
                                        else "ios_qualification_record"),
        "retained_observation": True,
        "cleanup_verified": True,
        "status": "passed",
        "case_id": FLOW["case_id"],
        "flow_sha256": FLOW_SHA,
        "assertions": assertions or [{"id": "ready", "status": "passed"},
                                      {"id": "marker", "status": "passed"}],
        "tree": _tree(bounds, label) if tree else None,
        "frame": {"path": f"frames/{platform}.png", "sha256": frame_sha or ("a" if platform == "android" else "b") * 64,
                  "dimensions": [402, 874]},
    }


def _png(width=2, height=2):
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    pixels = zlib.compress(b"\x00" + b"\xff\x00\x00\xff" * width * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


class PlatformComparisonTests(unittest.TestCase):
    def test_missing_or_malformed_evidence_cannot_match_itself(self):
        for nodes in ([], [None], [{"testId": "x", "visible": "false"}]):
            case = make_android_run()
            case["tree"]["nodes"] = nodes
            case["assertions"] = []
            result = compare_runs(case, case)
            for key in ("accessibility", "behavior"):
                self.assertEqual(result[key]["status"], "inconclusive")

    def test_comparison_reports_missing_accessibility_evidence_without_a_zero(self):
        result = compare_runs(make_android_run(), make_ios_run_without_tree())
        self.assertEqual(result["accessibility"]["status"], "inconclusive")
        self.assertIn("missing tree", result["accessibility"]["reason"])

    def test_comparison_reports_behavior_and_visual_mismatch_without_winner(self):
        android = make_android_run()
        ios = make_android_run()
        ios["platform"] = "ios"
        ios["assertions"] = [{"id": "ready", "status": "failed"}]
        ios["frame"]["sha256"] = "b" * 64
        result = compare_runs(android, ios)
        self.assertEqual(result["behavior"]["status"], "failed")
        self.assertEqual(result["visual"]["status"], "failed")
        self.assertNotIn("score", result)
        self.assertNotIn("winner", result)

    def test_retained_comparison_separates_semantics_from_intentional_styling(self):
        android = _retained("android")
        ios = _retained("ios", bounds=(8, 12, 390, 850), label="Home (iOS)")
        result = compare_retained(android, ios, flow=FLOW)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["asserted_actions"]["status"], "passed")
        self.assertEqual(result["semantic_equivalence"]["status"], "passed")
        self.assertEqual(result["presentation"]["status"], "different")
        self.assertEqual(result["visual"]["status"], "failed")
        self.assertNotIn("score", result)
        self.assertNotIn("winner", result)

    def test_a_run_that_did_not_pass_cannot_prove_equivalence(self):
        passed = compare_retained(_retained("android"), _retained("ios"), flow=FLOW)
        self.assertEqual(passed["status"], "passed")
        for side, change in (("android", {"status": "infrastructure_error"}),
                             ("android", {"suite_verdict": "failed"}),
                             ("ios", {"status": "canceled"}), ("ios", {"status": "failed"})):
            with self.subTest(side=side, change=change):
                runs = {name: _retained(name) for name in ("android", "ios")}
                runs[side].update(change)
                result = compare_retained(runs["android"], runs["ios"], flow=FLOW)
                self.assertEqual(result["asserted_actions"]["status"], "passed")
                self.assertEqual(result["status"], "inconclusive")
                self.assertIn(next(iter(change.values())), result["run_outcomes"].values())

    def test_retained_comparison_rejects_different_asserted_action_ids(self):
        android = _retained("android")
        ios = _retained("ios", assertions=[{"id": "ready", "status": "passed"},
                                            {"id": "different", "status": "passed"}])
        result = compare_retained(android, ios, flow=FLOW)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("asserted action IDs", result["asserted_actions"]["reason"])

    def test_legacy_visible_targets_are_not_asserted_action_ids(self):
        ios = {"platform": "ios", "source_kind": "ios_qualification_record",
               "retained_observation": True, "cleanup_verified": True, "status": "passed",
               "case_id": FLOW["case_id"], "flow_sha256": FLOW_SHA,
               "visible_targets": ["home-feed"], "tree": _tree(),
               "frame": {"path": "frames/ios.png", "sha256": "b" * 64, "dimensions": [402, 874]}}
        result = compare_retained(_retained("android"), ios, flow=FLOW)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("asserted action IDs", " ".join(result["gates"]["branch"]))

    def test_retained_missing_tree_is_inconclusive_but_actions_remain_visible(self):
        result = compare_retained(_retained("android"), _retained("ios", tree=False), flow=FLOW)
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["asserted_actions"]["status"], "passed")
        self.assertIn("missing tree", result["semantic_equivalence"]["reason"])

    def test_retained_frame_file_hash_is_rechecked_when_roots_are_supplied(self):
        with tempfile.TemporaryDirectory() as directory:
            base_root, branch_root = Path(directory) / "base", Path(directory) / "branch"
            (base_root / "frames").mkdir(parents=True)
            (branch_root / "frames").mkdir(parents=True)
            (base_root / "frames" / "frame.png").write_bytes(_png())
            (branch_root / "frames" / "frame.png").write_bytes(_png())
            android = _retained("android", frame_sha="c" * 64)
            ios = _retained("ios", frame_sha="c" * 64)
            android["frame"]["path"] = ios["frame"]["path"] = "frames/frame.png"
            result = compare_retained(android, ios, flow=FLOW, base_root=base_root, branch_root=branch_root)
            self.assertEqual(result["status"], "inconclusive")
            self.assertIn("hash does not match", result["visual"]["reason"])

    def test_ios_loader_requires_explicit_observed_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "record.json"
            payload = _retained("ios")
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = load_ios_observation(path, flow=FLOW)
            self.assertEqual(loaded["asserted_action_ids"], ["ready", "marker"])
            path.write_text(json.dumps({key: value for key, value in payload.items()
                                       if key not in {"assertions"}} | {"visible_targets": ["home-feed"]}),
                            encoding="utf-8")
            loaded = load_ios_observation(path, flow=FLOW)
            result = compare_retained(_retained("android"), loaded, flow=FLOW)
            self.assertEqual(result["status"], "blocked")
            self.assertIn("asserted action IDs", " ".join(result["gates"]["branch"]))

    def test_android_loader_verifies_real_suite_files_and_reuses_frame_artifact(self):
        class Worker:
            def __init__(self):
                self.recorder = None
                self.teardown = None

            def acquire(self, index, case):
                return {"session_id": "session-0", "generation": 1}

            def set_recorder(self, recorder):
                self.recorder = recorder

            def perform(self, case, cancelled):
                self.recorder.attach("frames/android.png", _png(), kind="frame", retain=True)
                return "passed", [{"id": "ready", "status": "passed"}]

            def release(self):
                return True

        flow = {"schema": 1, "case_id": "suite.case", "requires": ["ui.tree"],
                "steps": [{"id": "ready", "op": "assert_visible", "target": {"testId": "home-feed"}}]}
        manifest_case = {"flow": flow, "flow_sha256": sha(encode(flow)), "assertions": ["ready"],
                        "locks": [], "needs": [], "estimate_ms": 1}
        workload = {"platform": "android", "cases": {"suite.case": manifest_case},
                    "inputs": {"backend": "adb", "mode": "relaunch"}}
        manifest = {"schema": 1, **workload, "workload_sha256": sha(encode(workload)),
                    "strategy": "split", "workers": 1, "entries": [["suite.case", 0]]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "suite"
            result = run_suite(manifest, root, [Worker()])
            loaded = load_android_retained(root, case_id="suite.case")
            self.assertEqual(result["status"], "passed")
            self.assertEqual(loaded["source_kind"], "android_suite_artifact")
            self.assertEqual(loaded["asserted_action_ids"], ["ready"])
            self.assertEqual(loaded["frame"]["path"], "frames/android.png")
            self.assertTrue((root / "recordings" / "0" / "frames" / "android.png").is_file())
            ios_root = Path(directory) / "ios"
            (ios_root / "frames").mkdir(parents=True)
            ios_bytes = _png()
            (ios_root / "frames" / "ios.png").write_bytes(ios_bytes)
            ios_payload = {
                "platform": "ios", "source_kind": "ios_qualification_record",
                "retained_observation": True, "cleanup_verified": True,
                "status": "passed", "case_id": "suite.case",
                "flow_sha256": sha(encode(flow)),
                "assertions": [{"id": "ready", "status": "passed"}],
                "frame": {"path": "frames/ios.png", "sha256": hashlib.sha256(ios_bytes).hexdigest(),
                          "dimensions": [2, 2]},
            }
            ios_record = ios_root / "record.json"
            ios_record.write_text(json.dumps(ios_payload), encoding="utf-8")
            ios_loaded = load_ios_observation(ios_record, flow=flow)
            comparison = compare_retained(loaded, ios_loaded, flow=flow,
                                          base_root=loaded["_artifact_root"],
                                          branch_root=ios_loaded["_artifact_root"])
            self.assertEqual(comparison["visual"]["status"], "passed")

    def test_offline_cli_loads_two_retained_records_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            android = root / "android.json"
            ios = root / "ios.json"
            flow = root / "flow.json"
            android.write_text(json.dumps(_retained("android")), encoding="utf-8")
            ios.write_text(json.dumps(_retained("ios")), encoding="utf-8")
            flow.write_text(json.dumps(FLOW), encoding="utf-8")
            before = sorted(path.name for path in root.iterdir())
            output = StringIO()
            with redirect_stdout(output):
                code = experience_main(["compare-retained", str(android), str(ios), "--flow", str(flow)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["status"], "passed")
            self.assertEqual(sorted(path.name for path in root.iterdir()), before)
