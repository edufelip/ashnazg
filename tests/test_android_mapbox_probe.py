import unittest

from scripts.android_mapbox_probe import correlate_crashes, is_mapbox_crash, parse_events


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

    def test_non_mapbox_native_crash_is_not_mapbox_crash(self):
        self.assertFalse(is_mapbox_crash("1101 FATAL signal=SIGSEGV library=libfoo.so"))


if __name__ == "__main__":
    unittest.main()
