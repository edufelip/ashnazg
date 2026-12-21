"""Two independently built Metro bundles and synthetic users on dedicated API 35 guests.

All paths originate in the service roots of the reserved Ashnazg session.
Each endpoint serves a single immutable resource. The test verifies exact
delivered bytes before the guest is ever allowed to load the bundle.
"""
import argparse
import concurrent.futures
import contextlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from .benchmark import NoActiveWindow, mcp_snapshot_payload
from .ci_emulator import focused_application_window, process_group_exists, terminate_process_group
from .fleet_accounting import RootSpec, observe, process_identity
from .suite_android import AndroidWorker
from .suite_io import MIB, decode, encode, persist, read, sha

ROOT = Path(__file__).resolve().parents[1]
RN = ROOT / 'fixtures/reactnative'
PACKAGE = 'com.ashnazg.fixture.reactnative.metro'
ACTIVITY = PACKAGE + '/com.ashnazg.fixture.reactnative.MetroActivity'
PORT = 18081
MOCK = 18082
BRANCHES = ('cedar', 'indigo')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def private_root(root):
    for path in [root, *(root / k for k in ('app', 'metro', 'mock', 'reverse', 'evidence'))]:
        info = path.lstat()
        require(path.resolve(strict=True) == path.absolute() and stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.getuid() and not info.st_mode & 0o077, 'unsafe lease root')
    return root


def fetch(port, path, expected=200):
    require(type(port) is int and 1024 <= port < 65536, 'invalid local endpoint')
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=8)) as client:
        client.request('GET', path)
        reply = client.getresponse()
        require(reply.status == expected and reply.length is not None and 0 <= reply.length <= 16*MIB,
                'unexpected service response')
        return reply.read()


class BranchService:
    def __init__(self, root, branch, epoch):
        self.root = private_root(root)
        require(branch in BRANCHES and re.fullmatch(r'[0-9a-f]{32}', epoch), 'invalid branch or epoch')
        self.branch, self.epoch = branch, epoch
        self.alias = secrets.token_hex(8)
        self.process = None
        self.ports = None

    def start(self):
        # Only generated identifiers enter the branch module. No arbitrary JS
        # from the app, emulator, branch label or an RPC request is accepted.
        symbol = dict(branch=self.branch, epoch=self.epoch)
        app = self.root / 'app'
        persist(self.root / 'mock/identity.json', encode(dict(symbol, alias=self.alias)))
        entry = ("import React from 'react';\nimport {AppRegistry} from 'react-native';\n"
                 "import BranchProbe from './BranchProbe';\n"
                 f"const identity = {json.dumps(symbol)};\n"
                 "const App = () => React.createElement(BranchProbe, identity);\n"
                 "AppRegistry.registerComponent('AshnazgRNFixture', () => App);\n")
        persist(app / 'index.js', entry.encode())
        persist(app / 'BranchProbe.js', read(RN / 'js/BranchProbe.js'))
        preset = str(RN / 'node_modules/@react-native/babel-preset')
        persist(app / 'babel.config.js', f'module.exports = {{presets:[{json.dumps(preset)}]}};\n'.encode())
        self.sources = {name: sha(read(app / name)) for name in ('index.js', 'BranchProbe.js', 'babel.config.js')}
        self.source = sha(encode(self.sources))
        environment = dict(PATH=os.environ['PATH'], LANG='C.UTF-8', HOME=str(self.root / 'metro'),
                           TMPDIR=str(self.root / 'metro'), CI='1', NODE_ENV='production')
        with (self.root / 'metro/build.log').open('xb') as log:
            self.process = subprocess.Popen(['node', '--max-old-space-size=1024', ROOT/'scripts/branch_services.cjs'],
                                            cwd=self.root, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, start_new_session=True)
        ready = self.root / 'metro/ready.json'
        end = time.monotonic() + 180
        while not ready.exists():
            require(self.process.poll() is None and time.monotonic() < end, 'Metro build failed or timed out')
            time.sleep(0.1)
        info = decode(read(ready))
        require(info['schema'] == 1 and info['branch'] == self.branch and info['epoch'] == self.epoch,
                'service identity mismatch')
        self.ports = info['bundlePort'], info['mockPort']
        self.digest = info['digest']
        self.confirm()

    def confirm(self):
        require(self.process.poll() is None, 'Metro is absent')
        for name, digest in self.sources.items():
            require(sha(read(self.root / 'app' / name)) == digest, 'branch changed')
        delivered = fetch(self.ports[0], '/index.bundle')
        require(sha(delivered) == self.digest == sha(read(self.root/'metro/index.bundle', 16*MIB))
                and self.epoch.encode() in delivered, 'served bundle mismatch')

    def counts(self):
        return decode(fetch(self.ports[0], '/observations'))

    def stop(self):
        proc = self.process
        if proc is None:
            return
        if proc.poll() is None or process_group_exists(proc.pid):
            terminate_process_group(proc, grace_seconds=8)
        require(not process_group_exists(proc.pid), 'Metro process group survived cleanup')
        if self.ports is not None:
            require(proc.returncode in (0, -15), 'Metro exited unexpectedly')


