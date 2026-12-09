#!/usr/bin/env python3
"""Summarize NUI-02D0 raw evidence without manufacturing qualified tail metrics."""
import argparse
import csv
import json
from pathlib import Path
import statistics


def read_rows(directory):
    for path in sorted(directory.glob('*.jsonl')):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            row['raw_file'] = str(path)
            yield row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence', type=Path, required=True)
    args = ap.parse_args(); root = args.evidence.resolve()
    rows = []
    memory = []
    allocations = {}
    for r in read_rows(root / 'alloc-final'):
        if r['operation'] == 'create':
            memory.append(dict(kind=r['kind'], n=r['n'], suite=r['suite'],
                               rust_requested_retained_bytes=r['rust_retained_bytes'],
                               sqlite_live_bytes=r['sqlite_memory'][0],
                               process_rss_kib=r['resources']['Rss'],
                               process_pss_kib=r['resources']['Pss'],
                               input_bytes=r['input_bytes_excluded_from_retained'],
                               entry_size=r['entry_size'], raw_file=r['raw_file']))
        else:
            s = r['samples']
            allocations[(r['kind'], r['n'], r['suite'], r['operation'])] = dict(
                instrumented_samples=len(s),
                rust_allocations_p50=statistics.median(x['rust_allocations'] for x in s),
                rust_allocated_bytes_p50=statistics.median(x['rust_allocated_bytes'] for x in s),
                rust_live_delta_min=min(x['rust_live_delta'] for x in s),
                rust_live_delta_max=max(x['rust_live_delta'] for x in s),
                rust_peak_extra_bytes_max=max(x['rust_peak_extra_bytes'] for x in s),
                sqlite_peak_extra_bytes_max=max(x['sqlite_peak_extra_bytes'] for x in s),
                instrumented_process_rss_after_kib=r['resources_after']['Rss'],
                instrumented_process_pss_after_kib=r['resources_after']['Pss'])
    for r in read_rows(root / 'timing-final'):
        if r['operation'] == 'create':
            ns = r['ns']
        else:
            ns = [x['ns'] for x in r['samples']]
        item = dict(kind=r['kind'], n=r['n'], suite=r['suite'], operation=r['operation'],
                    samples=len(ns), p50_ns=statistics.median(ns), max_ns=max(ns),
                    qualified_p95_ns=None, qualified_p99_ns=None,
                    tail_limit='one process per cell; warm serial samples; no independent-run tail claim',
                    raw_file=r['raw_file'])
        item.update(allocations.get((r['kind'], r['n'], r['suite'], r['operation']), {}))
        rows.append(item)
    (root / 'comparison.json').write_text(json.dumps(rows, indent=2)+'\n')
    (root / 'memory-comparison.json').write_text(json.dumps(memory, indent=2)+'\n')
    columns = sorted({k for r in rows for k in r})
    with (root / 'comparison.csv').open('w') as f:
        w = csv.DictWriter(f, fieldnames=columns); w.writeheader(); w.writerows(rows)
    tables = []
    for n in [256, 1000, 10000, 100000, 500000, 1000000]:
        for suite in ['micro', 'contract']:
            table = [f'### {n:,} / {suite}', '', '| Operation | Vec p50 ms | Chunk 1024 p50 ms | SQLite p50 ms |',
                     '| --- | ---: | ---: | ---: |']
            selected = [r for r in rows if r['n'] == n and r['suite'] == suite]
            for op in dict.fromkeys(r['operation'] for r in selected):
                cells = []
                for kind in ['vec', 'chunk1024', 'sqlite']:
                    found = next((r for r in selected if r['operation'] == op and r['kind'] == kind), None)
                    cells.append(f"{found['p50_ns']/1e6:.6f}" if found else 'NOT MEASURED')
                table.append('| '+op+' | '+' | '.join(cells)+' |')
            tables.append('\n'.join(table))
    (root / 'comparison-tables.md').write_text('\n\n'.join(tables)+'\n')
    mixed_allocations = {}
    for r in read_rows(root / 'mixed-alloc'):
        mixed_allocations[(r['kind'], r['n'], r['suite'])] = dict(
            rust_allocation_calls_total=sum(s['rust_allocations'] for s in r['steps']),
            rust_allocated_bytes_total=sum(s['rust_allocated_bytes'] for s in r['steps']),
            rust_peak_extra_bytes_max=max(s['rust_peak_extra_bytes'] for s in r['steps']),
            sqlite_peak_extra_bytes_max=max(s['sqlite_peak_extra_bytes'] for s in r['steps']))
    mixed = []
    for r in read_rows(root / 'mixed-timing'):
        assert len(r['steps']) == r['step_count']
        assert sum(s['ns'] for s in r['steps']) == r['total_operation_ns']
        row = dict(kind=r['kind'], n=r['n'], suite=r['suite'], steps=r['step_count'],
                   total_operation_ns=r['total_operation_ns'], raw_file=r['raw_file'],
                   status=r['status'], percentiles='not qualified; dependent edit stream')
        row.update(mixed_allocations.get((r['kind'], r['n'], r['suite']), {})); mixed.append(row)
    (root / 'mixed-comparison.json').write_text(json.dumps(mixed, indent=2)+'\n')
    table = ['| N | Suite | Steps | Vec total ms | Chunk total ms | SQLite total ms |',
             '| ---: | --- | ---: | ---: | ---: | ---: |']
    for n in [256, 1000, 10000, 100000, 500000, 1000000]:
        for suite in ['micro', 'contract']:
            selected = [r for r in mixed if r['n'] == n and r['suite'] == suite]
            if not selected:
                continue
            cells = []
            for kind in ['vec', 'chunk1024', 'sqlite']:
                r = next((r for r in selected if r['kind'] == kind), None)
                cells.append(f"{r['total_operation_ns']/1e6:.3f}" if r else 'NOT MEASURED')
            table.append(f"| {n} | {suite} | {selected[0]['steps']} | "+' | '.join(cells)+' |')
    (root / 'mixed-comparison.md').write_text('\n'.join(table)+'\n')
    print('timing rows', len(rows), 'memory rows', len(memory))


if __name__ == '__main__':
    main()
