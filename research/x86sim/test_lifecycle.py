import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from trial import defer_stop, end_command, load_flow


class LifecycleTests(unittest.TestCase):
    def test_missing_journey_cannot_pass_as_a_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flow"
            for text in ("null", "{}", "[]", '{"steps":[]}', '{"steps":[{"action":"unknown"}]}'):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    load_flow(path)

    def test_second_signal_deferred_until_cleanup(self):
        events = []
        with self.assertRaises(KeyboardInterrupt):
            with defer_stop():
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGINT)
                events.append("deleted")
        self.assertEqual(events, ["deleted"])

    def test_timeout_kills_owned_group_even_when_a_descendant_holds_pipes(self):
        with subprocess.Popen([sys.executable, "-c", "import os,time; os.fork(); print('up',flush=True); time.sleep(30)"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as p:
            self.assertEqual(p.stdout.readline(), b"up\n")
            with patch("trial.os.killpg", wraps=os.killpg) as kill:
                end_command(p)
            kill.assert_called_once_with(p.pid, signal.SIGTERM)
            self.assertEqual(p.returncode, -signal.SIGTERM)

    def test_dead_leader_does_not_exempt_a_descendant_holding_output(self):
        from trial import Trial
        with tempfile.TemporaryDirectory() as tmp:
            t = Trial(Path(tmp))
            engine = t.out / "orphan"
            engine.write_text("#!/bin/sh\nsleep 30 &\nexit 0\n")
            engine.chmod(0o700)
            with patch("trial.ENGINE", engine), patch("trial.os.killpg", wraps=os.killpg) as kill:
                with self.assertRaisesRegex(RuntimeError, "deadline"):
                    t.command("check", timeout=0.25)
            self.assertEqual(kill.call_args.args[1], signal.SIGTERM)
