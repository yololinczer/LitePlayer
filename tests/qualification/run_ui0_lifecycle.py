#!/usr/bin/env python3
"""Targeted UI-0 product checks; owned XDG profiles/audio daemon, no user DB changes."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import time

from isolated_pipewire import Server
from run_slint_application import desktop_env, sample, sha


NATIVE_PROFILE_PATH = Path('liteplayer-0.2') / 'library.db'


class App:
    def __init__(self, binary, env, out, args=(), socket_path=None):
        self.binary, self.env = binary, env
        out.mkdir(parents=True)
        self.log = (out / 'app.log').open('w')
        self.socket = socket_path
        self.started_ns = time.monotonic_ns()
        self.child = subprocess.Popen([str(binary), *args], env=env, stdout=self.log, stderr=self.log)
        try:
            self.until(lambda s: s['ready'])
        except BaseException:
            if self.child.poll() is None:
                self.child.kill()
                self.child.wait()
            self.log.close()
            raise

    def request(self, line='snapshot'):
        if self.socket is None:
            candidates = list(Path(self.env['XDG_RUNTIME_DIR']).glob('liteplayer-*.sock'))
            if not candidates:
                raise FileNotFoundError('endpoint not ready')
            self.socket = candidates[0]
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(6)
            client.connect(str(self.socket))
            client.sendall((line + '\n').encode())
            data = b''
            while not data.endswith(b'\n'):
                chunk = client.recv(65536)
                if not chunk:
                    raise ConnectionError('IPC closed before reply')
                data += chunk
        result = json.loads(data)
        assert result['ok'], result
        return result

    def until(self, check, timeout=25):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            assert self.child.poll() is None, (self.log.name, Path(self.log.name).read_text())
            try:
                last = self.request()
                if check(last):
                    return last
            except (FileNotFoundError, ConnectionRefusedError):
                pass
            time.sleep(.04)
        raise AssertionError(last)

    def relaunch(self, *args):
        result = subprocess.run([str(self.binary), *args], env=self.env, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr.decode()
        return self.until(lambda s: s['visible'])

    def close(self, action='quit'):
        try:
            if self.child.poll() is None:
                self.request(action)
                self.child.wait(timeout=15)
            assert self.child.returncode == 0
            assert not self.socket.exists(), 'socket must be removed after join'
            assert not Path(f'/proc/{self.child.pid}').exists()
        finally:
            if self.child.poll() is None:
                self.child.kill()
                self.child.wait()
            self.log.close()


def resources(app, state):
    time.sleep(.4)
    before = sample(app.child.pid)
    frame = app.request()['frame_count']
    time.sleep(2)
    after = sample(app.child.pid)
    after['cpu_percent'] = ((after['cpu_ticks'] - before['cpu_ticks']) / os.sysconf('SC_CLK_TCK')
                            / ((after['at_ns'] - before['at_ns']) / 1e9) * 100)
    after['state'] = state
    after['rendered_frames_delta'] = app.request()['frame_count'] - frame
    return after


def run(binary, platform, out):
    out.mkdir(parents=True)
    with Server(out / 'server') as server:
        env = desktop_env(server, platform)
        env['XDG_DATA_HOME'] = str(server.runtime / 'данные с пробелами')
        music = server.runtime / 'музыка с пробелами'
        music.mkdir()
        empty = server.runtime / 'пустая папка'
        empty.mkdir()
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=330:duration=90:sample_rate=48000', '-ac', '2',
                        '-metadata', 'title=UI0 Native Track', str(music / 'песня.flac')], check=True)
        database = Path(env['XDG_DATA_HOME']) / NATIVE_PROFILE_PATH
        app = App(binary, env, out / 'first')
        metrics = []
        try:
            assert database.exists()
            app.until(lambda s: s['model_rows'] == 0 and s['library_status'] == 'No tracks found')
            app.request('screenshot ' + str(out / 'first-run.rgba'))
            metrics.append(resources(app, 'visible-idle'))
            app.request('hide')
            metrics.append(resources(app, 'hidden-idle'))
            app.relaunch()
            app.request('release')
            metrics.append(resources(app, 'released-idle'))
            app.relaunch()
            app.request('add-folder ' + str(empty))
            app.until(lambda s: 'READY:' in (s['setup_status'] or ''))
            app.request('add-folder ' + str(server.runtime / 'missing'))
            app.until(lambda s: 'SCAN_ERROR:' in (s['setup_status'] or ''))
            denied = server.runtime / 'no-access'
            denied.mkdir(mode=0)
            app.request('add-folder ' + str(denied))
            app.until(lambda s: 'PERMISSION_ERROR:' in (s['setup_status'] or ''))
            denied.chmod(0o700)
            app.request('add-folder ' + str(music))
            app.until(lambda s: 'READY:' in (s['setup_status'] or '') and len(s['rows']) == s['model_rows'] == 1)
            with sqlite3.connect(database) as db:
                revision = db.execute('SELECT revision FROM nl_meta').fetchone()[0]
                assert db.execute('SELECT COUNT(*) FROM nl_roots').fetchone()[0] == 2
            app.until(lambda s: s['library_revision'] == revision)
            track_id = app.request()['rows'][0]['id']
            app.request('add-folder ' + str(music))
            app.until(lambda s: (s['setup_status'] or '').startswith('READY:')
                      and '1 unchanged' in s['setup_status'])
            assert app.request()['rows'][0]['id'] == track_id
            with sqlite3.connect(database) as db:
                revision = db.execute('SELECT revision FROM nl_meta').fetchone()[0]
                assert db.execute('SELECT COUNT(*) FROM nl_items').fetchone()[0] == 1
            app.until(lambda s: s['library_revision'] == revision)
            app.request('screenshot ' + str(out / 'ready.rgba'))
            app.request('play-row 0')
            playing = app.until(lambda s: s['authority'] is not None and s['authority']['transport'] == 'Playing' and s['authority']['occurrence'] is not None and s['authority']['generation'] is not None and s['authority']['pending'] is None and s['occurrence'] == s['authority']['occurrence'])
            app.request('add-row 0')
            queued = app.until(lambda s: len(s['queue']) == 2 and len(s['authority']['order']) == 2)
            metrics.append(resources(app, 'visible-playing'))
            assert queued['authority']['occurrence'] == playing['authority']['occurrence']
            authority = queued['authority']
            occurrence, generation, queue = authority['occurrence'], authority['generation'], authority['order']
            queue_revision, owner_pid = authority['queue_revision'], playing['process_id']
            for action in ['hide', 'release'] * 10:
                previous = app.request()['position_ms']
                app.request(action)
                time.sleep(.12)
                hidden = app.request()
                assert hidden['position_ms'] >= previous
                restored = app.relaunch()
                assert restored['authority']['occurrence'] == occurrence, (authority, restored)
                assert restored['authority']['generation'] == generation
                assert restored['authority']['order'] == queue
                assert restored['authority']['queue_revision'] == queue_revision
                assert restored['authority']['transport'] == 'Playing'
                assert restored['process_id'] == owner_pid
                assert restored['ui_title'] == 'UI0 Native Track'
                assert restored['ui_status'] == 'Playing'
            app.request('release')
            metrics.append(resources(app, 'released-playing'))
            assert metrics[-1]['rendered_frames_delta'] == 0
            app.relaunch()
            app.close('close')  # X = normal retirement.
        finally:
            if app.child.poll() is None:
                app.close()
        # A plain relaunch reuses the DB, without re-registering or reimporting.
        app = App(binary, env, out / 'repeat')
        try:
            recovered = app.until(lambda s: len(s['rows']) == 1 and len(s['queue']) == 2)
            assert [entry['title'] for entry in recovered['queue']] == ['UI0 Native Track'] * 2
            assert len(set(recovered['authority']['order'])) == 2
            assert recovered['authority']['occurrence'] is None
            assert recovered['authority']['transport'] == 'Closed'
            assert not recovered['history']
            with sqlite3.connect(database) as db:
                assert db.execute('SELECT revision FROM nl_meta').fetchone()[0] == revision
            app.request('hide')
        finally:
            app.close()  # Hidden → Quit.
        app = App(binary, env, out / 'released-quit')
        try:
            app.request('release')
        finally:
            app.close()  # Released → Quit.
        # Invalid persistence data is visible. An untouched quit preserves it and the catalog.
        sidecar = database.with_name(database.name + '.queue')
        corrupt = b'corrupt saved queue'
        sidecar.write_bytes(corrupt)
        app = App(binary, env, out / 'corrupt-queue')
        try:
            recovered = app.until(lambda s: len(s['rows']) == 1 and s['model_rows'] == 1)
            assert recovered['rows'][0]['id'] == track_id
            assert 'Cannot restore queue' in recovered['application_error']
            assert recovered['authority']['order'] == []
        finally:
            app.close()
        assert sidecar.read_bytes() == corrupt
        # Explicit developer profile, scan and headless contracts remain available.
        override = server.runtime / 'override.db'
        sock = server.runtime / 'custom.sock'
        args = ['--library', str(override), '--create', '--scan', str(empty), '--control', str(sock), '--headless']
        app = App(binary, env, out / 'headless', args, sock)
        app.close()
        assert override.exists()
        # Simulate process death on an owned idle profile; kernel lock and stale socket recover.
        crash_db = server.runtime / 'crash.db'
        args = ['--library', str(crash_db), '--create', '--control', str(sock)]
        app = App(binary, env, out / 'crash', args, sock)
        app.child.kill()
        app.child.wait(timeout=10)
        app.log.close()
        assert sock.exists()
        app = App(binary, env, out / 'crash-restart', ['--library', str(crash_db), '--control', str(sock)], sock)
        app.close()
        # Existing invalid/missing explicit DB must fail, never silently select default.
        for target in [server.runtime / 'absent.db', server.runtime / 'invalid.db']:
            if target.name == 'invalid.db':
                target.write_text('not sqlite')
            result = subprocess.run([str(binary), '--library', str(target), '--headless', '--control', str(sock)],
                                    env=env, capture_output=True, timeout=10)
            assert result.returncode != 0
            assert not sock.exists()
        # A saved/default profile which has become corrupt must also fail without fallback.
        failure_env = dict(env, XDG_DATA_HOME=str(server.runtime / 'bad-profile'))
        bad = Path(failure_env['XDG_DATA_HOME']) / NATIVE_PROFILE_PATH
        bad.parent.mkdir(parents=True)
        bad.write_text('invalid saved database')
        result = subprocess.run([str(binary), '--headless', '--control', str(sock)], env=failure_env,
                                capture_output=True, timeout=10)
        assert result.returncode != 0 and bad.read_text() == 'invalid saved database'
        # Database permission failure before owner startup.
        parent = server.runtime / 'readonly'
        parent.mkdir(mode=0o500)
        result = subprocess.run([str(binary), '--library', str(parent / 'library.db'), '--create',
                                 '--headless', '--control', str(sock)], env=env, capture_output=True, timeout=10)
        parent.chmod(0o700)
        assert result.returncode != 0 and not sock.exists()
        # Quit while a real scanner owns a running epoch, then explicitly resume it.
        large = server.runtime / 'interrupt-music'
        large.mkdir()
        for index in range(256):
            os.link(music / 'песня.flac', large / f'{index}.flac')
        interrupt_db = server.runtime / 'interrupt.db'
        args = ['--library', str(interrupt_db), '--create', '--control', str(sock)]
        app = App(binary, env, out / 'interrupt', args, sock)
        try:
            app.request('add-folder ' + str(large))
            app.until(lambda s: 'SCANNING:' in (s['setup_status'] or ''))
        finally:
            app.close()
        with sqlite3.connect(interrupt_db) as db:
            assert db.execute('SELECT state FROM nl_scans ORDER BY id DESC LIMIT 1').fetchone()[0] == 'cancelled'
        app = App(binary, env, out / 'resume-scan', ['--library', str(interrupt_db), '--control', str(sock)], sock)
        try:
            app.request('add-folder ' + str(large))
            app.until(lambda s: 'READY:' in (s['setup_status'] or ''), timeout=90)
            # The optional system dialog is also an owned child: Quit must reap it.
            app.request('browse-folder')
            if shutil.which('zenity'):
                app.until(lambda s: s['setup_busy'])
            else:
                app.until(lambda s: 'Folder chooser unavailable' in (s['setup_status'] or ''))
        finally:
            app.close()
        result = {'platform': platform, 'status': 'PASS', 'binary_sha256': sha(binary), 'resources': metrics,
                  'cycles': 20, 'same_occurrence_generation_queue': True, 'normal_close_joins': True}
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        print(platform, 'PASS', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--platform', choices=['x11', 'wayland'], required=True)
    parser.add_argument('--out', type=Path, required=True)
    options = parser.parse_args()
    run(options.binary.resolve(), options.platform, options.out.resolve())
