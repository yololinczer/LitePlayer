#!/usr/bin/env python3
"""0.6.0 Stage 2.5 stabilization, end to end through the headless app.

Owned isolated PipeWire (null sinks only), a temporary profile and ffmpeg
fixtures in OUTDIR. Never touches the user's audio server or profile.

  python3 tests/qualification/run_stabilization_e2e.py BINARY OUTDIR [CHECK...]
"""
import argparse, json, os, shutil, signal, socket, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from isolated_pipewire import Server

CHECKS = {}


def check_group(fn):
    CHECKS[fn.__name__] = fn
    return fn


def tone(path, title, seconds=20, rate=44100, codec='flac'):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    f'sine=frequency={300 + 37 * (sum(map(ord, title)) % 20)}:duration={seconds}',
                    '-ar', str(rate), '-ac', '2', '-metadata', f'title={title}',
                    '-metadata', 'artist=Fixture', '-metadata', 'album=Fixture',
                    '-c:a', codec, str(path)], check=True)


def music(root):
    root.mkdir(parents=True, exist_ok=True)
    for name in 'abcd':
        tone(root / f'{name}.flac', name)


class App:
    def __init__(self, binary, server, profile, scan=None):
        self.profile = Path(profile)
        self.profile.mkdir(parents=True, exist_ok=True)
        self.sock = self.profile / 'control.sock'
        args = [binary, '--library', str(self.profile / 'library.db'), '--control', str(self.sock),
                '--headless']
        if not (self.profile / 'library.db').exists():
            args.append('--create')
        if scan:
            args += ['--scan', str(scan)]
        self.log = (self.profile / 'app.log').open('ab')
        self.proc = subprocess.Popen(args, env=server.env, stdout=self.log, stderr=subprocess.STDOUT)
        self.wait(lambda s: s['ready'], 15)

    def request(self, line='snapshot'):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(str(self.sock))
            s.sendall((line + '\n').encode())
            data = b''
            while not data.endswith(b'\n'):
                chunk = s.recv(1 << 20)
                if not chunk:
                    break
                data += chunk
        return json.loads(data)

    def wait(self, predicate, timeout=10):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                raise RuntimeError(f'app exited with {self.proc.returncode}')
            try:
                last = self.request()
                if predicate(last):
                    return last
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        raise TimeoutError(json.dumps({k: (last or {}).get(k) for k in (
            'transport', 'position_ms', 'failure', 'application_error', 'queue')}, ensure_ascii=False))

    def quit(self):
        try:
            self.request('quit')
        except OSError:
            pass
        try:
            return self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return 'killed'


def titles(s):
    return [r['title'] for r in s['queue']]


def row(s, title):
    return next(i for i, r in enumerate(s['rows']) if r['title'] == title)


def library_app(binary, server, out, name):
    root = out / f'{name}-music'
    music(root)
    app = App(binary, server, out / name, scan=root)
    app.wait(lambda s: len(s['rows']) == 4, 30)
    return app, root


@check_group
def queue_persistence(binary, server, out, check):
    app, _ = library_app(binary, server, out, 'persist')
    s = app.request()
    for title in 'abc':
        app.request(f'add-row {row(s, title)}')
    app.wait(lambda s: titles(s) == list('abc'))
    time.sleep(1.5)
    app.proc.send_signal(signal.SIGKILL)
    app.proc.wait()
    app = App(binary, server, out / 'persist')
    s = app.request()
    check('queue survives SIGKILL after a change', titles(s) == list('abc'), titles(s))
    app.request(f'add-row {row(s, "d")}')
    app.wait(lambda s: titles(s) == list('abcd'))
    app.request(f'play-row {row(s, "a")}')
    app.wait(lambda s: s['transport'] == 'Playing')
    app.proc.send_signal(signal.SIGTERM)
    rc = app.proc.wait(15)
    check('SIGTERM is an orderly quit', rc == 0, f'rc={rc}')
    app = App(binary, server, out / 'persist')
    s = app.request()
    check('queue survives SIGTERM', titles(s)[-4:] == list('abcd'), titles(s))
    rc = app.quit()
    check('quit after restore', rc == 0, f'rc={rc}')



def readable(text):
    return bool(text) and not any(t in text for t in ('(', '::', 'Rejected', 'Command result'))


@check_group
def user_messages(binary, server, out, check):
    app, _ = library_app(binary, server, out, 'messages')
    s = app.request()
    app.request(f'play-row {row(s, "a")}')
    app.wait(lambda s: s['transport'] == 'Playing')
    app.request('next')
    s = app.wait(lambda s: s['application_error'])
    check('Next at the end explains itself', readable(s['application_error']), s['application_error'])
    app.request('previous')
    s = app.wait(lambda s: s['application_error'] != '' and 'previous' in s['application_error'].lower(), 5)
    check('Previous without history explains itself', readable(s['application_error']), s['application_error'])
    app.request(f'add-row {row(s, "b")}')
    s = app.wait(lambda s: s['application_error'] == '', 5)
    check('a successful command clears the message', s['application_error'] == '', repr(s['application_error']))
    rc = app.quit()
    check('quit', rc == 0, f'rc={rc}')



