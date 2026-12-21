import unittest

from scripts.android_install_capacity import (
    HARD_CAP_BYTES,
    InstallCapacityError,
    admit_install,
    legacy_capacity,
    negotiated_capacity,
)


class InstallCapacityTests(unittest.TestCase):
    def test_legacy_capacity_stays_at_128_mib(self):
        capacity = legacy_capacity()
        self.assertIsNone(admit_install(capacity, 128 * 1024 * 1024))
        with self.assertRaisesRegex(InstallCapacityError, "too large"):
            admit_install(capacity, 128 * 1024 * 1024 + 1)

    def test_larger_capacity_requires_matching_backend_and_session(self):
        capacity = negotiated_capacity("android-vm", "session-1", 256 * 1024 * 1024)
        self.assertIsNone(admit_install(capacity, 200 * 1024 * 1024, "android-vm", "session-1"))
        with self.assertRaisesRegex(InstallCapacityError, "gate"):
            admit_install(capacity, 200 * 1024 * 1024, "external", "session-1")
        with self.assertRaisesRegex(InstallCapacityError, "gate"):
            admit_install(capacity, 200 * 1024 * 1024, "android-vm", "old-session")

    def test_negotiated_limit_never_exceeds_hard_cap(self):
        with self.assertRaisesRegex(InstallCapacityError, "hard"):
            negotiated_capacity("android-vm", "session-1", HARD_CAP_BYTES + 1)


if __name__ == "__main__":
    unittest.main()
