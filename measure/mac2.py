#!/usr/bin/env python3
"""macOS: the helper from this source, as it is and with the template check moved to where the template is used."""
import json, os, pathlib, re, shutil, subprocess, sys, tempfile, time
OUT, BIN = pathlib.Path(os.environ['OUT']), pathlib.Path(os.environ['BIN'])
OUT.mkdir(parents=True, exist_ok=True); WORK = pathlib.Path(tempfile.mkdtemp()).resolve()
def note(row):
    with open(OUT / 'mac2.jsonl', 'a') as stream: stream.write(json.dumps(row) + '\n')
    print(json.dumps(row), flush=True)
def swap(path, pairs):
    text = path.read_text()
    for old, new in pairs:
        assert text.count(old) >= 1, old
        text = text.replace(old, new)
    path.write_text(text)
for name in ('base', 'late'):
    source = WORK / name; shutil.copytree('platform/macos', source)
    swap(source / 'Sources/AshnazgVM/Assets.swift', [('manifest.version == "0.4.0"', 'manifest.version == "0.3.1"')])
    if name == 'late':
        swap(source / 'Sources/AshnazgVM/Assets.swift', [
            ('        try verify(rootfs, file: manifest.files["rootfs.ext4"]!)\n', '        try requireRegularFile(rootfs)\n'),
            ('    private static func verify(', '    /// Checks the disk template. Call this before every copy of it.\n    func verifyRootfs() throws { try Self.verify(rootfs, file: manifest.files["rootfs.ext4"]!) }\n\n    private static func verify(')])
        swap(source / 'Sources/AshnazgVM/Runtime.swift', [
            ('try FileManager.default.copyItem(at: assets.rootfs, to: diskURL)', 'try assets.verifyRootfs(); try FileManager.default.copyItem(at: assets.rootfs, to: diskURL)'),
            ('try FileManager.default.copyItem(at: assets.rootfs, to: disk)', 'try assets.verifyRootfs(); try FileManager.default.copyItem(at: assets.rootfs, to: disk)')])
    subprocess.run(['swift', 'build', '-c', 'release', '--package-path', str(source)], check=True)
subprocess.run(['swiftc', '-O', '-o', str(WORK / 'hash'), 'measure/hash_ways.swift'], check=True)
roots = {}
for name, switches in (('dense', {}), ('sparse', {'P_SPARSE': '1'})):
    cache = WORK / ('cache-' + name); cache.mkdir(mode=0o700)
    subprocess.run([str(BIN / 'acquire-base'), str(cache), '0', '900'], env={**os.environ, **switches}, check=True)
    roots[name] = next(cache.rglob('assets/rootfs.ext4')).parent
def start(arm, kind, state, step, purge):
    if purge: subprocess.run(['sudo', 'purge'], check=True)
    began = time.time()
    done = subprocess.run([str(WORK / arm / '.build/release/ashnazg-vm'), '--assets', str(roots[kind]), '--state-dir', str(state)],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    note({'arm': arm, 'template': kind, 'step': step, 'purged': purge, 'seconds': time.time() - began, 'code': done.returncode, 'text': done.stdout[-300:]})
for index in range(5):
    for arm in ('base', 'late') if index % 2 else ('late', 'base'):
        for kind in ('dense', 'sparse'):
            state = WORK / 'state'; shutil.rmtree(state, ignore_errors=True)
            start(arm, kind, state, 'first', False)
            start(arm, kind, state, 'second', False)
            start(arm, kind, state, 'second', True)
# A damaged template must still be refused on a first start, by both. Same size, one changed byte.
with open(roots['sparse'] / 'rootfs.ext4', 'r+b') as stream:
    stream.seek(1 << 20); byte = stream.read(1); stream.seek(1 << 20); stream.write(bytes([byte[0] ^ 1]))
for arm in ('base', 'late'):
    state = WORK / ('damaged-' + arm); start(arm, 'sparse', state, 'first-damaged', False)
    note({'arm': arm, 'step': 'damaged-state', 'copied': (state / 'rootfs.ext4').exists()})
for index in range(6):
    for purge in (False, True):
        for way in ('mapped', 'stream') if index % 2 else ('stream', 'mapped'):
            if purge: subprocess.run(['sudo', 'purge'], check=True)
            text = subprocess.run([str(WORK / 'hash'), way, str(roots['dense'] / 'rootfs.ext4')], check=True, text=True, stdout=subprocess.PIPE).stdout.split()
            note({'arm': 'hash-' + way, 'purged': purge, 'seconds': float(text[0]), 'digest': text[1]})
