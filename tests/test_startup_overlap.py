import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from scripts.session_isolation import workload
from scripts.suite_io import encode
from scripts.startup_overlap import summarize
from tests.fixtures.avd_receipt import receipt


class StartupOverlapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name)
        common = dict(run_id='id', manifest_sha256='hash', case_id='isolation.left',
                      replica=0, attempt=1, worker_id=1)
        (self.run / '0.cleanup').write_bytes(encode(dict(common, verified=True,
                                                        started_ns=0, finished_ns=111_000_000_000)))
        events = dict(first_useful_snapshot=0, last_assertion=110_000_000_000)
        self.record = dict(common, timing={'clock': 'monotonic_ns', 'events': events})
        (self.run / '0.timing.json').write_bytes(encode(self.record))
        self.steps = self.run / 'recordings/0/events.jsonl'
        self.steps.parent.mkdir(parents=True)
        self.rows = []
        seq = 0
        for step in next(workload())['steps']:
            self.rows.append(encode(dict(kind='action', payload={'id': step['id']})))
            if step['op'] in ('text', 'tap'):
                payload = dict(id='counter', seq=seq, observed_ns=seq*1_000_000_000, sha256=str(seq))
                self.rows.append(encode(dict(kind='frame', payload=payload)))
                seq += 1
        self.steps.write_bytes(b''.join(self.rows))
        self.plan = dict(workers=1, strategy='split', platform='android',
                         inputs={'cleanup_protocol': 'adb-v1'},
                         cases={'isolation.left': {'flow': next(workload())}})
        (self.run / 'manifest.json').write_bytes(encode(self.plan))
        manifest = patch('scripts.startup_overlap.check_manifest', return_value=self.plan)
        manifest.start()
        self.addCleanup(manifest.stop)
        check = patch('scripts.startup_overlap.verify', return_value={
            'status': 'passed', 'expected': 1, 'passed': 1, 'cases': {'isolation.left#0': 'passed'}})
        check.start()
        self.addCleanup(check.stop)
        self.trial = receipt('cold', 1, base_port=5554, base_ns=14_999_000_000)
        slot, = self.trial['admission']
        slot['ready']['at_ns'] = 50_000_000_000
        slot['all_ready']['at_ns'] = 51_000_000_000
        slot['finished_ns'] = 52_000_000_000
        self.trial['instance_results'][0]['elapsed_ms'] = 25_000

    def test_discounts_queue_and_guard_at_each_edge(self):
        result = summarize(self.run, 'id', 'hash', self.trial)
        self.assertEqual((result['first_count_during'], result['last_count_during']), (27, 48))
        self.assertEqual(result['guarded_overlap_taps'], 22)

    def test_serial_rehearsal_or_incomplete_counter_is_not_evidence(self):
        self.trial['instance_results'][0]['elapsed_ms'] = 1900
        with self.assertRaisesRegex(ValueError, 'sustained progress'):
            summarize(self.run, 'id', 'hash', self.trial)
        self.steps.write_bytes(b''.join(self.rows[:-4]))
        with self.assertRaisesRegex(ValueError, 'incomplete counter'):
            summarize(self.run, 'id', 'hash', self.trial)

    def test_mismatched_record_or_wall_clock_cannot_prove_overlap(self):
        for change in ({'worker_id': 2}, {'timing': {'clock': 'wall'}}):
            (self.run / '0.timing.json').write_bytes(encode(dict(self.record, **change)))
            with self.assertRaisesRegex(ValueError, 'unrelated timing'):
                summarize(self.run, 'id', 'hash', self.trial)

    def test_changed_flow_under_original_name_is_not_the_workload(self):
        self.plan['cases']['isolation.left']['flow']['steps'][2]['equals'] = 'Wrong'
        with self.assertRaisesRegex(ValueError, 'unexpected workload'):
            summarize(self.run, 'id', 'hash', self.trial)

    def test_spoofed_duration_or_incomplete_cleanup_cannot_prove_overlap(self):
        self.trial['instance_results'][0]['elapsed_ms'] = 40_000
        with self.assertRaisesRegex(ValueError, 'outside admission'):
            summarize(self.run, 'id', 'hash', self.trial)
        self.trial['instance_results'][0]['elapsed_ms'] = 25_000
        self.trial['cleanup']['staging_removed'] = False
        with self.assertRaisesRegex(ValueError, 'verified sibling'):
            summarize(self.run, 'id', 'hash', self.trial)
