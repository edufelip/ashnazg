import unittest
from auth_check import local_success


class AuthOrigin(unittest.TestCase):
    def test_only_the_expected_local_fixture_can_enable_sign_in(self):
        base = dict(app="meer", method="GET", url="http://127.0.0.1:47319/mobile/config", status=200)
        def matches(**kw):
            return local_success([{**base, **kw}], "meer", 47319, "GET", "/mobile/config")
        self.assertTrue(matches())
        for url in ("https://api.dev.guiabrecho.com.br/mobile/config", "http://localhost:4010/mobile/config",
                    "http://127.0.0.1:47319@example.org/mobile/config", "http://localhost:47319/other"):
            self.assertFalse(matches(url=url))
        for change in (dict(mock="timeout"), dict(status=401), dict(method="POST"), dict(app="other"),
                       dict(pending=True), dict(error="timeout")):
            self.assertFalse(matches(**change))

    def test_link_confirmation_must_be_unambiguous_and_for_meer_dev(self):
        from auth_check import open_confirmation
        base = dict(app="com.apple.springboard", layer="system", frame=[10, 10, 5, 5])
        title = dict(base, role="text", label='Open in “GuiaBrechó Dev”?')
        button = dict(base, role="button", label="Open", ref="e2")
        def check(*elements):
            return open_confirmation({"elements": elements})
        self.assertEqual(check(title, button), "e2")
        for elements in ((button,), (title, button, button), (dict(title, label="Another app"), button),
                         (title, dict(button, covered=True)), (title, dict(button, layer="app"))):
            self.assertIsNone(check(*elements))

    def test_deny_only_meer_notification_prompt(self):
        from auth_check import notification_denial
        base = dict(app="com.apple.springboard", layer="system", frame=[0, 0, 1, 1])
        title = dict(base, label="“GuiaBrechó Dev” Would Like to Send You Notifications")
        button = dict(base, role="button", label="Don’t Allow", ref="e5")
        def match(*items):
            return notification_denial(dict(elements=items))
        self.assertEqual(match(title, button), "e5")
        self.assertIsNone(match(dict(title, label="GuiaBrechó Dev Location"), button))
        self.assertIsNone(match(title, dict(button, label="Allow")))
        self.assertIsNone(match(title, dict(button, covered=True)))
