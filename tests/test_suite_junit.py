import unittest
from scripts.suite_junit import project

class ProjectionTests(unittest.TestCase):
    def test_missing_case_is_an_error(self):
        suite = project([("home", "passed"), ("search", "incomplete")])
        self.assertEqual(suite.get("tests"), "2")
        self.assertEqual(suite.get("errors"), "1")
        self.assertEqual(suite.find("testcase/error").get("type"), "incomplete")
