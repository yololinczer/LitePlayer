#!/usr/bin/env python3
"""NUI-02C synthetic queue qualification; no audio or product capacity changes.

Builds the real reducer at cap 256 and an isolated source copy at cap 100000.
The latter is research only; all capacity/revision/identity checks remain on.
Uses a per-process watchdog and preserves raw timing/peak RSS results.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'native/liteplayer-queue/examples/nui02_audit.rs'
TYPES = ROOT / 'native/liteplayer-queue/src/types.rs'
REDUCER = ROOT / 'native/liteplayer-queue/src/reducer.rs'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--sources', type=Path, help='Saved before/after sources directory')
    parser.add_argument('--sizes', default='32,128,256,1000,10000')
    parser.add_argument('--repeats', type=int, default=101)
    parser.add_argument('--timeout', type=float, default=10)
    args = parser.parse_args()
    global SOURCE, TYPES, REDUCER
    if args.sources:
        SOURCE = args.sources.resolve() / 'nui02_audit.rs'
        TYPES = args.sources.resolve() / 'types.rs'
        REDUCER = args.sources.resolve() / 'reducer.rs'
    args.out.mkdir(parents=True, exist_ok=False)
    hashes = {str(p): digest(p) for p in [SOURCE, TYPES, REDUCER]}
    sources = args.out / 'sources'
    sources.mkdir()
    for source in [SOURCE, TYPES, REDUCER]:
        (sources / source.name).write_bytes(source.read_bytes())
    rows = []
    builds = []
    initial_load = os.getloadavg()
    with tempfile.TemporaryDirectory(prefix='liteplayer-nui02-') as temporary:
        temp = Path(temporary)
        for label, capacity in [('production', 256), ('experimental', 100000)]:
            # Copy only the type module into an isolated research directory.
            # The product constant and actual reducer source are never patched.
            types = temp / (label + '_types.rs')
            types.write_text(TYPES.read_text().replace(
                'pub const MAX_QUEUE: usize = 256;', f'pub const MAX_QUEUE: usize = {capacity};'))
            source = temp / (label + '.rs')
            harness = SOURCE.read_text().replace('    let original = queue(n);', """    let mut original = queue(n);
    if operation == "next" || operation == "previous" {
        play(&mut original, 0, 1);
        if operation == "previous" { play(&mut original, 1, 2); }
    }""").replace('        let command = match operation.as_str() {', """        let command = match operation.as_str() {
            "next" => Some(SessionCommand::Next),
            "previous" => Some(SessionCommand::Previous),""")
            source.write_text(harness.replace(
                '#[path = "../src/types.rs"]', '#[path = ' + json.dumps(str(types), ensure_ascii=False) + ']').replace(
                '#[path = "../src/reducer.rs"]', '#[path = ' + json.dumps(str(REDUCER), ensure_ascii=False) + ']'))
            (sources / (label + '_harness.rs')).write_text(source.read_text())
            (sources / (label + '_types.rs')).write_text(types.read_text())
            binary = temp / label
            command = ['rustc', '--edition=2024', '-O', '-A', 'dead_code', str(source), '-o', str(binary)]
            subprocess.run(command, check=True)
            builds.append(dict(mode=label, capacity=capacity, command=command,
                               binary_sha256=digest(binary), harness_sha256=digest(source), types_sha256=digest(types)))
            for n in [int(n) for n in args.sizes.split(',')]:
                operations = ['admission'] if n > capacity else [
                    'admission', 'clone', 'snapshot_ids', 'lookup_last',
                    'remove', 'reorder', 'replace_existing', 'append', 'next', 'previous',
                    'play_next_insert', 'adapter_membership_equivalent',
                ]
                if n == 100000 and n <= capacity:
                    operations = ['admission', 'clone', 'snapshot_ids', 'lookup_last']
                for operation in operations:
                    input_n = n - 1 if operation in ['append', 'play_next_insert'] else n
                    repeats = args.repeats if n <= 1000 else min(args.repeats, 21)
                    command = [str(binary), str(input_n), operation, str(repeats)]
                    start = time.monotonic()
                    try:
                        process = subprocess.run(command, capture_output=True, text=True, timeout=args.timeout)
                        row = dict(mode=label, requested_size=n, repeats=repeats, elapsed_s=time.monotonic()-start,
                                   returncode=process.returncode, command=command)
                        if process.returncode:
                            row.update(status='ERROR', stderr=process.stderr)
                        else:
                            row.update(json.loads(process.stdout), status='MEASURED')
                            row.update(median_ns=statistics.median(row['ns']), max_ns=max(row['ns']))
                            if 'composition_ns' in row:
                                row['composition_median_ns'] = statistics.median(row['composition_ns'])
                    except subprocess.TimeoutExpired:
                        row = dict(mode=label, requested_size=n, n=input_n, operation=operation,
                                   status='WATCHDOG', repeats=repeats, timeout_s=args.timeout, command=command)
                    rows.append(row)
                    (args.out / 'measurements.json').write_text(json.dumps(rows, indent=2) + '\n')
                    print(label, n, operation, row['status'], row.get('median_ns', ''), flush=True)
        assert hashes == {str(p): digest(p) for p in [SOURCE, TYPES, REDUCER]}
    (args.out / 'environment.json').write_text(json.dumps(dict(
        source_hashes=hashes, rustc=subprocess.check_output(['rustc', '-Vv'], text=True),
        builds=builds,
        kernel=platform.platform(), cpu=Path('/proc/cpuinfo').read_text().split('model name')[1].split('\n')[0],
        loadavg_start=initial_load, loadavg_end=os.getloadavg(),
        synthetic=True, audio=False, optimized=True, allocator_counts='NOT MEASURED',
        operation_timing='reset excluded; command construction measured separately; apply validation clone included',
        peak_rss='whole child process VmHWM, including setup, not isolated operation allocation',
        experimental_capacity=100000, production_capacity=256,
        invoked_as=__import__('sys').argv,
    ), indent=2) + '\n')
    assert not any(row['status'] == 'ERROR' for row in rows), 'see raw measurements'


if __name__ == '__main__':
    main()
