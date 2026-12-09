#!/usr/bin/env python3
"""FIX2A accounting infrastructure validation only: targeted tests, one rescan, one scan.

No suite, GUI priming, resource certification sample or retry of invalid runs.
"""
from pathlib import Path
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import argparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from perf.evidence import provenance, sha

VALIDATION = ROOT/'perf/results/perf0-cgroup-fix2a-validation'


def source_manifest():
    """Same inputs as provenance(), with paths retained for drift auditing."""
    return {str(p.relative_to(ROOT)):sha(p)
        for base in ('main.py', 'audio', 'core', 'integrations', 'services',
                     'ui', 'utils', 'native', 'perf', 'scripts/perf')
        for p in ([ROOT/base] if (ROOT/base).is_file() else (ROOT/base).rglob('*'))
        if p.is_file() and p.suffix in ('.py', '.rs', '.toml', '.lock')
        and 'target' not in p.relative_to(ROOT).parts}


def source_guard(before, after, scratch):
    """Only additional runtime lock files in this disposable profile are allowed.

    Existing files cannot change/disappear, and added code is never exempted.
    Full original provenance equality is checked after profile removal as well.
    """
    if any(after.get(path) != digest for path, digest in before.items()):
        raise ValueError('existing source changed or disappeared')
    additions = sorted(after.keys()-before.keys())
    for name in additions:
        path = ROOT/name
        if not path.is_relative_to(Path(scratch).resolve()) or path.suffix != '.lock':
            raise ValueError('unexpected source addition: '+name)
    return {name:after[name] for name in additions}


