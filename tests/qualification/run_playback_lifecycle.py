#!/usr/bin/env python3
"""UX-Q01.2 real product scenarios using the existing Slint/PipeWire harness.

Python only orchestrates fixtures and the Rust executable. Native PCM reference
checks are run separately by run_headless_authority.py's ended-* cases.
"""
import argparse
import json
import sqlite3
from pathlib import Path
import subprocess
import time

import run_slint_application as ui
from isolated_pipewire import Server


def healthy(s):
    assert s['failure'] == s['owner_unknown'] == 'None', s
    assert not s['application_error'], s
    return s


def chain(p, expected):
    observed = []

    def complete(s):
        healthy(s)
        # During replacement, native generation already names the opening
        # source while accepted occurrence still names the last confirmed one.
        # Only current accepted projections are musical activations.
        if s['occurrence'] is not None and s['playback_label'] in ['Playing', 'Paused', 'Ended']:
            key = (s['native_generation'], s['occurrence'])
            if not observed or observed[-1] != key:
                observed.append(key)
        return s['transport'] == 'Ended'

    final = p.until(complete, timeout=15)
    assert [occ for _, occ in observed] == expected, observed
    assert len({gen for gen, _ in observed}) == len(expected), observed
    return final


def run(binary, mode, out, platform='x11'):
    with Server(out / 'server') as server:
        music = server.runtime / 'music'
        music.mkdir()
        for i, (name, rate) in enumerate([('a.flac', 48000), ('b.mp3', 44100), ('c.m4a', 48000)]):
            subprocess.run([
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                f'sine=frequency={220 + i * 110}:duration=2:sample_rate={rate}',
                '-ac', '2', '-metadata', f'title={chr(65 + i)} local', str(music / name),
            ], check=True)
        database = server.runtime / 'library.db'
        p = ui.Product(binary, ui.desktop_env(server, platform), out / 'application',
                       database, ['--create', '--scan', str(music)])
        try:
            # NUI-02: rows can appear before scan completion bumps the final
            # library revision. Wait for that committed fixture revision;
            # never retry an action or bypass stale authorization rejection.
            p.until(lambda s: 'Native library scan: Ok(' in
                    (p.out / 'application.txt').read_text())
            with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as reader:
                scan_revision = reader.execute(
                    'SELECT revision FROM nl_meta WHERE singleton=1').fetchone()[0]
            p.until(lambda s: s['library_revision'] == scan_revision)
            p.until(lambda s: len(s['rows']) == s['model_rows'] == 3)
            for i in range(3):
                p.request(f'add-row {i}')
                healthy(p.until(lambda s: len(s['queue']) == i + 1))
            idle = healthy(p.request())
            assert idle['transport'] == 'Closed' and idle['native_generation'] is None
            order = [row['occurrence'] for row in idle['queue']]
            # Space uses the actual transport callback, with row A selected.
            p.request('key Escape')
            p.request('key Space')
            p.until(lambda s: s['transport'] == 'Playing' and s['occurrence'] == order[0])
            if mode != 'visible':
                p.request('hide' if mode == 'hidden' else 'release')
            ended = chain(p, order)
            assert ended['history'] == order[:2], ended
            assert ended['volume'] == 1.0 and not ended['muted'], ended
            if mode != 'visible':
                assert not ended['visible']
                p.request('show')
                restored = healthy(p.until(lambda s: s['visible'] and s['ui_status'] == 'Ended'))
                assert restored['native_generation'] == ended['native_generation']
                assert restored['occurrence'] == order[-1]
                assert restored['queue'] == ended['queue']
                assert restored['position_ms'] == ended['position_ms']
                assert restored['ui_title'] == 'C local', restored
            for _ in range(10):
                p.request('hide')
                p.request('show')
                restored = healthy(p.request())
                assert restored['ui_title'] == 'C local', restored
                assert restored['native_generation'] == ended['native_generation']
                assert restored['history'] == ended['history']
            p.request('pause')
            healthy(p.until(lambda s: s['transport'] == 'Ended'))

            # Replay C, although A remains selected in the library.
            p.request('key Escape')
            p.request('key Space')
            replay = healthy(p.until(lambda s: s['transport'] == 'Playing'
                                    and s['native_generation'] > ended['native_generation']))
            assert replay['occurrence'] == order[-1]
            assert replay['history'] == order[:2], replay
            p.request('pause')
            healthy(p.until(lambda s: s['transport'] == 'Paused'))
            p.request('resume')
            healthy(p.until(lambda s: s['transport'] == 'Playing'))
            ended = chain(p, [order[-1]])

            # Add A, then Play Next B and C: future order B, C, A; no auto Play.
            p.request('add-row 0')
            p.until(lambda s: len(s['queue']) == 4)
            p.request('play-next-row 1')
            p.until(lambda s: len(s['queue']) == 5)
            p.request('play-next-row 2')
            queued = healthy(p.until(lambda s: len(s['queue']) == 6))
            assert queued['transport'] == 'Ended'
            assert queued['native_generation'] == ended['native_generation']
            pending = [row['occurrence'] for row in queued['queue']][3:]
            assert [row['title'] for row in queued['queue']][3:] == ['B local', 'C local', 'A local']
            p.request('key Space')
            p.until(lambda s: s['transport'] == 'Playing' and s['occurrence'] == pending[0])
            ended = chain(p, pending)

            # Play Now after Ended and manual Next near the actual endpoint.
            p.request('add-row 1')
            p.until(lambda s: len(s['queue']) == 7)
            p.request('add-row 2')
            future = healthy(p.until(lambda s: len(s['queue']) == 8))
            future_ids = [row['occurrence'] for row in future['queue']][-2:]
            p.request('play-row 0')
            playing = healthy(p.until(lambda s: s['transport'] == 'Playing'
                                     and s['native_generation'] > ended['native_generation']))
            assert len(playing['queue']) == 8
            assert [row['occurrence'] for row in playing['queue']][-2:] == future_ids
            p.until(lambda s: s['position_ms'] is not None and s['position_ms'] >= 1700)
            p.request('next')
            next_track = healthy(p.until(lambda s: s['transport'] == 'Playing'
                                        and s['native_generation'] > playing['native_generation']))
            assert next_track['occurrence'] == future_ids[0]
            generation = next_track['native_generation']
            # The old track's EOF cannot advance this replacement a second time.
            deadline = time.monotonic() + .35
            while time.monotonic() < deadline:
                s = healthy(p.request())
                assert s['native_generation'] == generation, s
                time.sleep(.015)
            p.request('stop')
            healthy(p.until(lambda s: s['transport'] == 'Closed'))

            # Library actions keep their meaning in Idle, Playing and Paused.
            # Ended is covered above with actual natural completions.
            for state in ['Closed', 'Playing', 'Paused']:
                if state != 'Closed':
                    p.request('resume')
                    p.until(lambda s: s['transport'] == 'Playing')
                    if state == 'Paused':
                        p.request('pause')
                        p.until(lambda s: s['transport'] == 'Paused')
                before = healthy(p.request())
                count = len(before['queue'])
                p.request('add-row 0')
                added = healthy(p.until(lambda s: len(s['queue']) == count + 1))
                assert added['transport'] == state
                assert added['native_generation'] == before['native_generation']
                p.request('play-next-row 2')
                inserted = healthy(p.until(lambda s: len(s['queue']) == count + 2))
                assert inserted['transport'] == state
                assert inserted['native_generation'] == before['native_generation']
                # All previous occurrences retain their relative order.
                old_ids = {r['occurrence'] for r in added['queue']}
                assert [r for r in inserted['queue'] if r['occurrence'] in old_ids] == added['queue']
                p.request('play-row 0')
                now = healthy(p.until(lambda s: s['transport'] == 'Playing'
                                     and s['native_generation'] > (before['native_generation'] or 0)))
                assert {r['occurrence'] for r in now['queue']} == {r['occurrence'] for r in inserted['queue']}
                p.request('stop')
                healthy(p.until(lambda s: s['transport'] == 'Closed'))
            # NUI-01: hidden UI retains the revision it displayed. A queue
            # mutation through the adapter must make its old Remove stale,
            # even when the occurrence still exists at the same index.
            p.request('show')
            p.request('hide')
            before = healthy(p.request())
            p.request('add-row 0')
            changed = healthy(p.until(lambda s: len(s['queue']) == len(before['queue']) + 1))
            p.request('remove 0')
            rejected = p.until(lambda s: 'StaleRevision' in s['application_error'])
            assert rejected['queue_revision'] == changed['queue_revision'], rejected
            assert rejected['queue'] == changed['queue'], rejected
            assert rejected['transport'] == 'Closed', rejected
        finally:
            assert p.close() == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--platform', choices=['x11', 'wayland'], default='x11')
    parser.add_argument('--label', default='ux-q01-2-' + time.strftime('%Y%m%dT%H%M%S'))
    args = parser.parse_args()
    out = ui.REPORT / args.label
    out.mkdir(parents=True, exist_ok=False)
    results = []
    for mode in ['visible', 'hidden', 'released']:
        run(args.binary.resolve(), mode, out / mode, args.platform)
        results.append(dict(mode=mode, platform=args.platform, status='PASS', hide_show_cycles=10))
        print(mode, 'PASS', flush=True)
    (out / 'result.json').write_text(json.dumps(results, indent=2) + '\n')


if __name__ == '__main__':
    main()
