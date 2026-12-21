"""Check that verified UI actions progressed while a sibling actually booted."""
import argparse
import json
from pathlib import Path

from .avd_summary import verify_case
from .suite_io import read, decode, MIB
from .suite_evidence import check_manifest, verify
from .suite_plan import MAX_MANIFEST
from .session_isolation import workload


def summarize(run: Path, run_id: str, manifest_sha256: str, baseline: dict) -> dict:
    """Compare only same-host monotonic records from one observation interval."""
    verdict = verify(run, run_id, manifest_sha256)
    _, errors = verify_case(baseline, 'cold', 1)
    if (verdict['status'] != 'passed' or verdict['expected'] != 1 or verdict['passed'] != 1
            or errors or baseline['errors']):
        raise ValueError('a verified app case and one verified sibling cold boot are required')
    plan = check_manifest(read(run / 'manifest.json', MAX_MANIFEST), manifest_sha256)
    expected = next(workload())
    if (list(verdict['cases']) != ['isolation.left#0'] or plan['workers'] != 1
            or plan['strategy'] != 'split' or plan['platform'] != 'android'
            or plan['inputs'].get('cleanup_protocol') != 'adb-v1'
            or plan['cases']['isolation.left']['flow'] != expected):
        raise ValueError('unexpected workload')
    slot, = baseline['admission']
    instance, = baseline['instance_results']
    start, end = slot['admitted_ns'], slot['ready']['at_ns']
    cleanup = decode(read(run / '0.cleanup'))
    record = decode(read(run / '0.timing.json'))
    keys = ('run_id', 'manifest_sha256', 'case_id', 'replica', 'attempt', 'worker_id')
    if (record['timing']['clock'] != 'monotonic_ns'
            or any(record[key] != cleanup[key] or type(record[key]) is not type(cleanup[key]) for key in keys)):
        raise ValueError('unrelated timing evidence')
    times = record['timing']['events']
    if not (cleanup['verified'] and cleanup['started_ns'] <= times['first_useful_snapshot']
            < start < end < times['last_assertion'] <= cleanup['finished_ns']):
        raise ValueError('expected an active worker across admission and readiness')
    evidence = read(run / 'recordings/0/events.jsonl', 8*MIB).splitlines()
    rows = list(map(decode, evidence))
    frames = [row['payload'] for row in rows if row['kind'] == 'frame']
    actions = [row['payload']['id'] for row in rows if row['kind'] == 'action']
    if (actions != [step['id'] for step in expected['steps']]
            or [row['seq'] for row in frames] != list(range(101))
            or len({row['sha256'] for row in frames}) != 101
            or any(row['id'] != 'counter' for row in frames)):
        raise ValueError('incomplete counter evidence')
    taps = frames[1:]
    if (any(type(row['observed_ns']) is not int for row in frames)
            or not times['first_useful_snapshot'] <= frames[0]['observed_ns']
            or taps[-1]['observed_ns'] > times['last_assertion']
            or not all(a['observed_ns'] < b['observed_ns'] for a, b in zip(frames, frames[1:]))):
        raise ValueError('observations are not ordered')
    # Restrict the overlap to measured emulator startup, excluding the
    # admission queue. Include a guard at each edge for timing overhead.
    duration = int(instance['elapsed_ms'] * 1_000_000)
    if duration > end - start + 1_000:  # elapsed_ms is rounded to microseconds
        raise ValueError('startup outside admission window')
    first = end - duration + 1_000_000_000
    last = end - 1_000_000_000
    during = [row for row in taps if max(start, first) < row['observed_ns'] < last]
    if len(during) < 2 or not taps[0]['observed_ns'] < start or taps[-1]['observed_ns'] <= end:
        raise ValueError('no sustained progress across sibling startup')
    return {'schema': 1, 'status': 'passed', 'verified_taps': len(taps),
            'guarded_overlap_taps': len(during), 'startup_ms': instance['elapsed_ms'],
            'first_count_during': during[0]['seq'], 'last_count_during': during[-1]['seq'],
            'scope': 'Same Linux host, verified Native fixture worker and a separate read-only cold boot'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('run_id')
    parser.add_argument('manifest_sha256')
    parser.add_argument('baseline', type=Path, help='cold baseline.json from the same Linux boot')
    args = parser.parse_args()
    try:
        result = summarize(args.run, args.run_id, args.manifest_sha256, decode(read(args.baseline)))
    except (OSError, KeyError, IndexError, AttributeError, TypeError, ValueError, OverflowError):
        parser.error('incomplete, inconsistent or non-overlapping evidence')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
