#!/usr/bin/env python3
"""Online reliability Stage 2, end to end through the real UI and adapter.

Needs a binary built with `--features link-fixtures`, network access, the
system yt-dlp and node. Fixtures:
  fixture-expired-youtube: link already expired (prefetch target);
  fixture-dead-youtube: real googlevideo URL with a broken signature, so the
    server answers 403 while the link still looks fresh (retry target).

  python3 tests/qualification/run_link_refresh_stage2_e2e.py BINARY OUTDIR
"""
import argparse, json, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from isolated_pipewire import Server
from run_slint_application import desktop_env
from run_ui0_lifecycle import App

VIDEO = 'jNQXAC9IVRw'  # public, long-lived; has m4a audio
TRACKS = [('Short A', 15), ('Long C', 240)]
checks = []


def check(name, ok, detail=''):
    checks.append(dict(check=name, ok=bool(ok), detail=str(detail)))
    print(('PASS ' if ok else 'FAIL ') + name + (f' — {detail}' if detail else ''), flush=True)


def music(path):
    path.mkdir(parents=True)
    for n, (title, seconds) in enumerate(TRACKS):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
            f'sine=frequency={330 + 110 * n}:duration={seconds}:sample_rate=44100', '-ac', '1',
            '-metadata', f'title={title}', '-metadata', 'artist=Fixture',
            '-metadata', 'album=Fixture', '-metadata', f'track={n + 1}',
            str(path / f'{n}.flac')], check=True)


def scenario(binary, out, name, body):
    out = out / name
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
                'queue', 'queue_revision', 'playback_label', 'application_error', 'failure', 'transport',
                'position_ms', 'authority')}), ensure_ascii=False) + '\n')
            trace.flush()
            return value
        def until(cond, timeout=60, labels=None):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                s = req()
                if labels is not None: labels.add(s['playback_label'])
                if cond(s): return s
                time.sleep(.05)
            return None
        try:
            app.until(lambda s: len(s['rows']) == len(TRACKS), timeout=60)
            rows = [r['title'] for r in req()['rows']]
            body(req, until, {t: rows.index(t) for t, _ in TRACKS}, lambda n: shot(req, out, n))
        finally:
            try: req('quit')
            except Exception: pass
            try: app.child.wait(timeout=15)
            except Exception: app.child.kill()
            trace.close()


def shot(req, out, name):
    raw = out / f'{name}.rgba'
    req('screenshot ' + str(raw))
    with raw.open('rb') as f:
        w, h = map(int, f.readline().split()); data = f.read()
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', f'{w}x{h}',
        '-i', '-', str(out / f'{name}.png')], input=data, check=True)
    raw.unlink()


def order(s): return s['authority']['order']
def playing(s): return s['authority']['occurrence']
def titles(s): return [r['title'] for r in s['queue']]
def audible(s, index):
    return (s['authority'] and len(order(s)) > index and playing(s) == order(s)[index]
        and s['transport'] == 'Playing' and (s['position_ms'] or 0) > 2000)


def prefetch(req, until, row, shot):
    req(f'play-row {row["Short A"]}')
    assert until(lambda s: s['transport'] == 'Playing')
    req(f'fixture-expired-youtube {VIDEO} Expired next')
    before = until(lambda s: s['authority'] and len(order(s)) == 2 and len(s['queue']) == 2)
    labels = set()
    swapped = until(lambda s: order(s)[1] != order(before)[1], timeout=12, labels=labels)
    check('prefetch: stale next link swapped in place before the current track ends', swapped is not None
        and playing(swapped) == order(before)[0] and titles(swapped) == titles(before),
        f'{titles(swapped)} while playing the first' if swapped else 'no swap')
    check('prefetch: silent (no "Getting link…", no error)', 'Getting link…' not in labels
        and (swapped or {}).get('application_error') == '', labels)
    if swapped: shot('prefetch-swapped')
    advanced = until(lambda s: audible(s, 1), timeout=40)
    check('prefetch: automatic continuation plays the refreshed link', advanced is not None
        and order(advanced)[1] == order(swapped)[1] and advanced['failure'] == 'None',
        advanced and advanced['failure'])
    if advanced: shot('prefetch-advanced')


def retry_on_advance(req, until, row, shot):
    req(f'play-row {row["Short A"]}')
    assert until(lambda s: s['transport'] == 'Playing')
    req(f'fixture-dead-youtube {VIDEO} Dead next')
    before = until(lambda s: s['authority'] and len(order(s)) == 2 and len(s['queue']) == 2, timeout=30)
    assert before, 'dead fixture not queued'
    time.sleep(3)
    s = req()
    check('retry: a link that looks fresh is not prefetched', order(s) == order(before))
    labels = set()
    retried = until(lambda s: audible(s, 1) and order(s)[1] != order(before)[1], timeout=60, labels=labels)
    check('retry: 403 on automatic continuation is retried once and plays', retried is not None
        and titles(retried) == titles(before) and order(retried)[0] == order(before)[0],
        f'labels seen: {sorted(labels)}')
    check('retry: "Getting link…" shown while retrying', 'Getting link…' in labels, sorted(labels))
    if retried:
        check('retry: no error left after the retried track plays',
            retried['application_error'] == '' and retried['failure'] == 'None',
            retried['application_error'] or retried['failure'])
        shot('retry-advance-playing')


def retry_on_enter(req, until, row, shot):
    req(f'play-row {row["Long C"]}')
    assert until(lambda s: s['transport'] == 'Playing')
    req(f'fixture-dead-youtube {VIDEO} Dead selected')
    before = until(lambda s: s['authority'] and len(order(s)) == 2 and len(s['queue']) == 2, timeout=30)
    assert before, 'dead fixture not queued'
    req('browse queue'); time.sleep(.3)
    req('key Down'); time.sleep(.1)
    req('key Enter')
    labels = set()
    retried = until(lambda s: audible(s, 1) and order(s)[1] != order(before)[1], timeout=60, labels=labels)
    check('retry: 403 after Enter on a fresh-looking link is retried once and plays', retried is not None
        and titles(retried) == titles(before) and order(retried)[0] == order(before)[0],
        f'labels seen: {sorted(labels)}')
    if retried: shot('retry-enter-playing')


def run(binary, out):
    out.mkdir(parents=True, exist_ok=True)
    for name, body in [('prefetch', prefetch), ('retry-advance', retry_on_advance), ('retry-enter', retry_on_enter)]:
        try:
            scenario(binary, out, name, body)
        except Exception as e:
            check(f'{name}: scenario completed', False, repr(e)[:400])
    (out / 'checks.json').write_text(json.dumps(checks, indent=1, ensure_ascii=False))
    return all(c['ok'] for c in checks)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    sys.exit(0 if run(args.binary, args.out) else 1)
