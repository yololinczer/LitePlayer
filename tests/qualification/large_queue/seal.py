#!/usr/bin/env python3
"""Seal evidence without traversing source copies or external fixture symlinks."""
from pathlib import Path
import argparse, hashlib, json, os, subprocess

ROOT = Path(__file__).resolve().parents[3]
E = ROOT/'reports/rust_core/nui02d3q0'

def sha(p):
    h = hashlib.sha256()
    with p.open('rb') as stream:
        while block := stream.read(1024*1024):
            h.update(block)
    return h.hexdigest()

def verify_files(base, files):
    for name, record in files.items():
        path = base/name
        assert path.is_file() and path.stat().st_size == record['bytes'], path
        assert sha(path) == record['sha256'], path

p = argparse.ArgumentParser()
p.add_argument('--verify', action='store_true')
p.add_argument('--verify-d22', action='store_true')
a = p.parse_args()
if a.verify_d22:
    prior = ROOT/'reports/rust_core/nui02d22'
    manifest = json.loads((prior/'evidence-integrity.json').read_text())
    verify_files(prior, manifest['regular_files'])
    sources = json.loads((prior/'source-binary-hashes.json').read_text())['isolated_source']
    for name, digest in sources.items():
        assert sha(prior/'isolated'/name) == digest, name
    result = {'original_sealed_d22_regular_files_verified': len(manifest['regular_files']), 'original_d22_native_sources_verified':len(sources), 'all_original_hashes_unchanged': True, 'manifest_sha256': sha(prior/'evidence-integrity.json')}
    (E/'d22-evidence-verification.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))
elif a.verify:
    manifest = json.loads((E/'evidence-integrity.json').read_text())
    verify_files(E, manifest['regular_files'])
    for name, target in manifest['symlinks_not_followed'].items():
        assert os.readlink(E/name) == target, name
    provenance = json.loads((E/'source-binary-hashes.json').read_text())
    for name, digest in provenance['isolated_source'].items():
        assert sha(E/'isolated'/name) == digest, name
    for name, digest in provenance['drivers'].items():
        assert sha(ROOT/name) == digest, name
    initial = json.loads((E/'initial-hashes.json').read_text())
    drift = json.loads((E/'baseline-drift.json').read_text())['drift']
    for name, digest in initial.items():
        expected = drift[name]['current_sha256'] if name in drift else digest
        assert sha(ROOT/name) == expected, name
        if name in drift:
            assert sha(E/'baseline-drift/current'/name) == expected, name
    for name, command in {'head':['git','rev-parse','HEAD'], 'branch':['git','branch','--show-current'], 'index':['git','ls-files','--stage'], 'diff':['git','diff','--binary'], 'staged':['git','diff','--cached','--binary']}.items():
        assert subprocess.check_output(command, cwd=ROOT) == (E/f'initial-{name}.txt').read_bytes(), name
    print(json.dumps({'sealed_regular_files_verified': len(manifest['regular_files']), 'isolated_native_files_verified': len(provenance['isolated_source']), 'unchanged_initial_files_verified': len(initial)-len(drift), 'recorded_baseline_drift_files':len(drift), 'drivers_and_git_verified': True}))
else:
    files, links = {}, {}
    for folder, dirs, names in os.walk(E, followlinks=False):
        dirs[:] = [name for name in dirs if name not in ['isolated', '__pycache__']]
        for name in [*dirs, *names]:
            path = Path(folder)/name
            relative = str(path.relative_to(E))
            if path.is_symlink():
                links[relative] = os.readlink(path)
            elif path.is_file() and relative != 'evidence-integrity.json':
                files[relative] = {'bytes':path.stat().st_size, 'sha256':sha(path)}
    manifest = {'algorithm':'SHA-256', 'excluded_directories':['isolated','__pycache__'], 'self_excluded':True, 'regular_files':files, 'symlinks_not_followed':links}
    (E/'evidence-integrity.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print(json.dumps({'sealed_regular_files':len(files),'symlinks_not_followed':len(links)}))