def playing(s):
    occurrence = s.get('occurrence')
    return next((r['title'] for r in s['queue'] if r['occurrence'] == occurrence), None)


@check_group
def skip_failures(binary, server, out, check):
    root = out / 'skip-music'
    music(root)
    tone(root / 'e.mp3', 'e', codec='libmp3lame')
    data = (root / 'e.mp3').read_bytes()
    (root / 'e.mp3').write_bytes(data[:len(data) // 5])  # truncated: ~4 s of 20
    app = App(binary, server, out / 'skip', scan=root)
    app.wait(lambda s: len(s['rows']) == 5, 30)
    s = app.request()

    # 1. automatic continuation into a file that vanished after it was queued
    app.request(f'play-row {row(s, "a")}')
    for t in 'bc':
        app.request(f'add-row {row(s, t)}')
    app.wait(lambda s: titles(s)[-3:] == list('abc') and s['transport'] == 'Playing')
    (root / 'b.flac').rename(out / 'b.flac')
    app.request('seek 19000')
    s = app.wait(lambda s: playing(s) == 'c' and s['transport'] == 'Playing'
                 or s['transport'] == 'Failed', 10)
    check('automatic continuation skips a vanished file', playing(s) == 'c' and s['transport'] == 'Playing',
          f'{playing(s)} {s["transport"]} {s["failure"]}')

    # 2. Next onto a vanished file skips it
    app.request('stop')
    app.wait(lambda s: s['transport'] == 'Closed')
    s = app.request()
    app.request(f'play-row {row(s, "a")}')
    app.wait(lambda s: playing(s) == 'a' and s['transport'] == 'Playing')
    app.request('next')
    s = app.wait(lambda s: playing(s) not in ('a', None) and s['transport'] == 'Playing'
                 or s['transport'] == 'Failed', 10)
    check('Next skips a vanished file', playing(s) == 'c' and s['transport'] == 'Playing',
          f'{playing(s)} {s["transport"]} {s["application_error"]!r}')

    # 3. explicit Play of the vanished file reports and does not jump elsewhere
    s = app.request()
    occurrence = next(r['occurrence'] for r in s['queue'] if r['title'] == 'b')
    app.request('stop')
    app.wait(lambda s: s['transport'] == 'Closed')
    s = app.request()
    app.request(f'play-row {row(s, "b")}')
    s = app.wait(lambda s: s['application_error'] != '' or s['transport'] == 'Playing', 10)
    time.sleep(1)
    s = app.request()
    check('explicit Play of a vanished file explains itself',
          s['transport'] != 'Playing' and 'file' in s['application_error'].lower(),
          f'{playing(s)} {s["transport"]} {s["application_error"]!r}')
    (out / 'b.flac').rename(root / 'b.flac')

    # 4. a decode error inside the playing file continues with the next one
    app.request('stop')
    app.wait(lambda s: s['transport'] == 'Closed')
    s = app.request()
    app.request(f'play-row {row(s, "e")}')
    app.wait(lambda s: playing(s) == 'e' and s['transport'] == 'Playing')
    app.request(f'play-next-row {row(s, "d")}')
    s = app.wait(lambda s: playing(s) == 'd' and s['transport'] == 'Playing'
                 or (s['transport'] == 'Failed' and playing(s) == 'e'), 15)
    time.sleep(0.5)
    s = app.request()
    check('a damaged file is skipped, the queue continues', playing(s) == 'd' and s['transport'] == 'Playing',
          f'{playing(s)} {s["transport"]} {s["failure"]}')
    rc = app.quit()
    check('quit', rc == 0, f'rc={rc}')



SINK = ('{ factory.name=support.null-audio-sink node.name=%s media.class=Audio/Sink '
        'audio.rate=48000 %s object.linger=true node.virtual=true node.pause-on-idle=false '
        'adapter.auto-port-config = { mode = dsp monitor = false position = preserve } }')
STEREO = 'audio.channels=2 audio.position=[FL FR]'
MONO = 'audio.channels=1 audio.position=[MONO]'


def pw(server, *args):
    return subprocess.run(list(args), env=server.env, capture_output=True, text=True, timeout=5)


def add_sink(server, name, layout):
    pw(server, 'pw-cli', '-r', server.socket_name, 'create-node', 'adapter', SINK % (name, layout))
    time.sleep(0.5)


def set_default(server, name):
    pw(server, 'pw-metadata', '-r', server.socket_name, '0', 'default.audio.sink',
       json.dumps({'name': name}))


def remove_sink(server, name):
    node = next(o['id'] for o in server.graph() if o['type'] == 'PipeWire:Interface:Node'
                and o['info']['props'].get('node.name') == name)
    pw(server, 'pw-cli', '-r', server.socket_name, 'destroy', str(node))


def linked(server):
    graph = server.graph()
    names = {o['id']: o['info']['props'].get('node.name') for o in graph
             if o['type'] == 'PipeWire:Interface:Node'}
    return sorted({names.get(o['info']['input-node-id']) for o in graph
                   if o['type'] == 'PipeWire:Interface:Link'} - {None})


@check_group
def output_routing(binary, server, out, check):
    add_sink(server, 'mono', MONO)
    add_sink(server, 'left', STEREO)
    add_sink(server, 'right', STEREO)
    set_default(server, 'mono')
    app, _ = library_app(binary, server, out, 'routing')
    s = app.request()
    for title in 'abc':
        app.request(f'add-row {row(s, title)}')
    app.wait(lambda s: titles(s) == list('abc'))
    app.request(f'play-row {row(s, "a")}')
    s = app.wait(lambda s: s['output_lost'], 6)
    check('an unusable default is reported, not a silent Playing',
          s['output_lost'] and s['playback_label'] == 'No audio output' and s['transport'] != 'Playing',
          f'{s["playback_label"]} {s["transport"]}')
    app.request('resume')
    s = app.wait(lambda s: s['application_error'], 5)
    check('Play without output explains itself', 'output' in s['application_error'], s['application_error'])
    set_default(server, 'left')
    s = app.wait(lambda s: not s['output_lost'] and 'left' in linked(server), 6)
    app.request('resume')
    s = app.wait(lambda s: s['transport'] == 'Playing' and (s['position_ms'] or 0) > 200, 6)
    check('a usable default is bound and Play works', linked(server) == ['left'], linked(server))

    set_default(server, 'right')
    time.sleep(0.5)
    check('a default change keeps the current track on its output', linked(server) == ['left'], linked(server))
    app.request('next')
    s = app.wait(lambda s: s['transport'] == 'Playing' and (s['position_ms'] or 0) > 200 and playing(s) == 'b', 6)
    check('the next track uses the new default', linked(server) == ['right'], linked(server))

    position = s['position_ms']
    set_default(server, 'left')
    remove_sink(server, 'right')
    s = app.wait(lambda s: s['transport'] == 'Paused', 5)
    check('unplugging the active output pauses', s['transport'] == 'Paused', s['transport'])
    s = app.wait(lambda s: not s['output_lost'] and linked(server) == ['left'], 6)
    app.request('resume')
    s = app.wait(lambda s: s['transport'] == 'Playing' and (s['position_ms'] or 0) > position, 6)
    check('Resume continues the same track on the new default', playing(s) == 'b' and linked(server) == ['left'],
          f'{playing(s)} {s["position_ms"]} {linked(server)}')
    rc = app.quit()
    check('quit', rc == 0, f'rc={rc}')



@check_group
def server_restart(binary, server, out, check):
    app, _ = library_app(binary, server, out, 'restart')
    s = app.request()
    for title in 'ab':
        app.request(f'add-row {row(s, title)}')
    app.wait(lambda s: titles(s) == list('ab'))
    app.request(f'play-row {row(s, "a")}')
    app.wait(lambda s: s['transport'] == 'Playing' and (s['position_ms'] or 0) > 200, 6)
    server.stop()
    s = app.wait(lambda s: s['transport'] != 'Playing', 5)
    check('a lost audio server is not a silent Playing', s['transport'] != 'Playing', s['transport'])
    check('the player process survives', app.proc.poll() is None, app.proc.poll())
    server.start()
    time.sleep(2)
    app.request('resume')
    s = app.wait(lambda s: s['transport'] == 'Playing' and (s['position_ms'] or 0) > 200, 8)
    check('Play after the restart plays the current track', playing(s) == 'a' and s['transport'] == 'Playing',
          f'{playing(s)} {s["transport"]}')
    s = app.wait(lambda s: not s['application_error'] and s['failure'] in (None, 'None'), 3)
    check('the error clears', not s['application_error'] and s['failure'] in (None, 'None'), f'{s["application_error"]!r} {s["failure"]!r}')
    app.request('next')
    s = app.wait(lambda s: playing(s) == 'b' and (s['position_ms'] or 0) > 200, 6)
    check('the queue continues', playing(s) == 'b', playing(s))
    server.restart()
    time.sleep(2)
    app.request('resume')
    s = app.wait(lambda s: s['transport'] == 'Playing' and (s['position_ms'] or 0) > 200, 8)
    check('a second restart recovers too', s['transport'] == 'Playing', s['transport'])
    rc = app.quit()
    check('quit after recovery saves and exits', rc == 0, f'rc={rc}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('binary')
    parser.add_argument('outdir')
    parser.add_argument('checks', nargs='*', default=list(CHECKS))
    a = parser.parse_args()
    out = Path(a.outdir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    results = []

    def check(name, ok, detail=''):
        results.append(dict(check=name, ok=bool(ok), detail=str(detail)))
        print(('PASS ' if ok else 'FAIL ') + name + (f' — {detail}' if detail else ''), flush=True)

    for name in a.checks:
        with Server(out / f'server-{name}') as server:
            try:
                CHECKS[name](a.binary, server, out, check)
            except Exception as e:  # a crashed group is a failed check, not a crashed run
                check(name + ' completed', False, repr(e))
    (out / 'results.json').write_text(json.dumps(results, indent=2, ensure_ascii=False))
    failed = [r for r in results if not r['ok']]
    print(f'{len(results) - len(failed)}/{len(results)} passed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
