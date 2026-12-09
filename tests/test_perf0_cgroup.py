"""Real delegated-cgroup proofs plus deterministic fail-closed fault injection.

No benchmarks: workers synchronize over pipes. Child work runs wholly between
explicit /proc samples; elapsed sleeps are never used as evidence of correctness.
"""
import array
import copy
import fcntl
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time
import uuid

import pytest

from perf.cgroup import WorkloadCgroup, compare, integers, io_counters
from perf.collectors import snapshot_tree

ROOT = Path(__file__).resolve().parents[1]


def line(process):
    result = b''
    with selectors.DefaultSelector() as sel:
        sel.register(process.stdout, selectors.EVENT_READ)
        while not result.endswith(b'\n'):
            assert sel.select(10), 'synthetic worker failed to signal boundary'
            chunk = os.read(process.stdout.fileno(), 1)
            assert chunk, 'synthetic worker exited before boundary'
            result += chunk
    return result.strip()


def scratch(tmp_path):
    target = ROOT/'perf/work'/('cgroup-calibration-'+uuid.uuid4().hex)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_EXCL, 0o600)
    try:
        flags = array.array('L', [0])
        try:
            fcntl.ioctl(fd, 0x80086601, flags, True)
            flags[0] |= 0x00800000
            fcntl.ioctl(fd, 0x40086602, flags)
        except OSError:
            pass
        payload = os.urandom(1024*1024)
        for _ in range(4):
            assert os.write(fd, payload) == len(payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    return target


def launch(tmp_path, body):
    group = WorkloadCgroup()
    assert not group.record['errors'], group.record
    process = group.launch([sys.executable, '-u', '-c', body], env=os.environ.copy(), cwd=ROOT,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.PIPE)
    return group, process


def stop(group, process, tmp_path):
    if process.poll() is None:
        process.stdin.close()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    process.stdout.close()
    process.stderr.close()
    if process.stdin and not process.stdin.closed:
        process.stdin.close()
    return group.finish(process, tmp_path/'cgroup.json')


CPU = '''
import time
start = time.process_time()
while time.process_time()-start < .20:
    pass
'''


def test_normal_no_child_cpu_and_io_calibration(tmp_path):
    """Real nonzero CPU + direct synchronous IO, incompressible scratch file.

NOCOW on btrfs permits direct IO without checksum/compression fallback. Only
this disposable perf test file is changed. The scanner/dataset is untouched.
"""
    target = scratch(tmp_path)
    body = f''' 
import os, sys, mmap, time
fd = os.open({str(target)!r}, os.O_RDONLY | os.O_DIRECT)
block = mmap.mmap(-1, 1024*1024)
print('READY', flush=True)
sys.stdin.buffer.read(1)
{CPU}
for i in range(4):
    assert os.readv(fd, [block]) == len(block)
os.close(fd)
print('DONE', flush=True)
sys.stdin.buffer.read(1)
'''
    group, process = launch(tmp_path, body)
    try:
        assert line(process) == b'READY'
        group.baseline = group.paired(process.pid, 'calibration_initial')
        process.stdin.write(b'W'); process.stdin.flush()
        assert line(process) == b'DONE'
        final = group.paired(process.pid, 'calibration_final')
        group.cross_check(final)
        check = group.record['cross_check']
        assert check['cpu']['proc_seconds'] >= .18
        assert check['cpu']['compatible'], check
        assert check['io']['compatible'], check
        assert 0 < check['io']['counters']['read_bytes']['proc_bytes'] <= 4*1024*1024
        assert check['io']['counters']['write_bytes']['proc_bytes'] == 0
        assert all(s['procs'] == [process.pid] for s in (group.baseline['after'], final['after']))
    finally:
        record = stop(group, process, tmp_path)
        target.unlink(missing_ok=True)
    assert record['drained'] and record['cleanup']['success']
    assert record['accounting_complete'], record['errors']
    evidence = Path(os.environ.get('PERF0_CGROUP_EVIDENCE_DIR', str(tmp_path)))
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence/'calibration.json').write_text(json.dumps(record, indent=2))


