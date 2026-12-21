# Android Mapbox lifecycle correlation

`android_mapbox_probe.py` parses bounded lifecycle and native crash markers and
links each Mapbox `SIGSEGV`/`SIGABRT` to the nearest preceding and following
activity events. A crash with no lifecycle marker remains `unlinked`; the
correlator does not invent a phase or root cause. A clean `crash_count: 0`
means only that no matching marker appeared in the supplied log receipt for
the recorded package, version, ABI, APK hash, and backend.
