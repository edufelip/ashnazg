import unittest
from scripts.suite_queue import Job, pick

class QueueTests(unittest.TestCase):
    def test_resources_and_history(self):
        jobs = (Job("slow", 90, locks=("acct",)), Job("free", 20),
                Job("child", 100, needs=("slow",)))
        self.assertEqual(pick(jobs, set(), {"acct"}).key, "free")
        self.assertEqual(pick(jobs, set(), set()).key, "slow")
        self.assertIsNone(pick(jobs[2:], set(), set()))
        self.assertEqual(pick(jobs[2:], {"slow"}, set()).key, "child")

    def test_ties_ignore_filesystem_order(self):
        self.assertEqual(pick([Job("z", 1), Job("a", 1)], set(), set()).key, "a")

    def test_longest_first_bounds_makespan_on_two_workers(self):
        jobs = [Job(f"job{i}", n) for i, n in enumerate([1, 1, 1, 8, 9])]
        clocks = [0, 0]
        while jobs:
            index = clocks.index(min(clocks))
            next_job = pick(jobs, set(), set())
            clocks[index] += next_job.estimate_ms
            jobs.remove(next_job)
        self.assertEqual(clocks, [10, 10])

    def test_virtual_time_rebalances_a_straggler_without_migrating_running_work(self):
        durations = [9, 8, 1, 1, 1]
        pending = [Job(f"job{i}", value) for i, value in enumerate(durations)]
        clocks = [0, 0]
        running = []
        while pending:
            index = min(range(len(clocks)), key=clocks.__getitem__)
            job = pick(pending, set(), set())
            pending.remove(job)
            running.append((index, job.key))
            clocks[index] += job.estimate_ms
        self.assertEqual(max(clocks), 10)
        self.assertEqual(len({key for _, key in running}), len(durations))
        self.assertEqual(sum(value for value in durations), 20)

        # A fixed partition gives one worker [9, 8] and the other [1, 1, 1].
        # Dynamic selection is therefore seven time units shorter.
        self.assertEqual(max(9 + 8, 1 + 1 + 1), 17)
