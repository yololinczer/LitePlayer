#!/usr/bin/env python3
"""Build the reconstructed source and rerun selected actual native scenarios."""
from pathlib import Path
import argparse, json, os, shutil, subprocess, sys

ROOT = Path(__file__).resolve().parents[3]
p = argparse.ArgumentParser()
p.add_argument('--source', type=Path, required=True)
p.add_argument('--out', type=Path, required=True)
p.add_argument('--suite', choices=['scale', 'races', 'live', 'desktop', 'regressions'], required=True)
a = p.parse_args()
source = a.source.resolve()
out = a.out.resolve()
out.mkdir(parents=True, exist_ok=False)
large = a.suite in ['scale', 'races', 'live']
features = 'diagnostics,large-queue,thin-order' if large else 'slint-qualification,thin-order'
env = dict(os.environ, CARGO_TARGET_DIR=str(ROOT/'native/target'), CARGO_PROFILE_DEV_DEBUG='0', CARGO_PROFILE_TEST_DEBUG='0')
env.pop('WAYLAND_DISPLAY', None)
env.setdefault('DISPLAY', ':0')
cmd = ['cargo', 'test', '--manifest-path', str(source/'native/Cargo.toml'), '--offline', '-j1', '-p', 'liteplayer-runtime', '--lib', '--features', features, '--no-run', '--message-format=json']
with (out/'build.jsonl').open('w') as stdout, (out/'build.stderr').open('w') as stderr:
    subprocess.run(cmd, env=env, stdout=stdout, stderr=stderr, check=True)
artifacts = [json.loads(line) for line in (out/'build.jsonl').read_text().splitlines()]
executables = [x['executable'] for x in artifacts if x.get('reason') == 'compiler-artifact' and x.get('executable') and x['target']['name'] == 'liteplayer_runtime']
assert len(executables) == 1, executables
binary = out/'native-tests'
shutil.copy2(executables[0], binary)
if a.suite == 'regressions':
    command = [sys.executable, str(ROOT/'tests/qualification/large_queue/regressions.py'), '--binary', str(binary), '--out', str(out/'results')]
else:
    cases, test = {
        'scale': (','.join(['q0-256-mixed','q0-257-mixed','q0-1000-mixed','q0-10000-mixed']+['q0-100000-'+s for s in ['mixed','same','distinct','equal','generation','warm','long']]), 'qualification::q0_tests::q0_native'),
        'races': ('q0-race-reorder,q0-race-generation,q0-race-undo-wins,q0-race-eof-wins,q0-race-stop-hash', 'qualification::q0_tests::q0_races'),
        'live': ('q0-100000-liveedit', 'qualification::q0_tests::q0_native'),
        'desktop': ('ui-auth-hide,ui-armed-release,ui-commit-release,ui-replan', 'qualification::slint_tests::d21::d21_slint_desktop'),
    }[a.suite]
    command = [sys.executable, str(ROOT/'tests/qualification/large_queue/run.py'), '--binary', str(binary), '--out', str(out/'results'), '--mode', 'd2', '--test', test, '--cases', cases]
(out/'commands.json').write_text(json.dumps([cmd, command], indent=2)+'\n')
subprocess.run(command, env=env, check=True)
