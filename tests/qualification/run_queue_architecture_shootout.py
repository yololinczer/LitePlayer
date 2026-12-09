#!/usr/bin/env python3
"""Run independent NUI-02D0 logical-order processes; retain failures and raw samples."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--binary', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--sizes', default='256,1000,10000,100000,500000,1000000')
    ap.add_argument('--kinds', default='vec,chunk256,sqlite')
    ap.add_argument('--suites', default='micro,contract')
    ap.add_argument('--repeats', type=int, default=31)
    ap.add_argument('--timeout', type=float, default=300)
    ap.add_argument('--mode', choices=['bench', 'mixed-check'], default='bench')
    args = ap.parse_args()
    binary = args.binary.resolve()
    out = args.out.resolve(); out.mkdir(parents=True, exist_ok=False)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    executions = []
    for n in [int(n) for n in args.sizes.split(',')]:
        for kind in args.kinds.split(','):
            for suite in args.suites.split(','):
                label = f'{kind}-{n}-{suite}'
                repeats = min(args.repeats, 11) if n >= 500000 else args.repeats
                if args.mode == 'mixed-check':
                    repeats = 1000 if n <= 10000 else 256 if n == 100000 else 128 if n == 500000 else 64
                cmd = [str(binary), args.mode, kind, str(n), suite, str(out / (label+'.sqlite')), str(repeats)]
                at = time.monotonic(); load = os.getloadavg()
                with (out / (label+'.jsonl')).open('w') as raw, (out / (label+'.stderr.txt')).open('w') as log:
                    try:
                        p = subprocess.run(cmd, stdout=raw, stderr=log, timeout=args.timeout)
                        status = 'MEASURED' if p.returncode == 0 else 'FAILED'
                        code = p.returncode
                    except subprocess.TimeoutExpired:
                        status = 'WATCHDOG'; code = None
                executions.append(dict(command=cmd, status=status, returncode=code,
                                       elapsed_s=time.monotonic()-at, binary_sha256=digest,
                                       loadavg_start=load, loadavg_end=os.getloadavg(),
                                       raw=label+'.jsonl', label=label))
                (out / 'executions.json').write_text(json.dumps(executions, indent=2)+'\n')
                print(label, status, round(executions[-1]['elapsed_s'], 2), flush=True)
    print('Completed', len(executions), 'processes; inspect execution statuses', flush=True)


if __name__ == '__main__':
    main()
