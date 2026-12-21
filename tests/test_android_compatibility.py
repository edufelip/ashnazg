import unittest

from scripts.android_compatibility import (
    CompatibilityError,
    append_row,
    meer_size_row,
    render_history,
    validate_history,
    validate_row,
)


class CompatibilityHistoryTests(unittest.TestCase):
    def test_history_rejects_qualified_rows_without_receipts(self):
        row = {"run_id": "run-1", "status": "qualified", "evidence_receipts": []}
        with self.assertRaisesRegex(CompatibilityError, "receipt"):
            validate_row(row)

    def test_history_keeps_estimate_separate_from_qualified_benchmark(self):
        row = meer_size_row()
        self.assertEqual(row["status"], "estimated")
        self.assertEqual(row["comparison"], "separate from old benchmark")
        self.assertFalse(row["native_cap_is_proof"])

    def test_history_rejects_duplicate_run_ids(self):
        with self.assertRaisesRegex(CompatibilityError, "unique"):
            validate_history([meer_size_row(), meer_size_row()])

    def test_render_keeps_blocked_rows_and_scope_visible(self):
        row = meer_size_row()
        row["run_id"] = "blocked-1"
        row["status"] = "blocked"
        output = render_history([row])
        self.assertIn("blocked-1", output)
        self.assertIn("local APK byte estimate", output)
        self.assertIn("native cap is proof: false", output)

    def test_qualified_rows_require_hashed_immutable_receipts(self):
        row = meer_size_row()
        row.update(
            status="qualified",
            build_source_sha="c" * 40,
            apk_sha256="a" * 64,
            evidence_receipts=[{"path": "receipts/run.json", "sha256": "b" * 64}],
        )
        self.assertIs(validate_row(row), row)
        row["evidence_receipts"] = [{"path": "/tmp/run.json", "sha256": "b" * 64}]
        with self.assertRaisesRegex(CompatibilityError, "immutable"):
            validate_row(row)

    def test_append_preserves_order_and_rejects_reused_run_id(self):
        first = meer_size_row()
        second = meer_size_row()
        second["run_id"] = "second"
        rows = append_row([first], second)
        self.assertEqual([row["run_id"] for row in rows], [first["run_id"], "second"])
        with self.assertRaisesRegex(CompatibilityError, "unique"):
            append_row(rows, second)


if __name__ == "__main__":
    unittest.main()
