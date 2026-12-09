"""Linux /proc measurements, without third-party monitoring dependencies.

Snapshots can miss children that both start and exit between samples; even a
complete snapshot cannot account for their work. Values are best-effort and
unavailable metrics retain an explicit reason.
"""
from __future__ import annotations

import os
from pathlib import Path
import time

PROC = Path('/proc')
SYS = Path('/sys')


def _parse_stat(text: str) -> dict:
    """Parse stat with a command that may contain spaces and parentheses."""
    start, end = text.find('('), text.rfind(')')
    if start < 0 or end < start:
        raise ValueError('invalid proc stat')
    fields = text[end + 1:].split()
    if len(fields) < 20:
        raise ValueError('short proc stat')
    ticks = os.sysconf('SC_CLK_TCK')
    return {'pid': int(text[:start].strip()), 'ppid': int(fields[1]),
            'comm': text[start + 1:end], 'state': fields[0],
            'starttime': int(fields[19]), 'cpu_seconds': (int(fields[11]) + int(fields[12])) / ticks,
            'reaped_children_cpu_seconds': (int(fields[13]) + int(fields[14])) / ticks}


def _key_values(path: Path) -> dict:
    result = {}
    for line in path.read_text().splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            fields = value.strip().split()
            if fields:
                try:
                    result[key] = int(fields[0]) * (1024 if len(fields) > 1 and fields[1] == 'kB' else 1)
                except ValueError:
                    pass
    return result


def _process(pid: int, identity: dict) -> dict:
    base = PROC / str(pid)
    result = dict(identity)
    missing = {}
    try:
        status = _key_values(base / 'status')
    except (OSError, ValueError) as exc:
        status = {}
        missing['status'] = str(exc)
    fields = {'threads': 'Threads', 'status_rss_bytes': 'VmRSS', 'virtual_bytes': 'VmSize',
              'rss_highwater_bytes': 'VmHWM', 'voluntary_context_switches': 'voluntary_ctxt_switches',
              'involuntary_context_switches': 'nonvoluntary_ctxt_switches'}
    for dest, source in fields.items():
        result[dest] = status.get(source)
        if result[dest] is None:
            missing[dest] = f'{source} unavailable in status'
    try:
        rollup = _key_values(base / 'smaps_rollup')
    except (OSError, ValueError) as exc:
        rollup = {}
        missing['smaps_rollup'] = str(exc)
    result['rss_bytes'] = rollup.get('Rss')
    result['pss_bytes'] = rollup.get('Pss')
    result['swap_bytes'] = rollup.get('Swap')
    result['swap_pss_bytes'] = rollup.get('SwapPss')
    private = [rollup.get('Private_Clean'), rollup.get('Private_Dirty')]
    shared = [rollup.get('Shared_Clean'), rollup.get('Shared_Dirty')]
    result['uss_bytes'] = sum(private) if all(x is not None for x in private) else None
    result['private_bytes'] = result['uss_bytes']
    result['shared_bytes'] = sum(shared) if all(x is not None for x in shared) else None
    # VmSize counts mapped virtual address space, including non-resident mappings.
    result['mapped_bytes'] = result['virtual_bytes']
    for name in ('rss_bytes', 'pss_bytes', 'swap_bytes', 'swap_pss_bytes', 'uss_bytes', 'private_bytes', 'shared_bytes', 'mapped_bytes'):
        if result[name] is None:
            missing[name] = 'source metric unavailable'
    try:
        io = _key_values(base / 'io')
    except (OSError, ValueError) as exc:
        io = {}
        missing['io'] = str(exc)
    for key in ('read_bytes', 'write_bytes', 'cancelled_write_bytes', 'rchar', 'wchar'):
        result[key] = io.get(key)
        if result[key] is None:
            missing[key] = 'unavailable in io'
    try:
        result['fd_count'] = len(list((base / 'fd').iterdir()))
    except OSError as exc:
        result['fd_count'] = None
        missing['fd_count'] = str(exc)
    result['missing'] = missing
    return result


