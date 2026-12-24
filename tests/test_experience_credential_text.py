"""Text that may show a credential is recognised in commands, build output and records."""

import time
import unittest

from scripts.experience.credential_text import shows_credential

VALUE = "hunter" + "2"


class CredentialTextTests(unittest.TestCase):
    def test_credentials_are_recognised(self):
        for text in ("DB_PASSWORD={0}", "AWS_SECRET_ACCESS_KEY={0}", "NPM_TOKEN={0}", "storePassword={0}", "keyPassword: {0}",
                     "KEYSTORE_PWD={0}", "https://me:{0}@example.org/x", "-storepass {0}", "--pass {0}", "--basic-auth me:{0}",
                     "sshpass -p '{0}'", "docker login -u me -p {0}", "curl -u me:{0} x", "auth: {0}", "password:\n  {0}",
                     "{{\"apiKey\": \"{0}\"}}",
                     "PASSWORD_PROD={0}", "tokenValue: {0}"):
            with self.subTest(text=text):
                self.assertTrue(shows_credential("line\n" + text.format(VALUE) + "\nline"))
        self.assertTrue(shows_credential("x gh" + "p_0123456789abcdef"))

    def test_ordinary_text_stays_visible(self):
        for text in ("Tests pass: 12, fail: 1", "docker run -v $PWD:/work -u 1000:1000 -p 80:80 image", "Unresolved reference: passwordHint\nBUILD FAILED",
                     "vite --no-auth --watch",
                     "jest --passWithNoTests src", "npm run pass through", "npm run auth server", "author.js: x", "tsc -u a",
                     "BUILD FAILED in 3s", "pwd && ls", "npm run login && serve -s -l 80", "http://localhost:8081/x@2x.png"):
            with self.subTest(text=text):
                self.assertFalse(shows_credential(text))

    def test_long_text_is_searched_quickly(self):
        started = time.process_time()
        for part in ("auth", "token-", "://a:", "-u a:", "password\n", "--pass", "login -", "login ", " -", "- "):
            shows_credential(part * (200_000 // len(part)))
        self.assertLess(time.process_time() - started, 5)
