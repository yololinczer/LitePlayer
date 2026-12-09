#!/usr/bin/env python3
"""NUI-02C bounded product resource workload; no PCM or capacity-override claim.

Use the software release binary, the existing private PipeWire fixture, and a
fresh owned Library. Control timings are upper bounds to observed snapshots.
"""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import time

from isolated_pipewire import Server
import run_slint_application as ui


def run(binary, platform, n, out, transitions, duration, replay, steady_resources):
    with Server(out / 'server') as server:
        music = server.runtime / 'music'
        music.mkdir()
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        f'sine=frequency=330:duration={duration}:sample_rate=48000', '-ac', '2',
                        '-metadata', 'title=Queue scalability fixture', str(music/'a.flac')], check=True)
        database = server.runtime/'library.db'
        p = ui.Product(binary, ui.desktop_env(server, platform), out/'application', database,
                       ['--create', '--scan', str(music)])
        resource = []
        timings = []
        observed = []
        periodic_mutations = 0
        previous_after_saturation = None
        try:
            p.until(lambda s: 'Native library scan: Ok(' in (p.out/'application.txt').read_text())
            with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as c:
                revision = c.execute('SELECT revision FROM nl_meta WHERE singleton=1').fetchone()[0]
            p.until(lambda s: len(s['rows']) == 1 and s['library_revision'] == revision)

            def samples(label, count=10):
                for _ in range(count):
                    resource.append(dict(state=label, **ui.sample(p.child.pid)))
                    time.sleep(.05)
                (out/(label+'-smaps.txt')).write_text(Path(f'/proc/{p.child.pid}/smaps').read_text())

            samples('idle-visible')
            for i in range(n):
                start = time.monotonic_ns()
                p.request('add-row 0')
                s = p.until(lambda s: len(s['queue']) == i+1)
                assert not s['application_error'], s
                assert s['native_queue_count'] == i+1
                timings.append(dict(operation='append_authorize_to_snapshot', size=i+1,
                                    ns=time.monotonic_ns()-start))
            order = [r['occurrence'] for r in s['queue']]
            assert len(set(order)) == n
            samples('admitted-visible')
            # Actual callback edits while paused: remove/undo and Play Next/undo.
            # No PCM transition is attributed to this editing section.
            p.request('resume'); p.until(lambda s: s['transport'] == 'Playing')
            p.request('pause'); p.until(lambda s: s['transport'] == 'Paused')
            for _ in range(4):
                p.request('show')
                start = time.monotonic_ns(); p.request(f'remove {n-1}')
                p.until(lambda s: len(s['queue']) == n-1 and s['undo']['token'] is not None)
                timings.append(dict(operation='remove_callback_to_snapshot', size=n, ns=time.monotonic_ns()-start))
                p.request('show'); start = time.monotonic_ns(); p.request('undo')
                p.until(lambda s: len(s['queue']) == n)
                timings.append(dict(operation='undo_callback_to_snapshot', size=n, ns=time.monotonic_ns()-start))
            for mode in ['visible', 'hidden', 'released']:
                if mode == 'hidden': p.request('hide')
                elif mode == 'released': p.request('release')
                samples('paused-'+mode)
            p.request('resume')
            start_audio = time.monotonic_ns()
            p.until(lambda s: s['transport'] == 'Playing')
            timings.append(dict(operation='resume_to_playing_snapshot', size=n, ns=time.monotonic_ns()-start_audio))
            if steady_resources:
                for mode, action in [('visible', 'show'), ('hidden', 'hide'), ('released', 'release')]:
                    p.request(action)
                    assert p.request()['transport'] == 'Playing'
                    samples('playing-'+mode)
                    assert p.request()['transport'] == 'Playing'
            deadline = time.monotonic()+max(15, transitions*2)
            last_edit = -1
            while len(observed) < transitions:
                assert time.monotonic() < deadline, ('long-run watchdog', observed)
                s = p.request()
                assert not s['application_error'], s
                assert s['failure'] == s['owner_unknown'] == 'None', s
                assert s['native_queue_count'] == len(s['queue']) == n
                assert len(s['history']) <= 256
                if s['playback_label'] == 'Playing' and s['occurrence'] is not None:
                    key = (s['native_generation'], s['occurrence'])
                    if not observed or observed[-1]['key'] != key:
                        assert key[1] == order[len(observed) % n], ('missed or wrong occurrence', len(observed), key)
                        observed.append(dict(key=key, at_ns=time.monotonic_ns(), history=len(s['history'])))
                        resource.append(dict(state='playing-released', **ui.sample(p.child.pid)))
                # Mutate the waiting suffix periodically while the UI is hidden.
                # A paired PlayNext/Undo tests retention without adding a ledger.
                if (len(observed) > 0 and len(observed) % 8 == 0 and last_edit != len(observed)
                        and s['transport'] == 'Playing'
                        and any(o['occurrence'] == s['queue'][-1]['occurrence'] for o in s['waiting_origins'])):
                    last_edit = len(observed)
                    periodic_mutations += 1
                    # At cap, remove a waiting tail and restore it; refresh callback revision.
                    p.request('show'); p.request('pause'); p.until(lambda s: s['transport'] == 'Paused')
                    p.request('show'); p.request(f'remove {n-1}')
                    p.until(lambda s: len(s['queue']) == n-1 and s['undo']['token'] is not None)
                    p.request('release'); p.request('undo')
                    p.until(lambda s: len(s['queue']) == n)
                    p.request('resume')
                if replay and s['transport'] == 'Ended' and len(observed) < transitions:
                    previous_generation = s['native_generation']
                    p.request('play-row 0')
                    # Wait for this replay's acceptance before sending another intent.
                    p.until(lambda current: current['playback_label'] == 'Playing'
                            and current['native_generation'] != previous_generation)
                time.sleep(.02)
            assert len({r['key'][0] for r in observed}) == len(observed)
            samples('playing-released-final')
            if replay and transitions > 256:
                state = p.request()
                if state['transport'] == 'Playing':
                    p.request('pause')
                    state = p.until(lambda s: s['transport'] in ['Paused', 'Ended'])
                assert state['transport'] in ['Paused', 'Ended']
                paused = state
                expected = paused['history'][-1]
                before_depth = len(paused['history'])
                p.request('previous')
                previous = p.until(lambda s: s['playback_label'] == 'Playing' and s['occurrence'] == expected)
                assert len(previous['history']) == before_depth-1
                previous_after_saturation = dict(status='PASS', before_depth=before_depth,
                    after_depth=len(previous['history']), occurrence=expected)
            p.request('stop')
            final = p.until(lambda s: s['transport'] == 'Closed' and s['undo']['token'] is None)
            assert final['undo']['retained_bytes'] == 0
            samples('stopped-released')
            assert final['native_queue_count'] == n  # Stop preserves live order/source retention.
        finally:
            code = p.close()
            assert code == 0
        result = dict(status='PASS', n=n, transitions_observed=len(observed),
                      transitions=observed, resources=resource, timings=timings, periodic_mutations=periodic_mutations,
                      previous_after_saturation=previous_after_saturation,
                      final_history=len(final['history']), shutdown_returncode=code,
                      long_run_kind='bounded sequential native observations with periodic edits',
                      pcm_oracle='NOT RECORDED HERE; run the separate 68-case oracle',
                      fd_policy='Stop retains live queue bindings; Shutdown exits the owned process',
                      latency='control callback to snapshot upper bound, not audio hardware latency',
                      binary_sha256=ui.sha(binary), platform=platform, fixture_duration=duration, replay=replay, steady_resources=steady_resources)
        (out/'result.json').write_text(json.dumps(result, indent=2)+'\n')
        print(platform, n, len(observed), 'PASS', flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--binary', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--platform', choices=['x11','wayland'], default='x11')
    ap.add_argument('--sizes', default='32,128,256')
    ap.add_argument('--transitions', type=int, default=24)
    ap.add_argument('--ui-regressions', action='store_true')
    ap.add_argument('--steady-resources', action='store_true')
    ap.add_argument('--duration', type=float, default=.7)
    ap.add_argument('--allow-replay', action='store_true')
    args = ap.parse_args()
    args.out = args.out.resolve(); args.out.mkdir(parents=True, exist_ok=False)
    ui.REPORT = args.out
    sizes = [int(n) for n in args.sizes.split(',')]
    assert all(2 <= n <= 256 for n in sizes)
    assert 1 <= args.transitions <= 512
    assert .1 <= args.duration <= 10
    assert not args.steady_resources or (args.duration >= 4 and args.transitions == 1)
    assert args.allow_replay or args.transitions < min(sizes)-1
    for n in sizes:
        run(args.binary.resolve(), args.platform, n, args.out/str(n), args.transitions, args.duration, args.allow_replay, args.steady_resources)
    if args.ui_regressions:
        import run_queue_undo
        import run_playback_lifecycle
        for mode in ['visible', 'hidden', 'released']:
            run_queue_undo.run(args.binary.resolve(), args.platform, mode, args.out/'undo'/mode)
            print(args.platform, mode, 'Undo PASS', flush=True)
            run_playback_lifecycle.run(args.binary.resolve(), mode, args.out/'lifecycle'/mode, args.platform)
            print(args.platform, mode, 'lifecycle PASS', flush=True)


if __name__ == '__main__':
    main()
