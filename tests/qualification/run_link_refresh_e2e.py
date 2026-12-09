#!/usr/bin/env python3
"""Online reliability Stage 1, end to end through the real UI and adapter.

Needs a binary built with `--features link-fixtures`, network access, the
system yt-dlp and node. The fixture verb appends a YouTube occurrence whose
stream link already expired; everything after that is production code:
Queue screen cursor -> Enter -> PlayQueued -> yt-dlp refresh -> in-place swap
-> playback.

  python3 tests/qualification/run_link_refresh_e2e.py BINARY OUTDIR
"""
import argparse, json, shutil, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from isolated_pipewire import Server
from run_slint_application import desktop_env
from run_ui0_lifecycle import App

VIDEO = 'jNQXAC9IVRw'      # public, long-lived; has m4a audio
MISSING = 'zzzzzzzzzz0'    # well-formed ID that does not resolve


def music(path):
    path.mkdir(parents=True)
    for n, title in enumerate(['Local A', 'Local B']):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
            f'sine=frequency={330 + 110 * n}:duration=240:sample_rate=44100', '-ac', '1',
            '-metadata', f'title={title}', '-metadata', 'artist=Fixture',
            '-metadata', 'album=Fixture', '-metadata', f'track={n + 1}',
            str(path / f'{n}.flac')], check=True)


def run(binary, out):
    out.mkdir(parents=True, exist_ok=True)
    checks = []
    def check(name, ok, detail=''):
        checks.append(dict(check=name, ok=bool(ok), detail=detail))
        print(('PASS ' if ok else 'FAIL ') + name + (f' — {detail}' if detail else ''), flush=True)
    with Server(out / 'server') as server:
        env = desktop_env(server, 'wayland')
        env['XDG_DATA_HOME'] = str(server.runtime / 'profile')
        root = server.runtime / 'music'
        music(root)
        app = App(binary, env, out / 'app', args=('--scan', str(root)))
        trace = (out / 'trace.jsonl').open('w')
        def req(line='snapshot'):
            value = app.request(line)
            trace.write(json.dumps(dict(at=time.monotonic(), command=line, result={k: value.get(k) for k in (
                'queue', 'queue_revision', 'playback_label', 'application_error', 'transport', 'position_ms',
                'authority')}), ensure_ascii=False) + '\n')
            trace.flush()
            return value
        def order(s): return s['authority']['order']
        def playing(s): return s['authority']['occurrence']
        def titles(s): return [r['title'] for r in s['queue']]
        def shot(name):
            raw = out / f'{name}.rgba'
            req('screenshot ' + str(raw))
            with raw.open('rb') as f:
                w, h = map(int, f.readline().split()); data = f.read()
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', f'{w}x{h}',
                '-i', '-', str(out / f'{name}.png')], input=data, check=True)
            raw.unlink()
        def until(cond, timeout=60, seen=None):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                s = req()
                if seen is not None: seen.add(s['playback_label'])
                if cond(s): return s
                time.sleep(.05)
            return None
        try:
            app.until(lambda s: len(s['rows']) == 2, timeout=60)
            rows = [r['title'] for r in req()['rows']]
            a, b = rows.index('Local A'), rows.index('Local B')
            req(f'play-row {a}')
            assert until(lambda s: s['transport'] == 'Playing')
            req(f'fixture-expired-youtube {VIDEO} Expired YouTube')
            assert until(lambda s: len(s['queue']) == 2)
            req(f'add-row {b}')
            before = until(lambda s: len(s['queue']) == 3 and s['authority'] and len(order(s)) == 3)
            check('setup: [Local A playing, expired YouTube, Local B]',
                titles(before) == ['Local A', 'Expired YouTube', 'Local B'] and playing(before) == order(before)[0],
                str(titles(before)))

            # 1. Select the expired occurrence on the Queue screen and press Enter.
            req('browse queue'); time.sleep(.3)
            req('key Down'); time.sleep(.1)
            shot('1-selected')
            started = time.monotonic()
            req('key Enter')
            labels = set()
            busy = until(lambda s: s['playback_label'] == 'Getting link…', timeout=5, seen=labels)
            check('status shows "Getting link…" while yt-dlp runs', busy is not None)
            if busy: shot('2-getting-link')
            after = until(lambda s: s['authority'] and len(order(s)) == 3 and order(s)[1] != order(before)[1]
                and playing(s) == order(s)[1] and s['transport'] == 'Playing' and (s['position_ms'] or 0) > 2000,
                timeout=60, seen=labels)
            check('refreshed occurrence plays', after is not None,
                f'{time.monotonic() - started:.1f}s to 2 s of audio' if after else json.dumps(req(), ensure_ascii=False)[:600])
            if after:
                check('position and neighbours kept',
                    titles(after) == titles(before) and order(after)[0] == order(before)[0]
                    and order(after)[2] == order(before)[2], str(titles(after)))
                check('stale occurrence replaced (new internal ID)', order(before)[1] not in order(after))
                check('no error after refresh', after['application_error'] == '' and after['failure'] == 'None',
                    after['application_error'] or after['failure'])
                shot('3-playing-refreshed')

            # 2. A refresh that fails leaves the queue and playback untouched.
            req(f'fixture-expired-youtube {MISSING} Missing YouTube')
            base = until(lambda s: len(order(s)) == 4)
            req('key End'); time.sleep(.1)
            req('key Enter')
            failed = until(lambda s: 'Could not refresh' in s['application_error'], timeout=60)
            check('failed refresh shows an error', failed is not None,
                failed['application_error'] if failed else '')
            if failed:
                time.sleep(.5); s = req()
                check('failed refresh: queue and playing track unchanged',
                    order(s) == order(base) and playing(s) == playing(base) and s['transport'] == 'Playing')
                check('failed refresh: status not stuck', s['playback_label'] != 'Getting link…', s['playback_label'])
                shot('4-refresh-failed')

            # 3. A later command cancels a refresh in flight: no swap, no error.
            req(f'fixture-expired-youtube {VIDEO} Cancelled YouTube')
            base = until(lambda s: len(order(s)) == 5)
            req('key End'); time.sleep(.1)
            req('key Enter')
            until(lambda s: s['playback_label'] == 'Getting link…', timeout=5)
            req('pause')
            time.sleep(12)  # longer than a successful refresh took above
            s = req()
            check('cancelled refresh: no swap, no play',
                order(s) == order(base) and playing(s) == playing(base), s['transport'])
            check('cancelled refresh: no error shown', s['application_error'] == '', s['application_error'])
        finally:
            try: req('quit')
            except Exception: pass
            try: app.child.wait(timeout=15)
            except Exception: app.child.kill()
            trace.close()
    (out / 'checks.json').write_text(json.dumps(checks, indent=1, ensure_ascii=False))
    return all(c['ok'] for c in checks)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    sys.exit(0 if run(args.binary, args.out) else 1)