_METRICS = ('cpu_seconds', 'threads', 'fd_count', 'rss_bytes', 'status_rss_bytes', 'pss_bytes', 'swap_bytes', 'swap_pss_bytes', 'uss_bytes',
            'private_bytes', 'shared_bytes', 'mapped_bytes', 'virtual_bytes', 'rss_highwater_bytes',
            'read_bytes', 'write_bytes', 'cancelled_write_bytes', 'rchar', 'wchar', 'voluntary_context_switches',
            'involuntary_context_switches')


def process_details(pid: int) -> dict:
    """Retain independently observed identity/command, including read failures."""
    result = {'observation_start_ns': time.monotonic_ns(), 'errors': []}
    base = PROC / str(pid)
    for name, read in (
        ('identity', lambda: _parse_stat((base / 'stat').read_text())),
        ('executable', lambda: os.readlink(base / 'exe')),
        ('cmdline', lambda: [os.fsdecode(x) for x in (base / 'cmdline').read_bytes().split(b'\0') if x]),
        ('identity_after', lambda: _parse_stat((base / 'stat').read_text())),
    ):
        try:
            result[name] = read()
        except (OSError, ValueError) as exc:
            result[name] = None
            result['errors'].append(dict(field=name, errno=getattr(exc, 'errno', None), error=str(exc)))
    result['observation_end_ns'] = time.monotonic_ns()
    return result


def snapshot_tree(root_pid: int, *, root_only=False) -> dict:
    """Capture the current Linux process tree; partial metrics are never totals."""
    timestamp = time.monotonic_ns()
    identities = {}
    errors = []
    try:
        entries = list(PROC.iterdir())
    except OSError as exc:
        return {'monotonic_ns': timestamp, 'root_pid': root_pid, 'processes': [], 'totals': {},
                'complete': False, 'errors': [str(exc)], 'limitation': 'Children can start and exit between samples.'}
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            item = _parse_stat((entry / 'stat').read_text())
            identities[item['pid']] = item
        except (OSError, ValueError) as exc:
            # Other users' restricted processes can conceal descendants, so flag it.
            if entry.exists():
                errors.append(f'{entry.name}/stat: {exc}')
    if root_pid not in identities:
        errors.append(f'root pid {root_pid} unavailable')
    selected = {root_pid} if root_pid in identities else set()
    while True:
        added = {pid for pid, identity in identities.items() if identity['ppid'] in selected} - selected
        if not added:
            break
        selected.update(added)
    processes = []
    descendants = [identities[pid] for pid in sorted(selected - {root_pid})]
    for pid in sorted({root_pid} & selected if root_only else selected):
        record = _process(pid, identities[pid])
        # A PID may have exited/reused during metric collection.
        try:
            after = _parse_stat((PROC / str(pid) / 'stat').read_text())
            record['identity_after'] = after
            if after['starttime'] != record['starttime']:
                errors.append(f'{pid}: identity changed during sample')
            if record['state'] in ('Z', 'X', 'x') or after['state'] in ('Z', 'X', 'x'):
                errors.append(f'{pid}: process not live during sample')
        except (OSError, ValueError) as exc:
            errors.append(f'{pid}: identity unavailable after sample: {exc}')
        if record['missing']:
            errors.append(f"{pid}: unavailable metrics: {', '.join(sorted(record['missing']))}")
        processes.append(record)
    totals = {metric: sum(p[metric] for p in processes) if processes and all(p.get(metric) is not None for p in processes)
              else None for metric in _METRICS}
    return {'monotonic_ns': timestamp, 'end_monotonic_ns': time.monotonic_ns(),
            'root_pid': root_pid, 'processes': processes, 'totals': totals,
            'complete': not errors, 'errors': errors,
            'observed_descendants': descendants,
            'memory_scope': 'root process only' if root_only else 'observed process tree',
            'limitation': 'Children can start and exit between samples; their work is not accounted.'}


