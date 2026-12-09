#!/usr/bin/env python3
"""NUI-02D0 production resource attribution, private audio, unchanged admission cap."""
import argparse
import collections
import json
import shutil
from pathlib import Path
import sqlite3
import subprocess
import time

from isolated_pipewire import Server
import run_slint_application as ui


def capture(product, out, label):
    rows = []
    for _ in range(10):
        row = ui.sample(product.child.pid)
        root = Path(f'/proc/{product.child.pid}')
        targets = {}
        for fd in (root / 'fd').iterdir():
            try:
                targets[fd.name] = str(fd.readlink())
            except FileNotFoundError:
                pass
        row['fd_targets'] = targets
        row['fd_classes'] = dict(collections.Counter(
            'media' if '/music/' in t else 'sqlite' if 'library.db' in t
            else 'pipewire-buffer' if 'memfd:' in t else 'socket' if t.startswith('socket:')
            else 'pipe' if t.startswith('pipe:') else 'anon-inode' if t.startswith('anon_inode:')
            else 'other' for t in targets.values()))
        rows.append(row)
        time.sleep(.05)
    (out / (label + '-smaps.txt')).write_text((root / 'smaps').read_text())
    (out / (label + '-snapshot.json')).write_text(json.dumps(product.request(), indent=2))
    return dict(state=label, samples=rows)


def run(binary, out, n, distinct, platform, corpus):
    out.mkdir(parents=True)
    with Server(out / 'server') as server:
        music = server.runtime / 'music'
        shutil.copytree(corpus, music)
        database = server.runtime / 'library.db'
        p = ui.Product(binary, ui.desktop_env(server, platform), out / 'application',
                       database, ['--create', '--scan', str(music)])
        resources = []
        timings = []
        try:
            p.until(lambda s: 'Native library scan: Ok(' in (p.out / 'application.txt').read_text(), timeout=90)
            with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
                revision = db.execute('SELECT revision FROM nl_meta WHERE singleton=1').fetchone()[0]
            p.until(lambda s: s['library_revision'] == revision and len(s['rows']) > 0)
            resources.append(capture(p, out, 'idle'))
            p.search('Track 000')
            for i in range(n):
                if distinct:
                    p.search(f'Track {i:03}')
                at = time.monotonic_ns()
                p.request('add-row 0')
                s = p.until(lambda s: len(s['queue']) == i + 1)
                assert not s['application_error'], s
                timings.append(dict(operation='authorize_append_snapshot', n=i+1, ns=time.monotonic_ns()-at))
            resources.append(capture(p, out, 'admitted'))
            if n:
                p.request('resume'); p.until(lambda s: s['transport'] == 'Playing')
                resources.append(capture(p, out, 'playing'))
                p.request('pause'); p.until(lambda s: s['transport'] == 'Paused')
            for label, action in [('paused', None), ('ui-hidden', 'hide'), ('ui-released', 'release')]:
                if action:
                    p.request(action)
                resources.append(capture(p, out, label))
            if n > 1:
                p.request('show'); p.request(f'remove {n-1}')
                p.until(lambda s: len(s['queue']) == n-1 and s['undo']['token'] is not None)
                resources.append(capture(p, out, 'removed-undo-retained'))
                p.request('undo'); p.until(lambda s: len(s['queue']) == n)
            p.request('stop'); p.until(lambda s: s['transport'] == 'Closed')
            resources.append(capture(p, out, 'stopped'))
        finally:
            pid = p.child.pid
            code = p.close()
        assert code == 0
        assert not Path(f'/proc/{pid}').exists()
        result = dict(status='PASS', n=n, distinct=distinct, platform=platform,
                      binary_sha256=ui.sha(binary), resources=resources, timings=timings,
                      shutdown=dict(returncode=code, process_gone=True),
                      media='256 distinct encoded FLAC representations; identical corpus across runs',
                      pcm='not recorded; separate unchanged native PCM oracle')
        (out / 'result.json').write_text(json.dumps(result, indent=2)+'\n')
        print(n, 'distinct' if distinct else 'duplicate', 'PASS', flush=True)


def eof_run(binary, out, platform):
    """Separate small workload: source retention after natural EOF, no PCM claim."""
    out.mkdir(parents=True)
    with Server(out / 'server') as server:
        music = server.runtime / 'music'; music.mkdir()
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=330:duration=0.2:sample_rate=48000', '-ac', '2',
                        str(music / 'a.flac')], check=True)
        p = ui.Product(binary, ui.desktop_env(server, platform), out / 'application',
                       server.runtime / 'library.db', ['--create', '--scan', str(music)])
        rows = []
        try:
            p.until(lambda s: len(s['rows']) == 1)
            for i in range(2):
                p.request('add-row 0'); p.until(lambda s: len(s['queue']) == i+1)
            rows.append(capture(p, out, 'admitted'))
            p.request('resume'); s = p.until(lambda s: s['transport'] == 'Ended')
            assert s['native_queue_count'] == len(s['queue']) == 2
            rows.append(capture(p, out, 'after-eof'))
            p.request('release'); rows.append(capture(p, out, 'after-eof-ui-released'))
            p.request('stop'); p.until(lambda s: s['transport'] == 'Closed')
            rows.append(capture(p, out, 'after-eof-stopped'))
        finally:
            code = p.close()
        assert code == 0
        (out / 'result.json').write_text(json.dumps(dict(status='PASS', resources=rows,
            n=2, distinct=False, platform=platform, binary_sha256=ui.sha(binary)), indent=2)+'\n')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--binary', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--sizes', default='0,32,64,128,256')
    ap.add_argument('--distinct-sizes', default='32,256')
    ap.add_argument('--platform', choices=['x11', 'wayland'], default='x11')
    ap.add_argument('--eof-only', action='store_true')
    args = ap.parse_args()
    args.out = args.out.resolve(); args.out.mkdir(parents=True, exist_ok=False)
    ui.REPORT = args.out
    if args.eof_only:
        eof_run(args.binary.resolve(), args.out / 'eof', args.platform)
        return
    corpus = args.out / 'corpus'; corpus.mkdir()
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    'sine=frequency=330:duration=60:sample_rate=48000', '-ac', '2',
                    '-metadata', 'title=Track 000', str(corpus / '000.flac')], check=True)
    data = (corpus / '000.flac').read_bytes()
    assert data.count(b'Track 000') == 1
    # A fixed-length Vorbis comment edit preserves every encoded audio byte and
    # FLAC metadata length; distinct tags create distinct library representations.
    for i in range(1, 256):
        (corpus / f'{i:03}.flac').write_bytes(data.replace(b'Track 000', f'Track {i:03}'.encode()))
    for distinct, sizes in [(False, args.sizes), (True, args.distinct_sizes)]:
        for n in [int(v) for v in sizes.split(',') if v]:
            assert 0 <= n <= 256
            run(args.binary.resolve(), args.out / f'{"distinct" if distinct else "duplicate"}-{n}',
                n, distinct, args.platform, corpus)


if __name__ == '__main__':
    main()
