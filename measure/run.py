#!/usr/bin/env python3
"""Measure the first and second runtime start on a disposable hosted runner.

usage: run.py SUITE   (binaries in $BIN, results in $OUT)
Rows go to $OUT/SUITE.jsonl, one per process run, with every phase it printed."""
import json, os, pathlib, platform, re, shutil, statistics, subprocess, sys, tempfile, threading, time

BIN, OUT = pathlib.Path(os.environ['BIN']), pathlib.Path(os.environ['OUT'])
WORK = pathlib.Path(os.environ.get('WORK') or tempfile.mkdtemp()).resolve()
SUITE, ROWS = sys.argv[1], []
MAC = platform.system() == 'Darwin'
SLOW = '''#define _GNU_SOURCE
#include <unistd.h>
#include <stdlib.h>
#include <sys/stat.h>
int fsync(int fd){struct stat s;fstat(fd,&s);if(s.st_size>100000000&&s.st_size<1000000000)sleep(atoi(getenv("SYNC_S")));return 0;}
'''
ALL = {'P_NOGUESTSYNC': '1', 'P_HASHTHREAD': '1', 'P_SPARSE': '1', 'P_OVERLAP': '1'}


def sh(command, check=True):
    print('+', command, flush=True)
    return subprocess.run(command, shell=True, check=check, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT).stdout


def note(row):
    ROWS.append(row)
    with open(OUT / f'{SUITE}.jsonl', 'a') as stream:
        stream.write(json.dumps(row) + '\n')
    print(json.dumps(row), flush=True)


def parse(text):
    phases = {}
    for name, value in re.findall(r'^PHASE (\S+) ([\d.]+)', text, re.M):
        value = float(value)
        if name in phases:
            name = next(f'{name}.{i}' for i in range(2, 99) if f'{name}.{i}' not in phases)
        phases[name] = value
    return phases


