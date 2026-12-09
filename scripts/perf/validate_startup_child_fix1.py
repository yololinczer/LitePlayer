#!/usr/bin/env python3
"""Frozen FIX1 ledger A/B, full diagnostic and separate-stratum R2 continuation."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import random
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from perf.cgroup import WorkloadCgroup
from perf.collectors import snapshot_tree
from perf.evidence import provenance, sha
from perf.spawn import source_contract
from perf.terminal import TerminalAccounting, atomic_json

OUT = ROOT/'perf/results/perf0-startup-child-fix1'
AB = OUT/'ab-lazy'
NATIVE = ROOT/'build/lib.linux-x86_64-cpython-314'
spec = importlib.util.spec_from_file_location('fix1_runner', ROOT/'scripts/perf/run_perf0.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def args_for(directory, size=50000):
    return runner.parse_args(['--scenario','startup','--dataset',str(size),'--runs','1',
        '--smoke','--mode','ISOLATED','--cache-mode','WARM_OS','--native-dir',str(NATIVE),
        '--results',str(directory)])


def preflight(directory, size=50000):
    directory.mkdir(parents=True, exist_ok=True)
    batch, problems = runner.preflight(args_for(directory,size))
    if problems:
        raise RuntimeError('fresh preflight rejected: '+str(problems))
    return batch


def timing_control(directory, profile, size, ledger):
    """Both arms are timing-only. Never counted as VALID resource samples."""
    directory.mkdir(parents=True)
    output = directory/'probe.json'
    config = dict(scenario='startup',dataset=size,output=str(output),
        manifest=str(ROOT/f'perf/work/datasets/DS-{size}/manifest.json'),
        terminal_handshake=dict(token=secrets.token_hex(16),receipt=str(directory/'receipt.json'),
                                ack_timeout_seconds=12),timeout=60)
    config_path = directory/'config.json'
    atomic_json(config_path,config)
    env = runner.child_env(profile,config_path,NATIVE)
    group = WorkloadCgroup()
    if ledger:
        group.spawn_ledger = directory/'spawn-ledger.jsonl'
        group.spawn_sources = source_contract()
        env.update(PERF0_SPAWN_LEDGER=str(group.spawn_ledger),PERF0_LEDGER_ROOT=str(ROOT),
                   PERF0_LEDGER_SOURCES=json.dumps(group.spawn_sources))
        env['PYTHONPATH'] = str(ROOT/'scripts/perf/spawn_ledger')+os.pathsep+env.get('PYTHONPATH','')
    cmd = [sys.executable,str(ROOT/'scripts/perf/launch_probe.py')]
    process = None
    terminal = None
    probe = {}
    try:
        with (directory/'stdout.log').open('w') as stdout, (directory/'stderr.log').open('w') as stderr:
            process = group.launch(cmd,env=env,cwd=ROOT,stdout=stdout,stderr=stderr,stdin=subprocess.PIPE)
            terminal = TerminalAccounting(process,cmd,config['terminal_handshake'])
            deadline = time.monotonic()+60
            while time.monotonic() < deadline:
                if output.exists():
                    probe = json.loads(output.read_text())
                    if probe.get('status') in ('DONE','ERROR'):
                        sample = snapshot_tree(process.pid,root_only=True)
                        if ledger and not group.validate_spawns():
                            raise RuntimeError(str(group.record['errors']))
                        if not terminal.acknowledge(probe,sample):
                            raise RuntimeError(str(terminal.record['errors']))
                        break
                if process.poll() is not None:
                    raise RuntimeError('timing control root exited before terminal')
                time.sleep(.01)
            else:
                raise RuntimeError('timing control timeout')
            process.wait(timeout=12)
            result = terminal.finish()
            if probe.get('status') != 'DONE' or probe.get('errors') or not result['accounting_complete']:
                raise RuntimeError('timing control correctness/root terminal failure: '+str(result))
            if probe.get('gui_platform') in ('offscreen','minimal'):
                raise RuntimeError('actual GUI required')
            t0 = group.record['release_ns']
            return dict(ledger=ledger,tti_ms=(probe['milestones_ns']['T3']-t0)/1e6,
                        milestones_ns=dict(T0=t0,**probe['milestones_ns']),terminal=result,
                        diagnostic_only=True,resource_certification=False)
    finally:
        if process and process.poll() is None:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            runner.terminate(process)
        # No paired cross-check in timing-only controls; retain this explicit
        # resource limitation rather than manufacturing a certification PASS.
        record = group.finish(process,directory/'cgroup.json')
        atomic_json(directory/'timing-control-scope.json',dict(
            diagnostic_only=True,resource_certification=False,
            note='Milestone timing control; no final paired resource cross-check.',
            drained=record['drained']))
        if not record['drained'] or not record['cleanup']['success']:
            raise RuntimeError('timing control cgroup failed to drain/cleanup')


def stats(values):
    mean = statistics.mean(values)
    return dict(n=len(values),median_ms=statistics.median(values),
                p95_ms=sorted(values)[math.ceil(.95*len(values))-1],
                variance_ms2=statistics.variance(values),cv_pct=100*statistics.stdev(values)/mean)


def compare_pairs(rows):
    off = [r['off']['tti_ms'] for r in rows]
    on = [r['on']['tti_ms'] for r in rows]
    a,b = stats(off),stats(on)
    delta = b['median_ms']-a['median_ms']
    rng = random.Random(1701)
    boot = []
    for _ in range(10000):
        indices = [rng.randrange(len(rows)) for _ in rows]
        x = statistics.median(off[i] for i in indices)
        y = statistics.median(on[i] for i in indices)
        boot.append(100*(y-x)/x)
    lower, upper = sorted(boot)[249], sorted(boot)[9749]
    pct = 100*delta/a['median_ms']
    return dict(off=a,on=b,delta_ms=delta,delta_pct=pct,
        paired_bootstrap_95pct_lower_pct=lower,paired_bootstrap_95pct_upper_pct=upper,
        pass_rule='absolute median change <=5%; paired 95% CI within [-5%,5%]; both CV <=20%',
        passed=abs(pct)<=5 and lower>=-5 and upper<=5 and max(a['cv_pct'],b['cv_pct'])<=20)


def verify_dataset(size):
    manifest = ROOT/f'perf/work/datasets/DS-{size}/manifest.json'
    data = json.loads(manifest.read_text())
    assert data['count']==size
    assert all(sha(manifest.parent/r['path'])==r['sha256'] for r in data['files']+data['playback'])
    return manifest


def ab():
    destination = AB
    destination.mkdir(parents=True,exist_ok=False)
    atomic_json(destination/'frozen-provenance.json',provenance())
    summary = dict(diagnostic_only=True,repetitions_per_dataset=30,datasets={},passed=False)
    atomic_json(destination/'summary.json',summary)
    for size in (1000,50000):
        manifest = verify_dataset(size)
        with tempfile.TemporaryDirectory(prefix='fix1-ab-',dir=ROOT/'perf/work') as temporary:
            temp = Path(temporary)
            profile = temp/'prepared'
            batch = preflight(destination/f'DS-{size}'/'prepare-preflight',size)
            prepared = runner.execute(args_for(destination/'setup',size),'prepare',size,manifest,
                                      profile,batch,provenance(),warmup=True)
            if prepared['validity']=='INVALID':
                raise RuntimeError('prepare failed')
            # Prime each arm once; these controls never enter matched n.
            for ledger in (False,True):
                target = temp/f'prime-{ledger}'
                shutil.copytree(profile,target)
                result = timing_control(destination/f'DS-{size}'/f'prime-{ledger}',target,size,ledger)
                atomic_json(destination/f'DS-{size}'/f'prime-{ledger}'/'timing.json',result)
            rows = []
            for repetition in range(30):
                pair_dir = destination/f'DS-{size}'/f'pair-{repetition:02d}'
                batch = preflight(pair_dir/'preflight',size)
                row = dict(repetition=repetition,preflight_busy_pct=batch['prebatch_busy_pct_machine'])
                for ledger in ((False,True) if repetition%2==0 else (True,False)):
                    target = temp/f'{repetition}-{ledger}'
                    shutil.copytree(profile,target)
                    arm = 'on' if ledger else 'off'
                    row[arm] = timing_control(pair_dir/arm,target,size,ledger)
                    atomic_json(pair_dir/arm/'timing.json',row[arm])
                    shutil.rmtree(target)
                rows.append(row)
                atomic_json(destination/f'DS-{size}'/'pairs.json',rows)
                print(f'AB DS-{size} pair {repetition+1}/30 OFF={row["off"]["tti_ms"]:.3f} ON={row["on"]["tti_ms"]:.3f}',flush=True)
            summary['datasets'][str(size)] = compare_pairs(rows)
            atomic_json(destination/'summary.json',summary)
    summary['passed'] = all(x['passed'] for x in summary['datasets'].values())
    atomic_json(destination/'summary.json',summary)
    print(json.dumps(summary,indent=2),flush=True)
    return 0 if summary['passed'] else 2


def diagnostic():
    assert json.loads((AB/'summary.json').read_text())['passed'], 'A/B must PASS first'
    manifest = verify_dataset(50000)
    directory = OUT/'diagnostic'
    directory.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='fix1-diag-',dir=ROOT/'perf/work') as temporary:
        profile = Path(temporary)/'prepared'
        batch = preflight(directory/'prepare-preflight')
        prepared = runner.execute(args_for(directory),'prepare',50000,manifest,profile,batch,provenance(),warmup=True)
        if prepared['validity']=='INVALID': return 2
        batch = preflight(directory/'prime-preflight')
        prime = runner.execute(args_for(directory),'startup',50000,manifest,profile,batch,provenance(),warmup=True)
        if prime['validity']=='INVALID': return 2
        batch = preflight(directory/'target-preflight')
        row = runner.execute(args_for(directory),'startup',50000,manifest,profile,batch,provenance())
        atomic_json(directory/'target.json',row)
        assert row['diagnostic_only']
        return 0 if row['validity']=='VALID' else 2


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=('ab','diagnostic'))
    opts = parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    with (ROOT/'perf/work/benchmark.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        raise SystemExit(ab() if opts.phase=='ab' else diagnostic())
