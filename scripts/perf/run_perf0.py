#!/usr/bin/env python3
"""Fail-closed PERF0 orchestrator. See perf/README.md for coverage and gates."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import selectors
import secrets
from pathlib import Path
import signal
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from perf.collectors import snapshot_tree, system_state, tree_delta
from perf.environment import capture, invalid_state
from perf.evidence import command, new_run, provenance, sha, write_run
from perf.terminal import TerminalAccounting
from perf.cgroup import WorkloadCgroup

SCENARIOS = ('startup', 'search', 'scan', 'rescan', 'delete', 'rename', 'navigation', 'queue',
             'scroll', 'reload', 'idle_visible', 'idle_hidden', 'playback_visible',
             'playback_hidden', 'hidden_soak', 'playback_soak', 'power')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', choices=('liteplayer', 'strawberry', 'audacious', 'tauon', 'deadbeef'), default='liteplayer')
    parser.add_argument('--scenario', choices=SCENARIOS, default='startup')
    parser.add_argument('--suite', choices=('liteplayer-baseline', 'competitor-baseline'))
    parser.add_argument('--dataset', type=int, choices=(0, 1000, 5000, 20000, 50000, 100000), default=1000)
    parser.add_argument('--dataset-root', type=Path, default=ROOT / 'perf/work/datasets')
    parser.add_argument('--results', type=Path, default=ROOT / 'perf/results')
    parser.add_argument('--runs', type=int)
    parser.add_argument('--mode', choices=('ISOLATED', 'REALISTIC_WORKLOAD', 'UNCONTROLLED'), default='ISOLATED')
    parser.add_argument('--load-config', type=Path, default=ROOT / 'perf/config/realistic.json')
    parser.add_argument('--allow-global-cache-drop', action='store_true')
    parser.add_argument('--cache-mode', choices=('WARM_OS', 'COLD_OS', 'WARM_APP'), default='WARM_OS')
    parser.add_argument('--native-dir', type=Path)
    parser.add_argument('--changed', type=int, choices=(0, 1, 100, 1000), default=1)
    parser.add_argument('--queue-size', type=int, choices=(100, 1000, 10000), default=100)
    parser.add_argument('--operations', type=int)
    parser.add_argument('--duration', type=float)
    parser.add_argument('--timeout', type=float, default=180)
    parser.add_argument('--terminal-ack-timeout', type=float, default=12)
    parser.add_argument('--shutdown-timeout', type=float, default=12)
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--smoke', action='store_true', help='Always diagnostic, never certifying')
    parser.add_argument('--spawn-ledger', choices=('on', 'off'), default='on')
    return parser.parse_args(argv)


def child_env(profile, config, native_dir):
    env = os.environ.copy()
    # Never leak test offscreen settings into a GUI product benchmark.
    env['LITEPLAYER_DATA_DIR'] = str(profile)
    env['LITEPLAYER_PERF_CONFIG'] = str(config)
    env['PYTHONHASHSEED'] = '1701'
    env['PYTHONOPTIMIZE'] = '0'
    env['LITEPLAYER_AUDIO_BACKEND'] = 'native'
    if native_dir:
        env['PYTHONPATH'] = str(native_dir.resolve()) + os.pathsep + env.get('PYTHONPATH', '')
    return env


def terminate(process):
    actions = []
    if process.poll() is None:
        actions.append(dict(action='SIGTERM process group', monotonic_ns=time.monotonic_ns()))
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            actions.append(dict(action='SIGKILL process group', monotonic_ns=time.monotonic_ns()))
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
    return actions


def execute(args, scenario, dataset, manifest, profile, batch, identity, *, warmup=False):
    row = new_run(args.app, scenario, dataset, args.cache_mode, args.mode, identity, batch)
    if scenario == 'prepare':
        row['cache_mode'] = 'N/A'
    elif scenario == 'startup' and args.cache_mode == 'WARM_APP':
        row['cache_mode'] = 'WARM_OS'
    row['diagnostic_only'] = args.smoke or args.mode == 'UNCONTROLLED'
    minimum_runs = 20 if scenario=='startup' else 5 if scenario=='scan' else 10 if scenario in ('rescan', 'delete', 'rename') else 1
    shortened = (args.runs is not None and args.runs < minimum_runs
                 or args.operations is not None and scenario in ('queue', 'navigation')
                    and args.operations < (500 if scenario=='queue' else 200)
                 or args.duration is not None and args.duration <
                    (1800 if scenario=='hidden_soak' else 3600 if scenario in ('playback_soak', 'power')
                     else 65 if scenario.startswith(('idle_', 'playback_')) else 10 if scenario=='scroll' else 0))
    row['diagnostic_only'] = bool(row['diagnostic_only'] or shortened)
    row['batch_requirements'] = dict(minimum_independent_runs=minimum_runs,
                                    requested_runs=args.runs or minimum_runs,
                                    shortened_parameters=bool(shortened))
    row['manifest_sha256'] = sha(manifest) if manifest else None
    before = system_state()
    row['system_before'] = before
    row['audio_route_before'] = command(['pactl', 'get-default-sink'])
    output_dir = args.results / 'logs' / row['run_id']
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / 'probe.json'
    config_path = output_dir / 'config.json'
    resource = scenario.startswith(('idle_', 'playback_')) or scenario in ('hidden_soak', 'power')
    duration = args.duration or (1800 if scenario == 'hidden_soak' else 3600 if scenario in ('playback_soak', 'power') else 65 if resource else 10)
    timeout = max(args.timeout, duration+60) if resource else args.timeout
    config = dict(scenario=scenario, dataset=dataset, output=str(output.resolve()),
                  manifest=str(manifest.resolve()) if manifest else None,
                  dataset_root=str(manifest.parent.resolve()) if manifest else None,
                  changed=args.changed, queue_size=args.queue_size, duration=duration,
                  operations=args.operations or (550 if scenario == 'queue' else 204), timeout=timeout)
    profile.mkdir(parents=True, exist_ok=True)
    env = child_env(profile.resolve(), config_path.resolve(), args.native_dir)
    worker = 'backend_worker.py' if scenario in ('scan', 'rescan', 'delete', 'rename', 'prepare') else 'launch_probe.py'
    cmd = [sys.executable, str(ROOT / 'scripts/perf' / worker)]
    if worker == 'backend_worker.py':
        cmd.append(str(config_path.resolve()))
    config['terminal_handshake'] = dict(token=secrets.token_hex(16),
        receipt=str((output_dir / 'terminal-receipt.json').resolve()),
        ack_timeout_seconds=args.terminal_ack_timeout)
    config_path.write_text(json.dumps(config))
    row['command'] = cmd
    row['configuration'] = config
    row['logs'] = dict(stdout=str(output_dir / 'stdout.log'), stderr=str(output_dir / 'stderr.log'))
    samples = []
    probe = {}
    reason = []
    terminal = None
    cgroup = WorkloadCgroup(row['run_id'])
    ledger_on = getattr(args, 'spawn_ledger', 'on') == 'on'
    if ledger_on:
        from perf.spawn import source_contract
        cgroup.spawn_ledger = output_dir.resolve()/'spawn-ledger.jsonl'
        try:
            cgroup.spawn_sources = source_contract()
        except (OSError, ValueError, ImportError) as exc:
            del cgroup.spawn_ledger  # No worker was released; no ledger is expected.
            cgroup.fail('frozen spawn source unavailable; worker not released', exc)
            row['workload_cgroup'] = cgroup.finish(None, output_dir/'cgroup.json')
            row['invalid_reason'] = '; '.join(cgroup.record['errors'])
            write_run(args.results, row)
            return row
        env.update(PERF0_SPAWN_LEDGER=str(cgroup.spawn_ledger), PERF0_LEDGER_ROOT=str(ROOT),
                   PERF0_LEDGER_SOURCES=json.dumps(cgroup.spawn_sources))
        env['PYTHONPATH'] = str(ROOT/'scripts/perf/spawn_ledger')+os.pathsep+env.get('PYTHONPATH', '')
    row['spawn_instrumentation'] = 'on' if ledger_on else 'off'
    if not ledger_on:
        row['diagnostic_only'] = True
    with (output_dir / 'stdout.log').open('w') as stdout, (output_dir / 'stderr.log').open('w') as stderr:
        if args.cache_mode == 'COLD_OS' and scenario != 'prepare':
            from drop_os_cache import drop
            row['cache_drop'] = drop()
        pre_spawn = time.monotonic_ns()
        try:
            process = cgroup.launch(cmd, env=env, cwd=ROOT, stdout=stdout, stderr=stderr,
                                    stdin=subprocess.PIPE)
        except (OSError, ValueError) as exc:
            cgroup.fail('worker not started', exc)
            row['workload_cgroup'] = cgroup.finish(None, output_dir/'cgroup.json')
            row['invalid_reason'] = '; '.join(cgroup.record['errors'])
            path = write_run(args.results, row)
            print(f'PARTIAL — STOP: {path}: {row["invalid_reason"]}', flush=True)
            return row
        t0 = cgroup.record['release_ns']
        row['launch'] = dict(pre_spawn_ns=pre_spawn, T0=t0,
                            boundary='startup gate release before exec',
                            spawn_overhead_ms=(t0-pre_spawn)/1e6)
        try:
            terminal = TerminalAccounting(process, cmd, config['terminal_handshake'])
            while time.monotonic_ns()-t0 < timeout*1e9:
                final_capture = False
                if terminal and output.exists():
                    probe = json.loads(output.read_text())
                    terminal.note_ready(probe)
                    final_capture = probe.get('status') in ('DONE', 'ERROR')
                workload = getattr(args, 'workload', None)
                if workload is not None and workload.poll() is not None:
                    reason.append('deterministic workload helper exited during run')
                    break
                if process.poll() is not None:
                    if terminal:
                        terminal.fail('worker exited before ACK unexpectedly')
                    break
                read_proc = (lambda pid: snapshot_tree(pid, root_only=True)) if ledger_on else snapshot_tree
                paired = cgroup.paired(process.pid, 'terminal' if final_capture else 'periodic', read_proc)
                sample = paired['proc']
                samples.append(dict(tree=sample, system=system_state(),
                                    phase='terminal_final' if final_capture else 'periodic'))
                if terminal:
                    terminal.observe(sample)
                if workload is not None:
                    load_tree = snapshot_tree(workload.pid)
                    samples[-1]['synthetic_workload_tree'] = load_tree
                    expected_processes = batch['synthetic_workload']['config']['workers']+1
                    if not load_tree['complete'] or len(load_tree['processes']) != expected_processes:
                        reason.append('synthetic workload tree incomplete or worker lost')
                        break
                if not sample['complete']:
                    reason.extend(sample['errors'])
                    break
                if terminal and final_capture:
                    cgroup.cross_check(paired)
                    terminal.acknowledge(probe, sample)
                    break
                if terminal and (terminal.record['errors'] or cgroup.record['errors']):
                    break
                if output.exists():
                    probe = json.loads(output.read_text())
                    if probe['status'] in ('DONE', 'ERROR'):
                        if terminal:
                            continue  # READY arrived during sample; capture again after READY.
                        break
                if invalid_state(before, samples[-1]['system']):
                    reason.extend(invalid_state(before, samples[-1]['system']))
                    break
                time.sleep(.25 if scenario == 'startup' else 1)
            else:
                reason.append('run timed out')
            if output.exists():
                probe = json.loads(output.read_text())
                if terminal:
                    terminal.note_ready(probe)
            if probe.get('status') not in ('DONE', 'ERROR'):
                reason.append(f'app exited or probe failed before completion (exit={process.poll()})')
            reason.extend(probe.get('errors', []))
            if process.poll() not in (None, 0):
                reason.append(f'app crash/nonzero exit: {process.returncode}')
            if terminal and terminal.record['ack_ns'] is None and process.stdin and not process.stdin.closed:
                process.stdin.close()  # Abort, never send ACK for incomplete accounting.
            # Retain actual wait outcome; DONE is not evidence of clean shutdown.
            try:
                process.wait(timeout=args.shutdown_timeout)
                if terminal:
                    terminal.record['wait_observed_ns'] = time.monotonic_ns()
                    terminal.record['wait_returncode_before_cleanup'] = process.returncode
                if process.returncode != 0:
                    reason.append(f'unclean application shutdown: {process.returncode}')
            except subprocess.TimeoutExpired:
                reason.append('application shutdown timed out')
                if terminal:
                    terminal.record['wait_timeout'] = True
                    terminal.record['wait_returncode_before_cleanup'] = None
        except (OSError, ValueError, KeyError) as exc:
            reason.append(f'collector failed: {type(exc).__name__}: {exc}')
        finally:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            if process.poll() is None:
                cgroup.record['wait_before_forced_cleanup'] = dict(returncode=process.returncode,
                    observed_ns=time.monotonic_ns(), timed_out=bool(terminal and terminal.record['wait_timeout']))
                cgroup.capture('before_forced_process_group_cleanup')
                from perf.terminal import atomic_json
                atomic_json(output_dir/'cgroup.json', cgroup.record)
            cleanup = terminate(process)
            if terminal:
                terminal.record['cleanup_actions'] = cleanup
                row['terminal_worker'] = terminal.finish()
                reason.extend(terminal.record['errors'])
            row['workload_cgroup'] = cgroup.finish(process, output_dir/'cgroup.json')
            row['metrics']['cgroup_io_observed'] = cgroup.record['observed_io']
            reason.extend(cgroup.record['errors'])
            if terminal:
                terminal.record['child_accounting'].update(
                    independent_cross_check=cgroup.record['accounting_complete'],
                    requirement='dedicated cgroup CPU/IO cross-check and final drain',
                    missing_child_memory='unavailable; never reconstructed from cgroup memory')
                terminal.record['accounting_complete'] &= cgroup.record['accounting_complete']
    row['raw_probe'] = probe
    row['resource_samples'] = samples
    after = system_state()
    row['system_after'] = after
    reason.extend(invalid_state(before, after))
    row['audio_route_after'] = command(['pactl', 'get-default-sink'])
    if row['audio_route_before'].get('stdout') != row['audio_route_after'].get('stdout'):
        reason.append('audio output route changed')
    if resource and (row['audio_route_before']['returncode'] != 0 or row['audio_route_after']['returncode'] != 0):
        reason.append('cannot verify audio output route')
    row['metrics']['observations'] = probe.get('measurements', [])
    milestones = probe.get('milestones_ns', {})
    if scenario == 'startup':
        row['metrics']['milestones_ns'] = dict(T0=t0, **milestones)
        if any(value < t0 for value in milestones.values()):
            reason.append('child milestone preceded successful spawn T0')
        for key, metric in (('T3', 'tti_ms'), ('T4', 'library_ready_ms')):
            if key in milestones:
                row['metrics'][metric] = (milestones[key]-t0)/1e6
            else:
                reason.append(f'missing startup milestone {key}')
    if worker == 'launch_probe.py' and probe.get('gui_platform') in ('offscreen', 'minimal'):
        row['diagnostic_only'] = True
        row['certification_blocker'] = 'offscreen/minimal is not product GUI evidence'
    if samples:
        for metric in ('pss_bytes', 'rss_bytes', 'uss_bytes', 'shared_bytes', 'mapped_bytes'):
            values = [s['tree']['totals'].get(metric) for s in samples]
            values = [v for v in values if v is not None]
            row['metrics'][('sampled_root_peak_' if ledger_on else 'sampled_peak_')+metric] = max(values) if values else None
        if ledger_on:
            row['metrics']['root_final_live_pss_bytes'] = (terminal.record.get('final_live_observation') or {}).get('totals', {}).get('pss_bytes')
            row['metrics']['memory_scope'] = 'root process PSS at final live boundary; vanished child PSS UNKNOWN; no startup tree PSS peak claim'
    deltas = []
    for first, last in zip(samples, samples[1:]):
        try:
            delta = tree_delta(first['tree'], last['tree'])
            deltas.append(delta)
            if delta['incomplete_accounting']:
                reason.append('STOP-7: process tree lifecycle or counters incomplete')
        except ValueError as exc:
            reason.append(f'STOP-7: {exc}')
    row['resource_deltas'] = deltas
    row['coverage'] = dict(certified=False, reasons=[
        'instrumentation A/B validation pending',
        'complete required matrix and sample-count aggregation pending',
        'competitor Gate A and LitePlayer Gate B pending',
        'missing per-process memory/context switches of any unseen child remain unavailable',
        'native artifact source/build provenance unverified'])
    if resource:
        ready = probe.get('resources_ready_ns')
        stable = [s for s in samples if ready and ready <= s['tree']['monotonic_ns'] < ready+10e9]
        if len(stable) < 10:
            reason.append('fewer than 10 stable memory observations')
        else:
            pss = [s['tree']['totals']['pss_bytes'] for s in stable]
            if max(pss)-min(pss) > .05*statistics.median(pss):
                reason.append('PSS not stable within frozen 5% criterion')
            row['metrics']['median_stable_pss_bytes'] = statistics.median(pss)
            row['metrics']['steady_state_pss_bytes'] = samples[-1]['tree']['totals']['pss_bytes']
        windows = []
        remaining = [s for s in samples if ready and s['tree']['monotonic_ns'] >= ready+10e9]
        index = 0
        while index < len(remaining):
            end = next((n for n in range(index+1, len(remaining))
                        if remaining[n]['tree']['monotonic_ns']-remaining[index]['tree']['monotonic_ns'] >= 5e9), None)
            if end is None:
                break
            window = tree_delta(remaining[index]['tree'], remaining[end]['tree'])
            if window['elapsed_seconds'] > 6.25:
                reason.append('resource window duration >6.25s; sampler delayed')
            windows.append(window)
            index = end
        row['metrics']['resource_windows'] = windows
        if len(windows) < 10:
            reason.append('fewer than 10 five-second resource windows')
        row['metrics']['observations'].extend(dict(metric='tree_cpu_pct', value=w['tree_cpu_pct']) for w in windows)
    row['validity'] = 'INVALID' if reason else 'WARMUP' if warmup else 'VALID'
    row['invalid_reason'] = '; '.join(dict.fromkeys(reason)) or None
    path = write_run(args.results, row)
    print(f'{row["validity"]} {scenario} DS-{dataset}: {path}', flush=True)
    if reason:
        print(row['invalid_reason'], flush=True)
    return row


def preflight(args):
    # Native module probing runs in the chosen interpreter, with explicit path.
    if args.native_dir:
        sys.path.insert(0, str(args.native_dir.resolve()))
    batch = capture(busy_seconds=5)
    args.results.mkdir(parents=True, exist_ok=True)
    path = args.results / 'environment.json'
    path.write_text(json.dumps(batch, ensure_ascii=False, indent=2))
    print(f'Environment: {path}', flush=True)
    problems = []
    if not batch['collector_self_check']['complete']:
        problems.append('STOP-1: cannot reliably collect complete process memory/CPU')
    if args.mode in ('ISOLATED', 'REALISTIC_WORKLOAD') and (batch['prebatch_busy_pct_machine'] is None or batch['prebatch_busy_pct_machine'] >= 5):
        problems.append('ISOLATED rejected: five-second machine CPU busy >=5%')
    if args.cache_mode == 'COLD_OS' and (os.geteuid() != 0 or not args.allow_global_cache_drop):
        problems.append('COLD_OS not executed: root-only cache drop must be independently verified per run')
    if args.cache_mode == 'WARM_APP' and args.scenario != 'reload':
        problems.append('WARM_APP supports only reload; not restart/startup')
    if args.app != 'liteplayer':
        problems.append('competitor Gate A/configured readiness adapter missing; NOT COMPARABLE')
    if args.suite == 'competitor-baseline' and args.app == 'liteplayer':
        problems.append('competitor-baseline requires a competitor app and confirmed Gate A')
    if args.scenario.startswith('playback') or args.scenario in ('hidden_soak', 'power') or args.suite:
        if batch['native'].get('available') is False:
            problems.append('native audio module unavailable; no backend substitution permitted')
    if not args.smoke and args.mode == 'ISOLATED':
        states = batch['state']
        if not states.get('thermal') and not any(k.endswith('_input') for k in states.get('hwmon', {})):
            problems.append('thermal control unavailable for certification')
    if problems:
        identity = provenance()
        row = new_run(args.app, 'preflight', args.dataset, args.cache_mode, args.mode, identity, batch)
        row['invalid_reason'] = '; '.join(problems)
        write_run(args.results, row)
        for problem in problems:
            print(f'PARTIAL — STOP: {problem}', flush=True)
    return batch, problems


def main():
    args = parse_args()
    if args.runs is not None and args.runs < 1:
        raise SystemExit('--runs must be positive')
    if args.duration is not None and args.duration <= 0:
        raise SystemExit('--duration must be positive')
    if args.duration is not None and not math.isfinite(args.duration):
        raise SystemExit('--duration must be finite')
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise SystemExit('--timeout must be finite and positive')
    if not math.isfinite(args.terminal_ack_timeout) or args.terminal_ack_timeout <= 0:
        raise SystemExit('--terminal-ack-timeout must be finite and positive')
    if not math.isfinite(args.shutdown_timeout) or args.shutdown_timeout <= 0:
        raise SystemExit('--shutdown-timeout must be finite and positive')
    if args.operations is not None and args.operations <= 0:
        raise SystemExit('--operations must be positive')
    args.results = args.results.resolve()
    args.dataset_root = args.dataset_root.resolve()
    lock_path = ROOT / 'perf/work/benchmark.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('another PERF0 batch is active')
        batch, problems = preflight(args)
        if args.preflight or problems:
            return 2 if problems else 0
        identity = provenance()
        workload = None
        if args.mode == 'REALISTIC_WORKLOAD':
            workload = subprocess.Popen([sys.executable, str(ROOT / 'scripts/perf/workload.py'), str(args.load_config.resolve())],
                                        stdout=subprocess.PIPE, text=True, start_new_session=True)
            selector = selectors.DefaultSelector()
            selector.register(workload.stdout, selectors.EVENT_READ)
            if not selector.select(timeout=10):
                terminate(workload)
                raise SystemExit('synthetic workload readiness timed out; no measurement started')
            selector.close()
            ready_line = workload.stdout.readline()
            if not ready_line or workload.poll() is not None:
                terminate(workload)
                raise SystemExit('synthetic workload failed before readiness; no measurement started')
            batch['synthetic_workload'] = dict(config=json.loads(args.load_config.read_text()),
                config_sha256=sha(args.load_config), ready=json.loads(ready_line))
            args.workload = workload
            import atexit
            atexit.register(terminate, workload)
        sizes = [1000, 5000, 20000, 50000] if args.suite == 'liteplayer-baseline' else [args.dataset]
        for size in sizes:
            root = args.dataset_root / f'DS-{size}'
            manifest = root / 'manifest.json'
            if not manifest.exists():
                raise SystemExit(f'generate dataset first: {root}')
            data = json.loads(manifest.read_text())
            if data['count'] != size:
                raise SystemExit('manifest count does not match requested dataset')
            # File hashes verified once outside all timed work.
            if any(sha(root / r['path']) != r['sha256'] for r in data['files']+data['playback']):
                raise SystemExit('dataset integrity failed')
            with tempfile.TemporaryDirectory(prefix='perf0-', dir=ROOT / 'perf/work') as temporary:
                profile = Path(temporary) / 'indexed-profile'
                prepared = execute(args, 'prepare', size, manifest, profile, batch, identity, warmup=True)
                if prepared['validity'] == 'INVALID':
                    return 2
                # Warm app caches/page cache; retain explicit warmup evidence.
                warmed = execute(args, 'startup', size, manifest, profile, batch, identity, warmup=True)
                if warmed['validity'] == 'INVALID':
                    return 2
                scenarios = list(SCENARIOS[:15]) if args.suite else [args.scenario]
                for scenario in scenarios:
                    count = args.runs or (20 if scenario == 'startup' else 5 if scenario == 'scan' else 10 if scenario in ('rescan', 'delete', 'rename') else 1)
                    for run in range(count):
                        target_profile = Path(temporary) / f'{scenario}-{run}'
                        if scenario not in ('scan', 'rescan', 'delete', 'rename'):
                            shutil.copytree(profile, target_profile)
                        result = execute(args, scenario, size, manifest, target_profile, batch, identity)
                        if result['validity'] == 'INVALID':
                            return 2
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
