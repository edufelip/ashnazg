"""Regression tests for the fake service manager used by cli_bootstrap."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


FIXTURE = Path(__file__).resolve().parents[1] / "rust-tests/fixtures/linux-sim-systemd.py"


class LinuxSimSystemdTest(unittest.TestCase):
    def test_show_reports_inactive_if_process_exits_during_stat_read(self):
        with tempfile.TemporaryDirectory() as root:
            unit = {"pid": 123, "unit": "test.service"}
            (Path(root) / "fake-unit.json").write_text(json.dumps(unit))
            read_text = Path.read_text

            def read(path, *args, **kwargs):
                if path == Path("/proc/123/stat"):
                    raise ProcessLookupError(3, "No such process")
                return read_text(path, *args, **kwargs)

            output = io.StringIO()
            with (
                patch.dict(os.environ, XDG_STATE_HOME=root),
                patch.object(sys, "argv", ["systemctl", "--user", "show", unit["unit"]]),
                patch.object(Path, "read_text", read),
                redirect_stdout(output),
                self.assertRaises(SystemExit) as exit_status,
            ):
                runpy.run_path(str(FIXTURE))
            self.assertEqual(exit_status.exception.code, 0)
            self.assertIn("ActiveState=inactive", output.getvalue().splitlines())
            self.assertIn("MainPID=0", output.getvalue().splitlines())
