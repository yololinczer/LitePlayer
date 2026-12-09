#!/usr/bin/env python3
"""Run current runtime checks under the existing private hardware-free server."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
from isolated_pipewire import Server


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--binary', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    binary = args.binary.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    results = []
    with Server(args.out/'server') as server:
        for label, filters in [
            ('ordinary', []),
            ('finite-races', ['--exact','tests::finite_tests::native_finite_terminal_races','--ignored']),
            ('pause-races', ['--exact','tests::native_pause_races','--ignored']),
            ('pause-failure', ['--exact','tests::native_pause_failure_policy','--ignored']),
            ('waiting-benchmark', ['--exact','queue_edits::nui02c_projection_tests::nui02c_waiting_benchmark','--ignored']),
        ]:
            command = [str(binary), '--test-threads=1', '--nocapture', *filters]
            start = time.monotonic()
            with (args.out/(label+'.log')).open('w') as log:
                code = subprocess.run(command, env=server.env, stdout=log, stderr=subprocess.STDOUT, timeout=120).returncode
            results.append(dict(label=label, command=command, returncode=code,
                                elapsed_s=time.monotonic()-start, binary_sha256=digest))
            (args.out/'results.json').write_text(json.dumps(results, indent=2)+'\n')
            assert code == 0, label
            print(label, 'PASS', flush=True)


if __name__ == '__main__':
    main()
