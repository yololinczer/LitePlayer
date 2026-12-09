#!/usr/bin/env python3
"""Real native Previous source-mutation cases, private audio and original bindings."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from isolated_pipewire import Server


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--binary', type=Path, required=True)
    ap.add_argument('--fixtures', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(); out = a.out.resolve(); out.mkdir(parents=True, exist_ok=False)
    binary = a.binary.resolve(); rows = []
    for mode in ['unchanged', 'deleted', 'replaced', 'identical-bytes-new-inode', 'root-symlink']:
        directory = out / mode; directory.mkdir()
        with Server(directory / 'server') as server:
            cmd = [str(binary), mode, str(directory / 'case'), str(a.fixtures.resolve())]
            with (directory / 'stdout.tsv').open('w') as log, (directory / 'stderr.txt').open('w') as err:
                p = subprocess.run(cmd, env=server.env, stdout=log, stderr=err, timeout=30)
            row = dict(mode=mode, command=cmd, returncode=p.returncode,
                       binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest())
            row['fields'] = dict(line.split('\t', 1) for line in (directory / 'stdout.tsv').read_text().splitlines() if '\t' in line)
            rows.append(row); (out / 'results.json').write_text(json.dumps(rows, indent=2)+'\n')
            assert p.returncode == 0, row
            print(mode, 'PASS', flush=True)


if __name__ == '__main__':
    main()
