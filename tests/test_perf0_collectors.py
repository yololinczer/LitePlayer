import os
import subprocess
import sys

import pytest

from perf.collectors import _parse_stat, snapshot_tree, system_state, tree_delta


def test_stat_parser_handles_parentheses_and_spaces():
    # stat fields after command: state, ppid, ... utime, stime, ... starttime
    fields = ['S', '42'] + ['0'] * 9 + ['100', '50'] + ['0'] * 6 + ['123456']
    parsed = _parse_stat('99 (odd ) name (x)) ' + ' '.join(fields))
    assert (parsed['pid'], parsed['ppid'], parsed['starttime']) == (99, 42, 123456)
    assert parsed['cpu_seconds'] == 150 / os.sysconf('SC_CLK_TCK')


def _snap(t, processes, complete=True):
    return {'monotonic_ns': t, 'root_pid': 10, 'processes': processes, 'complete': complete}


def _proc(pid, start, cpu):
    return dict(pid=pid, starttime=start, cpu_seconds=cpu, read_bytes=0, write_bytes=0, cancelled_write_bytes=0,
                rchar=0, wchar=0, voluntary_context_switches=0, involuntary_context_switches=0)


def test_delta_accounts_common_identity_and_flags_pid_reuse():
    old = _snap(1_000_000_000, [_proc(10, 1, 1), _proc(11, 2, 1)])
    new = _snap(2_000_000_000, [_proc(10, 1, 1.5), _proc(11, 3, 10)])
    delta = tree_delta(old, new)
    assert delta['process_cpu_pct'] == 50
    assert delta['child_cpu_pct'] == 0
    assert delta['incomplete_accounting']
    assert delta['exited_identities'] == [[11, 2]]
    assert delta['new_identities'] == [[11, 3]]
    with pytest.raises(ValueError):
        tree_delta(old, _snap(2_000_000_000, [_proc(10, 99, 0)]))


def test_delta_marks_counter_regression_and_partial_snapshot():
    old = _snap(1, [_proc(10, 1, 2)])
    new = _snap(1_000_000_001, [_proc(10, 1, 1)], complete=False)
    delta = tree_delta(old, new)
    assert delta['process_cpu_pct'] is None
    assert delta['incomplete_accounting']


def test_live_child_is_discovered_and_accounted():
    code = """import sys
x = bytearray(8 * 1024 * 1024)
print('ready', flush=True)
while True:
 line = sys.stdin.readline()
 if not line: break
 if line.strip() == 'burn':
  for i in range(1000000): i*i
  print('done', flush=True)
"""
    child = subprocess.Popen([sys.executable, '-u', '-c', code], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'ready'
        before = snapshot_tree(os.getpid())
        child.stdin.write('burn\n')
        child.stdin.flush()
        assert child.stdout.readline().strip() == 'done'
        after = snapshot_tree(os.getpid())
        record = next(p for p in after['processes'] if p['pid'] == child.pid)
        assert record['ppid'] == os.getpid()
        assert record['rss_bytes'] > 0
        delta = tree_delta(before, after)
        assert delta['child_cpu_pct'] is not None and delta['child_cpu_pct'] > 0
        assert delta['tree_cpu_pct'] >= delta['child_cpu_pct']
        assert 'pressure' in system_state()
    finally:
        child.terminate()
        child.wait(timeout=5)


def test_rollup_rss_and_swap_take_precedence(tmp_path, monkeypatch):
    import perf.collectors as collectors
    proc = tmp_path / '123'
    proc.mkdir()
    (proc / 'status').write_text('Threads: 1\nVmRSS: 99 kB\nVmSize: 200 kB\nVmHWM: 100 kB\nvoluntary_ctxt_switches: 1\nnonvoluntary_ctxt_switches: 2\n')
    (proc / 'smaps_rollup').write_text('Rss: 80 kB\nPss: 70 kB\nSwap: 4 kB\nSwapPss: 3 kB\nPrivate_Clean: 10 kB\nPrivate_Dirty: 20 kB\nShared_Clean: 30 kB\nShared_Dirty: 20 kB\n')
    (proc / 'io').write_text('read_bytes: 0\nwrite_bytes: 0\ncancelled_write_bytes: 0\nrchar: 0\nwchar: 0\n')
    (proc / 'fd').mkdir()
    monkeypatch.setattr(collectors, 'PROC', tmp_path)
    result = collectors._process(123, {'pid': 123, 'ppid': 1, 'starttime': 1, 'cpu_seconds': 0})
    assert result['rss_bytes'] == 80 * 1024
    assert result['status_rss_bytes'] == 99 * 1024
    assert result['swap_bytes'] == 4 * 1024
    assert result['swap_pss_bytes'] == 3 * 1024
