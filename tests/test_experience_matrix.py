import unittest

from scripts.experience.matrix import expand_profiles


class MatrixTests(unittest.TestCase):
    def test_matrix_is_explicit_cartesian_product_in_stable_order(self):
        rows = expand_profiles({"locale": ["en-US", "pt-BR"], "font_scale": [1.0, 1.25],
                                "theme": ["light"], "viewport": [[402, 874]]})
        self.assertEqual([row["id"] for row in rows], ["en-US-1.0-light-402x874", "en-US-1.25-light-402x874",
                                                         "pt-BR-1.0-light-402x874", "pt-BR-1.25-light-402x874"])

    def test_matrix_rejects_missing_or_ambiguous_profile_values(self):
        with self.assertRaisesRegex(ValueError, "required"):
            expand_profiles({"locale": ["en-US"], "font_scale": [1], "theme": ["light"]})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            expand_profiles({"locale": ["en-US", "en-US"], "font_scale": [1], "theme": ["light"], "viewport": [[1, 2]]})

