"""Text that may show a credential is recognised in commands, build output and records."""

import time
import unittest

from scripts.experience.credential_text import WITHHELD, shows_credential, withhold_lines

VALUE = "hunter" + "2"


class CredentialTextTests(unittest.TestCase):
    def test_credentials_are_recognised(self):
        for text in ("DB_PASSWORD={0}", "AWS_SECRET_ACCESS_KEY={0}", "NPM_TOKEN={0}", "storePassword={0}", "keyPassword: {0}",
                     "KEYSTORE_PWD={0}", "https://me:{0}@example.org/x", "-storepass {0}", "--pass {0}", "--basic-auth me:{0}",
                     "sshpass -p '{0}'", "docker login -u me -p {0}", "curl -u me:{0} x", "auth: {0}", "password:\n  {0}",
                     "{{\"apiKey\": \"{0}\"}}",
                     "PASSWORD_PROD={0}", "tokenValue: {0}", "--pwd {0}", "--proxy-user me:{0}", "encryptionKey={0}",
                     "KEY_PASSPHRASE={0}", "passcode: {0}", "credentials={0}", "sshpass -p {0} ssh me", "--session-token {0}", "authToken {0}", "secrettoken={0}", "['x', '-storepass', '{0}']",
                     '["--password", "{0}"]', "['--api-key', '{0}']", "Unexpected token = {0}", "Unexpected token 'hunter', '{0}' password: x", "Unexpected token -{0}",
                     "Unexpected token '}}' token: {0}", "[keytool, -storepass, {0}]", "Command [sh, --api-key, {0}] failed",
                     "[docker, login, -p, {0}]", "['docker', 'login', '-u', 'me', '-p', '{0}']", "[sshpass, -p, {0}, ssh]",
                     "[curl, -u, admin:{0}]", '["curl", "--user", "admin:{0}"]', "['--password', {0}]", "[sh, '--api-key', {0}]",
                     # YAML and compose files quote the value alone.
                     'command: [redis-server, --requirepass, "{0}"]', "[--password, '{0}']", '[keytool, -storepass, "{0}"]', "[--token, '{0}']",
                     "['sshpass', '-p{0}', 'ssh']", "[docker, login, -p{0}]", "['curl', '-uadmin:{0}']", "['curl', '--user=admin:{0}']",
                     "[curl, --proxy-user=admin:{0}]", "['curl', '--proxy-user=admin:{0}']", "[curl, -u=admin:{0}]"):
            with self.subTest(text=text):
                self.assertTrue(shows_credential("line\n" + text.format(VALUE) + "\nline"))
        self.assertTrue(shows_credential("x gh" + "p_0123456789abcdef"))
        # A password can start with digits, or be nothing else.
        for text in ("MYSQL_PWD=" + "2024-Summer! node x", "DB_PASS=42.x node x", "DB_PASS=1234 node x", "DB_PASS: 1234", "Unexpected token 'hunter'", "pass: " + "2024-Summer!"):
            with self.subTest(text=text):
                self.assertTrue(shows_credential(text))

    def test_ordinary_text_stays_visible(self):
        for text in ("Tests pass: 12, fail: 1", "docker run -v $PWD:/work -u 1000:1000 -p 80:80 image", "Unresolved reference: passwordHint\nBUILD FAILED",
                     "vite --no-auth --watch",
                     "jest --passWithNoTests src", "npm run pass through", "npm run auth server", "author.js: x", "tsc -u a",
                     "maestro test flows/login.yaml -p android", "npm run login:dev -- -p 80", "auth: 3 passed",
                     "SyntaxError: Unexpected token '}'", "Unexpected token } in JSON at position 3", "app.js: Unexpected token (3:10)",
                     "SyntaxError: Unexpected token 'export'", "the secretary called", "Tokenizer x", '["password", "username"]',
                     "['--no-auth', '--watch']", "[vite, --no-auth, --watch]", "[build, --token-file]",
                     "[vite, --no-auth, src/app.ts]", "[gradle, --no-token, assembleDebug]", "Options: --verbose, --no-auth, and --watch",
                     "['vite', '--skip-auth', 'src/app.ts']", "vite --no-auth src/app.ts", "[docker, run, -u, 1000:1000, -p, 80:80, image]",
                     "['docker', 'run', '-u', '1000:1000']", "['docker', 'run', '-u1000:1000']", "[curl, --user-agent, test:1]", "[--password, '']", "['--password', '--force']", "[--password, '--force']",
                     "[maestro, test, login.yaml, -p, android]", "[curl, -u]",
                     'Unknown option "--password", did you mean --passive?',
                     "BUILD FAILED in 3s", "pwd && ls", "npm run login && serve -s -l 80", "http://localhost:8081/x@2x.png"):
            with self.subTest(text=text):
                self.assertFalse(shows_credential(text))

    def test_only_the_lines_with_a_credential_are_withheld(self):
        for before, hidden in (("DB_PASSWORD={0}", 1), ("password:\n  {0}", 2), ("password\n{0}", 2), ("x token: password:\n{0}", 2), ("x token: a password\n{0}", 2),
                               ("DB_PASSWORD=\\\n{0}", 2), ("password: |\n  {0}", 2), ("password\n=\n{0}", 3)):
            with self.subTest(text=before):
                self.assertEqual(withhold_lines("first\n" + before.format(VALUE) + "\nlast\n").split("\n"),
                                 ["first", *[WITHHELD] * hidden, "last", ""])
        self.assertEqual(withhold_lines("password:\n\n" + VALUE + "\nlast"), f"{WITHHELD}\n\n{WITHHELD}\nlast")
        self.assertEqual(withhold_lines("first\ntoken: " + VALUE), f"first\n{WITHHELD}")
        self.assertEqual(withhold_lines("DB_PASS:\n" + " " * 20 + VALUE + "\nlast"), f"{WITHHELD}\n{WITHHELD}\nlast")
        self.assertTrue(shows_credential("DB_PASS:\n" + " " * 20 + VALUE) and shows_credential("dbPassword:\n" + " " * 20 + VALUE))
        for text in ("", "\n\n", "one\n"):
            self.assertEqual(withhold_lines(text), text)
        begin, end = ("-----" + mark + " RSA PRIVATE KEY-----" for mark in ("BEGIN", "END"))
        for text, wanted in ((f"a\n{begin}\nMIIE\n{end}\nb", ["a", *[WITHHELD] * 3, "b"]), (f"a\n{begin}\nMIIE", ["a", *[WITHHELD] * 2]),
                             (f"MIIE\n{end}\nb", [WITHHELD, WITHHELD, "b"])):
            self.assertEqual(withhold_lines(text).split("\n"), wanted)

    def test_long_text_is_searched_quickly(self):
        started = time.process_time()
        for part in ("auth", "token-", "://a:", "-u a:", "password\n", "--pass", "login -", "login ", " -", "- ", "unexpected token "):
            shows_credential(part * (200_000 // len(part)))
        withhold_lines("password:\n" * 800)
        self.assertLess(time.process_time() - started, 5)
