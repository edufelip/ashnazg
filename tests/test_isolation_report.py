import unittest

from scripts.isolation_report import verify_accounting, verify_markers


class IsolationReceiptTests(unittest.TestCase):
    def test_uncertain_or_duplicate_tree_cannot_prove_shared_cost(self):
        metrics = dict.fromkeys(('rss_bytes', 'cpu_ns', 'rchar_bytes', 'wchar_bytes',
                                 'read_bytes', 'write_bytes'), 1)
        processes = [dict(metrics, pid=n, start_time=n) for n in (2, 3, 4)]
        totals = dict.fromkeys(metrics, 3)
        groups = {'supervisor': totals}
        for n, name in enumerate(('cedar', 'indigo'), start=3):
            groups[name] = {'members': [{'pid': n, 'start_time': n, 'shared': True}]}
        row = dict(status='observed', at_ns=8, inventory_complete=True, processes=processes,
                   groups=groups, totals=totals, deduplicated_processes=2)
        summary = {'status': 'observed', 'samples': 1, 'peak_rss_bytes': 3}

        def verify(**updates):
            verify_accounting({'status': 'observed', 'samples': [dict(row, **updates)]}, summary)
        verify()
        for changes in (dict(status='unknown'), dict(inventory_complete=False),
                        dict(deduplicated_processes=0), dict(processes=processes + processes[:1]),
                        dict(totals=dict(totals, rss_bytes=4))):
            with self.assertRaises(RuntimeError):
                verify(**changes)

    def test_missing_or_unexpected_marker_steps_are_refused(self):
        for actions in ([], [dict(guest=0, action='clear', observed='foreign')]):
            with self.assertRaisesRegex(RuntimeError, 'incomplete isolation sequence'):
                verify_markers({'actions': actions})
