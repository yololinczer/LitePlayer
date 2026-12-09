#!/usr/bin/env python3
"""PERF0-STARTUP-CHILD-DIAG1: calibration or one diagnostic; no certification."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import selectors
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
OUT = ROOT/'perf/results/perf0-startup-child-diag1'
TRACER = ROOT/'scripts/perf/diag_lifecycle.py'
HOOK = ROOT/'scripts/perf/diag_spawn'


def attach(pid, path):
    proc = subprocess.Popen([sys.executable, str(TRACER), '--attach', str(pid), '--output', str(path)],
                            stdout=subprocess.PIPE, stderr=path.with_suffix('.stderr').open('w'), text=True)
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if not selector.select(10) or proc.stdout.readline().strip() != 'READY':
            proc.wait(timeout=3)
            raise RuntimeError('lifecycle attachment failed; no diagnostic release')
    return proc


def calibration():
    """Matched synthetic subprocess controls, not product/startup observations."""
    directory = OUT/'calibration'
    directory.mkdir(exist_ok=False)
    code = ('import os,subprocess,time,json; os.write(1,b"R\\n"); os.read(0,1); '
            't=time.monotonic_ns(); [subprocess.run(["/usr/bin/true"],check=True) for _ in range(8)]; '
            'print(json.dumps({"work_ns":time.monotonic_ns()-t}))')
    rows = []
    for repetition in range(7):
        # Alternate order to expose cache/order effects in the retained raw rows.
        modes = [(False, False), (True, False), (False, True), (True, True)]
        if repetition % 2:
            modes.reverse()
        for source, lifecycle in modes:
            label = f'{repetition}-source{int(source)}-trace{int(lifecycle)}'
            env = os.environ.copy()
            if source:
                env.update(PYTHONPATH=str(HOOK), PERF0_SPAWN_DIAG_LOG=str(directory/(label+'-source.jsonl')))
            start = time.monotonic_ns()
            worker = subprocess.Popen([sys.executable, '-c', code], env=env,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            assert worker.stdout.readline() == 'R\n'
            ready = time.monotonic_ns()
            tracer = attach(worker.pid, directory/(label+'-trace.jsonl')) if lifecycle else None
            released = time.monotonic_ns()
            worker.stdin.write('G'); worker.stdin.flush()
            result = json.loads(worker.stdout.readline())
            assert worker.wait(timeout=10) == 0
            completed = time.monotonic_ns()
            if tracer:
                assert tracer.wait(timeout=10) == 0
                events = [json.loads(x) for x in (directory/(label+'-trace.jsonl')).read_text().splitlines()]
                execs = [x for x in events if x['event']=='exec']
                assert len(execs)==8, (label,len(execs))
                assert all(x['process']['exe']=='/usr/bin/true' for x in execs)
                assert sum(x['event']=='wait_exit' for x in events)==9
            rows.append(dict(repetition=repetition, source=source, lifecycle=lifecycle,
                             startup_to_ready_ns=ready-start, released_to_wait_ns=completed-released, **result))
    medians = {f'source{int(a)}_trace{int(b)}':
               {key:statistics.median(r[key] for r in rows if r['source']==a and r['lifecycle']==b)
                for key in ('startup_to_ready_ns','released_to_wait_ns','work_ns')}
               for a,b in [(False,False),(True,False),(False,True),(True,True)]}
    result = dict(diagnostic_only=True, product_samples=0, repeats=7, children_per_control=8,
                  rows=rows, medians=medians, all_112_traced_execs_and_exits_captured=True,
                  caveat='Synthetic measured overhead; not a product timing correction or certification A/B. '
                         'Event handling stop durations exclude scheduling delay. Python imports shift earlier.')
    (OUT/'overhead.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(medians,indent=2),flush=True)


def run():
    assert (OUT/'overhead.json').exists(), 'measure instrumentation overhead first'
    spec = importlib.util.spec_from_file_location('diag1_runner', ROOT/'scripts/perf/run_perf0.py')
    runner = importlib.util.module_from_spec(spec); spec.loader.exec_module(runner)
    from perf.evidence import provenance, sha
    tracers = []
    base_group = runner.WorkloadCgroup
    class DiagnosticGroup(base_group):
        def paired(self, pid, stage, *args, **kwargs):
            if stage == 'before_work':
                path = OUT/'lifecycle'/f'{pid}.jsonl'
                path.parent.mkdir(exist_ok=True)
                tracers.append(attach(pid, path))
                self.record['diagnostic_only'] = True
                self.record['lifecycle_trace'] = str(path)
            return super().paired(pid, stage, *args, **kwargs)
    base_env = runner.child_env
    def env(*args, **kwargs):
        result = base_env(*args, **kwargs)
        result['PYTHONPATH'] = str(HOOK)+os.pathsep+result.get('PYTHONPATH','')
        result['PERF0_SPAWN_DIAG_LOG'] = str(OUT/'source-spawns.jsonl')
        return result
    args = runner.parse_args(['--scenario','startup','--dataset','50000','--runs','1','--smoke',
                             '--mode','ISOLATED','--cache-mode','WARM_OS',
                             '--results',str(OUT/'runs'), '--native-dir',str(ROOT/'build/lib.linux-x86_64-cpython-314')])
    manifest = ROOT/'perf/work/datasets/DS-50000/manifest.json'
    data = json.loads(manifest.read_text())
    assert data['count']==50000
    def intact():
        return all(sha(manifest.parent/x['path'])==x['sha256'] for x in data['files']+data['playback'])
    assert intact(), 'dataset hash mismatch'
    summary = dict(task='PERF0-STARTUP-CHILD-DIAG1', diagnostic_only=True, certification_samples=0,
                   manifest_sha256=sha(manifest), startup_diagnostics=0)
    def save():
        (OUT/'diagnostic.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    with (ROOT/'perf/work/benchmark.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix='perf0-diag1-', dir=ROOT/'perf/work') as scratch:
            scratch = Path(scratch)
            # Backend preparation is not a GUI startup; preserve independent evidence.
            batch, problems = runner.preflight(args)
            summary['prepare_preflight'] = dict(busy_pct=batch['prebatch_busy_pct_machine'], problems=problems)
            save()
            if problems:
                return 2
            prepared = runner.execute(args, 'prepare', 50000, manifest, scratch/'profile', batch, provenance(), warmup=True)
            summary['prepare'] = dict(run_id=prepared['run_id'],validity=prepared['validity'],reason=prepared['invalid_reason'])
            save()
            # Preserve STOP-7; a preparation failure cannot be bypassed.
            if prepared['validity']=='INVALID':
                return 2
            # Use the unchanged harness for required priming. Neither backend
            # preparation nor this WARMUP contributes a certification sample.
            batch, problems = runner.preflight(args)
            summary['warmup_preflight'] = dict(busy_pct=batch['prebatch_busy_pct_machine'],problems=problems)
            save()
            if problems:
                return 2
            warmed = runner.execute(args,'startup',50000,manifest,scratch/'profile',batch,provenance(),warmup=True)
            summary['warmup'] = dict(run_id=warmed['run_id'],validity=warmed['validity'],reason=warmed['invalid_reason'])
            save()
            if warmed['validity']=='INVALID':
                return 2
            runner.WorkloadCgroup = DiagnosticGroup
            runner.child_env = env
            batch, problems = runner.preflight(args)
            summary['startup_preflight'] = dict(busy_pct=batch['prebatch_busy_pct_machine'],problems=problems)
            save()
            if problems:
                return 2
            summary['startup_diagnostics'] = 1
            summary['cache_evidence'] = 'Indexed private profile, one completed priming launch, fully exited; no cache drops.'
            save()
            row = runner.execute(args,'startup',50000,manifest,scratch/'profile',batch,provenance())
            summary['startup'] = dict(run_id=row['run_id'],validity=row['validity'],reason=row['invalid_reason'])
            save()
        summary['tracers'] = [dict(pid=tracer.pid, returncode=tracer.wait(timeout=15)) for tracer in tracers]
    summary['dataset_unchanged'] = intact() and sha(manifest)==summary['manifest_sha256']
    save()
    return 0 if all(x['returncode']==0 for x in summary['tracers']) else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--calibrate', action='store_true')
    options = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    if options.calibrate:
        calibration()
    else:
        raise SystemExit(run())
