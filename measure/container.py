#!/usr/bin/env python3
"""Container path: image pull, Android boot and first tool result. usage: container.py boot|pull|deadline"""
import json, os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time
sys.argv, MODE = [sys.argv[0], 'container-' + sys.argv[1]], sys.argv[1]
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = pathlib.Path(os.environ['OUT']); OUT.mkdir(parents=True, exist_ok=True)
ARM = os.uname().machine == 'aarch64'
X64_IMAGE = 'redroid/redroid@sha256:81889852444606824d33eb0232fa5813bce3f0993afe871785120af0d7c991ad'
GUEST_IMAGE = 'redroid/redroid@sha256:b51bde9cef80f7bd7581148192f2b2f4d41f23c6344cfe88eceeb8ddd67490ee'


def note(row):
    with open(OUT / f'{sys.argv[1]}.jsonl', 'a') as stream:
        stream.write(json.dumps(row) + '\n')
    print(json.dumps(row), flush=True)


def sh(command, check=True, env=None):
    print('+', command, flush=True)
    done = subprocess.run(command, shell=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    print(done.stdout[-2500:], flush=True)
    if check and done.returncode:
        raise SystemExit(f'failed: {command}')
    return done.stdout


def shape(mbit):
    dev = sh("ip route show default | awk '{print $5; exit}'").strip()
    sh(f'sudo tc filter del dev {dev} ingress pref 1; sudo ip link del ifb9', check=False)
    if mbit:
        sh('sudo modprobe ifb numifbs=0; sudo modprobe sch_tbf', check=False)
        sh('sudo ip link add ifb9 type ifb && sudo ip link set ifb9 up')
        sh(f'sudo tc qdisc add dev {dev} clsact', check=False)  # the runner may have one already
        sh(f'sudo tc filter add dev {dev} ingress pref 1 protocol ip u32 match ip sport 443 0xffff action mirred egress redirect dev ifb9')
        sh(f'sudo tc qdisc add dev ifb9 root tbf rate {mbit}mbit burst {max(64, mbit * 2)}kb latency 60ms')


def boot():
    """The real supervisor. 'fast' polls every 0.25 s until Android has booted; both keep the 1 s gap between the two window checks."""
    fast = ROOT / 'scripts' / 'redroid_fast.py'
    text = (ROOT / 'scripts/redroid.py').read_text()
    old = '            time.sleep(min(1.0, self._remaining()))'
    assert text.count(old) == 1
    fast.write_text(text.replace(old, "            time.sleep(min(1.0 if previous_window is not None else 0.25, self._remaining()))"))
    child = ('import subprocess,sys;sys.path.insert(0,".");from pathlib import Path;'
             'sys.argv=["benchmark","--iterations","1","--output",sys.argv[1]];'
             'import scripts.benchmark as b;raise SystemExit(b.main())')
    image = GUEST_IMAGE if ARM else X64_IMAGE
    profile = ['--image-profile', 'android15-64only'] if ARM else []
    for index in range(int(os.environ.get('COUNT', 10))):
        for arm in ('base', 'fast') if index % 2 else ('fast', 'base'):
            out = pathlib.Path(tempfile.mkdtemp()) / 'o'
            cold = index == 0 and arm == 'fast' or index == 1 and arm == 'base'
            if cold:
                sh(f'sudo docker rmi -f {image}; docker image prune -af', check=False)
            bench = out.parent / 'bench.json'
            began = time.time()
            script = 'redroid_fast.py' if arm == 'fast' else 'redroid.py'
            with_tools = index < 4
            command = ['python3', '-c', child, str(bench)] if with_tools else ['true']
            done = subprocess.run(['python3', f'scripts/{script}', 'run', '--output-dir', str(out), '--adb-port', '5555',
                                   '--timeout', '600', *profile, '--', *command], cwd=ROOT, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            receipt = next((json.loads(p.read_text()) for p in out.rglob('*.json') if 'setup_timings_seconds' in p.read_text()), {})
            setup = json.loads(bench.read_text()) if bench.exists() else {}
            note({'suite': MODE, 'arm': arm, 'cold': cold, 'code': done.returncode, 'wall': time.time() - began,
                  'timings': receipt.get('setup_timings_seconds'), 'tools': setup.get('setup'),
                  'first': {k: v.get('samples_ms') for k, v in (setup.get('benchmarks') or {}).items()},
                  'output': done.stdout[-1200:] if done.returncode else ''})


def daemon(root):
    """The Docker version and storage driver of the native guest, in a private data directory."""
    sh('sudo true')
    log = open(OUT / 'dockerd.log', 'ab')
    sh(f'sudo rm -f {root}/run/docker.pid', check=False)
    process = subprocess.Popen(['sudo', 'env', f'PATH={root}/docker:' + os.environ['PATH'], f'{root}/docker/dockerd',
                                '--data-root', f'{root}/data', '--exec-root', f'{root}/run', '-p', f'{root}/run/docker.pid',
                                '-H', f'unix://{root}/d.sock', '--storage-driver=overlay2', '--iptables=false', '--ip6tables=false', '--bridge=none'],
                               stdout=log, stderr=log)
    for _ in range(120):
        if subprocess.run(['sudo', f'{root}/docker/docker', '-H', f'unix://{root}/d.sock', 'info'], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0:
            return process
        time.sleep(0.5)
    raise SystemExit('dockerd did not start')


def stop(root, process):
    sh(f'sudo kill -TERM $(sudo cat {root}/run/docker.pid)', check=False)
    process.wait(timeout=60)


def pull(root, limit):
    """Returns seconds until the download ended and until the pull ended, or None at the limit."""
    process = subprocess.Popen(['script', '-qfec', f'sudo {root}/docker/docker -H unix://{root}/d.sock pull {GUEST_IMAGE}', '/dev/null'],
                               stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, start_new_session=True)
    began, downloaded, last, tail = time.time(), None, '', b''
    os.set_blocking(process.stdout.fileno(), False)
    while process.poll() is None and time.time() - began < limit:
        data = process.stdout.read() or b''
        tail = (tail + data)[-4000:]
        text = tail.decode('utf-8', 'replace')
        found = re.findall(r'Downloading[^\r\n]*?([\d.]+\s?[kMG]?B/[\d.]+\s?[kMG]?B)', text)
        last = found[-1] if found else last
        if downloaded is None and ('Download complete' in text or 'Extracting' in text):
            downloaded = time.time() - began
        time.sleep(0.05)
    finished = process.poll()
    seconds = time.time() - began
    if finished is None:
        os.killpg(process.pid, signal.SIGINT); sh(f"sudo pkill -INT -f 'd.sock pull'", check=False); process.wait(timeout=30)
    return {'code': finished, 'downloaded': downloaded, 'seconds': seconds, 'last_progress': last}


def engine():
    root = pathlib.Path(tempfile.mkdtemp(dir=os.environ.get('WORK')))
    arch = 'aarch64' if ARM else 'x86_64'
    sh(f'curl -fsSL https://download.docker.com/linux/static/stable/{arch}/docker-28.3.3.tgz | tar xz -C {root}')
    return root


def pulls():
    root = engine()
    for mbit in (0, 0, 0, 0, 0, 1000, 1000, 100):
        shape(mbit)
        process = daemon(root)
        note({'suite': MODE, 'arm': 'pull', 'mbit': mbit, **pull(root, 600)})
        stop(root, process); sh(f'sudo rm -rf {root}/data')
    shape(0)


def deadline(mbit):
    """The helper allows 300 s for the whole guest start. Stop the engine there, as the guest does, then try again."""
    root = engine(); shape(mbit)
    for attempt in (1, 2):
        process = daemon(root)
        row = pull(root, 300)
        stop(root, process)
        note({'suite': MODE, 'arm': f'attempt-{attempt}', 'mbit': mbit, **row,
              'left_mib': sh(f'sudo du -sm {root}/data | cut -f1').strip()})
    shape(0)


def supervisor(limit, label, source=ROOT, **extra):
    out = pathlib.Path(tempfile.mkdtemp()) / 'o'; began = time.time()
    profile = ['--image-profile', 'android15-64only'] if ARM else []
    done = subprocess.run(['python3', 'scripts/redroid.py', 'run', '--output-dir', str(out), '--adb-port', '5555', '--timeout', str(limit),
                           *profile, '--', 'true'], cwd=source, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    receipt = next((json.loads(p.read_text()) for p in out.rglob('receipt.json')), {})
    note({'suite': MODE, 'arm': label, 'code': done.returncode, 'wall': time.time() - began, 'timings': receipt.get('setup_timings_seconds'),
          'failure': receipt.get('failure'), 'phase': receipt.get('startup_phase'), 'identity': receipt.get('image_identity'),
          'platform_digest': receipt.get('platform_digest'), 'pull': receipt.get('image_pull'), 'output': done.stdout[-700:], **extra})


def limits():
    """The Action's default 180 s limit on a slow link, then a start with the image present but no registry."""
    image = GUEST_IMAGE if ARM else X64_IMAGE
    sh('docker info | grep -iE "server version|storage driver|driver-type"', check=False)
    sh(f'docker rmi -f {image}; docker image prune -af', check=False)
    shape(40)
    supervisor(180, 'default-limit-1', mbit=40); supervisor(180, 'default-limit-2', mbit=40)
    shape(0)
    supervisor(600, 'full-speed')
    for command in ('docker context inspect --format "{{.Endpoints.docker.Host}}"', f'docker buildx imagetools inspect --raw {image}', 'adb devices -l'):
        times = []
        for _ in range(10):
            began = time.time(); subprocess.run(command, shell=True, check=True, stdout=subprocess.DEVNULL); times.append(round(time.time() - began, 3))
        note({'suite': MODE, 'arm': 'preflight-step', 'command': command.split('{')[0][:50], 'seconds': times})
    sh('sudo iptables -I OUTPUT -p tcp --dport 443 -j REJECT --reject-with tcp-reset')
    supervisor(180, 'image-present-no-registry')
    sh('sudo iptables -D OUTPUT -p tcp --dport 443 -j REJECT --reject-with tcp-reset')


def offline():
    """Image present, registry name not reachable: the state of a second start without internet."""
    supervisor(600, 'online')
    supervisor(180, 'online-again')
    sh("echo '127.0.0.1 registry-1.docker.io auth.docker.io' | sudo tee -a /etc/hosts")
    for _ in range(3):
        supervisor(180, 'image-present-no-registry')


def offline_final():
    """Real base and fix commits. The image is here; the registry's name does or does not resolve."""
    trees = {'base': pathlib.Path(os.environ['TREES']) / 'base', 'offline': pathlib.Path(os.environ['TREES']) / 'offline'}
    image = GUEST_IMAGE if ARM else X64_IMAGE
    supervisor(600, 'offline', trees['offline'], case='first start, pulls the image')
    for index in range(5):
        for arm in ('base', 'offline') if index % 2 else ('offline', 'base'):
            supervisor(180, arm, trees[arm], case='image here, registry reachable')
    sh("echo '127.0.0.1 registry-1.docker.io auth.docker.io' | sudo tee -a /etc/hosts")
    for index in range(4):
        for arm in ('base', 'offline') if index % 2 else ('offline', 'base'):
            supervisor(180, arm, trees[arm], case='image here, registry unreachable')
    # The same bytes under a tag only: no digest is recorded, so this must not start offline.
    sh(f'docker image inspect --format "{{{{.RepoDigests}}}} {{{{.RepoTags}}}}" {image}')
    sh(f'docker tag {image} redroid/redroid:local-copy && docker image rm {image}', check=False)
    sh('docker image inspect --format "{{.Id}} {{.RepoDigests}} {{.RepoTags}}" redroid/redroid:local-copy', check=False)
    for arm in trees:
        supervisor(180, arm, trees[arm], case='only a tag here, registry unreachable')


def slow_final(mbit):
    """The Action's default 180 s limit, no image yet, base and fix."""
    trees = {name: pathlib.Path(os.environ['TREES']) / name for name in ('base', 'slow')}
    image = GUEST_IMAGE if ARM else X64_IMAGE
    shape(mbit)
    for index in range(2 if mbit >= 40 else 1):
        for arm in ('base', 'slow') if index % 2 == 0 else ('slow', 'base'):
            sh(f'docker rmi -f {image}; docker image prune -af', check=False)
            supervisor(180, arm, trees[arm], case=f'no image, {mbit} Mbit/s')
    supervisor(180, 'slow', trees['slow'], case='image here')
    shape(0)


def faults_final():
    tree = pathlib.Path(os.environ['TREES']) / 'slow'; image = GUEST_IMAGE if ARM else X64_IMAGE
    import threading
    def fault(kind):
        time.sleep(25)
        if kind == 'sigterm':
            sh("pkill -TERM -f 'scripts/redroid.py run'", check=False); return
        sh('sudo iptables -I INPUT -p tcp --sport 443 -j DROP')
        time.sleep(60 if kind == 'silent for 60 s' else 200)
        sh('sudo iptables -D INPUT -p tcp --sport 443 -j DROP')
    for kind in ('sigterm', 'silent for 60 s', 'silent for good'):
        sh(f'docker rmi -f {image}; docker image prune -af', check=False); shape(100)
        thread = threading.Thread(target=fault, args=(kind,)); thread.start()
        supervisor(180, 'slow', tree, case=kind); thread.join()
        sh("ps aux | grep '[d]ocker pull'; docker ps -a", check=False)
    shape(0); supervisor(180, 'slow', tree, case='next start at full speed')


def guest_final(mbit):
    """The guest's Docker version and storage driver on a slow link, through the supervisor's own download step."""
    root = engine(); process = daemon(root); shape(mbit)
    sh(f'sudo chmod 666 {root}/d.sock')
    script = ('import sys,time,json,pathlib;sys.path.insert(0,sys.argv[1]);from scripts import redroid;'
              's=redroid.RedroidSupervisor(output_dir=pathlib.Path("."),docker_path=sys.argv[2],image_profile="android15-64only",timeout=600);'
              's.architecture=sys.argv[3];s.deadline=time.monotonic()+600;s._pull_image();s._pull_image();print(json.dumps([s.receipt,s._remaining()]))')
    began = time.time()
    done = subprocess.run(['python3', '-c', script, str(pathlib.Path(os.environ['TREES']) / 'slow'), f'{root}/docker/docker', 'arm64' if ARM else 'amd64'],
                          env={**os.environ, 'DOCKER_HOST': f'unix://{root}/d.sock'}, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    note({'suite': MODE, 'arm': 'slow', 'mbit': mbit, 'code': done.returncode, 'seconds': time.time() - began, 'out': done.stdout[-500:], 'err': done.stderr[-1500:]})
    stop(root, process); shape(0)


def partial_final():
    """Does an interrupted download continue? Both image stores of the guest's Docker version, daemon kept and daemon restarted."""
    global daemon
    plain = daemon
    for store in ('containerd',):  # overlay2 was measured in run 51905161179
        for restart in (True,):
            root = engine()
            if store == 'containerd':
                (root / 'config.json').write_text('{"features":{"containerd-snapshotter":true}}')
                real = root / 'docker/dockerd-real'; sh(f'mv {root}/docker/dockerd {real}')
                (root / 'docker/dockerd').write_text(f'#!/bin/bash\nargs=(); for a in "$@"; do [ "$a" = --storage-driver=overlay2 ] || args+=("$a"); done\nexec {real} --config-file {root}/config.json "${{args[@]}}"\n')
                sh(f'chmod +x {root}/docker/dockerd')
            process = plain(root)
            sh(f'sudo {root}/docker/docker -H unix://{root}/d.sock info | grep -A2 "Storage Driver"')
            shape(100)
            note({'suite': MODE, 'arm': store, 'restart': restart, 'try': 1, **pull(root, 40)})
            if restart:
                stop(root, process); sh('sudo systemctl restart containerd'); process = plain(root)
            note({'suite': MODE, 'arm': store, 'restart': restart, 'try': 'left', 'mib': sh(f'sudo du -sm {root}/data | cut -f1').strip()})
            note({'suite': MODE, 'arm': store, 'restart': restart, 'try': 2, **pull(root, 300)})
            shape(0); stop(root, process); sh(f'sudo rm -rf {root}')


if MODE.startswith('slow-'): slow_final(int(MODE[5:]))
elif MODE.startswith('guest-'): guest_final(int(MODE[6:]))
elif MODE == 'pull-faults': faults_final()
elif MODE == 'partial': partial_final()
elif MODE == 'offline-final': offline_final()
elif MODE == 'boot': boot()
elif MODE == 'offline': offline()
elif MODE == 'limits': limits()
elif MODE == 'pull': pulls()
else: deadline(int(MODE.split('-')[1]))
