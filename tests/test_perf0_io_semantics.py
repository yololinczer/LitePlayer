"""FIX2A accounting contract fixtures: no disk-speed/ratio/timing assertions."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from perf.cgroup import IO_POLICY, compare, io_counters
from test_perf0_cgroup import synthetic_pair

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT/'tests/fixtures/perf0_io_semantics.json').read_text())['cases']


@pytest.mark.parametrize('case', ['compressible-fsync-0', 'compressible-fsync-1',
    'compressible-fsync-2', 'random-fsync-0', 'random-fsync-2', 'random-fsync-3',
    'small-buffered', 'large-buffered', 'truncate', 'delete'])
def test_retained_kernel_write_cases_are_not_false_contradictions(case):
    """Replay actual raw vectors from distinct dirty/terminal/fsync boundaries.

    No normalization, magnitude tolerance or ratio selects the verdict.
    The incomplete random-fsync-1 observation remains failed raw evidence.
    """
    record = CASES[case]
    start = record['observations'][0]
    for observation in record['observations'][1:]:
        a, b = synthetic_pair(), synthetic_pair()
        for pair, source in ((a, start), (b, observation)):
            pair['proc']['processes'][0].update({k:source['proc'][k] for k in
                ('read_bytes', 'write_bytes', 'cancelled_write_bytes')})
            for side in ('before', 'after'):
                pair[side]['io'] = copy.deepcopy(source[side]['io'])
        result = compare(a, b)['io']
        assert result['policy'] == IO_POLICY
        assert result['compatible']
        assert not result['counters']['write_bytes']['equality_required']
        assert result['counters']['write_bytes']['compatible'] is None
        assert result['counters']['write_bytes']['proc_bytes'] == (
            observation['proc']['write_bytes']-start['proc']['write_bytes'])
        assert not result['normalization_applied']


def test_original_real_semantic_mismatch_no_longer_falsely_fails():
    a, b = synthetic_pair(), synthetic_pair(read=1363968, write=1019904)
    b['proc']['processes'][0]['write_bytes'] = 3764224
    result = compare(a, b)
    assert result['io']['compatible']
    assert not result['io']['counters']['write_bytes']['byte_equal']
    b['proc']['processes'][0]['read_bytes'] += 1
    assert not compare(a, b)['io']['compatible']  # real comparable contradiction


@pytest.mark.parametrize('field', ['write_bytes', 'cancelled_write_bytes'])
def test_diagnostic_counter_regression_still_fails(field):
    a, b = synthetic_pair(), synthetic_pair()
    a['proc']['processes'][0][field] = 1
    with pytest.raises(ValueError, match='regression'):
        compare(a, b)


def test_cancelled_writes_are_not_a_block_normalization():
    a, b = synthetic_pair(), synthetic_pair(write=65536)
    b['proc']['processes'][0].update(write_bytes=4096, cancelled_write_bytes=8192)
    result = compare(a, b)['io']
    assert result['compatible'] and result['proc_write_minus_cancelled_bytes'] == -4096
    assert not result['normalization_applied']  # cancellation can belong to another task


def test_minimal_cpu_short_io_child_retained_by_cgroup():
    record = CASES['pure-io-child']
    assert record['child']['reaped'] and record['child']['absent_from_proc']
    assert record['child']['pss_bytes'] is record['child']['uss_bytes'] is None
    assert record['child']['context_switches'] is None
    start, end = record['observations'][0], record['observations'][-1]
    assert start['after']['pids_current'] == end['after']['pids_current'] == 1
    assert start['after']['pids_peak'] == 1 and end['after']['pids_peak'] == 2
    assert sum(v.get('rbytes', 0) for v in end['after']['io'].values()) > 0
    assert record['after_exit']['pids_current'] == 0
    # Deliberately no requirement to reconstruct this child's /proc IO/CPU.


def test_nonzero_read_positive_control():
    record = CASES['root-read-control']
    a, b = record['observations'][0], record['observations'][-1]
    read = b['proc']['read_bytes']-a['proc']['read_bytes']
    block = sum(v.get('rbytes', 0) for v in b['after']['io'].values())
    block -= sum(v.get('rbytes', 0) for v in a['after']['io'].values())
    assert read > 0 and read == block


@pytest.mark.parametrize('case', ['small-buffered', 'large-buffered'])
def test_buffered_exit_is_not_writeback_completion(case):
    record = CASES[case]
    assert sum(v.get('wbytes', 0) for v in record['after_exit']['io'].values()) == 0
    assert sum(v.get('wbytes', 0) for v in record['after_external_fsync']['io'].values()) > 0


def test_diagnostic_fsync_does_not_make_compressed_bytes_equivalent():
    for number in range(3):
        record = CASES[f'compressible-fsync-{number}']
        first, final = record['observations'][0], record['observations'][-1]
        assert final['stage'] == 'diagnostic_fsync'
        task = final['proc']['write_bytes']-first['proc']['write_bytes']
        block = sum(v.get('wbytes', 0) for v in final['after']['io'].values())
        assert 0 < block < task
        assert final['proc']['cancelled_write_bytes'] == first['proc']['cancelled_write_bytes']


def test_kernel_device_without_activity_is_not_partial_vector():
    assert io_counters('8:0 \n') == {'8:0': {}}
    a, b = synthetic_pair(), synthetic_pair()
    for pair in (a, b):
        for side in ('before', 'after'):
            pair[side]['io'] = io_counters('8:0 \n')
    assert compare(a, b)['io']['compatible']
    with pytest.raises(ValueError, match='required'):
        io_counters('8:0 rbytes=0')


@pytest.mark.parametrize('raw', ['8:0 rbytes=512 wbytes=0 rios=0 wios=0',
    '8:0 rbytes=0 wbytes=512 rios=0 wios=0', '8:0 rbytes=0 wbytes=1 rios=0',
    '8:0 rbytes=0 wbytes=0 rios=0 wios=0 wios=1'])
def test_impossible_or_malformed_io_still_fails(raw):
    with pytest.raises(ValueError):
        io_counters(raw)


def test_one_device_regression_cannot_hide_behind_another_device():
    a, b = synthetic_pair(write=4096), synthetic_pair(write=0)
    for side in ('before', 'after'):
        b[side]['io']['8:16'] = dict(rbytes=0, wbytes=8192, rios=0, wios=1)
    with pytest.raises(ValueError, match='per-device IO counter regression'):
        compare(a, b)


def test_stacked_device_without_adapter_rejected(monkeypatch, tmp_path):
    real_exists, real_iter = Path.exists, Path.iterdir
    target = Path('/sys/dev/block/8:0/slaves')
    monkeypatch.setattr(Path, 'exists', lambda p: True if p == target else real_exists(p))
    monkeypatch.setattr(Path, 'iterdir', lambda p: iter([tmp_path/'slave']) if p == target else real_iter(p))
    with pytest.raises(ValueError, match='stacked IO'):
        compare(synthetic_pair(), synthetic_pair())


@pytest.mark.parametrize('kind', ['runtime_lock', 'added_code', 'changed_source', 'removed_source'])
def test_source_guard_exempts_only_new_profile_runtime_locks(kind):
    spec = importlib.util.spec_from_file_location('fix2a_validation', ROOT/'scripts/perf/validate_cgroup_fix2a.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    before = {'perf/cgroup.py':'original'}
    after = dict(before)
    if kind == 'runtime_lock':
        after['perf/work/profile/liteplayer.db.lock'] = 'runtime'
        assert module.source_guard(before, after, ROOT/'perf/work/profile') == {
            'perf/work/profile/liteplayer.db.lock':'runtime'}
    else:
        if kind == 'added_code':
            after['perf/work/profile/hidden.py'] = 'new-code'
        elif kind == 'changed_source':
            after['perf/cgroup.py'] = 'changed'
        else:
            after.clear()
        with pytest.raises(ValueError):
            module.source_guard(before, after, ROOT/'perf/work/profile')
