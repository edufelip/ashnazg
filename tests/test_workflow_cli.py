"""Public workflow dispatch."""
import contextlib
import io
import unittest

from scripts.workflows import __main__ as cli


class WorkflowCliTest(unittest.TestCase):
    def test_help_is_discoverable(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["--help"]), 0)
        for verb in cli.COMMANDS:
            self.assertIn(verb, output.getvalue())

    def test_invalid_command(self):
        for args in ([], ["../../scripts"], ["--bad"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(args), 2)
