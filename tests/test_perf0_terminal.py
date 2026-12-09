"""Lifecycle fault injection with real subprocesses; never baseline evidence."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import perf.collectors as collectors
from perf.datasets import generate_dataset
from perf.terminal import PROTOCOL

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runner(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('terminal_test_runner', ROOT/'scripts/perf/run_perf0.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Accelerate functional polling only; real measured runs retain their cadence.
    module.time = SimpleNamespace(monotonic_ns=time.monotonic_ns,
                                 sleep=lambda _: time.sleep(.01))
    monkeypatch.setattr(module, 'system_state', lambda: {})
    monkeypatch.setattr(module, 'command', lambda cmd: dict(command=cmd, returncode=0, stdout='test', stderr=''))
    args = module.parse_args(['--mode', 'UNCONTROLLED', '--smoke', '--results', str(tmp_path/'evidence')])
    args.spawn_ledger = 'off'  # Exercise the original strict tree path and fault hooks.
    args.shutdown_timeout = .4
    args.terminal_ack_timeout = 2
    identity = dict(app_commit='functional-test', source_sha256='functional-test', contract_sha256='functional-test')
    return module, args, identity


def fake_worker(module, tmp_path, mode='normal'):
    """Replace only the benchmark script in an isolated test root."""
    root = tmp_path/'fake-root'
    script = root/'scripts/perf/backend_worker.py'
    script.parent.mkdir(parents=True)
    script.write_text(f'''
import sys, os, json, time, signal, subprocess
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from perf.terminal import publish_terminal, atomic_json, PROTOCOL
from perf.collectors import _parse_stat
config = json.loads(Path(sys.argv[1]).read_text())
result = dict(status='DONE', errors=[], measurements=[])
mode = {mode!r}
child = None
time.sleep(.05)  # Ensure a baseline observation before fault/terminal publication.
if mode == 'descendant':
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
try:
    if mode == 'early_exit':
        i = _parse_stat(Path('/proc/self/stat').read_text())
        result['terminal'] = dict(protocol=PROTOCOL, state='TERMINAL_READY',
            pid=os.getpid(), starttime=i['starttime'], token=config['terminal_handshake']['token'],
            ready_ns=time.monotonic_ns())
        atomic_json(config['output'], result)
        sys.exit(0)
    code = publish_terminal(config, result)
    if mode == 'nonzero':
        code = 9
    elif mode == 'signal':
        os.kill(os.getpid(), signal.SIGTERM)
    elif mode == 'shutdown_timeout':
        time.sleep(30)
    sys.exit(code)
finally:
    if child is not None:
        child.terminate()
        child.wait(timeout=2)
''')
    module.ROOT = root


def execute(runner, tmp_path):
    module, args, identity = runner
    return module.execute(args, 'rescan', 12, None, tmp_path/'profile', {}, identity)


def assert_invalid(row):
    assert row['validity'] == 'INVALID', row
    assert 'STOP-7' in row['invalid_reason']
    assert not row['terminal_worker']['accounting_complete']


def test_normal_terminal_handshake(runner, tmp_path):
    module, args, _ = runner
    fake_worker(module, tmp_path)
    row = execute(runner, tmp_path)
    assert row['validity'] == 'VALID', row['invalid_reason']
    t = row['terminal_worker']
    assert t['accounting_complete'] and t['clean_observed_exit']
    assert t['returncode'] == 0 and t['signal'] is None
    assert t['normal_exit'] and not t['wait_timeout'] and not t['cleanup_actions']
    final = t['final_live_observation']
    assert t['terminal_ready_ns'] <= final['monotonic_ns'] < final['end_monotonic_ns'] <= t['ack_ns']
    assert t['ack_ns'] <= t['worker_receipt']['ack_received_ns'] <= t['wait_observed_ns']
    assert final['totals']['pss_bytes'] > 0 and final['totals']['rss_bytes'] > 0
    root = final['processes'][0]
    assert root['pid'] == t['pid'] and root['comm'] and root['state'] in ('R', 'S', 'D', 'I')
    assert t['terminal_identity_observation']['cmdline'] == t['requested_cmdline']
    assert t['first_observation']['identity']['starttime'] == root['starttime']
    assert t['child_accounting']['independent_cross_check']
    assert t['exit_timestamp_ns'] is None  # Never relabel wait time as exact exit time.


@pytest.mark.parametrize('mode,code', [('early_exit', 0), ('nonzero', 9), ('signal', -signal.SIGTERM)])
def test_early_nonzero_and_signal_exit(runner, tmp_path, mode, code):
    module, _, _ = runner
    fake_worker(module, tmp_path, mode)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    t = row['terminal_worker']
    assert t['returncode'] == code
    if mode == 'early_exit':
        assert t['clean_observed_exit']  # Clean OS exit does not imply accounting.
        assert t['ack_ns'] is None
    else:
        assert t['final_capture_complete'] and t['ack_ns'] is not None
        assert not t['clean_observed_exit']
    if mode == 'signal':
        assert t['signal'] == signal.SIGTERM and not t['normal_exit']


@pytest.mark.parametrize('field', ['pid', 'starttime'])
def test_pid_starttime_mismatch(runner, tmp_path, monkeypatch, field):
    module, _, _ = runner
    fake_worker(module, tmp_path)
    original = module.snapshot_tree
    def mismatch(pid):
        snapshot = original(pid)
        for p in snapshot['processes']:
            if p['pid'] == pid:
                p[field] += 1
        return snapshot
    monkeypatch.setattr(module, 'snapshot_tree', mismatch)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    assert row['terminal_worker']['ack_ns'] is None


@pytest.mark.parametrize('failure', [FileNotFoundError(2, 'missing smaps_rollup'),
                                    PermissionError(13, 'permission denied'),
                                    OSError(5, 'read failure')])
def test_missing_smaps_permission_and_read_failure(runner, tmp_path, monkeypatch, failure):
    module, _, _ = runner
    fake_worker(module, tmp_path)
    original = collectors._key_values
    def broken(path):
        if (path.name == 'smaps_rollup'
                and b'cgroup_gate.py' not in (path.parent/'cmdline').read_bytes()):
            raise failure
        return original(path)
    monkeypatch.setattr(collectors, '_key_values', broken)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    assert row['terminal_worker']['ack_ns'] is None
    sample = row['resource_samples'][0]['tree']
    for field in ('pss_bytes', 'rss_bytes', 'uss_bytes', 'private_bytes', 'shared_bytes'):
        assert sample['totals'][field] is None
        assert sample['processes'][0][field] is None


def test_process_disappears_during_metric_read(runner, tmp_path, monkeypatch):
    module, _, _ = runner
    fake_worker(module, tmp_path)
    original_popen = subprocess.Popen
    holder = {}
    def popen(*args, **kwargs):
        holder['process'] = original_popen(*args, **kwargs)
        return holder['process']
    monkeypatch.setattr(module.subprocess, 'Popen', popen)
    original_process = collectors._process
    def disappear(pid, identity):
        process = holder['process']
        if pid == process.pid and b'cgroup_gate.py' not in Path(f'/proc/{pid}/cmdline').read_bytes():
            process.kill()
            process.wait(timeout=2)  # Reaped after discovery, before metrics.
        return original_process(pid, identity)
    monkeypatch.setattr(collectors, '_process', disappear)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    assert row['resource_samples'][0]['tree']['totals']['pss_bytes'] is None
    assert row['terminal_worker']['returncode'] == -signal.SIGKILL
    assert row['terminal_worker']['ack_ns'] is None


def test_unexpected_descendant(runner, tmp_path):
    module, _, _ = runner
    fake_worker(module, tmp_path, 'descendant')
    row = execute(runner, tmp_path)
    assert_invalid(row)
    assert (row['terminal_worker']['child_accounting']['observed_descendants']
            or any('unexpected cgroup member' in e for e in row['workload_cgroup']['errors']))
    assert row['terminal_worker']['ack_ns'] is None


def test_ack_timeout(runner, tmp_path, monkeypatch):
    module, args, _ = runner
    fake_worker(module, tmp_path)
    args.terminal_ack_timeout = .05
    # Delay only the final live capture beyond worker's ACK deadline.
    original = module.snapshot_tree
    def delayed(pid):
        if list(args.results.glob('logs/*/probe.json')):
            time.sleep(.10)
        return original(pid)
    monkeypatch.setattr(module, 'snapshot_tree', delayed)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    t = row['terminal_worker']
    assert t['returncode'] == 70
    assert t['worker_receipt']['outcome'] == 'ACK_TIMEOUT'
    assert t['ack_ns'] is None


def test_shutdown_timeout_retains_cleanup(runner, tmp_path):
    module, _, _ = runner
    fake_worker(module, tmp_path, 'shutdown_timeout')
    row = execute(runner, tmp_path)
    assert_invalid(row)
    t = row['terminal_worker']
    assert t['ack_ns'] is not None and t['final_capture_complete']
    assert t['wait_timeout'] and t['wait_returncode_before_cleanup'] is None
    assert t['cleanup_actions'][0]['action'] == 'SIGTERM process group'
    assert t['returncode'] == -signal.SIGTERM


def test_counter_regression_prevents_ack(runner, tmp_path, monkeypatch):
    module, args, _ = runner
    fake_worker(module, tmp_path)
    original = module.snapshot_tree
    calls = 0
    def regression(pid):
        nonlocal calls
        snapshot = original(pid)
        calls += 1
        for p in snapshot['processes']:
            p['read_bytes'] = 100 if calls == 1 else 0
        return snapshot
    monkeypatch.setattr(module, 'snapshot_tree', regression)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    assert row['terminal_worker']['ack_ns'] is None


@pytest.mark.parametrize('field', ['cpu_seconds', 'read_bytes', 'write_bytes', 'cancelled_write_bytes', 'rchar', 'wchar',
                                  'private_bytes', 'uss_bytes'])
def test_missing_required_counter_never_becomes_zero(runner, tmp_path, monkeypatch, field):
    module, _, _ = runner
    fake_worker(module, tmp_path)
    original = module.snapshot_tree
    def missing(pid):
        snapshot = original(pid)
        for p in snapshot['processes']:
            if p['pid'] == pid:
                p[field] = None
        snapshot['totals'][field] = None
        # Even a malformed collector 'complete=True' cannot bypass explicit checks.
        return snapshot
    monkeypatch.setattr(module, 'snapshot_tree', missing)
    row = execute(runner, tmp_path)
    assert_invalid(row)
    assert row['resource_samples'][0]['tree']['totals'][field] is None
    assert row['terminal_worker']['ack_ns'] is None


def test_real_backend_timing_ends_before_terminal_wait(runner, tmp_path):
    module, _, identity = runner
    corpus = tmp_path/'corpus'
    generate_dataset(corpus, 12, playback_seconds=1)
    row = module.execute(runner[1], 'rescan', 12, corpus/'manifest.json', tmp_path/'profile', {}, identity)
    assert row['validity'] == 'VALID', row['invalid_reason']
    t = row['terminal_worker']
    window = row['raw_probe']['workload_window']
    assert window['end_ns'] < t['terminal_ready_ns'] < t['ack_ns']
    assert row['raw_probe']['counts']['changed'] == 1
    assert row['raw_probe']['counts']['unchanged'] == 11
    assert row['metrics']['observations'][0]['value'] == (window['end_ns']-window['start_ns'])/1e6


def test_worker_rejects_wrong_ack_identity(tmp_path):
    """A syntactically valid ACK cannot release a different process identity."""
    config = dict(output=str(tmp_path/'probe.json'), terminal_handshake=dict(
        token='test', receipt=str(tmp_path/'receipt.json'), ack_timeout_seconds=1))
    code = f'''from perf.terminal import publish_terminal
import sys
sys.exit(publish_terminal({config!r}, dict(status='DONE', errors=[])))'''
    process = subprocess.Popen([sys.executable, '-c', code], cwd=ROOT, stdin=subprocess.PIPE)
    try:
        process.communicate(json.dumps(dict(protocol=PROTOCOL, token='test', state='ACK',
                                            pid=-1, starttime=-1, ack_ns=1)).encode()+b'\n', timeout=3)
        assert process.returncode == 70
        assert json.loads((tmp_path/'receipt.json').read_text())['outcome'] == 'ACK_FAILED'
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
