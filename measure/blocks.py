#!/usr/bin/env python3
"""Decode the same guest archive as released, as multi-block XZ on several threads, and as zstd."""
import json, os, pathlib, subprocess, sys, tempfile, time
OUT = pathlib.Path(os.environ['OUT']); OUT.mkdir(parents=True, exist_ok=True); WORK = pathlib.Path(tempfile.mkdtemp())
def sh(command): print('+', command, flush=True); return subprocess.run(command, shell=True, check=True, text=True, stdout=subprocess.PIPE).stdout
def note(row):
    with open(OUT / 'blocks.jsonl', 'a') as stream: stream.write(json.dumps(row) + '\n')
    print(json.dumps(row), flush=True)
sh(f'curl -fsSL -o {WORK}/one.xz https://github.com/edufelip/ashnazg/releases/download/v0.3.1/ashnazg-microvm-v0.3.1-linux-aarch64.tar.xz')
note({'versions': sh('xz --version; zstd --version'), 'cpus': os.cpu_count()})
sh(f'xz -dc {WORK}/one.xz > {WORK}/tar')
for block in (16, 64):
    began = time.time(); sh(f'xz -6 -T0 --block-size={block}MiB -c {WORK}/tar > {WORK}/b{block}.xz'); note({'encode': f'b{block}', 'seconds': time.time() - began})
began = time.time(); sh(f'zstd -q -19 -T0 --long=27 -c {WORK}/tar > {WORK}/z.zst'); note({'encode': 'zstd-19', 'seconds': time.time() - began})
os.remove(WORK / 'tar')
note({'sizes': {n: (WORK / n).stat().st_size for n in ('one.xz', 'b16.xz', 'b64.xz', 'z.zst')}})
arms = {'one-block': 'xz -T1 -dc one.xz', 'b16-T1': 'xz -T1 -dc b16.xz', 'b16-T3': 'xz -T3 -dc b16.xz', 'b64-T3': 'xz -T3 -dc b64.xz', 'zstd': 'zstd -q --long=27 -dc z.zst'}
names = list(arms)
for index in range(6):
    for name in names[index % 5:] + names[:index % 5]:
        began = time.time(); sh(f'cd {WORK} && /usr/bin/time -p {arms[name]} > /dev/null'); note({'decode': name, 'seconds': time.time() - began})
