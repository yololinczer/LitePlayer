"""Expected dependency children require the entire frozen contract."""
import copy
from pathlib import Path

import pytest

from perf.spawn import SOURCE, validate

SOURCES = {'ctypes': 'hash1', 'vlc': 'hash2'}
CG = '0::/dedicated'


def events(pid=2, ident=1):
    parent = dict(parent_pid=1, parent_starttime=100)
    child = dict(pid=pid, starttime=200+pid, ppid=1, cgroup=CG)
    return [dict(event='installed', sources=SOURCES, **parent),
            dict(event='spawn', id=ident, **parent, child=child,
                 source=SOURCE, sources=SOURCES, executable=str(Path('/usr/bin/ldconfig').resolve()),
                 source_frames=[dict(file='ctypes',function='_findSoname_ldconfig',library_name='vlc'),
                                dict(file='ctypes',function='find_library',library_name='vlc'),
                                dict(file='vlc',function='find_lib',library_name=None)],
                 requested_executable='/sbin/ldconfig', argv=['/sbin/ldconfig','-p'],
                 parent_cgroup=CG, spawn_ns=1, observed_ns=2, exec_success=True),
            dict(event='reap', id=ident, **parent, child=copy.deepcopy(child),
                 parent_cgroup=CG, observed_ns=3, reaped_ns=4, wait_status=0, returncode=0,
                 wait_api='wait4',cpu_seconds=.001)]


def check(rows, **kw):
    return validate(rows, root_pid=1, root_starttime=100, cgroup=CG, sources=SOURCES, **kw)


def test_expected_ldconfig_exit_zero_and_unknown_memory():
    result = check(events(), drained=True)
    assert result['complete'] and result['count'] == 1
    assert result['children'][0]['pss_bytes'] is None
    assert result['children'][0]['pss'] == 'UNKNOWN'
    assert result['children'][0]['cpu_seconds'] == .001
    assert result['children'][0]['io_bytes'] is None


@pytest.mark.parametrize('fault', ['nonzero','signal','missing_wait','escape','wrong_exe','wrong_argv',
    'wrong_parent','parent_reuse','unknown_extra','no_spawn','no_child','not_drained',
    'source','source_hash','pre_reap_escape','wrong_child_start','bad_order','duplicate','no_install',
    'unsupported','exec_failed','missing_source_frames'])
def test_fail_closed(fault):
    rows = events()
    kwargs = dict(drained=True)
    if fault == 'nonzero': rows[2].update(returncode=1, wait_status=256)
    elif fault == 'signal': rows[2].update(returncode=-15, wait_status=15)
    elif fault == 'missing_wait': rows.pop()
    elif fault == 'escape': rows[1]['child']['cgroup'] = '0::/elsewhere'
    elif fault == 'wrong_exe': rows[1]['executable'] = '/usr/bin/true'
    elif fault == 'wrong_argv': rows[1]['argv'] = ['/sbin/ldconfig','-X']
    elif fault == 'wrong_parent': rows[1]['parent_pid'] = 9
    elif fault == 'parent_reuse': rows[1]['parent_starttime'] = 99
    elif fault == 'unknown_extra': kwargs['observed'] = [dict(pid=99,starttime=3)]
    elif fault == 'no_spawn': rows.pop(1)
    elif fault == 'no_child': rows[1]['child'] = None
    elif fault == 'not_drained': kwargs['drained'] = False
    elif fault == 'source': rows[1]['source'] = 'UNKNOWN'
    elif fault == 'source_hash': rows[1]['sources'] = {'ctypes':'changed'}
    elif fault == 'pre_reap_escape': rows[2]['child']['cgroup'] = '0::/elsewhere'
    elif fault == 'wrong_child_start': rows[2]['child']['starttime'] += 1
    elif fault == 'bad_order': rows[2]['reaped_ns'] = 0
    elif fault == 'duplicate': rows.append(copy.deepcopy(rows[1]))
    elif fault == 'no_install': rows.pop(0)
    elif fault == 'unsupported': rows.append(dict(event='unsupported',parent_pid=1,parent_starttime=100))
    elif fault == 'exec_failed': rows[1]['exec_success'] = False
    elif fault == 'missing_source_frames': rows[1].pop('source_frames')
    result = check(rows, **kwargs)
    assert not result['complete']
    assert all(e.startswith('STOP-7:') for e in result['errors'])


def test_two_valid_expected_helpers():
    rows = events()+events(pid=3,ident=2)[1:]
    result = check(rows, drained=True, observed=[dict(pid=2,starttime=202),dict(pid=3,starttime=203)])
    assert result['complete'] and result['count'] == 2 and result['observed_count'] == 2


def test_spawn_without_contained_observation_is_invalid():
    rows = events()
    rows[1]['child'] = {}
    assert not check(rows)['complete']


def test_aggregate_cpu_io_retained_with_reaped_child():
    from perf.cgroup import compare
    from test_perf0_cgroup import synthetic_pair
    first, last = synthetic_pair(), synthetic_pair(cpu=1,read=4096,write=8192)
    first['proc']['processes'][0]['reaped_children_cpu_seconds'] = 0
    last['proc']['processes'][0].update(cpu_seconds=.8, reaped_children_cpu_seconds=.2)
    result = compare(first,last,known_child_cpu_seconds=[.2])
    assert result['cpu']['compatible'] and result['cpu']['proc_seconds'] == 1
    assert result['io']['compatible']
    assert last['after']['io']['8:0']['wbytes'] == 8192


