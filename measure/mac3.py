#!/usr/bin/env python3
"""macOS: the helper from this source, as it is and with the template check moved to where the template is used."""
import json, os, pathlib, re, shutil, subprocess, sys, tempfile, time
OUT, BIN = pathlib.Path(os.environ['OUT']), pathlib.Path(os.environ['BIN'])
OUT.mkdir(parents=True, exist_ok=True); WORK = pathlib.Path(tempfile.mkdtemp()).resolve()
def note(row):
    with open(OUT / 'mac3.jsonl', 'a') as stream: stream.write(json.dumps(row) + '\n')
    print(json.dumps(row), flush=True)
def swap(path, pairs):
    text = path.read_text()
    for old, new in pairs:
        assert text.count(old) >= 1, old
        text = text.replace(old, new)
    path.write_text(text)
TREES = pathlib.Path(os.environ['TREES'])
for name in ('base', 'late'):  # real commits; only the published version number is put in
    shutil.copytree(TREES / name / 'platform/macos', WORK / name)
    swap(WORK / name / 'Sources/AshnazgVM/Assets.swift', [('manifest.version == "0.4.0"', 'manifest.version == "0.3.1"')])
builds = [subprocess.Popen(['swift', 'build', '-c', 'release', '--package-path', str(WORK / name)]) for name in ('base', 'late')]
assert all(build.wait() == 0 for build in builds)
roots = {}
for name, arm in (('dense', 'base'), ('sparse', 'extract')):
    cache = WORK / ('cache-' + name); cache.mkdir(mode=0o700)
    subprocess.run([str(BIN / f'acquire-{arm}'), str(cache), '0', '900'], check=True)
    roots[name] = next(cache.rglob('assets/rootfs.ext4')).parent
def start(arm, kind, state, step, purge):
    if purge: subprocess.run(['sudo', 'purge'], check=True)
    began = time.time()
    done = subprocess.run([str(WORK / arm / '.build/release/ashnazg-vm'), '--assets', str(roots[kind]), '--state-dir', str(state)],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    note({'arm': arm, 'template': kind, 'step': step, 'purged': purge, 'seconds': time.time() - began, 'code': done.returncode, 'text': done.stdout[-300:]})
for index in range(8):
    for arm in ('base', 'late') if index % 2 else ('late', 'base'):
        for kind in ('dense', 'sparse'):
            state = WORK / 'state'; shutil.rmtree(state, ignore_errors=True)
            start(arm, kind, state, 'first', False)
            start(arm, kind, state, 'second', False)
            start(arm, kind, state, 'second', True)
# SIGTERM while the first start reads the template (8 s of hashing on this machine when it is not cached).
import signal
for arm in ('base', 'late'):
    state = WORK / ('stopped-' + arm); subprocess.run(['sudo', 'purge'], check=True)
    process = subprocess.Popen([str(WORK / arm / '.build/release/ashnazg-vm'), '--assets', str(roots['dense']), '--state-dir', str(state)],
                               text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    time.sleep(1); running = process.poll() is None; sent = time.time(); process.send_signal(signal.SIGTERM); text = process.communicate(timeout=60)[0]
    note({'arm': arm, 'step': 'sigterm-while-hashing', 'was_running': running, 'seconds': time.time() - sent, 'code': process.returncode,
          'copied': (state / 'rootfs.ext4').exists(), 'state_files': sorted(p.name for p in state.glob('*')) if state.exists() else [], 'text': text[-300:]})
# A damaged template must still be refused on a first start, by both. Same size, one changed byte.
with open(roots['sparse'] / 'rootfs.ext4', 'r+b') as stream:
    stream.seek(1 << 20); byte = stream.read(1); stream.seek(1 << 20); stream.write(bytes([byte[0] ^ 1]))
for arm in ('base', 'late'):
    state = WORK / ('damaged-' + arm); start(arm, 'sparse', state, 'first-damaged', False)
    note({'arm': arm, 'step': 'damaged-state', 'copied': (state / 'rootfs.ext4').exists()})