@contextlib.contextmanager
def services(roots, epochs):
    require(len(set(roots)) == len(set(epochs)) == 2, 'two distinct roots and epochs required')
    with contextlib.ExitStack() as cleanup, concurrent.futures.ThreadPoolExecutor(2) as pool:
        pair = [BranchService(*row) for row in zip(roots, BRANCHES, epochs, strict=True)]
        for branch in pair:
            cleanup.callback(branch.stop)
        futures = [pool.submit(service.start) for service in pair]
        for result in futures:
            result.result()
        require(len({port for service in pair for port in service.ports}) == 4
                and pair[0].digest != pair[1].digest and pair[0].alias != pair[1].alias,
                'branch services overlap')
        for branch, other in (pair, pair[::-1]):
            require(fetch(branch.ports[1], '/identity/' + other.epoch, 403) == b''
                    and branch.counts()['users'] == 0 and branch.counts()['refusals'] == 1,
                    'foreign user reached mock service')
        yield pair


def verify_apk(binary, apk, digest):
    require(re.fullmatch('[0-9a-f]{64}', digest or '') and sha(read(apk, 128*MIB)) == digest,
            'Metro fixture pin mismatch')
    observed = decode(subprocess.run([binary, 'apk-doctor', '--json', apk], timeout=30,
                                     capture_output=True, check=True).stdout)
    require(observed['package'] == PACKAGE and 'x86_64' in observed['abis']
            and observed['sha256'] == digest, 'expected test Metro APK')


def reverse_table(output):
    result = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        row = line.split()
        require(len(row) in (2, 3) and row[-2] not in result, 'unrecognized reverse table')
        result[row[-2]] = row[-1]
    return result


def label_of(node):
    return {node.get('text'), node.get('contentDescription'), node.get('label')}


def branch_screen(snapshot, service):
    if snapshot.get('truncated') is not False or not isinstance(snapshot.get('nodes'), list):
        return False
    expected = {'branch-banner': f'Branch {service.branch} {service.epoch[:12]}',
                'branch-account': 'Synthetic user ' + service.alias}
    for name, value in expected.items():
        candidates = [n for n in snapshot['nodes'] if n.get('testId') == name]
        if len(candidates) != 1 or value not in label_of(candidates[0]):
            return False
    return True