def test_short_lived_child_entirely_between_proc_samples(tmp_path):
    target = scratch(tmp_path)
    child_code = CPU + f'''
import os, mmap
fd = os.open({str(target)!r}, os.O_RDONLY | os.O_DIRECT)
block = mmap.mmap(-1, 1024*1024)
for i in range(4):
    assert os.readv(fd, [block]) == len(block)
os.close(fd)
'''
    body = f'''
import sys, subprocess
print('READY', flush=True)
sys.stdin.buffer.read(1)
child = subprocess.Popen([sys.executable, '-c', {child_code!r}])
print('CHILD '+str(child.pid), flush=True)
assert child.wait() == 0
print('DONE', flush=True)
sys.stdin.buffer.read(1)
'''
    group, process = launch(tmp_path, body)
    try:
        assert line(process) == b'READY'
        group.baseline = group.paired(process.pid, 'before_child')
        process.stdin.write(b'W'); process.stdin.flush()
        child_pid = int(line(process).split()[1])
        assert line(process) == b'DONE'  # wait() completed, before second /proc capture
        assert not Path(f'/proc/{child_pid}').exists()
        final = group.paired(process.pid, 'after_child')
        observed = {p['pid'] for x in (group.baseline, final) for p in x['proc']['processes']}
        assert observed == {process.pid} and child_pid not in observed
        group.cross_check(final)
        check = group.record['cross_check']['cpu']
        assert check['cgroup_lower_seconds'] > check['proc_seconds']+.15
        assert not check['compatible']
        io = group.record['cross_check']['io']['counters']['read_bytes']
        assert io['cgroup_lower_bytes'] > 0
        # Linux may fold reaped-child IO into the parent's /proc/io. That is
        # aggregate evidence, never a recovered per-process child measurement.
        assert any('CPU accounting contradiction' in e for e in group.record['errors'])
        group.record['short_lived_child_proof'] = dict(child_pid=child_pid, observed_by_proc=False,
            reaped_before_final_sample=True, aggregate_cpu_detected=True, aggregate_io_detected=True,
            child_cpu_seconds=None, child_io_bytes=None, child_pss_bytes=None,
            child_context_switches=None)
    finally:
        record = stop(group, process, tmp_path)
    target.unlink()
    assert not record['accounting_complete'] and record['drained']
    destination = Path(os.environ.get('PERF0_CGROUP_EVIDENCE_DIR', str(tmp_path)))/'short-lived-child.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(record, indent=2))


@pytest.mark.parametrize('survives', [False, True], ids=['long-lived-child', 'child-survives-root'])
def test_unexpected_child_and_final_drain(tmp_path, survives):
    body = '''
import os, sys, subprocess
child = subprocess.Popen([sys.executable, '-c', "import sys; sys.stdin.buffer.read(1)"],
                         stdin=subprocess.PIPE)
print('CHILD '+str(child.pid), flush=True)
sys.stdin.buffer.read(1)
'''
    # A survivor must retain its own write end, so block on a different resource.
    if survives:
        body = '''
import os, sys
read, write = os.pipe()
pid = os.fork()
if pid == 0:
    os.read(read, 1)
    os._exit(0)
print('CHILD '+str(pid), flush=True)
sys.stdin.buffer.read(1)
'''
    group, process = launch(tmp_path, body)
    try:
        child = int(line(process).split()[1])
        pair = group.paired(process.pid, 'child_live')
        assert child in pair['after']['procs']
        assert any('unexpected' in x for x in group.record['errors'])
        if survives:
            process.stdin.close()
            process.wait(timeout=3)
            assert child in (group.capture('root_exited')['procs'])
        else:
            os.kill(child, 15)
    finally:
        record = stop(group, process, tmp_path)
    assert not record['accounting_complete']
    if survives:
        assert not record['drained']
        saved = json.loads((tmp_path/'cgroup.json').read_text())
        assert child in next(s for s in saved['snapshots'] if s['stage']=='after_wait')['procs']
        assert saved['cleanup']['residual_action'].startswith('cgroup.kill after persisted')


def synthetic_pair(cpu=0, read=0, write=0):
    cg = dict(cpu={'usage_usec':int(cpu*1e6)}, io={'8:0':dict(rbytes=read,wbytes=write,rios=int(read>0),wios=int(write>0))})
    return dict(before=copy.deepcopy(cg),after=copy.deepcopy(cg),proc=dict(complete=True,processes=[
        dict(pid=1,starttime=1,cpu_seconds=cpu,read_bytes=read,write_bytes=write,cancelled_write_bytes=0)]))


@pytest.mark.parametrize('fault', ['cpu', 'io_read', 'proc_regression', 'identity', 'missing'])
def test_cross_check_faults_fail_closed(fault):
    first, final = synthetic_pair(), synthetic_pair(cpu=1, read=4096, write=4096)
    if fault == 'cpu':
        final['proc']['processes'][0]['cpu_seconds'] = .5
    elif fault == 'io_read':
        final['proc']['processes'][0]['read_bytes'] = 0
    elif fault == 'proc_regression':
        final['proc']['processes'][0]['cpu_seconds'] = -1
    elif fault == 'identity':
        final['proc']['processes'][0]['starttime'] = 2
    else:
        final['after'] = None
    group = WorkloadCgroup.__new__(WorkloadCgroup)
    group.record = dict(errors=[])
    group.baseline = first
    group.cross_check(final)
    assert group.record['errors']


def test_frozen_cpu_tick_tolerance_and_io_brackets():
    first, final = synthetic_pair(), synthetic_pair(cpu=1, read=8192, write=4096)
    tick = 1/os.sysconf('SC_CLK_TCK')
    final['proc']['processes'][0]['cpu_seconds'] += 1.9*tick
    assert compare(first, final)['cpu']['compatible']
    final['proc']['processes'][0]['cpu_seconds'] += .2*tick
    assert not compare(first, final)['cpu']['compatible']
    final['before']['io']['8:0']['rbytes'] = 4096
    final['proc']['processes'][0]['read_bytes'] = 6144
    assert compare(first, final)['io']['compatible']
    final['proc']['processes'][0]['read_bytes'] = 8193
    assert not compare(first, final)['io']['compatible']


