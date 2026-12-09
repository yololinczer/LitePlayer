#!/usr/bin/env python3
"""FIX2 infrastructure validation only: targeted tests, one rescan, one scan.

No suite, GUI priming, resource certification sample or retry of invalid runs.
"""
from pathlib import Path
import fcntl
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from perf.evidence import provenance, sha

VALIDATION = ROOT/'perf/results/perf0-cgroup-fix2-validation'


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
    VALIDATION.mkdir(parents=True, exist_ok=True)
    identity = provenance()
    old_dirs = sorted(p for p in (ROOT/'perf/results').iterdir()
                      if p.is_dir() and not p.name.startswith('perf0-cgroup-fix2'))
    old = {p.name:inventory(p) for p in old_dirs}
    summary = dict(task='PERF0-CGROUP-FIX2', provenance=identity,
                   old_evidence_before=old, certification=False, rescan=None, scan=None,
                   tests=None, preflights=[])
    def save():
        summary['old_evidence_after'] = {p.name:inventory(p) for p in old_dirs}
        summary['old_evidence_unchanged'] = summary['old_evidence_after']==old
        (VALIDATION/'verification.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT/'tests').glob('test_perf0_*.py'))
    args = [sys.executable, '-m', 'pytest', '-q', *tests,
            '--junitxml='+str(VALIDATION/'junit-final.xml')]
    completed = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (VALIDATION/'tests-final.log').write_text(completed.stdout)
    print(completed.stdout, flush=True)
    suites = ET.parse(VALIDATION/'junit-final.xml').getroot().findall('testsuite')
    summary['tests'] = dict(command=args, returncode=completed.returncode,
        count=sum(int(s.get('tests',0)) for s in suites),
        failures=sum(int(s.get('failures',0)) for s in suites),
        errors=sum(int(s.get('errors',0)) for s in suites),
        skipped=sum(int(s.get('skipped',0)) for s in suites),
        warnings=int((re.search(r'(\d+) warnings?', completed.stdout) or [None,0])[1]))
    assert provenance()['source_sha256']==identity['source_sha256'], 'source changed during validation'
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
        with tempfile.TemporaryDirectory(prefix='perf0-fix2-', dir=ROOT/'perf/work') as scratch:
            for scenario in ('rescan','scan'):
                args = runner.parse_args(['--scenario',scenario,'--dataset','1000','--changed','1',
                    '--cache-mode','WARM_OS','--mode','ISOLATED','--runs','1','--smoke',
                    '--results',str(ROOT/('perf/results/perf0-cgroup-fix2-'+scenario)),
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
                assert intact() and sha(manifest)==summary['manifest_sha256']
                summary['dataset_unchanged']=True
                save()
                if row['validity']!='VALID':
                    return 2
    return 0


if __name__=='__main__':
    raise SystemExit(main())
