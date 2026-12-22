"""Exercise the roadmap tracker with temporary plans and no app checkout."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ideas import progress


class ProjectIndependenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.path = root / "sample" / "X01-example.md"
        self.path.parent.mkdir()
        override = patch.object(progress, "ROOT", root)
        override.start()
        self.addCleanup(override.stop)

    def write(self, status, check):
        self.path.write_text(
            f"""# X01 · Example

| Status | {status} |
| Priority | Next |
| Effort | S |
| Version added | v1.0.0 |
| Date added | 2026-01-01 |
| Evidence | fixture test |

## Verification

- [x] **Acceptance** · Check the outcome.
{check}
""",
            encoding="utf-8",
        )

    def test_missing_or_duplicate_item_cannot_bypass_review(self):
        item = "- [x] **[Project independence](../README.md#project-independence)** · Change IDs."
        for check in ("", f"{item}\n{item}"):
            with self.subTest(check=check):
                self.write("Implemented", check)
                with self.assertRaisesRegex(ValueError, "one Project independence"):
                    progress.render()

    def test_only_a_checked_item_allows_implementation_credit(self):
        item = "- [ ] **[Project independence](../README.md#project-independence)** · Change IDs."
        self.write("In review", item)
        self.assertIn("| In review | 1/2 |", progress.render())
        self.write("Implemented", item)
        with self.assertRaisesRegex(ValueError, "verify project independence"):
            progress.render()
        for mark in ("x", "X"):
            self.write("Implemented", item.replace("[ ]", f"[{mark}]"))
            self.assertIn("| Implemented | 2/2 |", progress.render())
