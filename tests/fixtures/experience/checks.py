"""Shared, disposable examples for the offline outcome and detour checks."""

import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.experience.__main__ import main
from scripts.suite_io import decode, encode, read

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def save_case():
    return decode(read(EXAMPLES / "outcomes/collateral-delete.json"))


def repeat(test, command, request, evaluate, exit_code):
    original = encode(request)
    reports = []
    for _ in range(2):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            path.write_bytes(original)
            out = io.StringIO()
            with patch("socket.socket", side_effect=AssertionError), \
                    patch("subprocess.Popen", side_effect=AssertionError), redirect_stdout(out):
                expected = evaluate(request)
                test.assertEqual(main([command, str(path)]), exit_code)
            reports.append(json.loads(out.getvalue()))
            test.assertEqual(reports[-1], expected)
            test.assertEqual(encode(request), original)
            test.assertEqual(path.read_bytes(), original)
    test.assertEqual(reports[0], reports[1])
    return reports[0]
