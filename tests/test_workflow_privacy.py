"""Exercise identical canaries at every mobile-lab publication boundary."""

import base64
import json
import unittest

from scripts.workflows import backend, console, devicepack


class PrivacyTests(unittest.TestCase):
    def test_credential_fields_values_and_type_actions(self):
        encoded = base64.b64encode(b"example:CANARY123").decode()
        for text in (
            "Cookie: session=CANARY123; other=CANARY456",
            "Set-Cookie: session=CANARY123; HttpOnly",
            "authorization: Basic CANARY123", "Authorization: Basic short",
            "Basic: Basic " + encoded, "basic=Basic " + encoded,
            "Basic Basic Basic " + encoded, '"Basic": "Basic ' + encoded + '"',
            "Basic " + encoded, "Basic: " + encoded, "basic=" + encoded,
            '"Basic": "' + encoded + '"', "Bearer CANARY123", "token=CANARY123",
            "access_token=CANARY123", "refresh-token:CANARY123", "accessToken=CANARY123",
            "x-api-key: CANARY123", "password = CANARY123", "client_secret=CANARY123",
            '"refresh_token": "CANARY123"', "session_token=CANARY123",
        ):
            with self.subTest(text=text):
                for data in ({"message": text}, {text: "opaque"}):
                    with self.assertRaises(backend.BackendError):
                        backend._safe_json(data)
                    for cleaned in (console.redact(data), devicepack._safe(data)):
                        rendered = json.dumps(cleaned)
                        self.assertNotIn("CANARY", rendered)
                        self.assertNotIn(encoded, rendered)
                        self.assertNotIn("short", rendered)
                with self.assertRaises(console.ConsoleError):
                    console.validate_action({"kind": "type", "text": text})

    def test_sensitive_keys_protect_opaque_values(self):
        for key in ("private_key", "accessToken", "session-token", "client_secret", "Set-Cookie"):
            data = {key: "opaque"}
            with self.subTest(key=key):
                with self.assertRaises(backend.BackendError):
                    backend._safe_json(data)
                for clean in (console.redact(data), devicepack._safe(data)):
                    self.assertNotIn("opaque", json.dumps(clean))

    def test_ordinary_basic_labels_remain_usable(self):
        for text in ("Basic plan", "Basic information", "Basic İnformation", "Choose Basic or Pro",
                     "Basic: Basic plan", "Basic=Basic=plan"):
            with self.subTest(text=text):
                self.assertEqual(backend._safe_json(text), text)
                self.assertEqual(devicepack._safe(text), text)
                self.assertEqual(console.redact(text), text)
                self.assertEqual(console.validate_action({"kind": "type", "text": text})["text"], text)
