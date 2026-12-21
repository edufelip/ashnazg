import tempfile
import unittest
from pathlib import Path

from scripts.experience.http_replay import ReplayTransport
from scripts.experience.scenarios import Scenario, run_parallel
from tests.fixtures.experience.support import fixture_transport


class ScenarioTests(unittest.TestCase):
    def test_http_replay_matches_request_without_network(self):
        transport = ReplayTransport.from_jsonl(Path("tests/fixtures/experience/http/guest-home.jsonl"))
        response = transport.request("GET", "/mobile/config", headers={"X-App": "fixture"})
        self.assertEqual(response.status, 200)
        self.assertEqual(transport.network_calls, 0)

    def test_parallel_scenarios_are_seeded_and_sorted(self):
        cases = [Scenario("guest.home", seed=4, replica=1), Scenario("guest.home", seed=4, replica=0)]
        first = run_parallel(cases, workers=2, transport_factory=fixture_transport)
        second = run_parallel(cases, workers=2, transport_factory=fixture_transport)
        self.assertEqual([row["replica"] for row in first], [0, 1])
        self.assertEqual(first, second)
        self.assertTrue(all(row["status"] == "passed" for row in first))

    def test_http_replay_rejects_query_and_unexpected_requests(self):
        with self.assertRaisesRegex(ValueError, "query"):
            ReplayTransport([{"request": {"method": "GET", "path": "/x?a=1"}, "response": {"status": 200}}])
        transport = fixture_transport()
        with self.assertRaisesRegex(AssertionError, "diverged"):
            transport.request("POST", "/mobile/config")

    def test_duplicate_replica_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            run_parallel([Scenario("guest.home", seed=1, replica=0), Scenario("guest.home", seed=2, replica=0)],
                         workers=1, transport_factory=fixture_transport)

    def test_parallel_runner_rejects_live_transport_and_empty_pass(self):
        class LiveTransport:
            network_calls = 1

            def request(self, *_args, **_kwargs):
                return type("Response", (), {"status": 200})()

        with self.assertRaisesRegex(ValueError, "offline"):
            run_parallel([Scenario("guest.home", seed=1, replica=0)], workers=1,
                         transport_factory=lambda: LiveTransport())

        def no_assertions(_transport, _seed):
            return {"status": "passed"}

        result = run_parallel([Scenario("guest.home", seed=1, replica=0, run=no_assertions)],
                              workers=1, transport_factory=fixture_transport)
        self.assertEqual(result[0]["status"], "failed")

    def test_http_replay_rejects_response_cookie_and_secret_body(self):
        with self.assertRaisesRegex(ValueError, "unsafe header"):
            ReplayTransport([{"request": {"method": "GET", "path": "/x"},
                             "response": {"status": 200, "headers": {"Set-Cookie": "sid=x"}}}])
        with self.assertRaisesRegex(ValueError, "unsafe field"):
            ReplayTransport([{"request": {"method": "GET", "path": "/x"},
                             "response": {"status": 200, "body": {"token": "secret"}}}])

    def test_http_replay_rejects_secret_request_header(self):
        with self.assertRaisesRegex(ValueError, "unsafe request header"):
            ReplayTransport([{"request": {"method": "GET", "path": "/x",
                                            "headers": {"X-App": "token=secret"}},
                              "response": {"status": 200}}])
        with self.assertRaisesRegex(ValueError, "unsafe request header"):
            ReplayTransport([{"request": {"method": "GET", "path": "/x",
                                            "headers": {"X-App": "token hunter2"}},
                              "response": {"status": 200}}])

    def test_http_replay_bounds_jsonl_recording_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recording.jsonl"
            row = '{"request":{"method":"GET","path":"/x"},"response":{"status":200}}\n'
            path.write_text(row * 4097, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "line limit"):
                ReplayTransport.from_jsonl(path)

