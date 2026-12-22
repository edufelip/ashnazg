"""Independently check the private two-guest branch and marker receipts."""
from pathlib import Path
import argparse
import json
import re
from types import SimpleNamespace

from .metro_pair import BRANCHES, MOCK, PACKAGE, PORT, branch_screen, private_root, require
from .suite_io import MIB, decode, encode, read, sha


def verify_accounting(trace, summary):
    rows = trace['samples']
    require(bool(rows) and len(rows) == summary['samples'] and
            trace['status'] == summary['status'] == 'observed', 'missing supervisor samples')
    last = -1
    for row in rows:
        require(row['status'] == 'observed' and row['at_ns'] > last and row['inventory_complete'],
                'incomplete process inventory')
        last = row['at_ns']
        identities = [(p['pid'], p['start_time']) for p in row['processes']]
        require(len(set(identities)) == len(identities), 'duplicate process')
        groups = row['groups']
        require(set(groups) == {'supervisor', *BRANCHES}, 'incorrect accounting groups')
        for name in BRANCHES:
            members = groups[name]['members']
            require(members and all(m['shared'] and (m['pid'], m['start_time']) in identities
                                    for m in members), 'unobserved service')
        require(row['deduplicated_processes'] >= 2, 'missing shared services')
        for key in ('rss_bytes', 'cpu_ns', 'rchar_bytes', 'wchar_bytes', 'read_bytes', 'write_bytes'):
            require(sum(x[key] for x in row['processes']) == row['totals'][key] == groups['supervisor'][key],
                    'inconsistent process totals')
    require(summary['peak_rss_bytes'] == max(row['totals']['rss_bytes'] for row in rows),
            'incorrect peak memory')


def verify_markers(report):
    actions = [(r['guest'], r['action'], r['observed']) for r in report['actions']]
    require(actions == [
        (0, 'seed', 'all_match'), (1, 'inspect', 'empty'), (1, 'seed', 'all_match'),
        (0, 'inspect', 'all_match'), (0, 'clear', 'foreign'), (0, 'inspect', 'all_match'),
        (1, 'clear', 'foreign'), (1, 'inspect', 'all_match'), (0, 'clear', 'empty'),
        (0, 'inspect', 'empty'), (1, 'inspect', 'all_match'), (1, 'clear', 'empty'),
        (1, 'inspect', 'empty')], 'incomplete isolation sequence')
    require(report['distinct_boots'] and report['distinct_leases'] and report['distinct_agent_tokens']
            and report['verified_releases'] == report['own_markers_cleared'] ==
            report['foreign_clear_refused'] == report['observed_after_activity_restart'] == 2,
            'missing guest or release')


def verify_branch(root, row, apk):
    from PIL import Image
    from io import BytesIO
    root = private_root(root)
    app = root / 'app'
    user = decode(read(root / 'mock/identity.json'))
    require(user['epoch'] == root.name and user['branch'] == row['branch']
            and re.fullmatch(r'[0-9a-f]{16}', user['alias']), 'foreign identity')
    digest = row['bundle_sha256']
    expected = {'bundle_id': PACKAGE, 'digest': digest}
    require(decode(read(app / 'identity.json')) == expected, 'unexpected app binding')
    sources = {name: sha(read(app / name)) for name in ('index.js', 'BranchProbe.js', 'babel.config.js')}
    require(sha(encode(sources)) == row['source_sha256'] and sha(read(app / 'metro.apk', 128*MIB)) == apk,
            'source or APK changed')
    bundle = read(root / 'metro/index.bundle', 16*MIB)
    require(sha(bundle) == digest and root.name.encode() in bundle, 'wrong bundle')
    mapping = decode(read(root / 'reverse/mappings.json'))
    ready = decode(read(root / 'metro/ready.json'))
    require(ready['digest'] == digest and ready['epoch'] == root.name and
            mapping == {'reverse': {str(PORT): ready['bundlePort'], str(MOCK): ready['mockPort']},
                        'source_sha256': row['source_sha256'], 'bundle_sha256': digest,
                        'apk_sha256': apk, 'package': PACKAGE}, 'crossed mappings')
    require(row['guest_downloads'] == row['mock_user_requests'] == 1 and row['guest_digest_matches']
            and row['rejected_foreign_epoch'], 'incomplete branch confirmation')
    for phase, field in [('initial', 'frame_sha256'), ('retained', 'retained_frame_sha256')]:
        info = decode(read(root / 'evidence' / (phase + '.json')))
        png = read(root / 'evidence' / (phase + '.png'), 32*MIB)
        require(info['frame_sha256'] == sha(png) == row[field] and info['installed_bundle_sha256'] == digest
                and info['mock_user_requests'] == 1, 'inconsistent guest evidence')
        for key in ('before', 'after'):
            require(branch_screen(info[key], SimpleNamespace(**user)), 'wrong user or branch')
        with Image.open(BytesIO(png)) as image:
            require(image.format == 'PNG' and max(image.size) <= 4096, 'invalid frame')
            color = image.convert('RGB').getpixel((image.width // 2, image.height // 4))
            require(color == {'cedar': (22, 101, 52), 'indigo': (30, 64, 175)}[row['branch']], 'wrong pixels')
    return set(mapping['reverse'].values()), user['alias']


def verify(state, markers, metro):
    guest = decode(read(markers / 'report.json'))
    service = decode(read(metro / 'report.json'))
    verify_markers(guest)
    require(all(service['sha256'][k] == guest['sha256'][k] for k in ('agent', 'fixture', 'binary')),
            'different inputs')
    require(service['distinct_boots'] and service['distinct_tokens'] and service['launch_overlap_ns'] > 0
            and service['verified_releases'] == service['verified_uninstalls'] == 2 and
            service['services'] == 'stopped' and service['reverse_cleanup'] == 'verified', 'unverified pair')
    require(service['negative_controls'] == {'absent_metro': 'unavailable', 'stale_asset': 'digest_rejected',
            'unexpected_user_requests': 0, 'wrong_branch': 'digest_rejected'}, 'missing rejection evidence')
    verify_accounting(decode(read(metro / 'accounting.json', 16*MIB)), service['accounting'])
    rows = service['branches']
    require([r['branch'] for r in rows] == list(BRANCHES), 'wrong branch set')
    by_digest = {r['bundle_sha256']: r for r in rows}
    require(len(by_digest) == 2, 'duplicate bundle')
    aliases, ports = set(), set()
    for flag in (state / 'sessions').glob('*/metro/ready.json'):
        digest = decode(read(flag)).get('digest')
        if digest in by_digest:
            group, alias = verify_branch(flag.parents[1], by_digest.pop(digest), service['sha256']['apk'])
            ports.update(group)
            aliases.add(alias)
    require(not by_digest and len(ports) == 4 and len(aliases) == 2, 'missing or shared lease evidence')
    return {'schema': 1, 'retained_frame_checks': 4, 'marker_actions': len(guest['actions']),
            'matched_bundles': 2, 'distinct_ports': len(ports), 'distinct_synthetic_users': len(aliases),
            'observed_accounting_samples': service['accounting']['samples']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('state', 'markers', 'metro'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.state, args.markers, args.metro), sort_keys=True))
