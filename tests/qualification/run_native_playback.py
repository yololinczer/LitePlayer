#!/usr/bin/env python3
"""Qualify local transport on an installed binary with an owned PipeWire sink."""

import argparse
import json
from pathlib import Path
import subprocess
import time

from isolated_pipewire import Server
from run_slint_application import desktop_env, sha
from run_ui0_lifecycle import App, resources


def playing(app, title, occurrence=None, cause=None):
    def accepted(snapshot):
        authority = snapshot['authority']
        return (authority and authority['transport'] == 'Playing'
                and authority['pending'] is None and authority['generation'] is not None
                and authority['occurrence'] is not None
                and authority['occurrence'] == snapshot['occurrence']
                and (occurrence is None or occurrence == authority['occurrence'])
                and (cause is None or cause == authority['cause'])
                and snapshot['ui_title'] == title and snapshot['ui_status'] == 'Playing')

    return app.until(accepted)['authority']


def run(binary, platform, out, endurance_seconds):
    out.mkdir(parents=True)
    result = dict(status='IN_PROGRESS', platform=platform, binary_sha256=sha(binary), cases={})

    def checkpoint():
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')

    checkpoint()
    try:
        with Server(out / 'server') as server:
            env = desktop_env(server, platform)
            env['XDG_DATA_HOME'] = str(server.runtime / 'profile')
            env['LITEPLAYER_UI_TRACE'] = '1'
            music = server.runtime / 'music'
            music.mkdir()
            fixtures = (
                ('A FLAC', 'flac', 'flac', 90),
                ('B MP3', 'mp3', 'libmp3lame', 10),
                ('C AAC', 'm4a', 'aac', endurance_seconds + 30),
            )
            for title, extension, codec, seconds in fixtures:
                subprocess.run([
                    'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    f'sine=frequency=330:duration={seconds}:sample_rate=48000',
                    '-ac', '2', '-c:a', codec, '-metadata', f'title={title}',
                    str(music / f'{title}.{extension}'),
                ], check=True)

            app = App(binary, env, out / 'app', args=('--scan', str(music)))
            try:
                page = app.until(lambda s: len(s['rows']) == s['model_rows'] == len(fixtures))
                indexes = {row['title']: index for index, row in enumerate(page['rows'])}
                assert set(indexes) == {fixture[0] for fixture in fixtures}
                app.request(f'play-row {indexes["A FLAC"]}')
                flac = playing(app, 'A FLAC')
                for count, title in enumerate(('B MP3', 'C AAC'), 2):
                    app.request(f'add-row {indexes[title]}')
                    queue = app.until(lambda s: len(s['queue']) == len(s['authority']['order']) == count)
                flac_id, mp3_id, aac_id = queue['authority']['order']
                assert flac['occurrence'] == flac_id

                app.request('pause')
                app.until(lambda s: s['authority']['transport'] == 'Paused' and s['can_seek'])
                app.request('seek 1500')
                paused = app.until(lambda s: s['authority']['transport'] == 'Paused'
                                   and s['authority']['position_ms'] == 1500)
                time.sleep(.2)
                assert app.request()['authority']['position_ms'] == paused['authority']['position_ms']
                app.request('resume')
                playing(app, 'A FLAC', flac_id)
                result['cases']['flac_pause_seek_resume'] = 'PASS'

                app.request('next')
                mp3 = playing(app, 'B MP3', mp3_id)
                assert mp3['position_ms'] is not None and mp3['position_ms'] < 3000
                app.request('previous')
                playing(app, 'A FLAC', flac_id)
                app.request('next')
                mp3 = playing(app, 'B MP3', mp3_id)
                result['cases']['mp3_next_previous'] = 'PASS'
                aac = playing(app, 'C AAC', aac_id, 'Some(AutomaticContinuation)')
                assert aac['generation'] != mp3['generation']
                result['cases']['mp3_eof_to_aac_m4a'] = 'PASS'
                checkpoint()

                start = time.monotonic()
                readings = [resources(app, 'visible-playing')]
                while True:
                    remaining = endurance_seconds - (time.monotonic() - start)
                    if remaining > 0:
                        time.sleep(min(5, remaining))
                    current = app.request()['authority']
                    assert current['transport'] == 'Playing', current
                    assert current['occurrence'] == aac_id and current['generation'] == aac['generation']
                    if remaining <= 0:
                        break
                elapsed = time.monotonic() - start
                assert current['position_ms'] - aac['position_ms'] >= elapsed * 900
                result['endurance_seconds'] = elapsed
                result['resources'] = readings
                result['cases']['aac_endurance'] = 'PASS'
                app.request('stop')
                app.until(lambda s: s['authority']['transport'] == 'Closed')

                (music / 'A FLAC.flac').rename(music / 'renamed.flac')
                app.request(f'play-row {indexes["A FLAC"]}')
                missing = app.until(lambda s: 'Source unavailable' in s['application_error'])
                assert missing['authority']['transport'] == 'Closed'
                result['cases']['renamed_source'] = 'PASS'
                checkpoint()
            finally:
                app.close()
    except BaseException:
        result['status'] = 'FAIL'
        checkpoint()
        raise
    result['status'] = 'PASS'
    checkpoint()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--platform', choices=('x11', 'wayland'), required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--endurance-seconds', type=int, default=120)
    args = parser.parse_args()
    if args.endurance_seconds < 5:
        parser.error('--endurance-seconds must be at least 5')
    run(args.binary.resolve(strict=True), args.platform, args.out.resolve(), args.endurance_seconds)
