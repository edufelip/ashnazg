"""Optional Linux user scopes and Ashnazg admission for a staged emulator trial."""
from pathlib import Path
import subprocess
import time
import uuid

from .ci_emulator import check_port_available
from .suite_android import AndroidWorker
from .suite_io import MIB, decode


SCOPE_MIB = 4608


class Admissions:
    """Reserve the complete port set until shutdown, including failed startup."""

    def __init__(self, binary, adb):
        self.binary = str(Path(binary).resolve(strict=True))
        self.adb = adb
        self.entries = []

    def reserve(self, allocation, command):
        index = len(self.entries)
        serial = f"emulator-{allocation['console_port']}"
        worker = AndroidWorker(self.binary, serial, [], {})
        scope = f'ashnazg-avd-{uuid.uuid4().hex}.scope'
        row = {'index': index, 'requested_ns': time.monotonic_ns(), 'released': False}
        self.entries.append((worker, scope, row))
        worker.acquire(index, {'locks': [f'port.{value}' for value in sorted(allocation.values())]})
        row['admitted_ns'] = time.monotonic_ns()
        check_port_available(self.adb, allocation['console_port'])
        worker._check()
        # The generic ADB lease budgets work on a booted device. A new
        # emulator can consume the entire scope limit before it is ready.
        # Re-sample after obtaining the exclusive boot permit. This slot is
        # already held, so the count of additional free slots is irrelevant.
        info = decode(subprocess.run([self.binary, 'capacity'], check=True,
                                     capture_output=True, timeout=5).stdout)
        limit = info.get('limit') if isinstance(info, dict) else None
        headroom = limit.get('memory') if isinstance(limit, dict) else None
        row['scope_limit_bytes'] = SCOPE_MIB * MIB
        if type(headroom) is int and headroom >= 0:
            row['startup_headroom_bytes'] = headroom
        if (not isinstance(limit, dict) or limit.get('pressure') is not False
                or row.get('startup_headroom_bytes', 0) < row['scope_limit_bytes']):
            raise RuntimeError('insufficient or unknown emulator startup headroom')
        return ['systemd-run', '--user', '--quiet', '--scope', '--unit', scope,
                f'--property=MemoryMax={SCOPE_MIB}M', '--property=MemorySwapMax=0', *command]

    def sample(self, record):
        worker, scope, row = self.entries[record['index']]
        worker._check()
        proc = record['process']
        if proc.poll() is not None:
            raise RuntimeError('emulator exited before accounting')
        path, = [line[3:] for line in Path(f'/proc/{proc.pid}/cgroup').read_text().splitlines()
                 if line.startswith('0::/')]
        if '..' in Path(path).parts or Path(path).name != scope:
            raise RuntimeError('emulator did not enter its own cgroup')
        root = Path('/sys/fs/cgroup') / path.lstrip('/')
        memory = dict(line.split() for line in (root / 'memory.stat').read_text().splitlines())
        sample = {'at_ns': time.monotonic_ns(),
                  'current_bytes': int((root / 'memory.current').read_text()),
                  'peak_bytes': int((root / 'memory.peak').read_text()),
                  'anon_bytes': int(memory['anon']), 'file_bytes': int(memory['file'])}
        if proc.poll() is not None:
            raise RuntimeError('emulator exited during accounting')
        if 'ready' not in row:
            row['ready'] = sample
            worker._check('ready')
        else:
            row['all_ready'] = sample

    def finish(self, receipt):
        # A worker without a complete disposal proof must stay charged.
        released = True
        receipt['startup_capacity_policy'] = 'scope-v1'
        receipt['admission'] = [r for _, _, r in self.entries]
        for worker, scope, row in reversed(self.entries):
            try:
                if worker.admitted:
                    deadline = time.monotonic() + 8
                    while True:
                        check = subprocess.run(['systemctl', '--user', 'show', '--property=ActiveState',
                                                '--value', scope], text=True, capture_output=True, timeout=4)
                        if check.stdout.strip() == 'inactive' and check.returncode == 0:
                            break
                        if time.monotonic() >= deadline:
                            raise RuntimeError('scope termination unverified')
                        time.sleep(.1)
                    if not receipt['cleanup']['staging_removed']:
                        raise RuntimeError('temporary copy retained')
                row['released'] = worker.release()
                row['finished_ns'] = time.monotonic_ns()
                released &= row['released']
            except Exception:
                released = False
                if worker.host is not None:
                    # EOF leaves the charged reservation available for explicit reconciliation.
                    # A host that ignores it must not stop the remaining releases.
                    try:
                        worker.host.stdin.close()
                        worker.host.wait(timeout=10)
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        receipt['errors'].append('admission host did not exit after its input closed')
        if not released:
            receipt['errors'].append('emulator admission or release incomplete')
