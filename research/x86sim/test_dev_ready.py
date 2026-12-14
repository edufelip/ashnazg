import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

import trial


def response(body='{"status":"UP"}', status=200, elapsed=.15, dns=.02, rc=0):
    return CompletedProcess([], rc, f"{body}\n{status} {dns} {elapsed}", "")


class DevReadyTests(unittest.TestCase):
    def test_waits_for_fast_success_and_never_exposes_body(self):
        with patch("trial.subprocess.run", side_effect=[
                response(rc=28), response(status=503), response('{"status":"DOWN"}'),
                response(elapsed=5.2, dns=5), response('{"status":"UP","secret":"hidden"}')
        ]) as run, patch("trial.time.sleep"):
            attempts = trial.wait_for_dev_api(lambda: None)
        self.assertEqual(len(attempts), 5)
        self.assertEqual(attempts[-1]["dns_s"], .02)
        self.assertTrue(attempts[-1]["ready"])
        self.assertFalse(any(r["ready"] for r in attempts[:-1]))
        self.assertNotIn("hidden", json.dumps(attempts))
        cmd = run.call_args.args[0]
        self.assertIn("https://api.dev.guiabrecho.com.br/actuator/health", cmd)
        self.assertNotIn("--location", cmd)
        self.assertNotIn("--insecure", cmd)

    def test_deadline_is_bounded(self):
        with patch("trial.subprocess.run", return_value=response(rc=28)), \
                patch("trial.time.sleep"), patch("trial.time.monotonic", side_effect=[0, 1, 90, 91]), \
                self.assertRaises(TimeoutError):
            trial.wait_for_dev_api(lambda: None)

    def test_prelaunch_failure_prevents_app_launch_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as folder, patch("builtins.print"):
            t = trial.Trial(Path(folder))
            flow = {"name": "ios-linux-sim-guest-smoke", "steps": []}
            with patch.object(t, "command", return_value="{}"), patch("trial.check_host"), \
                    patch.object(t, "boot"), patch.object(t, "install"), patch.object(t, "cleanup") as cleanup, \
                    patch.object(t, "launch") as launch, patch("trial.wait_for_dev_api", side_effect=TimeoutError), \
                    self.assertRaises(TimeoutError):
                t.run(Path("Meer.app"), "com.edufelip.meer.dev", flow)
            cleanup.assert_called_once()
            launch.assert_not_called()
            self.assertEqual(t.report["result"], "failed")

    def test_config_probe_requires_fast_200_from_dev_before_capture(self):
        with patch("trial.subprocess.run", side_effect=[
                response(status=401), response('{"environment":"PROD"}'),
                response('{"environment":"DEV"}', elapsed=2),
                response('{"environment":"DEV","private":"not retained"}')
        ]) as run, patch("trial.time.sleep"):
            probes = trial.wait_for_dev_api(lambda: None, config=True)
        self.assertEqual([p["ready"] for p in probes], [False, False, False, True])
        self.assertNotIn("private", json.dumps(probes))
        self.assertIn("X-Push-Environment: DEV", run.call_args.args[0])
        self.assertEqual(run.call_args.args[0][-1], "https://api.dev.guiabrecho.com.br/mobile/config")