class ProbeGuest(AndroidWorker):
    """A fixed test APK on a reserved emulator, never the user's development app."""

    def command(self, *args, timeout=15):
        self._check()
        require(self.boot_id == self._boot_id(), 'guest changed')
        result = self.device.adb_cmd(*args, timeout=timeout).stdout.strip()
        self._check()
        return result

    def check_installed(self, digest):
        base = self.command('shell', 'pm', 'path', PACKAGE)
        require(re.fullmatch(r'package:/data/app/[A-Za-z0-9_./=~+-]+/base\.apk', base), 'unexpected APK path')
        path = base.removeprefix('package:')
        require(self.command('shell', 'sha256sum', path, timeout=30).split() == [digest, path],
                'unexpected installed APK')

    def reverse(self):
        return reverse_table(self.command('reverse', '--list'))

    @contextlib.contextmanager
    def mapping(self, source, target):
        remote, local = f'tcp:{source}', f'tcp:{target}'
        require(remote not in self.reverse(), 'reverse already in use')
        self.command('reverse', '--no-rebind', remote, local)
        try:
            require(self.reverse().get(remote) == local, 'reverse binding failed')
            yield
        finally:
            require(self.reverse().get(remote) == local, 'reverse owner changed')
            self.command('reverse', '--remove', remote)
            require(remote not in self.reverse(), 'reverse survived cleanup')

    @contextlib.contextmanager
    def installation(self, apk, digest):
        def present():
            listing = self.command('shell', 'pm', 'list', 'packages', '-u', PACKAGE)
            require(all(line.startswith('package:') for line in listing.splitlines()), 'invalid package list')
            return 'package:' + PACKAGE in listing.splitlines()

        require(not present(), 'Metro fixture already present')
        try:
            require('Success' in self.command('install', str(apk.resolve()), timeout=120).splitlines(),
                    'Metro fixture installation failed')
            self.check_installed(digest)
            yield
        finally:
            if present():
                # A failed install response can still have published the APK.
                # Never remove a package we cannot identify as ours.
                self.check_installed(digest)
                try:
                    self.command('shell', 'am', 'force-stop', PACKAGE)
                finally:
                    require('Success' in self.command('uninstall', PACKAGE, timeout=60).splitlines(),
                            'fixture removal failed')
                require(not present(), 'fixture survived removal')

    def launch(self, digest):
        require(re.fullmatch('[0-9a-f]{64}', digest), 'invalid bundle pin')
        require(self.command('shell', 'pm', 'clear', PACKAGE) == 'Success', 'fixture reset failed')
        # The digest comes from the local immutable build, never the HTTP response.
        # Only this debuggable test package's private directory is writable.
        self.command('shell', f"run-as {PACKAGE} sh -c 'mkdir -p files && printf %s {digest} >files/branch.sha256'")
        require(self.command('shell', 'run-as', PACKAGE, 'cat', 'files/branch.sha256') == digest,
                'fixture digest pin not installed')
        self.command('shell', 'am', 'start', '-W', '-n', ACTIVITY, timeout=30)

    def snapshot(self):
        self._check()
        result = mcp_snapshot_payload(self.mcp.call_tool('ui_snapshot', {}))
        self._check()
        return result

    def wait(self, predicate, label):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            try:
                tree = self.snapshot()
            except NoActiveWindow:
                self._check()
                time.sleep(.17)
                continue
            if predicate(tree):
                focus = focused_application_window(self.command('shell', 'dumpsys', 'input'))
                if focus and re.fullmatch(r'[0-9a-fA-F]+ ' + re.escape(PACKAGE) + r'/\S+', focus):
                    return tree
            time.sleep(.17)
        raise RuntimeError('no confirmed screen for ' + label)

    def reject(self, digest, expected):
        self.launch(digest)
        tree = self.wait(lambda s: any(expected in label_of(n) for n in s['nodes']), expected)
        require(not any(n.get('testId') in {'branch-banner', 'branch-account'} for n in tree['nodes']),
                'unexpected JavaScript during rejection')
        require(self.command('shell', 'run-as', PACKAGE, 'ls', 'files') == '',
                'an unapproved file survived')

    def confirm(self, service, phase):
        from io import BytesIO
        from PIL import Image
        service.confirm()
        before = self.wait(lambda s: branch_screen(s, service), 'matching bundle and user')
        png = self.mcp.screenshot('png')
        after = self.wait(lambda s: branch_screen(s, service), 'stable branch identity')
        with Image.open(BytesIO(png)) as image:
            require(image.format == 'PNG' and image.width <= 4096 and image.height <= 4096,
                    'bad branch frame')
            color = image.convert('RGB').getpixel((image.width//2, image.height//4))
            expected = {'cedar': (22, 101, 52), 'indigo': (30, 64, 175)}[service.branch]
            require(color == expected, 'wrong branch pixels')
        actual = self.command('shell', 'run-as', PACKAGE, 'sha256sum', 'files/branch.js')
        require(actual.split() == [service.digest, 'files/branch.js'], 'guest file digest mismatch')
        require(service.counts()['users'] == 1, 'expected one synthetic user')
        # Keep the projected fixture nodes and frame private to this lease.
        # The shareable report contains hashes only.
        def projection(snapshot):
            return {'truncated': snapshot['truncated'],
                    'nodes': [{k: n[k] for k in ('testId', 'label', 'contentDescription', 'text') if k in n}
                              for n in snapshot['nodes'] if n.get('testId') in ('branch-banner', 'branch-account')]}
        evidence = private_root(service.root) / 'evidence'
        persist(evidence / (phase + '.png'), png)
        persist(evidence / (phase + '.json'), encode({
            'before': projection(before), 'after': projection(after), 'frame_sha256': sha(png),
            'installed_bundle_sha256': actual.split()[0], 'mock_user_requests': service.counts()['users']}))
        return sha(png)


def paired_workers(args):
    """Use the same authority and admission checks as the production suite."""
    state = Path(os.environ['ASHNAZG_STATE_ROOT'])
    require(state.is_absolute() and state.resolve() == state, 'explicit private state root required')
    require(len(set(args.serials)) == 2 and all(re.fullmatch(r'emulator-[1-9]\d{3,4}', serial)
                                               for serial in args.serials), 'two disposable emulators required')
    return [ProbeGuest(str(args.binary.resolve()), serial, [args.agent, args.fixture],
                       {'api': 35, 'abi': 'x86_64'}) for serial in args.serials]


@contextlib.contextmanager
def pair_lease(args):
    guests = paired_workers(args)
    with contextlib.ExitStack() as cleanup:
        def release(guest):
            admitted = guest.admitted
            verified = guest.release()
            require(not admitted or verified is True, 'release not verified')

        for i, guest in enumerate(guests):
            cleanup.callback(release, guest)
            guest.acquire(i, {'locks': []})
            guest._start()
        require(guests[0].boot_id != guests[1].boot_id and guests[0].device.token != guests[1].device.token
                and guests[0].lease['session_id'] != guests[1].lease['session_id'],
                'guests must have independent boots, tokens and leases')
        yield guests


def account_services(pair, output):
    """Measure a bounded idle interval, never extrapolate it to a whole run."""
    supervisor = RootSpec('supervisor', **process_identity(os.getpid()))
    children = [RootSpec(s.branch, **process_identity(s.process.pid)) for s in pair]
    trace = observe([supervisor], shared=children, duration_s=2, interval_s=.2)
    persist(output / 'accounting.json', encode(trace))
    samples = trace['samples']
    complete = trace['status'] == 'observed' and all(
        row['deduplicated_processes'] >= len(children) and
        row['totals']['rss_bytes'] == row['groups']['supervisor']['rss_bytes']
        for row in samples)
    return {'scope': 'Linux test supervisor tree including two idle Metro and mock processes',
            'status': 'observed' if complete else 'unknown', 'samples': len(samples),
            'interval_s': trace['interval_s'], 'duration_s': trace['duration_s'],
            'peak_rss_bytes': max(r['totals']['rss_bytes'] for r in samples) if complete else None,
            'minimum_duplicate_memberships_removed': min(
                r['deduplicated_processes'] for r in samples) if complete else None}


def experiment(args):
    from .session_isolation_acceptance import roots, bind_bundle_identity
    paths = {k: getattr(args, k) for k in ('binary', 'agent', 'fixture', 'apk')}
    paths.update({'probe': RN / 'js/BranchProbe.js', 'metro_config': RN / 'metro.config.js',
                  'package_json': RN / 'package.json', 'package_lock': RN / 'package-lock.json',
                  'builder': ROOT / 'scripts/branch_services.cjs', 'launcher': Path(__file__)})

    def pins():
        return {key: sha(read(path, 128*MIB)) for key, path in paths.items()}
    before = pins()
    verify_apk(args.binary, args.apk, args.sha256)
    observed = []
    with pair_lease(args) as guests:
        epochs = [g.lease['session_id'] for g in guests]
        directories = [Path(os.environ['ASHNAZG_STATE_ROOT']) / 'sessions' / epoch for epoch in epochs]
        with services(directories, epochs) as pair, contextlib.ExitStack() as stack:
            accounting = account_services(pair, args.output)
            for guest, service in zip(guests, pair):
                guest._check()
                private_root(service.root)
                bind_bundle_identity(roots(service.root), bundle_id=PACKAGE, digest=service.digest)
                app = service.root / 'app' / 'metro.apk'
                persist(app, read(args.apk, 128*MIB))
                verify_apk(args.binary, app, args.sha256)
                stack.enter_context(guest.installation(app, args.sha256))
                require(not any(f'tcp:{p}' in guest.reverse() for p in (PORT, MOCK)), 'reserved port busy')
                stack.enter_context(guest.mapping(MOCK, service.ports[1]))

            # The first guest gets a complete, valid bundle for a different
            # session. The second gets a mismatched asset digest. Neither may
            # start the JS runtime or request a synthetic identity.
            a, b = guests
            cedar, indigo = pair
            a.reject(cedar.digest, 'Metro unavailable')
            with a.mapping(PORT, indigo.ports[0]):
                a.reject(cedar.digest, 'Metro digest rejected')
            with b.mapping(PORT, indigo.ports[0]):
                b.reject(sha(read(indigo.root / 'metro/index.bundle', 16*MIB) + b'\n'),
                         'Metro digest rejected')
            require(indigo.counts()['downloads'] == 3 and all(s.counts()['users'] == 0 for s in pair),
                    'negative controls did not observe the intended service')
            for guest, service in zip(guests, pair):
                stack.enter_context(guest.mapping(PORT, service.ports[0]))
                persist(service.root / 'reverse/mappings.json', encode({
                    'package': PACKAGE, 'apk_sha256': args.sha256, 'source_sha256': service.source,
                    'bundle_sha256': service.digest, 'reverse': {str(PORT): service.ports[0],
                                                                str(MOCK): service.ports[1]}}))

            def launch(guest, service):
                prior = service.counts()['downloads']
                start = time.monotonic_ns()
                guest.launch(service.digest)
                frame = guest.confirm(service, 'initial')
                end = time.monotonic_ns()
                counts = service.counts()
                # One guest request plus one independent host verification.
                require(counts['downloads'] == prior + 2 and counts['refusals'] == 1, 'delivery count changed')
                return {'branch': service.branch, 'start': start, 'end': end, 'source_sha256': service.source,
                        'bundle_sha256': service.digest, 'guest_digest_matches': True,
                        'frame_sha256': frame, 'guest_downloads': 1, 'mock_user_requests': counts['users'],
                        'rejected_foreign_epoch': True}

            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(launch, guest, service) for guest, service in zip(guests, pair)]
                observed = [job.result() for job in jobs]
            overlap = min(row.pop('end') for row in observed) - max(row.pop('start') for row in observed)
            require(overlap > 0, 'launch intervals did not overlap')
            # Both applications must retain their own banner and user after
            # the sibling has loaded. No remount or second mock login.
            for guest, service, row in zip(guests, pair, observed, strict=True):
                row['retained_frame_sha256'] = guest.confirm(service, 'retained')
            require(before == pins(), 'application or fixture inputs changed')
        for guest in guests:
            reverse = guest.reverse()
            require(all(f'tcp:{n}' not in reverse for n in (PORT, MOCK)), 'test reverse leaked')
    return dict(schema=1, scope='Two API 35 React Native Metro fixture builds with synthetic users',
                sha256=before, branches=observed, distinct_boots=True, distinct_tokens=True,
                distinct_service_ports=4, launch_overlap_ns=overlap,
                negative_controls={'wrong_branch': 'digest_rejected', 'stale_asset': 'digest_rejected',
                                   'absent_metro': 'unavailable', 'unexpected_user_requests': 0},
                guest_observations_per_branch=2, verified_uninstalls=2, verified_releases=2,
                reverse_cleanup='verified', services='stopped', accounting=accounting)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serials', nargs=2, required=True)
    for name in ('binary', 'agent', 'fixture', 'apk', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    args = parser.parse_args()
    args.output.mkdir(mode=0o700, exist_ok=False)
    try:
        result = experiment(args)
    except Exception:
        persist(args.output / 'blocked.json', encode({'schema': 1, 'status': 'incomplete'}))
        raise
    persist(args.output / 'report.json', (json.dumps(result, indent=2, sort_keys=True)+'\n').encode())


if __name__ == '__main__':
    main()
