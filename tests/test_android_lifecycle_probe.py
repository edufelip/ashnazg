import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import android_lifecycle_probe as probe


class AndroidLifecycleProbeTest(unittest.TestCase):
    def test_lifecycle_log_parser_keeps_only_fixed_app_markers(self):
        lines = [
            "1760000000.100 101 101 I AshnazgFixture: lifecycle=onCreate",
            "1760000000.150 101 101 I/AshnazgFixture: lifecycle=onStart",
            "1760000000.200 101 101 I OtherTag: lifecycle=onPause",
            "1760000000.300 101 101 I AshnazgFixture: fixture-opened",
            "1760000000.400 101 101 I AshnazgFixture: lifecycle=onResume",
        ]
        self.assertEqual(
            [event["event"] for event in probe.lifecycle_events(lines)],
            ["onCreate", "onStart", "onResume"],
        )

    def test_malformed_tagged_lifecycle_input_is_not_evidence(self):
        with self.assertRaises(probe.LifecycleProbeError):
            probe.lifecycle_events(["not-a-log-line AshnazgFixture lifecycle=onCreate"])

    def test_log_ring_rotation_fails_closed(self):
        self.assertEqual(probe.append_only_delta(["a"], ["a", "b"]), ["b"])
        with self.assertRaises(probe.LifecycleProbeError):
            probe.append_only_delta(["a"], ["b"])

    def test_busy_guest_cannot_push_fixture_lines_out_of_the_observed_window(self):
        fixture = [f"17600000{i:02d}.100 101 101 I AshnazgFixture: lifecycle=onCreate" for i in range(3)]
        noise = ["1760000099.100 9 9 I Other: chatter"] * 1500

        class Device:
            def adb_cmd(self, *args, **_kwargs):
                if args[0] == "shell":
                    return subprocess.CompletedProcess(args, 0, "101\n", "")
                # Model logcat: filters apply on the device, -t counts what they leave.
                lines = fixture + noise
                if "--pid=101" in args:
                    lines = [line for line in lines if line.split()[1] == "101"]
                if "-t" in args:
                    lines = lines[-int(args[args.index("-t") + 1]):]
                return subprocess.CompletedProcess(args, 0, "\n".join(lines), "")

        worker = SimpleNamespace(device=Device())
        with patch.object(probe, "check_current"):
            self.assertEqual(probe._logs(worker), fixture)

    def test_frame_capture_waits_for_drawing_but_never_accepts_a_wrong_count(self):
        snapshot = {"snapshotId": 7, "truncated": False, "nodes": [
            {"testId": probe.TITLE, "text": "Ashnazg fixture"},
            {"testId": probe.COUNTER, "text": "Count: 0", "enabled": True},
            {"testId": probe.MARKER, "contentDescription": "Frame count: 0", "rect": [0, 0, 1, 1]},
        ]}
        png = b"\x89PNG\r\n\x1a\n" + bytes(8) + (4).to_bytes(4, "big") + (4).to_bytes(4, "big")
        worker = SimpleNamespace(_snapshot=lambda: snapshot,
                                 mcp=SimpleNamespace(screenshot=lambda _format: png))
        with patch.object(probe, "check_current"), patch.object(probe.time, "sleep"):
            with patch.object(probe, "frame_count", side_effect=[RuntimeError("animating"), 0]) as seen:
                self.assertEqual(probe.capture_frame(worker, deep_link=False, phase="warm")["pixel_marker"], 0)
                self.assertEqual(seen.call_count, 2)
            with patch.object(probe, "frame_count", return_value=1) as seen:
                with self.assertRaises(probe.LifecycleProbeError):
                    probe.capture_frame(worker, deep_link=False, phase="warm")
                self.assertEqual(seen.call_count, 1)

    def test_ordered_lifecycle_markers_require_every_phase(self):
        self.assertEqual(
            probe.ordered_events(
                [{"event": "onPause"}, {"event": "onCreate"}, {"event": "onResume"}],
                ("onPause", "onResume"),
            ),
            ["onPause", "onCreate", "onResume"],
        )
        with self.assertRaises(probe.LifecycleProbeError):
            probe.ordered_events([{"event": "onPause"}], ("onPause", "onCreate"))

    def test_semantic_state_distinguishes_home_and_local_link_route(self):
        base = {
            "snapshotId": 7,
            "truncated": False,
            "nodes": [
                {"testId": probe.TITLE, "text": "Ashnazg fixture"},
                {"testId": probe.COUNTER, "text": "Count: 0", "enabled": True},
                {"testId": probe.MARKER, "contentDescription": "Frame count: 0"},
            ],
        }
        self.assertEqual(probe.semantic_state(base, deep_link=False)["route_nodes"], 0)
        linked = dict(base, nodes=base["nodes"] + [{"testId": probe.ROUTE, "text": "Deep link"}])
        self.assertEqual(probe.semantic_state(linked, deep_link=True)["route_nodes"], 1)
        with self.assertRaises(probe.LifecycleProbeError):
            probe.semantic_state(linked, deep_link=False)

    def test_semantic_state_rejects_partial_or_mutated_fixture(self):
        base = {
            "snapshotId": 1,
            "truncated": False,
            "nodes": [
                {"testId": probe.TITLE, "text": "Ashnazg fixture"},
                {"testId": probe.COUNTER, "text": "Count: 1", "enabled": True},
                {"testId": probe.MARKER, "contentDescription": "Frame count: 1"},
            ],
        }
        for invalid in (dict(base, truncated=True), dict(base, snapshotId=None), base):
            with self.assertRaises(probe.LifecycleProbeError):
                probe.semantic_state(invalid, deep_link=False)

    def test_os_resolution_and_dispatch_require_exact_fixture_activity(self):
        expected = f"{probe.PACKAGE}/{probe.ACTIVITY}"
        # Shapes copied from `dumpsys activity activities` on the API 35 guest.
        launcher = "com.example.launcher/.LauncherActivity"
        for line in (f"      topResumedActivity=ActivityRecord{{f6eb18f u0 {expected} t7}}",
                     f"  ResumedActivity: ActivityRecord{{f6eb18f u0 {expected} t7}}",
                     f"  mFocusedApp=ActivityRecord{{f6eb18f u0 {expected} t7}}"):
            self.assertEqual(probe.parse_top_activity(line), expected)
        self.assertEqual(probe.parse_top_activity(
            f"  ResumedActivity: ActivityRecord{{abc u0 {launcher} t1}}\n"
            f"  mFocusedApp=ActivityRecord{{def u0 {expected} t2}}"
        ), launcher)
        self.assertIsNone(probe.parse_top_activity(
            f"  mLastPausedActivity: ActivityRecord{{abc u0 {expected} t1}}"))
        self.assertIsNone(probe.parse_top_activity("dumpsys output without a resumed activity"))
        self.assertEqual(
            probe.parse_resolved_activity("priority=0\n" + expected + "\n", expected), expected
        )
        self.assertEqual(probe.parse_am_start("Status: ok\nActivity: " + expected, expected),
                         {"Status": "ok", "Activity": expected})
        self.assertEqual(probe.parse_package_version("versionCode=1 minSdk=34\nversionName=1.0\n"), "1.0")
        with self.assertRaises(probe.LifecycleProbeError):
            probe.parse_package_version("versionCode=1\n")
        with self.assertRaises(probe.LifecycleProbeError):
            probe.parse_resolved_activity("priority=0\nother.package/.Activity\n", expected)
        with self.assertRaises(probe.LifecycleProbeError):
            probe.parse_resolved_activity(
                "priority=0\n" + expected + "\nother.package/.Fallback\n", expected
            )
        with self.assertRaises(probe.LifecycleProbeError):
            probe.parse_am_start("Status: ok\nActivity: other.package/.Activity", expected)

    def test_crashes_are_correlated_without_turning_absence_into_a_pass(self):
        lifecycle = [
            {"timestamp_ms": 1000, "pid": 22, "event": "onResume"},
            {"timestamp_ms": 1100, "pid": 22, "event": "onPause"},
        ]
        none = probe.crash_disposition([], pids={22}, lifecycle=lifecycle,
                                       started_ms=900, ended_ms=1200)
        self.assertEqual(none["status"], "unobserved")
        self.assertFalse(none["qualified"])
        scoped = probe.crash_disposition(
            ["1.101 22 22 F libc: Fatal signal 11 in libfixture.so"], pids={22},
            lifecycle=lifecycle, started_ms=900, ended_ms=1200,
        )
        self.assertEqual(scoped["status"], "observed")
        self.assertEqual(scoped["crashes"][0]["signal"], "SIGSEGV")
        self.assertEqual(scoped["crashes"][0]["preceding_event"], "onPause")
        unscoped = probe.crash_disposition(
            ["1.101 99 99 F libc: Fatal signal 6 in libother.so"], pids={22},
            lifecycle=lifecycle, started_ms=900, ended_ms=1200,
        )
        self.assertEqual(unscoped["status"], "inconclusive")
        self.assertEqual(unscoped["unscoped_native_crashes"], 1)


if __name__ == "__main__":
    unittest.main()