@pytest.mark.parametrize('raw', ['usage_usec -1', 'usage_usec 1\nusage_usec 2', 'usage_usec nope', 'usage_usec'])
def test_malformed_cpu(raw):
    with pytest.raises(ValueError):
        integers(raw)


@pytest.mark.parametrize('raw', ['8:0 rbytes=1', 'bad rbytes=1', '8:0 rbytes=-1 wbytes=0 rios=0 wios=0'])
def test_malformed_io(raw):
    with pytest.raises(ValueError):
        io_counters(raw)


@pytest.mark.parametrize('fault', ['creation', 'controller_unavailable', 'controller_setup'])
def test_setup_failures_never_start_work(tmp_path, monkeypatch, fault):
    parent = tmp_path/'parent'; parent.mkdir()
    (parent/'cgroup.controllers').write_text('cpu io pids' if fault!='controller_unavailable' else 'cpu pids')
    (parent/'cgroup.subtree_control').write_text('cpu io pids' if fault!='controller_setup' else '')
    (parent/'cgroup.procs').write_text('123' if fault=='controller_setup' else '')
    if fault=='creation':
        (parent/'perf0-test').mkdir()
    group = WorkloadCgroup('test', parent)
    assert group.record['errors']
    with pytest.raises(ValueError, match='no proc-only fallback'):
        group.launch(['must-not-run'], env={}, cwd=tmp_path, stdout=None, stderr=None)


@pytest.mark.parametrize('fault', ['membership', 'escape', 'cpu_regression', 'io_regression', 'final_read',
                                 'malformed', 'identity', 'cleanup'])
def test_real_cgroup_faults_retained(tmp_path, monkeypatch, fault):
    group, process = launch(tmp_path, "import sys; print('READY', flush=True); sys.stdin.buffer.read(1)")
    assert line(process) == b'READY'
    original_read = Path.read_text
    original_stat = Path.stat
    original_rmdir = Path.rmdir
    if fault=='membership':
        assert not group.membership(process.pid, -1, group.capture('wrong_identity'))
    elif fault=='escape':
        escaped = WorkloadCgroup()
        try:
            (escaped.path/'cgroup.procs').write_text(str(process.pid))
            assert not group.membership(process.pid, group.record['worker_starttime'], group.capture('escaped'))
        finally:
            (group.path/'cgroup.procs').write_text(str(process.pid))
            escaped.finish(None, tmp_path/'escape-destination.json')
    elif fault=='cpu_regression':
        group.previous['cpu']['usage_usec'] = 10**15
        assert group.capture('regressed') is None
        group.previous = None
    elif fault=='io_regression':
        group.previous['io'] = {'8:0':dict(rbytes=10**18,wbytes=0,rios=0,wios=0)}
        assert group.capture('regressed') is None
        group.previous = None
    elif fault in ('final_read', 'malformed'):
        def broken(path, *a, **kw):
            if path == group.path/'cpu.stat':
                if fault=='final_read':
                    raise OSError(5, 'injected final-read failure')
                return 'usage_usec nope'
            return original_read(path, *a, **kw)
        monkeypatch.setattr(Path, 'read_text', broken)
    elif fault=='identity':
        group.identity += 1
        assert group.capture('wrong_inode') is None
        group.identity -= 1
    elif fault=='cleanup':
        def broken(path):
            if path == group.path:
                raise OSError(16, 'injected cleanup failure')
            return original_rmdir(path)
        monkeypatch.setattr(Path, 'rmdir', broken)
    record = stop(group, process, tmp_path)
    assert not record['accounting_complete'] and record['errors']
    assert (tmp_path/'cgroup.json').exists()
    if fault in ('final_read', 'malformed'):
        assert not record['drained']
        assert next(s for s in record['snapshots'] if s['stage']=='after_wait')['complete'] is False
    if fault=='cleanup':
        assert record['cleanup']['attempted'] and not record['cleanup']['success']
        assert record['cleanup']['errno'] == 16
        original_rmdir(group.path)
    monkeypatch.setattr(Path, 'read_text', original_read)
    monkeypatch.setattr(Path, 'stat', original_stat)


def test_membership_failure_gate_never_executes_worker(tmp_path, monkeypatch):
    group = WorkloadCgroup()
    target = tmp_path/'must-not-exist'
    monkeypatch.setattr(group, 'membership', lambda *a: False)
    with pytest.raises(ValueError, match='membership'):
        group.launch([sys.executable,'-c',f'open({str(target)!r}, "w").close()'], env=os.environ.copy(),
                     cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    record = group.finish(None, tmp_path/'evidence.json')
    assert not target.exists()
    assert not record['membership_before_work']
    assert record['startup_wait_returncode'] == 71
    assert record['drained'] and not record['accounting_complete']
