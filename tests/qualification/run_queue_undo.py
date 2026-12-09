#!/usr/bin/env python3
"""NUI-02B1: real Slint -> adapter -> owner Undo, with existing private audio harness."""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import time

from isolated_pipewire import Server
import run_slint_application as ui


def run(binary, platform, mode, out):
    with Server(out / 'server') as server:
        music = server.runtime / 'music'
        music.mkdir()
        for i in range(3):
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            f'sine=frequency={220+i*110}:duration=8:sample_rate=48000',
                            '-ac', '2', '-metadata', f'title={chr(65+i)} undo', str(music/f'{i}.flac')], check=True)
        database = server.runtime / 'library.db'
        p = ui.Product(binary, ui.desktop_env(server, platform), out / 'application',
                       database, ['--create', '--scan', str(music)])
        try:
            p.until(lambda s: 'Native library scan: Ok(' in (p.out/'application.txt').read_text())
            with sqlite3.connect(database.as_uri()+'?mode=ro', uri=True) as reader:
                revision = reader.execute('SELECT revision FROM nl_meta WHERE singleton=1').fetchone()[0]
            p.until(lambda s: s['library_revision'] == revision and len(s['rows']) == s['model_rows'] == 3)
            for i in range(3):
                p.request(f'add-row {i}')
                p.until(lambda s: len(s['queue']) == i+1)
            p.request('resume')
            p.until(lambda s: s['transport'] == 'Playing')
            p.request('pause')
            before = p.until(lambda s: s['transport'] == 'Paused')
            original = before['queue']
            generation = before['native_generation']
            expected_transport = 'Paused'
            assert before['current_origin'] == 'Append'
            resources_before = ui.sample(p.child.pid)

            def prepare():
                p.request('show')  # Refresh the actual displayed revision/token.

            def remove(index, count):
                prepare()
                revision = p.request()['queue_revision']
                p.request(f'remove {index}')
                return p.until(lambda s: len(s['queue']) == count and s['queue_revision'] > revision
                               and s['undo']['token'] is not None)

            def undo(count):
                old = p.request()['queue_revision']
                p.request('undo')
                result = p.until(lambda s: len(s['queue']) == count and s['queue_revision'] > old)
                assert result['native_generation'] == generation and result['transport'] == expected_transport
                assert not result['application_error'], result
                return result

            remove(2, 2)
            if mode != 'visible':
                p.request('resume')
                p.until(lambda s: s['transport'] == 'Playing')
                expected_transport = 'Playing'
            if mode == 'hidden':
                p.request('hide')
            elif mode == 'released':
                p.request('release')
            else:
                prepare()
            restored = undo(3)
            assert restored['queue'] == original
            assert restored['native_queue_count'] == len(restored['queue'])
            assert all(o['origin'] == 'Append' for o in restored['waiting_origins'])
            prepare()
            assert p.request()['ui_current_origin'] == 'Added manually'
            assert p.request()['ui_title'] == 'A undo'
            if mode != 'visible':
                p.request('pause')
                p.until(lambda s: s['transport'] == 'Paused')
                expected_transport = 'Paused'
            if mode == 'released':
                remove(2, 2)
                p.request('release')
                prepare()
                assert p.request()['ui_can_undo']
                assert undo(3)['queue'] == original

            remove(2, 2)
            remove(1, 1)
            prepare(); undo(2)
            prepare(); result = undo(3)
            assert result['queue'] == original

            p.request('add-row 1')
            duplicated = p.until(lambda s: len(s['queue']) == 4 and s['undo']['token'] is not None)
            assert duplicated['queue'][1]['title'] == duplicated['queue'][3]['title']
            assert duplicated['queue'][1]['occurrence'] != duplicated['queue'][3]['occurrence']
            remove(3, 3)
            prepare(); result = undo(4)
            assert result['queue'] == duplicated['queue']
            prepare(); result = undo(3)  # Undo the original append, not another duplicate.
            assert result['queue'] == original

            removed = remove(2, 2)
            token = removed['undo']['token']
            p.request('resume'); p.until(lambda s: s['transport'] == 'Playing')
            p.request('pause'); paused = p.until(lambda s: s['transport'] == 'Paused')
            assert paused['undo']['token'] == token
            prepare(); result = undo(3)
            assert result['queue'] == original and result['history'] == before['history']
            assert result['undo']['retained_bytes'] <= 65536 and result['undo']['depth'] <= 8
            resources_after = ui.sample(p.child.pid)
            p.request('stop')
            stopped = p.until(lambda s: s['transport'] == 'Closed' and s['undo']['token'] is None)
            assert stopped['undo']['retained_bytes'] == 0
            assert stopped['failure'] == stopped['owner_unknown'] == 'None'
        finally:
            assert p.close() == 0
    (out/'result.json').write_text(json.dumps(dict(status='PASS', platform=platform, mode=mode,
        scenarios=['remove_undo','multiple_undo','duplicate_remove_undo','append_undo','pause_resume_undo',
                   'owner_undo_while_hidden_or_released' if mode != 'visible' else 'Slint_undo_callback',
                   'undo_after_recreate' if mode == 'released' else 'readonly_undo_projection'],
        resources_before=resources_before, resources_after=resources_after), indent=2)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--platform', choices=['x11', 'wayland'], required=True)
    parser.add_argument('--label', required=True)
    args = parser.parse_args()
    out = ui.REPORT / args.label
    out.mkdir(parents=True, exist_ok=False)
    results = []
    for mode in ['visible', 'hidden', 'released']:
        run(args.binary.resolve(), args.platform, mode, out/mode)
        results.append(dict(mode=mode, platform=args.platform, status='PASS'))
        print(args.platform, mode, 'PASS', flush=True)
    (out/'result.json').write_text(json.dumps(results, indent=2)+'\n')


if __name__ == '__main__':
    main()
