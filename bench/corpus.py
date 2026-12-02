#!/usr/bin/env python3
"""Benchmark or byte-compare Artifactize's literal rs-fn-fingerprint commands."""
import argparse
import concurrent.futures
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import resource
import shutil
import statistics
import subprocess
import tempfile
import time

MODES = {'--rust', '--json', '--toml', '--file'}
DECODER = json.JSONDecoder()
FINGERPRINT = re.compile(r'^\s*fingerprint\s*=\s*script\(\s*command\s*=\s*"rs-fn-fingerprint"\s*,\s*args\s*=\s*', re.M)


def inventory(root):
    calls = []
    for path in sorted((root / '.artifactize').rglob('*.artf')):
        text = path.read_text()
        count = 0
        for block in re.split(r'^artf\s+', text, flags=re.M):
            for match in FINGERPRINT.finditer(block):
                args, _ = DECODER.raw_decode(block, match.end())
                cwd = re.search(r'^\s*path\s*=\s*', block, re.M)
                if not cwd:
                    raise ValueError(f'missing artifact path: {path}')
                calls.append((root / DECODER.raw_decode(block, cwd.end())[0], tuple(args)))
                count += 1
        if count != len(re.findall(r'\bcommand\s*=\s*"rs-fn-fingerprint"', text)):
            raise ValueError(f'unrecognized fingerprint declaration: {path}')
    if not calls:
        raise ValueError('no fingerprint declarations found')
    return calls


def distinct(calls):
    # Different chain folders often resolve to the same skill's inputs. Preserve
    # both the verbatim argv (hashed!) and the identity of every resolved input.
    unique = {}
    for cwd, args in calls:
        paths = tuple((cwd / args[i + 1]).resolve() for i, arg in enumerate(args) if arg in MODES)
        unique.setdefault((args, paths), (cwd, args))
    return list(unique.values())


def run(binary, call, scratch, rss=False):
    cwd, args = call
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        env = os.environ | dict.fromkeys(('TMPDIR', 'TMP', 'TEMP', 'XDG_RUNTIME_DIR'), temp)
        cmd = [binary, *args]
        if rss:
            cmd = ['/usr/bin/time', '-f', '%M', '-o', temp + '/rss', *cmd]
        start = time.perf_counter()
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True)
        elapsed = time.perf_counter() - start
        peak = int(Path(temp, 'rss').read_text()) if rss else None
        return (p.returncode, p.stdout, p.stderr), elapsed, peak


def checked(binary, call, scratch, rss=False):
    (code, out, err), wall, peak = run(binary, call, scratch, rss)
    if code or err or not re.fullmatch(rb'sha256:[0-9a-f]{64}\n', out):
        raise ValueError((call, code, out, err))
    return wall, peak


def mapped(fn, items, jobs):
    if jobs == 1:
        return list(map(fn, items))
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        return list(pool.map(fn, items))


def cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def bench(binary, calls, jobs, repeats, scratch):
    def rust_size(call):
        cwd, a = call
        sizes = [(cwd / a[i + 1]).stat().st_size for i, arg in enumerate(a)
                 if arg == '--rust' and (cwd / a[i + 1]).is_file()]
        return max(sizes, default=0)

    skills = sorted((c for c in calls if any(q.startswith('item:') for q in c[1])), key=rust_size)
    cases = {'representative': skills[len(skills) // 2], 'largest': max(calls, key=rust_size)}
    for name, call in cases.items():
        checked(binary, call, scratch)  # filesystem warmup; always a fresh process
        walls = sorted(1000 * checked(binary, call, scratch)[0] for _ in range(repeats))
        print(name, call, f'Rust={rust_size(call)} bytes; mean={statistics.mean(walls):.3f} ms;',
              f'p95={walls[math.ceil(.95 * repeats) - 1]:.3f} ms;',
              f'peak RSS={max(checked(binary, call, scratch, True)[1] for _ in range(5))} KiB', flush=True)
    random.Random(0).shuffle(calls)
    for n in [1, jobs]:
        start, used = time.perf_counter(), cpu()
        mapped(lambda c: checked(binary, c, scratch), calls, n)
        print(f'jobs={n}: wall={time.perf_counter()-start:.3f} s; child CPU={cpu()-used:.3f} s', flush=True)
    # GNU time forks from its small native process, not from the Python driver
    # (Linux wait4 can otherwise inherit the driver's pre-exec RSS high-water mark).
    peaks = mapped(lambda c: checked(binary, c, scratch, True)[1], calls, jobs)
    print(f'corpus max peak RSS={max(peaks)} KiB')


def compare(old, new, call, scratch):
    a = run(old, call, scratch)[0]
    b = run(new, call, scratch)[0]
    if a != b:
        raise ValueError(f'mismatch: {call}: {a!r} != {b!r}')
    return a


def modified_inputs(old, new, calls, scratch):
    # Keep all path spellings stable across edits (they are hashed by multi).
    cwd = Path(scratch) / 'edited'
    cwd.mkdir()
    fixtures = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures'
    for name in ('items.rs', 'tables.toml'):
        shutil.copyfile(fixtures / name, cwd / name)
    origin, args = next(c for c in calls if any(q.startswith('item:families:skillId:') for q in c[1]))
    i = next(i for i, q in enumerate(args) if q.startswith('item:families:skillId:'))
    shutil.copyfile(origin / args[i - 1], cwd / 'items.json')
    call = (cwd, ('multi', '--combine', '--rust', 'items.rs', 'fn:separate',
                  '--json', 'items.json', args[i], '--toml', 'tables.toml', 'settings.100'))

    def digest():
        code, out, err = compare(old, new, call, scratch)
        if code or err:
            raise ValueError((code, err))
        return out

    previous = digest()
    for name, before, after in [('items.rs', '{ OTHER }', '{ OTHER + 1 }'),
                                ('items.json', '', ''),
                                ('tables.toml', 'amount = 2', 'amount = 3')]:
        file = cwd / name
        text = file.read_text()
        if name == 'items.json':
            obj = json.loads(text)
            row = next(row for row in obj['families'] if row['skillId'] == json.loads(args[i].split(':', 3)[3]))
            row['benchmarkEdit'] = True
            file.write_text(json.dumps(obj, ensure_ascii=False))
        else:
            if text.count(before) != 1:
                raise ValueError(f'unexpected fixture: {file}')
            file.write_text(text.replace(before, after))
        current = digest()
        if current == previous:
            raise ValueError(f'edit to {name} did not affect digest')
        previous = current
    print('temporary function, JSON item, TOML table: 3/3 changed digests; 0 mismatches')


def check_rss(old, new, calls, jobs, scratch):
    def pair(call):
        before = checked(old, call, scratch, True)[1]
        after = checked(new, call, scratch, True)[1]
        return after / before, before, after, call

    ratio, before, after, call = max(mapped(pair, calls, jobs))
    print(f'worst paired peak RSS: {ratio:.3f}x ({before} -> {after} KiB; {call})')
    if ratio > 1.2:
        raise ValueError('per-call peak RSS limit exceeded')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('corpus', type=Path)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--compare', type=Path, help='check both binaries in EVERY real cwd instead of timing')
    parser.add_argument('--jobs', type=int, default=len(os.sched_getaffinity(0)))
    parser.add_argument('--repeats', type=int, default=50)
    opts = parser.parse_args()
    if min(opts.repeats, opts.jobs) < 1:
        parser.error('--jobs and --repeats must be positive')
    root = opts.corpus.resolve()
    calls = inventory(root)
    unique = distinct(calls)
    signature = hashlib.sha256(json.dumps([(str(c.relative_to(root)), a) for c, a in calls]).encode()).hexdigest()
    print(f'{len(calls)} declarations; {len(unique)} distinct; manifest SHA-256={signature}', flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        binary = opts.binary.resolve()
        if opts.compare:
            other = opts.compare.resolve()
            mapped(lambda c: compare(binary, other, c, scratch), calls, opts.jobs)
            print(f'{len(calls)} comparisons, 0 mismatches', flush=True)
            modified_inputs(binary, other, calls, scratch)
            check_rss(binary, other, unique, opts.jobs, scratch)
        else:
            bench(binary, unique, opts.jobs, opts.repeats, scratch)


if __name__ == '__main__':
    main()