def test_unmatched_reaped_cpu_is_never_globally_allowed():
    from perf.cgroup import compare
    from test_perf0_cgroup import synthetic_pair
    first,last = synthetic_pair(),synthetic_pair(cpu=1)
    last['proc']['processes'][0].update(cpu_seconds=.5,reaped_children_cpu_seconds=.5)
    assert not compare(first,last,known_child_cpu_seconds=[.001])['cpu']['compatible']


def test_known_child_cpu_cannot_mask_root_counter_regression():
    from perf.cgroup import compare
    from test_perf0_cgroup import synthetic_pair
    first,last = synthetic_pair(cpu=1),synthetic_pair(cpu=.5)
    with pytest.raises(ValueError,match='regression'):
        compare(first,last,known_child_cpu_seconds=[1])


@pytest.mark.parametrize('unknown', [False, True, 'native'], ids=['real-ldconfig','real-unknown-child','native-unknown-alongside-expected'])
def test_real_ledger_without_ptrace(tmp_path, unknown):
    import os
    import json
    import subprocess
    import sys
    from perf.cgroup import WorkloadCgroup
    from perf.collectors import snapshot_tree
    from perf.spawn import source_contract
    from test_perf0_cgroup import line
    root = Path(__file__).resolve().parents[1]
    group = WorkloadCgroup()
    group.spawn_ledger = tmp_path/'ledger.jsonl'
    group.spawn_sources = source_contract()
    env = os.environ.copy()
    env.update(PERF0_SPAWN_LEDGER=str(group.spawn_ledger),PERF0_LEDGER_ROOT=str(root),
               PERF0_LEDGER_SOURCES=json.dumps(group.spawn_sources),
               PYTHONPATH=str(root/'scripts/perf/spawn_ledger'))
    body = "import vlc,sys,subprocess; "
    if unknown == 'native':
        body += '''
import ctypes,time,os
libc=ctypes.CDLL(None)
pid=libc.fork()
assert pid>=0
if pid==0:
    start=time.process_time()
    while time.process_time()-start<.2: pass
    os._exit(0)
status=ctypes.c_int()
assert libc.waitpid(pid,ctypes.byref(status),0)==pid
'''
    elif unknown:
        body += "subprocess.run(['/usr/bin/true'],check=True); "
    body += "print('READY',flush=True); sys.stdin.buffer.read(1)"
    process = group.launch([sys.executable,'-c',body],env=env,cwd=root,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.PIPE)
    try:
        assert line(process) == b'READY'
        pair = group.paired(process.pid,'live',lambda pid:snapshot_tree(pid,root_only=True))
        group.cross_check(pair)
    finally:
        process.stdin.close()
        process.wait(timeout=5)
        record = group.finish(process,tmp_path/'cgroup.json')
        process.stdout.close(); process.stderr.close()
    assert record['drained'] and record['cleanup']['success']
    assert record['accounting_complete'] is (not unknown), record['errors']
    if unknown:
        assert any('STOP-7' in e for e in record['errors'])
        if unknown == 'native':
            assert record['spawn_accounting']['complete']
            assert not record['cross_check']['cpu']['compatible']
    else:
        assert record['spawn_accounting']['count'] == 1
        assert record['observed_io'] is not None


def test_bootstrap_does_not_eagerly_import_dependencies(tmp_path):
    import os,json,subprocess,sys
    from perf.spawn import source_contract
    root=Path(__file__).resolve().parents[1]
    env=os.environ.copy()
    env.update(PERF0_SPAWN_LEDGER=str(tmp_path/'ledger'),PERF0_LEDGER_ROOT=str(root),
               PERF0_LEDGER_SOURCES=json.dumps(source_contract()),
               PYTHONPATH=str(root/'scripts/perf/spawn_ledger'))
    code="import sys; print([m for m in ('subprocess','ctypes.util','json','pathlib') if m in sys.modules])"
    baseline_env=os.environ.copy()
    for key in ('PERF0_SPAWN_LEDGER','PERF0_LEDGER_ROOT','PERF0_LEDGER_SOURCES'):
        baseline_env.pop(key,None)
    baseline=subprocess.run([sys.executable,'-c',code],env=baseline_env,capture_output=True,text=True,check=True)
    result=subprocess.run([sys.executable,'-c',code],
        env=env,capture_output=True,text=True,check=True)
    assert result.stdout==baseline.stdout
    assert len((tmp_path/'ledger').read_text().splitlines())==1


def test_changed_source_stops_before_worker_and_cleans_group(tmp_path,monkeypatch):
    import importlib.util
    import perf.spawn
    root=Path(__file__).resolve().parents[1]
    spec=importlib.util.spec_from_file_location('spawn_source_fault_runner',root/'scripts/perf/run_perf0.py')
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    def unavailable():
        raise ValueError('source hash differs')
    monkeypatch.setattr(perf.spawn,'source_contract',unavailable)
    args=module.parse_args(['--mode','UNCONTROLLED','--smoke','--results',str(tmp_path/'results')])
    row=module.execute(args,'startup',0,None,tmp_path/'profile',{},dict(app_commit='test'))
    assert row['validity']=='INVALID'
    assert 'STOP-7: frozen spawn source unavailable' in row['invalid_reason']
    assert row['workload_cgroup']['cleanup']['success']
    assert not row['workload_cgroup']['membership_before_work']
    assert not Path(row['workload_cgroup']['path']).exists()