def acquire(arm, build='base', switches=None, warm=0, limit=900, root=None, keep=False, wrap=(), label=None, **extra):
    """One process, one private cache."""
    root = pathlib.Path(root or tempfile.mkdtemp(dir=WORK)); cache = root / 'r'
    cache.mkdir(mode=0o700, exist_ok=True)
    began = time.time()
    done = subprocess.run([*wrap, str(BIN / f'acquire-{build}'), str(cache), str(warm), str(limit)],
                          env={**os.environ, **(switches or {})}, text=True, stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    row = {'suite': SUITE, 'arm': arm, 'code': done.returncode, 'wall': round(time.time() - began, 3),
           'at': round(began, 2), 'phases': parse(done.stderr), **extra}
    errors = re.findall(r'^(?:FAILED|REQUEST_ERROR|BODY_ERROR|HTTP) .*', done.stderr, re.M)
    row['http'] = [e for e in errors if e.startswith('HTTP')][:12]
    row['errors'] = [e[:1200] for e in errors if not e.startswith('HTTP')]
    if done.returncode not in (0, 3):
        row['stderr'] = done.stderr[-1500:]
    entries = list((cache / 'entries').glob('*')) if (cache / 'entries').exists() else []
    row['left_in_cache'] = sorted(str(p.relative_to(cache)) for p in cache.rglob('*') if p.is_file())[:30]
    rootfs = next(iter(cache.rglob('assets/rootfs.ext4')), None)
    if rootfs:
        row['rootfs_allocated_mib'] = rootfs.stat().st_blocks * 512 >> 20
    note(row)
    if not keep:
        shutil.rmtree(root, ignore_errors=True)
    return row


# ---- link shaping (Linux): arriving port 443 traffic goes through one ifb device
def device():
    return sh("ip route show default | awk '{print $5; exit}'").strip()


def shape(spec):
    dev = device()
    sh(f'sudo tc filter del dev {dev} ingress pref 1; sudo ip link del ifb9', check=False)
    if not spec:
        return
    sh('sudo modprobe ifb numifbs=0; sudo modprobe sch_tbf; sudo modprobe sch_netem', check=False)
    sh('sudo ip link add ifb9 type ifb && sudo ip link set ifb9 up')
    sh(f'sudo tc qdisc add dev {dev} clsact', check=False)  # the runner may have one already
    sh(f'sudo tc filter add dev {dev} ingress pref 1 protocol ip u32 match ip sport 443 0xffff '
       'action mirred egress redirect dev ifb9')
    sh(f'sudo tc qdisc add dev ifb9 root {spec}')
    print(sh('tc qdisc show dev ifb9'))


def rate(mbit):
    return f'tbf rate {mbit}mbit burst {max(64, mbit * 2)}kb latency 60ms' if mbit else None


def speed_check(mbit):
    text = sh('curl -fsSL -r 0-%d -o /dev/null -w "%%{speed_download}" https://github.com/edufelip/ashnazg/releases/download/v0.3.1/'
              'ashnazg-microvm-v0.3.1-linux-aarch64.tar.xz' % (min(mbit, 200) * 1000000))
    note({'suite': SUITE, 'arm': 'link-check', 'code': 0, 'mbit': mbit, 'phases': {'curl_mbit_per_s': float(text) * 8 / 1e6}})


def rotate(arms, count):
    for index in range(count):
        order = arms[index % len(arms):] + arms[:index % len(arms)]
        for arm in order:
            yield arm


def extract_suite():
    arms = [('base', 'base', {}), ('new-liblzma', 'new', {}), ('hash-thread', 'base', {'P_HASHTHREAD': '1'}),
            ('no-guest-sync', 'base', {'P_NOGUESTSYNC': '1'}), ('sparse', 'base', {'P_SPARSE': '1'}),
            ('overlap', 'base', {'P_OVERLAP': '1', 'P_NOGUESTSYNC': '1'}),
            ('all', 'new', ALL), ('base+sync-assets', 'base', {'P_SYNCASSETS': '1'}),
            ('all+sync-assets', 'new', {**ALL, 'P_SYNCASSETS': '1'})]
    for arm, build, switches in rotate(arms, int(os.environ.get('COUNT', 6))):
        acquire(arm, build, switches, warm=20 if arm == 'base' else 0)


def parts_suite():
    archive = WORK / 'guest.tar.xz'
    sh(f'curl -fsSL -o {archive} https://github.com/edufelip/ashnazg/releases/download/v0.3.1/'
       'ashnazg-microvm-v0.3.1-linux-aarch64.tar.xz')
    for index in range(8):
        for build in ('base', 'new') if index % 2 else ('new', 'base'):
            text = subprocess.run([str(BIN / f'parts-{build}'), str(archive)], text=True, check=True,
                                  stderr=subprocess.PIPE).stderr
            note({'suite': SUITE, 'arm': f'parts-{build}', 'code': 0, 'phases': parse(text)})


def rates_suite(mbit):
    counts = {10: 1, 100: 4, 1000: 6}
    arms = [('base', 'base', {}), ('new-liblzma+thread+nosync', 'new', {'P_HASHTHREAD': '1', 'P_NOGUESTSYNC': '1'}),
            ('all', 'new', ALL)]
    shape(rate(mbit))
    speed_check(mbit)
    for arm, build, switches in rotate(arms, counts[mbit]):
        acquire(arm, build, switches, mbit=mbit)
    shape(None)


def window_suite():
    url = ('https://github.com/edufelip/ashnazg/releases/download/v0.3.1/ashnazg-microvm-v0.3.1-linux-aarch64.tar.xz')
    arms = [('base', {}), ('adaptive', {'P_ADAPTIVE': '1'}), ('window16', {'P_WINDOW16': '1'}), ('curl', None)]
    for delay in (50, 150):
        shape(f'netem delay {delay}ms limit 200000' if delay else None)
        for arm, switches in rotate(arms, 5):
            if switches is None:
                began = time.time(); sh(f'curl -fsSL -o {WORK}/c {url}')
                note({'suite': SUITE, 'arm': arm, 'code': 0, 'delay': delay, 'phases': {'fetch_Guest': time.time() - began}})
            else:
                acquire(arm, 'base', {**switches, 'P_DOWNLOAD_ONLY': '1', 'P_NOGUESTSYNC': '1'}, delay=delay)
    shape(None)


def stale_suite():
    """The guest archive's sync takes S seconds. The production code then asks for the helper."""
    (WORK / 'slow.c').write_text(SLOW)

    sh(f'cc -shared -fPIC -o {WORK}/slow.so {WORK}/slow.c')
    def one(arm, seconds, switches):
        acquire(arm, 'base', {**switches, 'P_DOWNLOAD_ONLY': '1', 'SYNC_S': str(seconds),
                              'LD_PRELOAD': f'{WORK}/slow.so'}, sync=seconds)
    for _ in range(3):
        jobs = [('base', s, {}) for s in (0, 20, 40, 50, 55, 58, 61, 64, 70, 80, 86, 95)]
        jobs += [('no-pool', s, {'P_NOPOOL': '1'}) for s in (0, 64, 80)]
        jobs += [('idle-20s', s, {'P_IDLE20': '1'}) for s in (15, 64, 80)]
        threads = [threading.Thread(target=one, args=j) for j in jobs]
        for thread in threads:
            thread.start(); time.sleep(0.2)
        for thread in threads:
            thread.join()


def cut_suite():
    faults_suite(True)


def natural_suite(mbit):
    """No injected fault but a disk that needs 10 s for the archive: GitHub closes its idle connection meanwhile."""
    (WORK / 'slow.c').write_text(SLOW); sh(f'cc -shared -fPIC -o {WORK}/slow.so {WORK}/slow.c')
    shape(rate(mbit)); speed_check(mbit)
    for index in range(6):
        for arm, switches in (('base', {}),) if index % 3 else (('base', {}), ('idle-20s', {'P_IDLE20': '1'})):
            acquire(arm, 'base', {**switches, 'P_DOWNLOAD_ONLY': '1', 'SYNC_S': '10', 'LD_PRELOAD': f'{WORK}/slow.so'}, mbit=mbit, sync=10)
    shape(None)


def faults_suite(cut_only=False):
    # Two processes, one empty cache. The second must wait, then reuse.
    for _ in range(0 if cut_only else 3):
        shared = pathlib.Path(tempfile.mkdtemp(dir=WORK)); (shared / 'r').mkdir(mode=0o700)
        threads = [threading.Thread(target=acquire, args=(f'pair-{i}',), kwargs={'root': shared, 'keep': True}) for i in range(2)]
        for thread in threads:
            thread.start(); time.sleep(0.3)
        for thread in threads:
            thread.join()
        shutil.rmtree(shared)
    # Little disk space.
    for mib in () if cut_only else (150, 1500, 4300, 4700):
        for arm, build, switches in (('disk-base', 'base', {}), ('disk-all', 'new', ALL)):
            image, mount = WORK / 'disk.img', WORK / 'mnt'
            mount.mkdir(exist_ok=True)
            sh(f'truncate -s {mib}M {image} && mkfs.ext4 -q -m 0 -O ^has_journal {image} && sudo mount -o loop {image} {mount} && sudo chown $(id -u) {mount}')
            root = mount / 'x'; root.mkdir()
            acquire(arm, build, switches, root=root, disk_mib=mib)
            sh(f'sudo umount {mount}; rm -f {image}')
    # The connection breaks in the middle, then a second try. Throttled so that the moment is known.
    shape(rate(200))
    def cut(kind, after, seconds):
        time.sleep(after)
        target = 'REJECT --reject-with tcp-reset' if kind == 'reset' else 'DROP'
        chain = 'OUTPUT -p tcp --dport 443' 
        sh(f'sudo iptables -I {chain} -j {target}' + ('; sudo iptables -I INPUT -p tcp --sport 443 -j DROP' if kind == 'silent' else ''))
        time.sleep(seconds)
        sh(f'sudo iptables -D {chain} -j {target}' + ('; sudo iptables -D INPUT -p tcp --sport 443 -j DROP' if kind == 'silent' else ''))
    for kind, seconds in (('reset', 3), ('silent', 20), ('silent', 100)):
        root = pathlib.Path(tempfile.mkdtemp(dir=WORK))
        thread = threading.Thread(target=cut, args=(kind, 6, seconds)); thread.start()
        acquire(f'{kind}-{seconds}s', root=root, keep=True, limit=150)
        thread.join()
        acquire(f'{kind}-{seconds}s-again', root=root)
    shape(None)


# ---- final measurements: real base and fix commits, built by prepare.py
ARCHIVE_URL = ('https://github.com/edufelip/ashnazg/releases/download/v0.3.1/'
               'ashnazg-microvm-v0.3.1-linux-aarch64.tar.xz')
SHIM = r'''#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>
static int number(const char*n){const char*v=getenv(n);return v?atoi(v):0;}
int fsync(int fd){struct stat s;fstat(fd,&s);if(s.st_size>100000000&&s.st_size<1000000000)sleep(number("SYNC_S"));return 0;}
ssize_t write(int fd,const void*b,size_t n){static ssize_t(*real)(int,const void*,size_t);
if(!real)real=dlsym(RTLD_NEXT,"write");if(n>1000&&number("WRITE_US")){struct stat s;fstat(fd,&s);if(S_ISREG(s.st_mode))usleep(number("WRITE_US"));}return real(fd,b,n);}
'''


def shim():
    (WORK / 'shim.c').write_text(SHIM)
    sh(f'cc -shared -fPIC -o {WORK}/shim.so {WORK}/shim.c -ldl')
    return {'LD_PRELOAD': f'{WORK}/shim.so'}


def mac_delay(ms):
    sh('sudo pfctl -d; sudo dnctl -q flush', check=False)
    if ms:
        sh(f'sudo dnctl pipe 1 config delay {ms} queue 100')
        sh("(cat /etc/pf.conf; echo 'dummynet in proto tcp from any port 443 to any pipe 1') | sudo pfctl -f - ; sudo pfctl -e", check=False)


def window_final(name):
    """w-DELAY[-loss|-full] | w-rateN | w-slowdisk"""
    pair, only = ['base', 'window'], {'P_DOWNLOAD_ONLY': '1'}
    delay = int((re.match(r'w-(\d+)', name) or [0, 0])[1])
    if name.startswith('w-rate'):
        mbit = int(name[6:]); shape(rate(mbit)); speed_check(mbit)
        for arm in rotate(pair, 2 if mbit <= 10 else 4):
            acquire(arm, arm, only, mbit=mbit)
    elif name == 'w-slowdisk':
        # Synthetic: every write of network data takes 0.4 ms longer, so the disk is slower than the link.
        for arm in rotate(pair, 6):
            acquire(arm, arm, {**only, **shim(), 'WRITE_US': '400'}, case='slow-writes')
    else:
        if MAC:
            mac_delay(delay)
        else:
            shape(f'netem delay {delay}ms limit 200000' + (' loss 0.1%' if 'loss' in name else '') if delay else None)
        if delay:
            print(sh('curl -o /dev/null -sSL -w "connect %{time_connect} first %{time_starttransfer}\\n" https://github.com/robots.txt'))
        for arm in rotate(pair, 5 if 'full' in name else 10):
            acquire(arm, arm, {} if 'full' in name else only, delay=delay)
    if not MAC:
        shape(None)


def stale_final():
    base = shim()
    def one(arm, seconds):
        acquire(arm, arm, {**base, 'P_DOWNLOAD_ONLY': '1', 'SYNC_S': str(seconds)}, sync=seconds)
    for _ in range(3):
        threads = [threading.Thread(target=one, args=(arm, s)) for s in (0, 15, 30, 64, 70, 80, 86, 95) for arm in ('base', 'window')]
        for thread in threads:
            thread.start(); time.sleep(0.2)
        for thread in threads:
            thread.join()


def cut_final():
    shape(rate(200))
    def cut(kind):
        time.sleep(4)
        rule = ('-p tcp --dport 443 -j REJECT --reject-with tcp-reset', '-p tcp --dport 443 -j DROP')[kind == 'silent']
        sh(f'sudo iptables -I OUTPUT {rule} || sudo iptables-legacy -I OUTPUT {rule}', check=False)
        print(sh('sudo ss -K dport = 443', check=False) if kind == 'reset' else '')
        time.sleep(3 if kind == 'reset' else 60)
        sh(f'sudo iptables -D OUTPUT {rule} || sudo iptables-legacy -D OUTPUT {rule}', check=False)
    for kind in ('reset', 'silent'):
        for arm in rotate(['base', 'window'], 3 if kind == 'reset' else 2):
            root = pathlib.Path(tempfile.mkdtemp(dir=WORK))
            thread = threading.Thread(target=cut, args=(kind,)); thread.start()
            acquire(arm, arm, {}, root=root, keep=True, limit=120, case=kind)
            thread.join()
            acquire(arm, arm, {}, root=root, case=f'{kind}, then again')
    shape(None)


def assets_of(root):
    return next(pathlib.Path(root).rglob('assets/rootfs.ext4')).parent


def sha(path):
    import hashlib
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def intact(root):
    """Does every published file match the manifest and the receipt that the acquisition wrote?"""
    entries = [p for p in (pathlib.Path(root) / 'r/entries').glob('*')] if (pathlib.Path(root) / 'r/entries').exists() else []
    if not entries:
        return 'no entry'
    try:
        receipt = json.loads((entries[0] / 'integrity.json').read_text())
        bad = [m['name'] for m in receipt['members']
               if not (entries[0] / 'assets' / m['name']).exists() or sha(entries[0] / 'assets' / m['name']) != m['sha256']]
        return 'intact' if not bad else 'damaged: ' + ' '.join(bad)
    except Exception as error:
        return f'damaged: {type(error).__name__}'


def extract_final():
    arms = ['base', 'nosync', 'extract']
    for arm in rotate(arms, int(os.environ.get('COUNT', 10))):
        acquire(arm, arm)


def same_final():
    """Byte identity, and every hole of the new file against the bytes the old code wrote."""
    roots = {}
    for arm in ('base', 'extract'):
        roots[arm] = pathlib.Path(tempfile.mkdtemp(dir=WORK)); acquire(arm, arm, root=roots[arm], keep=True)
    old, new = assets_of(roots['base']), assets_of(roots['extract'])
    names = sorted(p.name for p in old.iterdir())
    assert names == sorted(p.name for p in new.iterdir()) and len(names) == 11, names
    for name in names:
        same = subprocess.run(['cmp', str(old / name), str(new / name)]).returncode == 0
        size, holes, at, nonzero = (new / name).stat().st_size, 0, 0, 0
        with open(new / name, 'rb') as a, open(old / name, 'rb') as b:
            while at < size:
                hole = os.lseek(a.fileno(), at, os.SEEK_HOLE)
                if hole >= size:
                    break
                try: data = os.lseek(a.fileno(), hole, os.SEEK_DATA)
                except OSError: data = size
                b.seek(hole); left = data - hole; holes += left
                while left:
                    part = b.read(min(left, 1 << 22)); left -= len(part); nonzero += len(part) - part.count(0)
                at = data
        note({'suite': SUITE, 'arm': 'identity', 'case': name, 'code': 0 if same and not nonzero else 1, 'same': same, 'size': size,
              'hole_bytes': holes, 'nonzero_in_holes': nonzero, 'phases': {},
              'allocated_mib': [(old / name).stat().st_blocks * 512 >> 20, (new / name).stat().st_blocks * 512 >> 20]})


def disk_final():
    for mib in (150, 700, 1000, 1500, 4300, 4700):
        for arm in ('base', 'extract'):
            image, mount = WORK / 'disk.img', WORK / 'mnt'; mount.mkdir(exist_ok=True)
            sh(f'truncate -s {mib}M {image} && mkfs.ext4 -q -m 0 -O ^has_journal {image} && sudo mount -o loop {image} {mount} && sudo chown $(id -u) {mount}')
            root = mount / 'x'; root.mkdir()
            row = acquire(arm, arm, root=root, disk_mib=mib, keep=True)
            print('left behind:', row['left_in_cache'] if row['code'] else 'entry', intact(root))
            sh(f'sudo umount {mount}; rm -f {image}')


def kill_final():
    """kill -9 at one moment after another, then a normal start in the same cache."""
    for arm in ('extract', 'base'):
        for at in (0.5, 2, 4, 6, 8, 10, 12, 14, 16) if arm == 'extract' else (4, 12):
            root = pathlib.Path(tempfile.mkdtemp(dir=WORK)); (root / 'r').mkdir(mode=0o700)
            process = subprocess.Popen([str(BIN / f'acquire-{arm}'), str(root / 'r'), '0', '900'], stderr=subprocess.DEVNULL)
            time.sleep(at); done = process.poll(); process.kill(); process.wait()
            after = intact(root)
            left = sorted(str(p.relative_to(root / 'r')) for p in (root / 'r').rglob('*') if p.is_file())
            row = acquire(arm, arm, root=root, keep=True, case='after kill -9')
            note({'suite': SUITE, 'arm': arm, 'case': f'kill at {at}s', 'code': 0, 'phases': {}, 'had_finished': done is not None,
                  'visible_after_kill': after, 'files_left': left[-6:], 'next_start': row['code'], 'final': intact(root)})
            shutil.rmtree(root)


def power_final():
    """The disk stops accepting writes N seconds after the acquisition reported success. Then remount and look."""
    image, mount = WORK / 'power.img', WORK / 'power'; mount.mkdir()
    sh(f'truncate -s 9G {image}'); loop = sh(f'sudo losetup -f --show {image}').strip()
    size = sh(f'sudo blockdev --getsz {loop}').strip()
    def table(kind, load='load'):
        line = f'0 {size} linear {loop} 0' if kind == 'linear' else f'0 {size} error'
        sh(f"echo '{line}' | sudo dmsetup {load} power")
    table('linear', 'create')
    for index in range(3):
        for after in (0, 8):
            for arm in rotate(['base', 'nosync', 'extract'], 1):
                sh('sudo mkfs.ext4 -q -F -m 0 /dev/mapper/power')
                sh(f'sudo mount /dev/mapper/power {mount} && sudo chown $(id -u) {mount}')
                root = mount / 'x'; root.mkdir()
                row = acquire(arm, arm, root=root, keep=True, case='before the power loss')
                time.sleep(after)
                sh('sudo dmsetup suspend --noflush --nolockfs power'); table('error'); sh('sudo dmsetup resume power')
                sh(f'sudo umount {mount} || sudo umount -l {mount}')
                sh('sudo dmsetup suspend --noflush --nolockfs power'); table('linear'); sh('sudo dmsetup resume power')
                sh('sync; echo 3 | sudo tee /proc/sys/vm/drop_caches')
                sh(f'sudo mount /dev/mapper/power {mount}')
                state = intact(root)
                again = acquire(arm, arm, root=root, keep=True, case='start after the power loss')
                note({'suite': SUITE, 'arm': arm, 'case': f'power lost {after}s after success', 'code': 0, 'phases': {},
                      'state': state, 'next_start': again['code'], 'errors': again['errors'], 'after_next_start': intact(root)})
                sh(f'sudo umount {mount}')


def summary():
    groups = {}
    for row in ROWS:
        key = tuple((k, row[k]) for k in ('arm', 'mbit', 'delay', 'sync', 'disk_mib', 'case') if k in row)
        groups.setdefault(key, []).append(row)
    lines = [f'## {SUITE} on {platform.system()} {platform.machine()}', '']
    for key, rows in groups.items():
        name = ' '.join(f'{v}' if k == 'arm' else f'{k}={v}' for k, v in key)
        lines.append(f'### {name}: n={len(rows)}, exit codes {[r["code"] for r in rows]}')
        names = list(dict.fromkeys(p for r in rows for p in r['phases']))
        for p in names:
            v = sorted(r['phases'][p] for r in rows if p in r['phases'])
            lines.append(f'- {p}: p50 {statistics.median(v):.3f} (min {v[0]:.3f}, max {v[-1]:.3f}, n={len(v)})')
        for error in dict.fromkeys(e for r in rows for e in r.get('errors', [])):
            lines.append(f'- `{error[:300]}`')
        lines.append('')
    (OUT / f'{SUITE}.md').write_text('\n'.join(lines))


OUT.mkdir(parents=True, exist_ok=True)
(OUT / 'machine.txt').write_text(sh('uname -a; (nproc && lscpu && df -h . && free -m) || sysctl hw.ncpu hw.memsize machdep.cpu.brand_string', check=False))
try:
    if SUITE.startswith('rate-'):
        rates_suite(int(SUITE[5:]))
    elif SUITE.startswith('w-'):
        window_final(SUITE)
    elif SUITE.startswith('natural-'):
        natural_suite(int(SUITE[8:]))
    else:
        {'extract': extract_suite, 'parts': parts_suite, 'window': window_suite, 'stale': stale_suite,
         'faults': faults_suite, 'cut': cut_suite, 'stale-final': stale_final, 'cut-final': cut_final, 'x-time': extract_final, 'x-same': same_final,
         'x-disk': disk_final, 'x-kill': kill_final, 'x-power': power_final}[SUITE]()
finally:
    summary()
