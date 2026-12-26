"""Lease lifecycle across the CLI boundary, without allocating a guest."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from scripts.workflows import warm


class WarmJobTest(unittest.TestCase):
    def trial(self, failure, program):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            host = root / "host"
            log = root / "calls"
            host.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
op = 'acquire' if 'acquire' in sys.argv else 'release'
with Path(__file__).with_name("calls").open('a') as output:
    print(op, file=output)
if op == %r:
    sys.exit(1)
print(json.dumps(dict(state="ready" if op=="acquire" else "free", adb_port=5599)))
""" % failure)
            host.chmod(0o700)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = warm.main(["warm", "--binary", str(host), "--state-dir", folder,
                                  "--binder-bootstrap", str(host), "--session-id", "a"*32,
                                  "--generation", "1", "--owner-id", "test", "--proof-file", str(root/"proof"),
                                  "--command", sys.executable, "-c", program])
            return code, json.loads(out.getvalue()), log.read_text().splitlines()

    def test_scoped_job(self):
        code, result, calls = self.trial(None, 'import os; assert os.environ["ANDROID_SERIAL"] == "127.0.0.1:5599"')
        self.assertEqual((code, calls), (0, ["acquire", "release"]))
        self.assertTrue(result["cleanup_verified"])

    def test_failed_job_releases_guest(self):
        code, report, calls = self.trial(None, "raise SystemExit(4)")
        self.assertEqual((code, report["job_exit"], calls), (1, 4, ["acquire", "release"]))

    def test_unconfirmed_release_never_passes(self):
        code, report, calls = self.trial("release", "pass")
        self.assertEqual((code, report["cleanup_verified"], calls), (2, False, ["acquire", "release"]))

    def test_refusal_does_not_release_an_existing_slot(self):
        code, report, calls = self.trial("acquire", "raise SystemExit(1)")
        self.assertEqual((code, report["job_exit"], calls), (2, None, ["acquire"]))
