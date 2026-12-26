#!/usr/bin/env python3
"""macOS: helper file work, and the public v0.3.1 package's own first and second start as far as the runner lets it go."""
import json, os, pathlib, select, shutil, subprocess, sys, tempfile, time
sys.argv = [sys.argv[0], 'mac']
OUT, BIN = pathlib.Path(os.environ['OUT']), pathlib.Path(os.environ['BIN'])
OUT.mkdir(parents=True, exist_ok=True)
WORK = pathlib.Path(tempfile.mkdtemp()).resolve()


def note(row):
    with open(OUT / 'mac.jsonl', 'a') as stream:
        stream.write(json.dumps(row) + '\n')
    print(json.dumps(row), flush=True)


def phases(text):
    return {p[1]: float(p[2]) for p in (line.split() for line in text.splitlines()) if len(p) == 3 and p[0] == 'PHASE'}


subprocess.run(['swiftc', '-O', '-o', str(WORK / 'steps'), 'measure/helper_steps.swift'], check=True)
files = {}
for name, switches in (('dense', {}), ('sparse', {'P_SPARSE': '1'})):
    cache = WORK / name; cache.mkdir(mode=0o700)
    subprocess.run([str(BIN / 'acquire-base'), str(cache), '0', '900'], env={**os.environ, **switches}, check=True)
    files[name] = next(cache.rglob('assets/rootfs.ext4'))
    note({'suite': 'mac', 'arm': name, 'allocated_mib': files[name].stat().st_blocks * 512 >> 20})
for index in range(6):
    for name in ('dense', 'sparse') if index % 2 else ('sparse', 'dense'):
        for memory in ('from-disk', 'cached'):
            if memory == 'from-disk':
                subprocess.run(['sudo', 'purge'], check=True)
            text = subprocess.run([str(WORK / 'steps'), str(files[name]), str(files[name].parent / 'kernel'), str(WORK / 'copy')],
                                  check=True, text=True, stdout=subprocess.PIPE).stdout
            note({'suite': 'mac', 'arm': f'helper-{name}-{memory}', 'phases': phases(text)})

# The real program, from the public package.
package = WORK / 'package'; package.mkdir()
subprocess.run(['curl', '-fsSL', '-o', str(WORK / 'p.zip'), 'https://github.com/edufelip/ashnazg/releases/download/v0.3.1/ashnazg-v0.3.1-macos-aarch64.zip'], check=True)
subprocess.run(['unzip', '-q', str(WORK / 'p.zip'), '-d', str(package)], check=True)
binary = next(p for p in package.rglob('ashnazg') if p.is_file())
home = WORK / 'home'; home.mkdir(mode=0o700)
environment = {k: v for k, v in os.environ.items() if not k.startswith(('ASHNAZG', 'ANDROID'))} | {'HOME': str(home)}
for run in ('first', 'second'):
    began = time.time(); marks, seen = [], set()
    log = open(OUT / f'native-{run}.stderr', 'w')
    process = subprocess.Popen([str(binary), 'mcp'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=environment)
    os.set_blocking(process.stdout.fileno(), False)
    def send(value):
        process.stdin.write(json.dumps({'jsonrpc': '2.0', **value}).encode() + b'\n'); process.stdin.flush()
    send({'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': {'name': 'measure', 'version': '0'}}})
    buffer, number, result = b'', 1, None
    while time.time() - began < 420 and process.poll() is None and result is None:
        select.select([process.stdout], [], [], 0.05)
        buffer += process.stdout.read() or b''
        while b'\n' in buffer:
            line, buffer = buffer.split(b'\n', 1); reply = json.loads(line)
            marks.append([round(time.time() - began, 3), line.decode()[:300]])
            if reply.get('id') == 1:
                send({'method': 'notifications/initialized'})
            elif 'still starting' not in line.decode():
                result = line.decode()[:600]; break
            number += 1
            send({'id': number, 'method': 'tools/call', 'params': {'name': 'ui_snapshot', 'arguments': {}}})
        for path in home.rglob('*'):
            key = str(path.relative_to(home))
            if key not in seen and len(seen) < 200:
                seen.add(key); marks.append([round(time.time() - began, 3), 'file ' + key])
    receipts = [p.read_text()[:2000] for p in home.rglob('runtime.json')]
    process.stdin.close()
    try: process.wait(timeout=60)
    except subprocess.TimeoutExpired: process.kill()
    note({'suite': 'mac', 'arm': f'native-{run}', 'seconds': time.time() - began, 'result': result, 'marks': marks, 'receipts': receipts})
    print((OUT / f'native-{run}.stderr').read_text()[-3000:])