def inventory(directory):
    files = sorted(p for p in directory.rglob('*') if p.is_file())
    digest = hashlib.sha256()
    for path in files:
        digest.update(str(path.relative_to(directory)).encode())
        digest.update(b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return dict(files=len(files), sha256=digest.hexdigest())


def brief(row):
    terminal = row.get('terminal_worker', {})
    group = row['workload_cgroup']
    final = terminal.get('final_live_observation') or {}
    return dict(run_id=row['run_id'], validity=row['validity'], invalid_reason=row['invalid_reason'],
        diagnostic_only=row['diagnostic_only'], certification_sample=False,
        observations=row['metrics'].get('observations'),
        terminal_handshake=(terminal.get('worker_receipt') or {}).get('outcome')=='ACKNOWLEDGED',
        final_live_pss_bytes=final.get('totals', {}).get('pss_bytes'),
        final_live_uss_bytes=final.get('totals', {}).get('uss_bytes'),
        dedicated_cgroup=group.get('created_at') is not None,
        membership_before_work=group['membership_before_work'],
        cross_check=group.get('cross_check'), drained=group['drained'], cleanup=group['cleanup'],
        returncode=terminal.get('returncode'), stop7='STOP-7' in (row['invalid_reason'] or ''),
        workload_window=row.get('raw_probe', {}).get('workload_window'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--continue-scan', action='store_true',
                        help='Continue after a retained VALID rescan; never repeat it')
    options = parser.parse_args()
    if not options.continue_scan:
        VALIDATION.mkdir(parents=True, exist_ok=False)
    decision_path = ROOT/'perf/results/perf0-cgroup-fix2a-investigation/decision.json'
    decision = json.loads(decision_path.read_text())
    assert decision['semantics_proven'] and decision['policy'] == 'C'
    identity = provenance()
    old_dirs = sorted(p for p in (ROOT/'perf/results').iterdir()
                      if p.is_dir() and not p.name.startswith('perf0-cgroup-fix2a'))
    old = {p.name:inventory(p) for p in old_dirs}
    if options.continue_scan:
        summary = json.loads((VALIDATION/'verification.json').read_text())
        assert summary['rescan']['validity'] == 'VALID' and summary['scan'] is None
        assert summary['rescan_provenance']['contract_sha256'] == identity['contract_sha256']
        original = json.loads((ROOT/'perf/results/perf0-cgroup-fix2a-investigation/before-driver-fix-manifest.json').read_text())
        current = source_manifest()
        changed = {name for name in original.keys() | current.keys() if original.get(name) != current.get(name)}
        assert changed == {'scripts/perf/validate_cgroup_fix2a.py'}, changed
        summary['continuation_provenance'] = identity
        summary['source_changes_since_rescan'] = sorted(changed)
    else:
        summary = dict(semantics_decision_sha256=sha(decision_path), task='PERF0-CGROUP-FIX2A', provenance=identity,
                   old_evidence_before=old, certification=False, rescan=None, scan=None,
                   tests=None, preflights=[])
    sources = source_manifest()
    summary['validation_source_manifest'] = sources
    def save():
        summary['old_evidence_after'] = {p.name:inventory(p) for p in old_dirs}
        summary['old_evidence_unchanged'] = summary['old_evidence_after']==old
        (VALIDATION/'verification.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT/'tests').glob('test_perf0_*.py'))
    test_label = 'scan-continuation' if options.continue_scan else 'final'
    args = [sys.executable, '-m', 'pytest', '-q', *tests,
            '--junitxml='+str(VALIDATION/('junit-'+test_label+'.xml'))]
    completed = subprocess.run(args, cwd=ROOT, env=dict(os.environ, PERF0_CGROUP_EVIDENCE_DIR=str(VALIDATION)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (VALIDATION/('tests-'+test_label+'.log')).write_text(completed.stdout)
    print(completed.stdout, flush=True)
    suites = ET.parse(VALIDATION/('junit-'+test_label+'.xml')).getroot().findall('testsuite')
    summary['tests'] = dict(command=args, returncode=completed.returncode,
        count=sum(int(s.get('tests',0)) for s in suites),
        failures=sum(int(s.get('failures',0)) for s in suites),
        errors=sum(int(s.get('errors',0)) for s in suites),
        skipped=sum(int(s.get('skipped',0)) for s in suites),
        warnings=int((re.search(r'(\d+) warnings?', completed.stdout) or [None,0])[1]))
    assert provenance()['source_sha256']==identity['source_sha256'], 'source changed during validation'
    assert provenance()['contract_sha256']==identity['contract_sha256'], 'contract changed during validation'
    save()
    if completed.returncode:
        return 2  # No benchmark before tests PASS.
    spec = importlib.util.spec_from_file_location('fix2_runner', ROOT/'scripts/perf/run_perf0.py')
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    manifest = ROOT/'perf/work/datasets/DS-1000/manifest.json'
    data = json.loads(manifest.read_text())
    assert data['count']==1000
    def intact():
        return all(sha(manifest.parent/r['path'])==r['sha256'] for r in data['files']+data['playback'])
    assert intact(), 'immutable dataset hash mismatch'
    summary['manifest_sha256']=sha(manifest)
    lock_path = ROOT/'perf/work/benchmark.lock'
    with lock_path.open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix='perf0-fix2a-', dir=ROOT/'perf/work') as scratch:
            for scenario in (('scan',) if options.continue_scan else ('rescan','scan')):
                args = runner.parse_args(['--scenario',scenario,'--dataset','1000','--changed','1',
                    '--cache-mode','WARM_OS','--mode','ISOLATED','--runs','1','--smoke',
                    '--results',str(ROOT/('perf/results/perf0-cgroup-fix2a-'+scenario)),
                    '--native-dir',str(ROOT/'build/lib.linux-x86_64-cpython-314')])
                batch, problems = runner.preflight(args)
                summary['preflights'].append(dict(scenario=scenario, problems=problems,
                    busy_pct=batch['prebatch_busy_pct_machine'], environment=str(args.results/'environment.json')))
                print('Preflight', scenario, batch['prebatch_busy_pct_machine'], problems, flush=True)
                save()
                if problems:
                    return 2
                row = runner.execute(args, scenario, 1000, manifest, Path(scratch)/scenario, batch, identity)
                summary[scenario]=brief(row)
                summary[scenario+'_provenance'] = row['provenance']
                save()  # Retain a completed diagnostic even if a later guard fails.
                assert intact() and sha(manifest)==summary['manifest_sha256']
                summary.setdefault('runtime_source_additions', {})[scenario] = source_guard(sources, source_manifest(), scratch)
                assert provenance()['contract_sha256']==identity['contract_sha256']
                summary['dataset_unchanged']=True
                save()
                if scenario == 'rescan':
                    from perf.evidence import command
                    private = Path(scratch)/scenario/'private-library'
                    representatives = {}
                    for file in sorted(private.rglob('*')):
                        if file.is_file():
                            representatives.setdefault(file.suffix, file)
                    representatives['database'] = Path(scratch)/scenario/'liteplayer.db'
                    summary['private_copy_evidence'] = [dict(path=str(file),
                        flags=command(['lsattr', str(file)]),
                        compression_property=command(['btrfs', 'property', 'get', str(file), 'compression']),
                        fiemap=command(['filefrag', '-v', str(file)]))
                        for file in representatives.values()]
                    summary['private_copy_mount'] = command(['findmnt', '-T', str(private), '-J'])
                    save()
                if row['validity']!='VALID':
                    return 2
    assert provenance()['source_sha256']==identity['source_sha256'], 'source changed after scratch cleanup'
    summary['source_guard_after_cleanup'] = True
    save()
    return 0


if __name__=='__main__':
    raise SystemExit(main())
