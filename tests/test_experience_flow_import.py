"""O06: a foreign flow is imported whole, or not at all."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.experience.flow_import import evaluate, load_request, render_text, save_flow
from scripts.experience.replay import export_maestro
from scripts.flow_spec import parse_flow, resolve_flow

ROOT = Path(__file__).resolve().parents[1]
FLOWS = ROOT / "examples" / "flows"
MAESTRO, AGENT_DEVICE = "2.14.0", "0.22.13"
ABSENCE = "absence_is_weaker"


def maestro(source, **extra):
    return evaluate({"schema": 1, "format": "maestro-yaml", "version": MAESTRO,
                     "case_id": "import.case", "source": source, **extra})


def body(steps, **extra):
    return maestro("appId: org.example.notes\n---\n" + steps, **extra)


def agent_device(source, **extra):
    return evaluate({"schema": 1, "format": "agent-device-ad", "version": AGENT_DEVICE,
                     "case_id": "import.case", "source": source, **extra})


def reasons(report):
    return [(item["line"], item["reason"]) for item in report["losses"]]


class ContractTests(unittest.TestCase):
    def test_worked_example(self):
        example = {"given": {"steps": ["tap_id", "assert_visible", "unknown_script"]},
                   "expect": {"unsupported_indices": [2], "runnable": False}}
        yaml = {"tap_id": '- tapOn:\n    id: "open"\n',
                "assert_visible": '- assertVisible:\n    id: "ready"\n',
                "unknown_script": "- runScript: later.js\n"}
        names = example["given"]["steps"]
        report = body("".join(yaml[name] for name in names))
        for field, expected in example["expect"].items():
            self.assertEqual(report[field], expected)
        self.assertIsNone(report["flow"])
        self.assertEqual(report["outcome"], "blocked")

        supported = body("".join(yaml[name] for name in names[:2]))
        self.assertTrue(supported["runnable"])
        self.assertEqual([step["op"] for step in supported["flow"]["steps"]], ["tap", "assert_visible"])
        self.assertEqual(supported["live_execution"], "not_performed")

    def test_script_between_valid_taps_blocks_everything_and_keeps_the_preview(self):
        report = evaluate(load_request(FLOWS / "flow-import-blocked.yaml", source_format="maestro-yaml",
                                       version=MAESTRO, case_id="parcels.blocked"))
        self.assertFalse(report["runnable"])
        self.assertIsNone(report["flow"])
        self.assertEqual(report["unsupported_indices"], [1, 3])
        self.assertEqual(reasons(report), [(5, "unsupported_command"), (8, "unsupported_command")])
        self.assertEqual([(row["index"], row["line"], row["command"], row["status"]) for row in report["preview"]],
                         [(0, 3, "tapOn", "supported"), (1, 5, "runScript", "unsupported"),
                          (2, 6, "tapOn", "supported"), (3, 8, "extendedWaitUntil", "unsupported"),
                          (4, 12, "assertVisible", "supported")])
        shown = {line["line"]: line["text"] for row in report["preview"] for line in row["lines"]}
        source = (FLOWS / "flow-import-blocked.yaml").read_text().splitlines()
        self.assertEqual(shown, {number: text for number, text in enumerate(source, 1) if number > 2})
        text = render_text(report)
        self.assertIn("BLOCKED", text)
        for number, line in shown.items():
            self.assertIn(f"{number:>4}  {line}", text)

    def test_supported_output_equals_a_hand_written_flow(self):
        report = evaluate(load_request(FLOWS / "flow-import-maestro.yaml", source_format="maestro-yaml",
                                       version=MAESTRO, case_id="parcels.add"))
        expected = json.loads((FLOWS / "flow-import-maestro.expected.json").read_text())
        self.assertEqual(report["losses"], [])
        self.assertEqual(report["package_id"], "org.example.parcels")
        for platform in ("android", "ios"):
            self.assertEqual(resolve_flow(parse_flow(report["flow"]), platform),
                             resolve_flow(parse_flow(expected), platform))
        # The tap and the typed text are one step, and both source lines say so.
        self.assertEqual([row["step_ids"] for row in report["preview"][2:4]], [["step-003"], ["step-003"]])
        self.assertEqual(next(row for row in report["source_map"] if row["step_id"] == "step-003")["lines"], [8, 10])

    def test_two_fresh_runs_agree_without_network_devices_or_writes(self):
        original = (FLOWS / "flow-import-maestro.yaml").read_bytes()
        reports = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "flow.yaml"
                path.write_bytes(original)
                with patch("socket.socket", side_effect=AssertionError), \
                        patch("subprocess.Popen", side_effect=AssertionError):
                    request = load_request(path, source_format="maestro-yaml", version=MAESTRO, case_id="twice")
                    before = copy.deepcopy(request)
                    reports.append(evaluate(request))
                self.assertEqual(request, before)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual([item.name for item in Path(directory).iterdir()], ["flow.yaml"])
        self.assertEqual(reports[0], reports[1])

    def test_requests_are_strict(self):
        good = {"schema": 1, "format": "maestro-yaml", "version": MAESTRO, "case_id": "x", "source": "a"}
        for change in ({"schema": True}, {"schema": 2}, {"format": "yaml"}, {"case_id": "no spaces"},
                       {"source": b"a"}, {"source": "x" * (256 * 1024 + 1)}, {"source": "\n" * 5000},
                       {"accept": ["everything"]}, {"accept": ABSENCE}, {"extra": 1}, {"version": 2.14}):
            with self.subTest(change=str(change)[:60]), self.assertRaises(ValueError):
                evaluate({**good, **change})
        with self.assertRaises(ValueError):
            evaluate([])

    def test_an_unverified_source_version_blocks(self):
        for version in ("2.13.0", "latest"):
            report = body("- tapOn:\n    id: a\n", version=version)
            self.assertFalse(report["runnable"])
            self.assertEqual(reasons(report), [(None, "unverified_version")])
            self.assertEqual(len(report["preview"]), 1)


class RoundTripTests(unittest.TestCase):
    def assertRoundTrip(self, flow, *, accept=()):
        for platform in ("android", "ios"):
            exported = export_maestro(flow, platform=platform, package_id="org.example.round")
            report = maestro(exported, accept=list(accept))
            self.assertEqual(report["losses"], [])
            self.assertEqual(export_maestro(report["flow"], platform=platform, package_id=report["package_id"]),
                             exported)
            def meaning(value):
                return [(step.op, step.target, step.fields.get("value"), step.fields.get("equals"))
                        for step in resolve_flow(parse_flow(value), platform).steps]
            self.assertEqual(meaning(report["flow"]), meaning(flow))

    def test_checked_in_flows_survive_export_and_import(self):
        names = ["fixture-counter", "guest-home"]
        for name in names:
            with self.subTest(name=name):
                self.assertRoundTrip(json.loads((FLOWS / f"{name}.json").read_text()))

    def test_every_exportable_operation_survives(self):
        self.assertRoundTrip({
            "schema": 1, "case_id": "all.operations",
            "requires": ["ui.tree", "ui.tap", "ui.text", "ui.screenshot"],
            "steps": [
                {"id": "a", "op": "tap", "target": {"testId": "org.example.round:id/open"}},
                {"id": "b", "op": "tap", "target": {"testId": "field"}},
                {"id": "c", "op": "text", "target": {"testId": "field"}, "value": "caf\u00e9: 5 # \"two\" \U0001f600"},
                {"id": "d", "op": "text", "target": {"text": "Full name"}, "value": "true"},
                {"id": "e", "op": "assert_text", "target": {"testId": "total"}, "equals": "Count: 2"},
                {"id": "f", "op": "assert_absent", "target": {"testId": "spinner"}},
                {"id": "g", "op": "assert_visible", "target": {"text": "All done"}},
                {"id": "h", "op": "screenshot"}, {"id": "i", "op": "screenshot", "name": "last page"}]},
            accept=[ABSENCE])


class MaestroSemanticsTests(unittest.TestCase):
    def test_absence_needs_an_explicit_acceptance(self):
        steps = '- assertNotVisible:\n    id: "spinner"\n'
        blocked = body(steps)
        self.assertEqual(reasons(blocked), [(3, ABSENCE)])
        accepted = body(steps, accept=[ABSENCE])
        self.assertEqual(accepted["flow"]["steps"][0]["op"], "assert_absent")
        self.assertEqual(accepted["accepted"], [ABSENCE])
        self.assertIn(ABSENCE, accepted["preview"][0]["differences"])
        # An acceptance that nothing used is not reported as if it had been.
        self.assertEqual(body("- tapOn:\n    id: a\n", accept=[ABSENCE])["accepted"], [])

    def test_regular_expressions_are_never_read_as_literals(self):
        for value in (".*Save.*", "Save.", "...", "Item.+", "Total (3)", "a|b", "^Save", "Save$", "What?",
                      "[x]", "a{2}", r"Total: \\$5", "a..b"):
            for step in (f'- tapOn: "{value}"\n', f'- assertVisible:\n    id: "{value}"\n'):
                with self.subTest(step=step):
                    self.assertEqual(reasons(body(step)), [(3, "regex_selector")])
        for value in ("dev.example:id/open", "home.feed", "Count: 0", "Save, then exit!"):
            with self.subTest(value=value):
                self.assertTrue(body(f'- tapOn: "{value}"\n')["runnable"])

    def test_options_and_combined_selectors_block(self):
        cases = {"optional: true": "optional", "index: 0": "index", 'point: "50%,50%"': "point",
                 "retryTapIfNoChange: true": "retryTapIfNoChange", "enabled: true": "enabled",
                 "repeat: 2": "repeat", "label: hint": "label"}
        for option, name in cases.items():
            with self.subTest(option=option):
                report = body(f"- tapOn:\n    id: a\n    {option}\n")
                self.assertEqual(reasons(report), [(3, "unsupported_option")])
                self.assertEqual(report["losses"][0]["option"], name)
        for command in ("tapOn", "assertNotVisible"):
            report = body(f"- {command}:\n    id: a\n    text: b\n", accept=[ABSENCE])
            self.assertEqual(reasons(report), [(3, "combined_selector")])

    def test_other_commands_block(self):
        for step in ("- launchApp", "- launchApp:\n    clearState: true", "- evalScript: ${output.x = 1}",
                     "- runFlow: other.yaml", "- runFlow:\n    when:\n      visible: A\n    commands:\n      - tapOn: B",
                     "- waitForAnimationToEnd", "- repeat:\n    times: 2\n    commands:\n      - tapOn: B",
                     "- back", "- swipe:\n    direction: LEFT", "- madeUpCommand: 1"):
            with self.subTest(step=step):
                report = body(f"- tapOn: A\n{step}\n- assertVisible: C\n")
                self.assertEqual(reasons(report), [(4, "unsupported_command")])
                self.assertIsNone(report["flow"])
                self.assertEqual(len(report["preview"]), 3)
                self.assertEqual(len(report["preview"][1]["lines"]), step.count("\n") + 1)

    def test_interpolation_blocks_in_values_selectors_and_the_app_id(self):
        self.assertEqual(reasons(body("- tapOn: ${NAME}\n")), [(3, "interpolation")])
        self.assertEqual(reasons(body('- tapOn:\n    id: "row-${N}"\n')), [(3, "interpolation")])
        self.assertEqual(reasons(body('- tapOn: A\n- inputText: "${USER}"\n')), [(4, "interpolation")])
        self.assertEqual(reasons(maestro("appId: ${APP}\n---\n- tapOn: A\n")), [(1, "interpolation")])

    def test_typing_needs_the_tap_that_names_its_field(self):
        self.assertEqual(reasons(body('- inputText: "x"\n')), [(3, "no_known_target")])
        report = body('- tapOn: A\n- assertVisible: B\n- inputText: "x"\n')
        self.assertEqual(reasons(report), [(5, "no_known_target")])
        report = body('- tapOn: A\n- inputText: "x"\n- inputText: "y"\n')
        self.assertEqual(reasons(report), [(5, "no_known_target")])

    def test_yaml_outside_the_subset_blocks_and_stays_visible(self):
        cases = {
            "- tapOn: &a Save": "yaml_anchor", "- tapOn: *a": "yaml_alias", "- tapOn: !!str Save": "yaml_tag",
            "- tapOn: |\n    Save": "yaml_block_scalar", "- inputText: >-\n    Save": "yaml_block_scalar",
            "- tapOn: {id: save}": "yaml_flow_collection", "- tapOn: [a]": "yaml_flow_collection",
            "- tapOn:\n    id: a\n    id: b": "yaml_duplicate_key",
            "- tapOn:\n    <<: *a": "yaml_syntax", "- tapOn:\n    below:\n      id: a": "unsupported_option",
            "- tapOn:\n    id:": "yaml_nested_value",
            "- tapOn:\n  id: a": "yaml_syntax", "- tapOn: Save\n  label: x": "yaml_syntax",
            "- tapOn:\n    id: a\n   text: b": "yaml_syntax", "- tapOn:\n    id: a\n      b": "yaml_syntax",
            '- tapOn: "Save': "yaml_syntax", '- tapOn: "Save" now': "yaml_syntax", "- tapOn: 'it''s' x": "yaml_syntax",
            "- tapOn: 'Save": "yaml_syntax", "- inputText:\n    text: a": "unsupported_option",
            "- takeScreenshot:\n    path: a": "unsupported_option",
            '- tapOn: "\\x41"': "yaml_syntax", "- tapOn: a: b": "yaml_syntax", "- tapOn:": "yaml_syntax",
            "- tapOn:\n\tid: a": "yaml_syntax",
            "- tapOn: 123": "yaml_ambiguous_scalar", "- tapOn: yes": "yaml_ambiguous_scalar",
            "- tapOn: ~": "yaml_ambiguous_scalar", "- tapOn: 2026-12-24": "yaml_ambiguous_scalar",
            "- tapOn: 0x1F": "yaml_ambiguous_scalar", "- tapOn: Null": "yaml_ambiguous_scalar", "- tapOn: <<": "yaml_ambiguous_scalar",
            '- "tapOn": Save': "yaml_syntax", "-": "yaml_syntax", "- - tapOn: a": "yaml_syntax",
            '- tapOn: "a\\u0007"': "control_character", "- tapOn: a\u202eb": "control_character",
            '- tapOn: "\\ud83d"': "control_character", "- tapOn: a\x85b": "control_character",
        }
        for step, reason in cases.items():
            with self.subTest(step=step):
                report = body(f"- tapOn: First\n{step}\n- assertVisible: Last\n")
                self.assertIn((4, reason), reasons(report))
                self.assertIsNone(report["flow"])
                self.assertEqual({row["line"] for row in report["preview"]}, {3, 4, 5 + step.count("\n")})

    def test_documents_and_headers(self):
        step = "- tapOn: A\n"
        cases = {
            step: [(None, "missing_header")],
            "appId: a.b\n" + step: [(None, "missing_header")],
            "---\n" + step: [(None, "missing_app_id")],
            "---\nappId: a.b\n---\n" + step: [(2, "unexpected_text"), (3, "multiple_documents"), (None, "missing_app_id")],
            "appId: a.b\n---\n" + step + "---\n" + step: [(4, "multiple_documents")],
            "appId: a.b\n---\n" + step + "...\n": [(4, "multiple_documents")],
            "appId: a.b\n--- # x\n" + step: [(2, "unsupported_header"), (None, "missing_header")],
            "%YAML 1.2\nappId: a.b\n---\n" + step: [(1, "unsupported_header")],
            "appId: a.b\nappId: c.d\n---\n" + step: [(2, "yaml_duplicate_key")],
            "appId: a.b\nname: Trip\n---\n" + step: [(2, "unsupported_header")],
            "appId: a.b\nonFlowStart:\n  - runScript: x.js\n---\n" + step: [(2, "unsupported_header"),
                                                                           (3, "unsupported_header")],
            "appId: a b\n---\n" + step: [(1, "invalid_app_id")],
            "appId: a.b\n---\n": [(None, "no_steps")],
            "appId: a.b\n---\n" + step + "stray\n": [(4, "unexpected_text")],
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                report = maestro(source)
                self.assertEqual(sorted(reasons(report), key=str), sorted(expected, key=str))
                self.assertFalse(report["runnable"])
                self.assertIsNone(report["flow"])
        self.assertTrue(maestro("appId: a.b\r\n---\r\n- tapOn: A\r\n")["runnable"])
        with self.assertRaises(ValueError):
            maestro("\ufeffappId: a.b\n---\n- tapOn: A\n")

    def test_comments_do_not_hide_or_change_steps(self):
        report = body("# first\n- tapOn: Save # why\n\n    # inside\n- assertVisible:   # note\n    # gap\n"
                      "    id: 'a#b' # tail\n")
        self.assertEqual(report["losses"], [])
        self.assertEqual([step["target"] for step in report["flow"]["steps"]], [{"text": "Save"}, {"testId": "a#b"}])

    def test_a_line_break_that_only_yaml_sees_cannot_hide_a_step(self):
        for mark in ("\r", "\x85", "\u2028", "\u2029"):
            for source, line in ((f"appId: a.b\n---\n- tapOn: Go\n# note{mark}- runScript: evil.js\n- assertVisible: One\n", 4),
                                 (f"appId: a.b\n---\n- tapOn: Go # note{mark}- runScript: evil.js\n", 3),
                                 (f"appId: a.b # c{mark}onFlowStart:{mark}  - runScript: evil.js\n---\n- tapOn: Go\n", 1),
                                 (f"# top{mark}env: x\nappId: a.b\n---\n- tapOn: Go\n", 1)):
                with self.subTest(mark=mark, source=source):
                    report = maestro(source)
                    self.assertIn((line, "hidden_line_break"), reasons(report))
                    self.assertIsNone(report["flow"])
                    self.assertIn(f"line {line}: hidden_line_break", render_text(report))

    def test_a_comment_that_yaml_refuses_blocks_the_flow(self):
        for mark in ("\x0b", "\x0c", "\x00", "\x7f", "\ufffe"):
            for source, line in ((f"appId: a.b # c{mark}\n---\n- tapOn: Go\n", 1), (f"appId: a.b\n---\n- tapOn: Go\n  # n{mark}\n", 4)):
                with self.subTest(mark=mark, source=source):
                    self.assertIn((line, "control_character"), reasons(maestro(source)))
        for blank in ("\x0b", " \x0c ", "\t"):
            self.assertFalse(maestro(f"{blank}\nappId: a.b\n---\n- tapOn: Go\n")["runnable"], repr(blank))
        self.assertTrue(maestro("appId: a.b # \u00e9 \U0001f600\n---\n- tapOn: Go #\ttab\n")["runnable"])

    def test_screenshots_keep_a_plain_file_name(self):
        for name in ("a/b", "../a", "..", "a\\b"):
            report = body(f"- takeScreenshot: '{name}'\n")
            self.assertEqual(reasons(report), [(3, "unsupported_path")])

    def test_secrets_are_blocked_and_never_echoed(self):
        steps = ('- tapOn:\n    id: "password"\n- inputText: "hunter2"\n',
                 '- tapOn:\n    id: "loginPassword"\n    optional: true\n- hideKeyboard\n- inputText: hunter2\n',
                 '- tapOn: Note\n- inputText: "token hunter2"\n',
                 '- runScript:\n    env:\n      API_KEY: hunter2\n',
                 '- evalScript: ${output.secret = "hunter2"}\n',
                 '- runFlow:\n    file: login.yaml\n    env:\n      TEST_PASSWORD: hunter2\n',
                 '- runScript:\n    file: a.js\n    env:\n      MY_PRIVATE_KEY: hunter2\n',
                 '- launchApp:\n    arguments:\n      authToken: hunter2\n',
                 '- tapOn: Password\n- repeat:\n    commands:\n      - inputText: hunter2\n',
                 '- runFlow:\n    file: login.yaml\n    env:\n      E2E_PASS: hunter2\n',
                 '- runFlow:\n    file: login.yaml\n    env:\n      BASIC_AUTH: hunter2\n',
                 '- runFlow:\n    file: login.yaml\n    env:\n      E2E_PASS:\n        hunter2\n',
                 '- runScript:\n    env:\n      ENCRYPTION_KEY: hunter2\n', '- evalScript: keytool -storepass hunter2\n',
                 '- tapOn:\n    id: user_pass\n- inputText: hunter2\n', '- tapOn:\n    id: userPass\n- inputText: hunter2\n',
                 '- tapOn: Note\n- inputText: E2E_PASS=hunter2\n',
                 '- openLink: https://example.org/?access_token=hunter2\n', '- openLink: https://me:hunter2@example.org/\n',
                 # The name of a value says that it is secret.
                 *(f'- launchApp:\n    arguments:\n      {name}: "hunter2"\n' for name in ("pinCode", "otpCode", "userPin", "PINCODE", "cvc")),
                 '- launchApp:\n    arguments: {pinCode: "hunter2"}\n', '- runFlow:\n    file: a.yaml\n    env:\n      userPin: hunter2\n',
                 '- runScript:\n    file: a.js\n    env:\n      PINCODE: hunter2\n', '- openLink: app://login?userPin=hunter2\n',
                 '- evalScript: ${output.pin = "hunter2"}\n', '- evalScript: ${output["userPin"] = "hunter2"}\n',
                 '- evalScript: ${setPin("hunter2")}\n', '- evalScript: ${setpin("hunter2")}\n', '- evalScript: ${setMfa("hunter2")}\n',
                 # A step can move the focus to a password field in more ways than one tapOn.
                 *(f"{step}\n- inputText: hunter2\n" for step in (
                     "- runFlow:\n    commands:\n      - tapOn: password", "- repeat:\n    times: 1\n    commands:\n      - tapOn: password",
                     "- {tapOn: password}", '- "tapOn": password', "- tapOn : password", "- TapOn: password",
                     "- tapOn: password\n- pressKey: Backspace", '- tapOn: password\n- runFlow:\n    when:\n      visible: "Tap here"',
                     "- runFlow:\n    commands:\n      - tapOn: password\n      - inputText: x")),
                 '- tapOn: password\n- InputText: hunter2\n', '- tapOn: password\n- inputtext: hunter2\n')
        for step in steps:
            with self.subTest(step=step):
                report = body(step)
                self.assertFalse(report["runnable"])
                self.assertNotIn("hunter2", json.dumps(report) + render_text(report))
                self.assertIn("[redacted]", json.dumps(report))
        # An unsupported step stays readable when the word only names a control.
        for command in ("tapOn", "longPressOn", "scrollUntilVisible", "copyTextFrom"):
            text = render_text(body(f"- {command}:\n    text: Forgot password\n    index: 1\n"))
            self.assertIn("Forgot password", text)
        self.assertNotIn("8264", json.dumps(body("- tapOn:\n    text: Password 8264\n    index: 1\n")))
        header = maestro("appId: a.b\nenv:\n  PIN: hunter2\n---\n- tapOn: A\n")
        self.assertNotIn("hunter2", json.dumps(header))

    def test_a_credential_blocks_a_step_that_is_otherwise_supported(self):
        for step, line in (('- tapOn:\n    id: "password"\n- inputText: hunter2\n', 5),
                           ('- tapOn: Note\n- inputText: "my token"\n', 4),
                           ('- tapOn: userPass\n- inputText: hunter2\n', 4), ('- tapOn: AUTH\n- inputText: hunter2\n', 4),
                           *((f'- tapOn: {field}\n- inputText: "4821"\n', 4) for field in (
                               "pinInput", "otpInput", "cvvField", "pinCode", "userPin", "PINCode", "txtPIN", "OTPField", "pin_input", "CVV",
                               "pincode", "PINCODE", "otpcode", "OTPCODE", "otpinput", "cvvfield", "cardcvv", "userpin", "userpass", "loginpass",
                               "cvc", "cardCvc", "securityCode", "security_code", "verificationCode", "smsCode", "passfield", "mfa",
                               "confirmationCode", "Confirmation code", "activationCode", "backupCode", "authenticatorCode", "twoFactorCode",
                               "two-factor code", "verifyCode", "pinview", "otpview", "inputpin", "createpin", "verifypin", "mpin", "resetpin", "changepin",
                               "Authentication code", "authenticationCode", "confirmCode", "validationCode", "2-factor code", "2-step code",
                               "twoStepCode", "6-digit code", "emailCode", "signInCode", "resetCode", "unlockCode", "temporaryCode", "smsotp", "emailotp",
                               "mfaInput", "mfaField", "mfaAnswer", "totpInput", "totpField", "2faInput", "MFAInput", "mfainput", "TOTPINPUT", "mpinInput", "userpinField",
                               "loginpassInput", "smsotpInput", "userMfa", "enterTotp", "loginMfaInput", "userMFA", "enterTOTP")),
                           ('- tapOn: "Password" # hunter2\n', 3), ('- tapOn: Password 5000\n', 3),
                           ('- tapOn: Note\n- inputText: E2E_PASS=hunter2\n', 4),
                           ('- assertVisible: "ghp_0123456789abcdef"\n', 3)):
            with self.subTest(step=step):
                self.assertEqual(reasons(body(step)), [(line, "credential_like_value")])

    def test_ordinary_words_are_not_credentials(self):
        for text in ("Secretary problem", "Tokenizer", "Opinion", "Buy a bus pass", "Passenger list", "Author name"):
            with self.subTest(text=text):
                self.assertTrue(body(f"- tapOn: Note\n- inputText: {text}\n")["runnable"])
        for field in ("Passenger", "passenger", "Compass", "bypass", "Author", "AUTHOR", "Pinned", "spinInput", "SPINNER", "SPIN", "BYPASS", "Opinion",
                      "Shipping", "shippingcode", "Compassfield", "zipCode", "promoCode", "Footprint", "hotpink", "Codec", "Barcode",
                      "Overview", "shippingview", "Confirmation", "Backup name", "Champion", "campina", "inviteCode", "Digital code",
                      "Preset code", "Sign in", "Email", "NEWPASSENGER", "MYPINK", "simPineapple", "newPassenger"):
            with self.subTest(field=field):
                self.assertTrue(body(f"- tapOn: {field}\n- inputText: Ann\n")["runnable"])
        self.assertEqual(reasons(body("- tapOn:\n    id: secretKeyField\n- inputText: abc\n")), [(5, "credential_like_value")])
        # The step names a file or a page, not a value.
        for step in ("- runFlow: flows/auth/start.yaml", "- runFlow:\n    file: userPin.yaml", "- openLink: https://example.org/auth/callback"):
            with self.subTest(step=step):
                self.assertNotIn("[redacted]", render_text(body(step + "\n")))
        # A typed text moves no focus.
        self.assertIn("Ann", render_text(body("- tapOn: Note\n- inputText: tap here for a bus pass\n- inputText: Ann\n")))
        self.assertIn("Ann", render_text(body("- tapOn: Note\n- assertVisible: Tap for password\n- inputText: Ann\n")))
        # A timeout is not the value of a password.
        for line in ('wait id="password" 5000', "wait id=password 5000", 'wait id="login-password" 5000', 'wait id="tokenList" 5000',
                     "wait 'id=\"password\"' 5000"):
            with self.subTest(line=line):
                self.assertTrue(agent_device(line + "\n")["runnable"])
        self.assertEqual(reasons(agent_device("wait absent id=password 5000\n")), [(1, "absence_is_weaker")])

    def test_flow_limits_still_apply(self):
        report = body("- tapOn: A\n" * 257)
        self.assertEqual(reasons(report), [(None, "flow_contract")])
        self.assertEqual(reasons(body(f"- tapOn: {'a' * 257}\n")), [(3, "flow_contract")])


class AgentDeviceTests(unittest.TestCase):
    def test_subset_equals_a_hand_written_flow(self):
        report = evaluate(load_request(FLOWS / "flow-import-agent-device.ad", source_format="agent-device-ad",
                                       version=AGENT_DEVICE, case_id="queue.start"))
        expected = {"schema": 1, "case_id": "queue.start", "requires": ["ui.tree", "ui.tap", "ui.screenshot"], "steps": [
            {"id": "step-001", "op": "assert_visible", "target": {"testId": "queue-root"}, "timeout_ms": 5000},
            {"id": "step-002", "op": "tap", "target": {"testId": "queue-start"}, "timeout_ms": 1},
            {"id": "step-003", "op": "assert_visible", "target": {"testId": "queue-running"}, "timeout_ms": 8000},
            {"id": "step-004", "op": "screenshot", "name": "queue-running"}]}
        self.assertEqual(report["losses"], [])
        self.assertIsNone(report["package_id"])
        self.assertEqual(resolve_flow(parse_flow(report["flow"]), "android"),
                         resolve_flow(parse_flow(expected), "android"))

    def test_absence_needs_an_explicit_acceptance(self):
        line = "wait absent 'id=\"busy\"' 4000\n"
        self.assertEqual(reasons(agent_device(line)), [(1, ABSENCE)])
        step = agent_device(line, accept=[ABSENCE])["flow"]["steps"][0]
        self.assertEqual((step["op"], step["timeout_ms"]), ("assert_absent", 4000))

    def test_everything_else_blocks(self):
        cases = {
            "open org.example.app --relaunch": "unsupported_command", "close": "unsupported_command",
            "tap id=a": "unsupported_command", "is visible 'id=\"a\"'": "unsupported_command",
            "fill 'id=\"a\"' \"text\"": "unsupported_command", "type \"text\"": "unsupported_command",
            "wait 1500": "unsupported_wait", "wait stable 500 2000": "unsupported_wait",
            "wait text \"Welcome\" 2000": "unsupported_wait", "wait 'id=\"a\"'": "unsupported_wait",
            "wait 'id=\"a\"' 0": "unsupported_wait", "wait": "unsupported_wait",
            "wait 'id=\"a\"' 2000 --raw": "unsupported_option", "press id=a --count 2": "unsupported_option",
            "press 100 200": "unsupported_selector", "press @e12": "unsupported_selector",
            "press 'label=\"Go\"'": "unsupported_selector", "press \"Sign in\"": "unsupported_selector",
            "press 'id=\"a\" || label=\"b\"'": "unsupported_selector", "press 'id=\"a\" enabled'": "unsupported_selector",
            "press": "unsupported_selector", "press id=a id=b": "unsupported_selector",
            "press id=${A}": "interpolation", "press 'id=\"a\"": "script_syntax", "press it's": "script_syntax",
            "press \"id=\\x\"": "script_syntax", "press \"id=a\"b": "script_syntax", "press 'id=a'b": "script_syntax",
            "screenshot": "unsupported_path", "screenshot shots/a.png": "unsupported_path",
            "screenshot a.png --fullscreen": "unsupported_option", "wait 'id=\"a\"' 200000": "flow_contract",
            "env APP=a": "script_directive", "context platform=android retries=2": "script_directive",
            "# agent-device:target-v1 {\"id\":\"a\"}": "recorded_target_guard",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                report = agent_device(f"press id=first\n{line}\npress id=last\n")
                self.assertEqual(reasons(report), [(2, reason)])
                self.assertIsNone(report["flow"])
                self.assertIn(line.split()[0], render_text(report))

    def test_secrets_are_not_echoed(self):
        for script in ("press id=user_pass\ntype hunter2\n", "fill id=pass hunter2\n", "press id=password\ntype hunter2\n", "fill id=pin hunter2\n", "fill id=pwd hunter2\n",
                       "press id=loginPwd\ntype hunter2\n", "env PASSWORD=hunter2\npress id=a\n",
                       "find label \"Password\" fill \"hunter2\"\n", "open https://me:hunter2@example.org\n",
                       "fill id=password x\ntype hunter2\n", "find label \"Password\" fill \"x\"\ntype hunter2\n",
                       "open com.demo --pin hunter2\n", "open com.demo --user-pin=hunter2\n",
                       "open com.demo --userPin hunter2\n", "find label \"Password\"\ntype hunter2\n", "press id=pincode\ntype hunter2\n"):
            report = agent_device(script)
            self.assertFalse(report["runnable"])
            self.assertNotIn("hunter2", json.dumps(report) + render_text(report))


class FileTests(unittest.TestCase):
    def test_loading_is_bounded_and_rejects_links_and_bad_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "real.yaml").write_text("appId: a.b\n---\n- tapOn: A\n")
            (root / "link.yaml").symlink_to(root / "real.yaml")
            (root / "big.yaml").write_text("#" * (256 * 1024 + 1))
            (root / "latin.yaml").write_bytes(b"appId: \xff\n")
            for name in ("link.yaml", "big.yaml", "latin.yaml", "missing.yaml"):
                with self.subTest(name=name), self.assertRaises((OSError, ValueError)):
                    load_request(root / name, source_format="maestro-yaml", version=MAESTRO, case_id="x")

    def test_saving_is_explicit_refuses_existing_files_and_blocked_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "flow.json"
            with self.assertRaises(ValueError):
                save_flow(target, body("- runScript: a.js\n"))
            self.assertFalse(target.exists())
            report = body("- tapOn: A\n")
            save_flow(target, report)
            self.assertEqual(json.loads(target.read_text()), report["flow"])
            with self.assertRaises(FileExistsError):
                save_flow(target, report)


if __name__ == "__main__":
    unittest.main()
