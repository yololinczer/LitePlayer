#!/usr/bin/env python3
"""NUI-02: real Slint paging of a copied corpus; no playback qualification."""
import argparse
import json
from pathlib import Path
import sqlite3
import time

from isolated_pipewire import Server
import run_slint_application as ui


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--library', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--platform', choices=['x11', 'wayland'], default='x11')
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    ui.REPORT = args.out  # Existing Product recorder requires paths under its report root.
    metrics = []
    with Server(args.out / 'server') as server:
        database = server.runtime / 'copied-library.db'
        with sqlite3.connect(args.library.resolve().as_uri() + '?mode=ro', uri=True) as source:
            count = source.execute('SELECT count(*) FROM nl_items').fetchone()[0]
            assert count >= 100000
            with sqlite3.connect(database) as target:
                source.backup(target)
        p = ui.Product(args.binary.resolve(), ui.desktop_env(server, args.platform),
                       args.out / 'application', database)
        try:
            initial = p.until(lambda s: len(s['rows']) == s['model_rows'] == 100)
            seen = {r['id'] for r in initial['rows']}
            for _ in range(20):
                before = p.request()
                start = time.monotonic_ns()
                p.request('page next')
                page = p.until(lambda s: s['search_generation'] > before['search_generation']
                               and len(s['rows']) == s['model_rows'] == 100)
                ids = {r['id'] for r in page['rows']}
                assert not ids & seen
                seen.update(ids)
                metrics.append(dict(metric='page_callback_to_model_observed_ns',
                                    ns=time.monotonic_ns() - start, rows=len(page['rows'])))
                assert page['native_queue_count'] == len(page['queue']) == 0
            for query in ['Track', 'Artist', 'nui02unfindablemetadata4099221', 'Track']:
                result = p.search(query)
                assert len(result['rows']) <= 100
                if query.startswith('nui02unfindable'):
                    assert not result['rows']
            resource = ui.sample(p.child.pid)
            status = Path(f'/proc/{p.child.pid}/status').read_text()
            peak = int(next(l for l in status.splitlines() if l.startswith('VmHWM:')).split()[1])
        finally:
            assert p.close() == 0
    (args.out / 'result.json').write_text(json.dumps(dict(
        status='PASS', platform=args.platform, library_rows=count,
        unique_rows_paged=len(seen), max_model_rows=100, queue_rows=0,
        page_metrics=metrics, resources=resource, whole_process_peak_rss_kib=peak,
        timing='control callback to model observation; not physical presentation',
        audio='NOT PLAYED; synthetic metadata corpus',
        source_library=str(args.library.resolve()), source_sha256=ui.sha(args.library),
    ), indent=2) + '\n')
    print(args.platform, 'library paging PASS', flush=True)


if __name__ == '__main__':
    main()
