import unittest

from scripts.android_mapbox_probe import correlate_crashes, is_mapbox_crash, mapbox_receipt, parse_events


class MapboxTests(unittest.TestCase):
    def test_mapbox_crash_links_to_nearest_lifecycle_events(self):
        events = parse_events(
            [
                "1000 ACTIVITY onResume com.edufelip.meer",
                "1010 MapboxMaps renderer initialized",
                "1100 ACTIVITY onPause com.edufelip.meer",
                "1101 FATAL signal=SIGSEGV library=libmapbox-maps.so",
            ]
        )
        crash = correlate_crashes(events)[0]
        self.assertEqual(crash["signal"], "SIGSEGV")
        self.assertEqual(crash["library"], "libmapbox-maps.so")
        self.assertEqual(crash["preceding_lifecycle"][-1]["event"], "onPause")

    def test_unlinked_mapbox_crash_is_retained_as_unlinked(self):
        events = parse_events(["1101 FATAL signal=SIGABRT library=libmapbox.so"])
        crash = correlate_crashes(events)[0]
        self.assertEqual(crash["link_status"], "unlinked")

    def test_a_real_logcat_signal_is_attributed_through_its_backtrace(self):
        signal = "F libc    : Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0 in tid 90 (Thread-4)"
        frame = "F DEBUG   :       #01 pc 00000000001a2b3c  /data/app/base.apk!libmapbox-maps.so (offset 0x1000)"
        crashed = mapbox_receipt(parse_events([signal, frame]))
        self.assertEqual(crashed["status"], "failed")
        self.assertEqual(crashed["crashes"][0]["signal"], "SIGSEGV")
        self.assertIn("libmapbox-maps.so", crashed["crashes"][0]["library"])
        # The signal line can name the thread or library itself.
        self.assertEqual(mapbox_receipt(parse_events([signal.replace("Thread-4", "MapboxRender")]))["status"], "failed")
        self.assertEqual(mapbox_receipt(parse_events([signal]))["status"], "inconclusive")

    def test_a_backtrace_only_explains_the_signal_before_it(self):
        def signal(number, name, thread):
            return f"F libc    : Fatal signal {number} ({name}), code 1, fault addr 0x0 in tid 90 ({thread})"
        receipt = mapbox_receipt(parse_events([
            signal(6, "SIGABRT", "RenderThread"), "F DEBUG : #00 pc 0001 /system/lib64/libhwui.so",
            signal(11, "SIGSEGV", "MapboxRender"), "F DEBUG : #00 pc 0002 /data/app/base.apk!libmapbox-maps.so"]))
        self.assertEqual(receipt["crash_count"], 1)
        self.assertEqual(receipt["crashes"][0]["signal"], "SIGSEGV")
        self.assertIn("libmapbox-maps.so", receipt["crashes"][0]["library"])
        self.assertEqual(receipt["unattributed_native_crashes"], 1)
        # An app whose own path contains the word is not the Mapbox library.
        other = mapbox_receipt(parse_events([
            signal(11, "SIGSEGV", "main"), "F DEBUG : #00 pc 0001 /data/app/com.example.mapboxdemo-1/libother.so"]))
        self.assertEqual(other["crash_count"], 0)

    def test_a_log_that_never_shows_mapbox_is_not_a_pass(self):
        self.assertEqual(mapbox_receipt([])["status"], "inconclusive")
        unrelated = parse_events(["1000 ACTIVITY onResume com.example", "1010 WindowManager: focus changed"])
        self.assertEqual(mapbox_receipt(unrelated)["status"], "inconclusive")
        self.assertEqual(mapbox_receipt(parse_events(["1010 MapboxMaps renderer initialized"]))["status"], "passed")

    def test_non_mapbox_native_crash_is_not_mapbox_crash(self):
        self.assertFalse(is_mapbox_crash("1101 FATAL signal=SIGSEGV library=libfoo.so"))


if __name__ == "__main__":
    unittest.main()
