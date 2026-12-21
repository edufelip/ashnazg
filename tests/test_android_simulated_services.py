import unittest

from scripts.android_simulated_services import (
    SimulatedServiceError,
    permission_result,
    service_receipt,
    validate_service_requests,
)


class SimulatedServicesTests(unittest.TestCase):
    def test_service_receipt_is_explicitly_simulated_and_redacted(self):
        report = service_receipt(
            "maps",
            [
                {"route": "/location", "status": 200, "request": {"token": "secret", "q": "x"}},
                {"route": "/tiles", "status": 200, "request": {"q": "y"}},
            ],
        )
        self.assertEqual(report["mode"], "simulated")
        self.assertEqual(report["request_count"], 2)
        self.assertEqual(report["routes"], ["/location", "/tiles"])
        self.assertNotIn("secret", repr(report))

    def test_location_data_does_not_satisfy_permission_dialog(self):
        self.assertEqual(permission_result([{"route": "/location", "status": 200}]), "location_data_observed")
        self.assertEqual(permission_result([{"route": "/tiles", "status": 200}]), "permission_dialog_unobserved")

    def test_missing_mock_response_is_blocked(self):
        with self.assertRaisesRegex(SimulatedServiceError, "missing mock response"):
            validate_service_requests([{"route": "/login", "status": None}], {"/tiles"})


if __name__ == "__main__":
    unittest.main()