def tree_delta(before: dict, after: dict) -> dict:
    elapsed = (after['monotonic_ns'] - before['monotonic_ns']) / 1e9
    if elapsed <= 0:
        raise ValueError('snapshots must have increasing monotonic timestamps')
    def index(snapshot):
        return {(p['pid'], p['starttime']): p for p in snapshot['processes']}
    old, new = index(before), index(after)
    root_before = next((k for k in old if k[0] == before['root_pid']), None)
    root_after = next((k for k in new if k[0] == after['root_pid']), None)
    if root_before is None or root_before != root_after:
        raise ValueError('root identity changed or unavailable')
    common = old.keys() & new.keys()
    changed = old.keys() != new.keys()
    negative = False
    def delta(metric, keys):
        nonlocal negative
        values = []
        for key in keys:
            a, b = old[key].get(metric), new[key].get(metric)
            if a is None or b is None:
                return None
            if b < a:
                negative = True
                return None
            values.append(b - a)
        return sum(values)
    process_cpu = delta('cpu_seconds', [root_before])
    child_cpu = delta('cpu_seconds', common - {root_before})
    counters = {name: delta(name, common) for name in ('read_bytes', 'write_bytes', 'cancelled_write_bytes', 'rchar', 'wchar',
                'voluntary_context_switches', 'involuntary_context_switches')}
    pct = lambda value: None if value is None else value / elapsed * 100
    result = {'elapsed_seconds': elapsed, 'process_cpu_pct': pct(process_cpu),
              'child_cpu_pct': pct(child_cpu), 'tree_cpu_pct': pct(None if process_cpu is None or child_cpu is None else process_cpu + child_cpu),
              'deltas': counters, 'new_identities': [list(x) for x in sorted(new.keys() - old.keys())],
              'exited_identities': [list(x) for x in sorted(old.keys() - new.keys())]}
    result['incomplete_accounting'] = changed or negative or not before.get('complete', False) or not after.get('complete', False)
    result['limitation'] = 'Children can start and exit between samples; their work is not accounted.'
    return result


def _read(path: Path):
    try:
        return path.read_text().strip()
    except OSError:
        return None


def system_state() -> dict:
    """Capture raw optional platform state; missing files are represented by null."""
    def paths(pattern):
        return {str(p.relative_to(SYS)): _read(p) for p in sorted(SYS.glob(pattern))}
    return {'monotonic_ns': time.monotonic_ns(),
            'loadavg': _read(PROC / 'loadavg'), 'meminfo': _read(PROC / 'meminfo'),
            'pressure': {name: _read(PROC / 'pressure' / name) for name in ('cpu', 'memory', 'io')},
            'thermal': paths('class/thermal/thermal_zone*/temp'),
            'thermal_types': paths('class/thermal/thermal_zone*/type'),
            'hwmon': {str(p.relative_to(SYS)): _read(p) for pattern in
                      ('class/hwmon/hwmon*/name', 'class/hwmon/hwmon*/temp*_input',
                       'class/hwmon/hwmon*/temp*_label') for p in sorted(SYS.glob(pattern))},
            'thermal_throttle': paths('devices/system/cpu/cpu[0-9]*/thermal_throttle/*_count'),
            'frequency': paths('devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq'),
            'frequency_min': paths('devices/system/cpu/cpu[0-9]*/cpufreq/scaling_min_freq'),
            'frequency_max': paths('devices/system/cpu/cpu[0-9]*/cpufreq/scaling_max_freq'),
            'frequency_base': paths('devices/system/cpu/cpu[0-9]*/cpufreq/base_frequency'),
            'platform_profile': _read(SYS / 'firmware/acpi/platform_profile'),
            'governor': paths('devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor'),
            'epp': paths('devices/system/cpu/cpu[0-9]*/cpufreq/energy_performance_preference'),
            'rapl': paths('class/powercap/*/energy_uj'),
            'power_supply': {str(p.relative_to(SYS)): _read(p) for pattern in ('class/power_supply/*/type',
                             'class/power_supply/*/online', 'class/power_supply/*/capacity',
                             'class/power_supply/*/status', 'class/power_supply/*/power_now')
                             for p in sorted(SYS.glob(pattern))}}
