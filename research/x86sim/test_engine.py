import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import session
from trial import Trial, check_host


HERE = Path(__file__).resolve().parent
CLI = HERE.parents[1] / "target/debug/ashnazg"
FAILURE = "Darling user namespace preflight failed"
DARLING_ID = "0123456789abcdef"
PROBES = ["-r -m true", "-r -m -p -f --mount-proc true"]


class EngineCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fixture = Path(temp.name)
        self.root = self.fixture / "trial"
        self.root.mkdir(mode=0o700)
        self.opt = self.fixture / "opt"
        self.opt.mkdir()
        self.helper = self.fixture / "helpers"
        self.local = self.root / "home/.local/bin"
        self.engine = self.fixture / "engine"
        # Redirect fixed host paths only in the fixture copy.
        source = (HERE / "engine").read_text()
        self.script(self.engine, source.replace(
            "/usr/local/libexec/ashnazg-x86sim", str(self.helper)
        ).replace("-d /opt", f'-d "{self.opt}"'))
        self.launcher_log = self.fixture / "launcher"
        self.probe_log = self.fixture / "probes"
        self.fail_at = self.fixture / "fail-at"
        self.hang = self.fixture / "hang"
        self.id_path = Path("release/squashfs-root/usr/share/x86sim/DARLING_ID")
        self.id_file = self.root / self.id_path
        self.id_file.parent.mkdir(parents=True)
        self.id_file.write_text(DARLING_ID + "\n")
        self.matches_log = self.fixture / "matches"
        for location in (self.helper, self.local):
            self.script(location / "unshare", f"""#!/bin/bash
if [[ ${{1:-}} == --matches ]]; then
    printf '%s|%s\\n' "$2" "$3" >> "{self.matches_log}"
    [[ $0 == "{self.helper / 'unshare'}" && $# == 3 &&
        $2 == "{self.root / 'state/cache/x86sim'}" && $3 == "{DARLING_ID}" ]] || exit 2
    exit 0
fi
printf '%s|%s|%s\\n' "$0" "$PATH" "$*" >> "{self.probe_log}"
printf 'probe stdout\\n'
printf 'probe stderr\\n' >&2
if [[ -f "{self.hang}" ]]; then
    trap '' TERM
    /usr/bin/sleep 30
fi
if [[ -f "{self.fail_at}" && "$*" == "$(<"{self.fail_at}")" ]]; then
    exit 42
fi
""")
        self.script(self.root / "release/squashfs-root/AppRun", f"""#!/bin/bash
printf '%s|%s\\n' "$PATH" "$*" >> "{self.launcher_log}"
printf 'AppRun delegated\\n'
""")
        self.env = dict(os.environ, X86SIM_TRIAL_ROOT=str(self.root),
                        XDG_RUNTIME_DIR=str(self.root), ASHNAZG_X86SIM_HOME=str(self.fixture),
                        ASHNAZG_X86SIM_DNS_CACHE="0")

    def script(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(0o700)

    def run_check(self, *args, command=None):
        if command is None:
            command = (self.engine, "check")
        return subprocess.run([*command, *args], env=self.env, capture_output=True,
                              text=True, timeout=20)

    def assert_probes(self, location, path, args):
        self.assertEqual(self.probe_log.read_text().splitlines(), [
            f"{location / 'unshare'}|{path}|{probe}" for probe in args
        ])

    def test_success_delegates_json_with_helper_first(self):
        result = self.run_check("--json")
        path = f"{self.helper}:{self.local}:/usr/bin:/bin"
        self.assert_probes(self.helper, path, PROBES)
        self.assertEqual(self.launcher_log.read_text(), f"{path}|check --json\n")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "AppRun delegated\n", ""))

    def test_non_executable_helper_falls_back_to_private_home(self):
        (self.helper / "unshare").chmod(0o600)
        result = self.run_check()
        path = f"{self.local}:/usr/bin:/bin"
        self.assert_probes(self.local, path, PROBES)
        self.assertEqual(self.launcher_log.read_text(), f"{path}|check\n")
        self.assertEqual(result.returncode, 0)

    def test_mismatched_cache_or_id_falls_back_and_reports_stock_failure(self):
        other_root = self.fixture / "other-trial"
        other_root.mkdir(mode=0o700)
        other_id_file = other_root / self.id_path
        other_id_file.parent.mkdir(parents=True)
        other_id_file.write_text(DARLING_ID)
        other_local = other_root / "home/.local/bin"
        self.script(other_local / "unshare", (self.local / "unshare").read_text())
        other_id = "fedcba9876543210"
        self.id_file.write_text(other_id)
        self.fail_at.write_text(PROBES[0])

        for root, local, darling_id in (
            (self.root, self.local, other_id),
            (other_root, other_local, DARLING_ID),
        ):
            with self.subTest(root=root, darling_id=darling_id), \
                    patch.dict(self.env, X86SIM_TRIAL_ROOT=str(root)):
                self.probe_log.unlink(missing_ok=True)
                self.matches_log.unlink(missing_ok=True)
                result = self.run_check()
                self.assertEqual(self.matches_log.read_text(),
                                 f"{root / 'state/cache/x86sim'}|{darling_id}\n")
                self.assert_probes(local, f"{local}:/usr/bin:/bin", PROBES[:1])
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (1, "", FAILURE + "\n"))
                self.assertFalse(self.launcher_log.exists())

    def test_missing_or_invalid_id_falls_back_without_consulting_helper(self):
        self.id_file.unlink()
        for darling_id in (None, "0123456789ABCDEF"):
            with self.subTest(darling_id=darling_id):
                if darling_id is not None:
                    self.id_file.write_text(darling_id)
                self.probe_log.unlink(missing_ok=True)
                result = self.run_check()
                self.assertEqual(result.returncode, 0)
                self.assert_probes(self.local, f"{self.local}:/usr/bin:/bin", PROBES)
                self.assertFalse(self.matches_log.exists())

    def test_first_probe_failure_stops_human_check(self):
        self.fail_at.write_text(PROBES[0])
        result = self.run_check()
        path = f"{self.helper}:{self.local}:/usr/bin:/bin"
        self.assert_probes(self.helper, path, PROBES[:1])
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", FAILURE + "\n"))
        self.assertFalse(self.launcher_log.exists())

    def test_second_probe_failure_returns_json_and_maps_to_trial_error(self):
        self.fail_at.write_text(PROBES[1])
        result = self.run_check("--json")
        path = f"{self.helper}:{self.local}:/usr/bin:/bin"
        self.assert_probes(self.helper, path, PROBES)
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        report = json.loads(result.stdout)
        self.assertEqual(report, {"schema": 1, "ready": False, "checks": [
            {"name": "Darling user namespace", "level": "fail"}
        ]})
        with self.assertRaisesRegex(RuntimeError, f"^{FAILURE}$"):
            check_host(report)
        self.assertFalse(self.launcher_log.exists())

    def test_hung_probe_is_killed_without_raw_output(self):
        self.hang.touch()
        result = self.run_check()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", FAILURE + "\n"))
        self.assertFalse(self.launcher_log.exists())

    def test_missing_opt_fails_before_probes(self):
        self.opt.rmdir()
        result = self.run_check()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", FAILURE + "\n"))
        self.assertFalse(self.probe_log.exists())
        self.assertFalse(self.launcher_log.exists())

    def test_trial_and_session_stop_before_device_creation(self):
        self.fail_at.write_text(PROBES[0])
        with patch.dict(os.environ, self.env), patch("trial.ENGINE", self.engine), \
                patch.object(Trial, "sample"), patch("builtins.print"):
            trial = Trial(self.root)
            with self.assertRaisesRegex(RuntimeError, f"^{FAILURE}$"):
                trial.run(None, "example.app")
            with self.assertRaisesRegex(RuntimeError, f"^{FAILURE}$"):
                session.start(self.root, None)
        self.assertFalse(self.launcher_log.exists())
        self.assertFalse((self.root / "interactive.json").exists())

    @unittest.skipUnless(CLI.is_file(), "requires a locally built debug CLI")
    def test_cli_check_delegates_only_after_probes_pass(self):
        command = (CLI, "x86sim", "check")
        self.fail_at.write_text(PROBES[1])
        result = self.run_check(command=command)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", FAILURE + "\n"))
        self.assertFalse(self.launcher_log.exists())
        self.fail_at.unlink()
        result = self.run_check(command=command)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "AppRun delegated\n", ""))
        self.assertTrue(self.launcher_log.exists())
