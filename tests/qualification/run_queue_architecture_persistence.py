#!/usr/bin/env python3
"""NUI-02D0 abrupt-exit recovery and separate SQLite I/O attribution diagnostic."""
import argparse
import hashlib
import json
from pathlib import Path
import selectors
import shutil
import sqlite3
import subprocess
import time


def order_hash(c):
    h = hashlib.sha256()
    for ident, source, origin in c.execute('SELECT id,source,origin FROM q ORDER BY rank'):
        h.update(ident); h.update(source.to_bytes(4, 'little')); h.update(origin.to_bytes(4, 'little'))
    return h.hexdigest()


def io():
    return {k: int(v) for k, v in (line.split(':') for line in Path('/proc/self/io').read_text().splitlines())}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--binary', type=Path, required=True)
    ap.add_argument('--database', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args(); out = args.out.resolve(); out.mkdir(parents=True, exist_ok=False)
    database = out / 'order.sqlite'; shutil.copy2(args.database, database)
    with sqlite3.connect(database) as c:
        before_hash = order_hash(c)
        count = c.execute('SELECT count(*) FROM q').fetchone()[0]
    command = [str(args.binary.resolve()), 'crash-delete', str(database)]
    with (out / 'crash-stderr.txt').open('w') as log:
        p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log)
        try:
            selector = selectors.DefaultSelector(); selector.register(p.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=10), 'child did not reach uncommitted transaction'
            line = p.stdout.readline().decode().strip(); selector.close()
            assert line == 'UNCOMMITTED_DELETE_READY', line
            p.kill(); code = p.wait(timeout=10)
        finally:
            if p.poll() is None:
                p.kill(); p.wait(timeout=10)
            p.stdout.close()
    with sqlite3.connect(database) as c:
        after_hash = order_hash(c)
        integrity = c.execute('PRAGMA integrity_check').fetchone()[0]
        assert before_hash == after_hash and integrity == 'ok'
        c.executescript('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA cache_size=-2048;')
        explain = [list(r) for r in c.execute('EXPLAIN QUERY PLAN SELECT id FROM q ORDER BY rank LIMIT 1 OFFSET 50000')]
        c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()
        before_io = io(); before_wal = Path(str(database)+'-wal').stat().st_size
        at = time.monotonic_ns(); compactions = 0
        for _ in range(100):
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT rank,id,source,origin FROM q ORDER BY rank LIMIT 1 OFFSET ?',
                            (min(50000, count-1),)).fetchone()
            c.execute('DELETE FROM q WHERE rank=?', (row[0],))
            left = c.execute('SELECT rank FROM q ORDER BY rank LIMIT 1 OFFSET 19').fetchone()[0]
            right = c.execute('SELECT rank FROM q ORDER BY rank LIMIT 1 OFFSET 20').fetchone()[0]
            if right-left <= 1:
                # Keep compaction and remove/reinsert in the same edit transaction.
                c.execute('CREATE TEMP TABLE ranks AS SELECT id,row_number() OVER(ORDER BY rank) AS n FROM q')
                c.execute('CREATE UNIQUE INDEX ranks_id ON ranks(id)')
                c.execute('UPDATE q SET rank=-rank')
                c.execute('UPDATE q SET rank=(SELECT n FROM ranks WHERE ranks.id=q.id)*4294967296')
                c.execute('DROP TABLE ranks')
                compactions += 1
                left = c.execute('SELECT rank FROM q ORDER BY rank LIMIT 1 OFFSET 19').fetchone()[0]
                right = c.execute('SELECT rank FROM q ORDER BY rank LIMIT 1 OFFSET 20').fetchone()[0]
            c.execute('INSERT INTO q VALUES(?,?,?,?)', ((left+right)//2, *row[1:]))
            c.commit()
        elapsed = time.monotonic_ns()-at; after_io = io()
        wal = Path(str(database)+'-wal').stat().st_size
        pages = c.execute('PRAGMA page_count').fetchone()[0]; page_size = c.execute('PRAGMA page_size').fetchone()[0]
        assert c.execute('SELECT count(*) FROM q').fetchone()[0] == count
        assert c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    (out / 'result.json').write_text(json.dumps(dict(status='PASS', count=count,
        crash=dict(command=command, returncode=code, before_order_sha256=before_hash,
                   after_order_sha256=after_hash, integrity=integrity,
                   scope='SIGKILL inside uncommitted native-candidate transaction; not a power-cut test'),
        io_diagnostic=dict(sqlite_version=sqlite3.sqlite_version, operations=100, compactions=compactions,
            elapsed_ns=elapsed, logical_entry_bytes=100*24, kernel_io_delta={k:after_io[k]-before_io[k] for k in before_io},
            wal_file_growth_bytes=wal-before_wal, database_page_bytes=pages*page_size,
            query_plan=explain,
            scope='separate Python SQLite diagnostic, same schema/ranks/durability; not Rust latency samples or SSD wear',
            timing_qualification=False)), indent=2)+'\n')
    print('recovery and I/O diagnostic PASS', flush=True)


if __name__ == '__main__':
    main()
