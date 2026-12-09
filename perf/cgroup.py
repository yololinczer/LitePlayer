"""Dedicated cgroup v2 accounting; never a substitute for live /proc memory.

All reads are retained, including failures. Empty io.stat is a kernel sparse
counter set, not a measurement of a missing process. Cross-checks use brackets
around /proc reads rather than an empirically selected jitter percentage.
"""
from __future__ import annotations

import datetime as dt
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import time
import uuid

from perf.collectors import _parse_stat, snapshot_tree
from perf.terminal import atomic_json

REQUIRED = {'cpu', 'io', 'pids'}
IO_POLICY = 'PERF0-IO-C-v2-observed-block-writes'
GATE = Path(__file__).resolve().parents[1] / 'scripts/perf/cgroup_gate.py'


def integers(raw):
    result = {}
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[0] in result:
            raise ValueError('malformed or duplicate counter')
        value = int(fields[1])
        if value < 0:
            raise ValueError('negative counter')
        result[fields[0]] = value
    return result


def io_counters(raw):
    result = {}
    for line in raw.splitlines():
        fields = line.split()
        if not fields or not re.fullmatch(r'\d+:\d+', fields[0]) or fields[0] in result:
            raise ValueError('malformed/duplicate IO device')
        values = integers('\n'.join(x.replace('=', ' ', 1) for x in fields[1:]))
        # blkcg_print_one_stat emits "MAJ:MIN " with no fields when an
        # associated device has no activity yet (v7.2 block/blk-cgroup.c).
        # Retain {} as supplied; only evaluation interprets that as zero.
        if values and not {'rbytes', 'wbytes', 'rios', 'wios'} <= values.keys():
            raise ValueError('required per-device IO counters unavailable')
        for byte_key, count_key in (('rbytes', 'rios'), ('wbytes', 'wios')):
            if values.get(byte_key, 0) > 0 and values.get(count_key, 0) == 0:
                raise ValueError('IO bytes without corresponding IO operations')
        result[fields[0]] = values
    return result


def parent_group():
    raw = Path('/proc/self/cgroup').read_text().strip()
    if not raw.startswith('0::/') or '\n' in raw:
        raise ValueError('unified cgroup v2 required')
    current = Path('/sys/fs/cgroup') / raw[3:].lstrip('/')
    # Never enable domain controllers in a populated application cgroup, move
    # unrelated processes, or use their aggregate counters. Select its parent.
    parent = current.parent
    if (parent / 'cgroup.procs').read_text().strip():
        raise ValueError('delegated parent must have no internal processes')
    return parent


class WorkloadCgroup:
    def __init__(self, run_id=None, parent=None):
        self.path = None
        self.identity = None
        self.previous = None
        self.record = dict(protocol='PERF0-cgroup-v2', io_policy=IO_POLICY,
                           required_controllers=sorted(REQUIRED),
                           created_at=None, creation_ns=None, path=None, parent=None,
                           snapshots=[], membership_before_work=False, errors=[],
                           memory_policy='supplementary aggregate only; /proc smaps_rollup authoritative',
                           cleanup=dict(attempted=False, success=False, timestamp=None, error=None, errno=None))
        try:
            parent = Path(parent) if parent else parent_group()
            self.record['parent'] = str(parent)
            available = set((parent / 'cgroup.controllers').read_text().split())
            enabled = set((parent / 'cgroup.subtree_control').read_text().split())
            self.record.update(controllers_available=sorted(available), controllers_enabled=sorted(enabled))
            if not REQUIRED <= available:
                raise ValueError('required controller unavailable: ' + ','.join(sorted(REQUIRED-available)))
            if not REQUIRED <= enabled:
                # Only an empty, delegated parent may be configured.
                if (parent / 'cgroup.procs').read_text().strip():
                    raise ValueError('cannot enable controllers in populated parent')
                (parent / 'cgroup.subtree_control').write_text(' '.join('+'+x for x in sorted(REQUIRED-enabled)))
                enabled = set((parent / 'cgroup.subtree_control').read_text().split())
                self.record['controllers_enabled'] = sorted(enabled)
                if not REQUIRED <= enabled:
                    raise ValueError('required controller setup not confirmed')
            self.path = parent / ('perf0-' + (run_id or uuid.uuid4().hex))
            self.record['path'] = str(self.path)
            self.path.mkdir()
            self.identity = self.path.stat().st_ino
            self.record.update(created_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                               creation_ns=time.monotonic_ns(), inode=self.identity)
            initial = self.capture('initial')
            if initial is None or initial['procs'] or initial['pids_current'] != 0:
                raise ValueError('initial empty accounting state unavailable')
        except (OSError, ValueError) as exc:
            self.fail('cgroup setup failed', exc)

    def fail(self, reason, exc=None):
        detail = 'STOP-7: ' + reason
        if exc is not None:
            detail += f': {type(exc).__name__}: {exc}'
        if detail not in self.record['errors']:
            self.record['errors'].append(detail)

    def capture(self, stage):
        sample = dict(stage=stage, start_ns=time.monotonic_ns(), raw={}, errors=[])
        self.record['snapshots'].append(sample)
        try:
            if self.path is None or self.path.stat().st_ino != self.identity:
                raise ValueError('cgroup identity mismatch/disappeared')
            for name in ('cgroup.procs', 'pids.current', 'cpu.stat', 'io.stat', 'cgroup.events'):
                sample['raw'][name] = (self.path/name).read_text()
            sample['procs'] = [int(x) for x in sample['raw']['cgroup.procs'].split()]
            if any(x <= 0 for x in sample['procs']) or len(set(sample['procs'])) != len(sample['procs']):
                raise ValueError('malformed membership')
            sample['pids_current'] = int(sample['raw']['pids.current'].strip())
            if sample['pids_current'] < 0:
                raise ValueError('negative pids.current')
            sample['cpu'] = integers(sample['raw']['cpu.stat'])
            if 'usage_usec' not in sample['cpu']:
                raise ValueError('CPU usage counter unavailable on host')
            sample['io'] = io_counters(sample['raw']['io.stat'])
            sample['events'] = integers(sample['raw']['cgroup.events'])
            if sample['events'].get('populated') not in (0, 1):
                raise ValueError('populated evidence unavailable')
            for name in ('memory.current', 'memory.peak', 'pids.peak'):
                try:
                    raw = (self.path/name).read_text()
                    sample['raw'][name] = raw
                    value = int(raw.strip())
                    if value < 0:
                        raise ValueError('negative supplementary counter')
                    sample[name.replace('.', '_')] = value
                except OSError as exc:
                    sample[name.replace('.', '_')] = None
                    sample['errors'].append(dict(optional=name, error=str(exc), errno=exc.errno))
            if self.previous:
                for key, value in self.previous['cpu'].items():
                    if key not in sample['cpu'] or sample['cpu'][key] < value:
                        raise ValueError('CPU counter regression or disappearance')
                for dev, values in self.previous['io'].items():
                    for key, value in values.items():
                        if sample['io'].get(dev, {}).get(key, 0) < value:
                            raise ValueError('IO counter regression or disappearance')
            self.previous = sample
            sample['complete'] = True
            return sample
        except (OSError, ValueError) as exc:
            sample.update(complete=False, error=str(exc), errno=getattr(exc, 'errno', None))
            self.fail(f'cgroup {stage} read failed', exc)
            return None
        finally:
            sample['end_ns'] = time.monotonic_ns()

    def membership(self, pid, expected, snapshot):
        try:
            before = _parse_stat(Path(f'/proc/{pid}/stat').read_text())
            raw = Path(f'/proc/{pid}/cgroup').read_text().strip()
            after = _parse_stat(Path(f'/proc/{pid}/stat').read_text())
            wanted = '0::/' + str(self.path.relative_to('/sys/fs/cgroup'))
            entry = dict(pid=pid, starttime=before['starttime'], before=before, after=after,
                         cgroup_raw=raw, expected_cgroup=wanted, observation_ns=time.monotonic_ns())
            self.record.setdefault('membership_observations', []).append(entry)
            if (before['starttime'] != expected or after['starttime'] != expected or raw != wanted
                    or before['state'] not in ('S', 'R', 'D', 'I')
                    or after['state'] not in ('S', 'R', 'D', 'I')
                    or snapshot is None or pid not in snapshot['procs']):
                raise ValueError('worker identity/membership not proven')
            return True
        except (OSError, ValueError) as exc:
            self.fail('worker membership failure', exc)
            return False

    def launch(self, command, *, env, cwd, stdout, stderr, stdin=None, timeout=10):
        if self.record['errors']:
            raise ValueError('dedicated cgroup setup failed; no proc-only fallback')
        gate_read, gate_write = os.pipe()
        ready_read, ready_write = os.pipe()
        process = None
        try:
            process = subprocess.Popen([sys.executable, str(GATE), str(ready_write), str(gate_read), *command],
                env=env, cwd=cwd, stdout=stdout, stderr=stderr, stdin=stdin,
                start_new_session=True, pass_fds=(ready_write, gate_read))
            os.close(ready_write)
            ready_write = None
            os.close(gate_read)
            gate_read = None
            with selectors.DefaultSelector() as selector:
                selector.register(ready_read, selectors.EVENT_READ)
                if not selector.select(timeout) or os.read(ready_read, 1) != b'R':
                    raise ValueError('startup gate readiness failure')
            identity = _parse_stat(Path(f'/proc/{process.pid}/stat').read_text())
            self.record.update(worker_pid=process.pid, worker_starttime=identity['starttime'],
                               gate_ready_ns=time.monotonic_ns())
            (self.path/'cgroup.procs').write_text(str(process.pid))
            member = self.capture('placed_before_work')
            if not self.membership(process.pid, identity['starttime'], member):
                raise ValueError('startup membership verification failed')
            self.baseline = self.paired(process.pid, 'before_work')
            if self.record['errors'] or not self.baseline['proc']['complete']:
                raise ValueError('initial accounting unavailable; gate stays closed')
            self.record['membership_before_work'] = True
            self.record['release_ns'] = time.monotonic_ns()
            os.write(gate_write, b'G')
            self.record['release_sent_ns'] = time.monotonic_ns()
            return process
        except (OSError, ValueError) as exc:
            self.fail('launch barrier failed', exc)
            if process is not None:
                # Closing gate causes a normal failed startup; no workload release.
                os.close(gate_write)
                gate_write = None
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                self.record['startup_wait_returncode'] = process.returncode
            raise ValueError(str(exc)) from exc
        finally:
            for fd in (gate_read, gate_write, ready_read, ready_write):
                if fd is not None:
                    os.close(fd)

    def paired(self, pid, stage, read_proc=snapshot_tree):
        before = self.capture(stage+'_before_proc')
        proc = read_proc(pid)
        after = self.capture(stage+'_after_proc')
        pair = dict(before=before, proc=proc, after=after)
        self.record.setdefault('paired_observations', []).append(pair)
        expected = self.record.get('worker_starttime')
        if expected is not None:
            self.membership(pid, expected, after)
        if not proc.get('complete'):
            self.fail('incomplete paired /proc accounting')
        if any(p['pid'] != pid for p in proc.get('processes', [])):
            self.fail('unexpected observed descendant (per-process memory/lifecycle incomplete)')
        ledger = getattr(self, 'spawn_ledger', None)
        if ledger is not None:
            observed = self.record.setdefault('descendant_observations', [])
            observed.extend(proc.get('observed_descendants', []))
            for snap in (before, after):
                for member in snap['procs'] if snap else []:
                    if member != pid:
                        try:
                            observed.append(_parse_stat(Path(f'/proc/{member}/stat').read_text()))
                        except (OSError, ValueError):
                            self.fail('cgroup member identity unavailable')
        elif before and after and (set(before['procs']) != {pid} or set(after['procs']) != {pid}):
            self.fail('unexpected cgroup member')
        for p in proc.get('processes', []):
            if p['pid'] != pid:
                self.membership(p['pid'], p['starttime'], after)
        return pair

    def validate_spawns(self, drained=None):
        from perf.spawn import read_events, validate
        try:
            events = read_events(self.spawn_ledger)
            result = validate(events, root_pid=self.record['worker_pid'],
                root_starttime=self.record['worker_starttime'],
                cgroup='0::/' + str(self.path.relative_to('/sys/fs/cgroup')),
                observed=self.record.get('descendant_observations', []), drained=drained,
                sources=self.spawn_sources)
            self.record['spawn_accounting'] = result
            self.record['spawn_events'] = events
            for error in result['errors']:
                self.fail(error.removeprefix('STOP-7: '))
            return result['complete']
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.fail('spawn ledger missing/malformed', exc)
            return False

    def cross_check(self, final):
        try:
            expected = getattr(self, 'spawn_ledger', None) is not None
            if expected and not self.validate_spawns():
                raise ValueError('source-bound child lifecycle not proven')
            children = self.record.get('spawn_accounting', {}).get('children', [])
            child_cpu = [p['cpu_seconds'] for p in children] if expected else []
            result = compare(self.baseline, final, known_child_cpu_seconds=child_cpu)
            self.record['cross_check'] = result
            if not result['cpu']['compatible']:
                self.fail('CPU accounting contradiction exceeds frozen tick/bracket tolerance')
            if not result['io']['compatible']:
                self.fail('IO read accounting contradiction under zero-byte compatibility gate')
        except (ValueError, KeyError, TypeError) as exc:
            self.fail('malformed cross-check evidence', exc)

    def finish(self, process, evidence_path):
        self.record.update(wait_returncode=process.returncode if process else self.record.get('startup_wait_returncode'),
                           wait_observed_ns=time.monotonic_ns())
        final = self.capture('after_wait') if self.identity is not None else None
        drained = bool(final is not None and not final['procs'] and final['pids_current'] == 0
                       and final['events']['populated'] == 0)
        if self.record.get('release_ns') and 'cross_check' not in self.record:
            self.fail('final live cgroup/proc cross-check unavailable')
        self.record['drained'] = drained
        if getattr(self, 'spawn_ledger', None) is not None:
            self.validate_spawns(drained=drained)
        self.record['observed_io'] = None
        if final is not None:
            initial = self.record['snapshots'][0]
            if initial.get('complete'):
                devices = set(initial['io']) | set(final['io'])
                self.record['observed_io'] = dict(authority='cgroup v2 io.stat', policy=IO_POLICY,
                    start_stage=initial['stage'], end_stage=final['stage'],
                    start_ns=initial['start_ns'], end_ns=final['end_ns'],
                    scope='block IO attributed by kernel through after_wait; includes setup/shutdown',
                    eventual_writeback_complete=None, scanner_only=False,
                    per_device={dev:{key:final['io'].get(dev, {}).get(key, 0)-
                        initial['io'].get(dev, {}).get(key, 0)
                        for key in ('rbytes', 'wbytes', 'rios', 'wios')} for dev in sorted(devices)})
        if not drained:
            self.fail('non-empty cgroup after worker exit or final state unavailable')
        # Persist pre-cleanup counters, membership, wait and drain even when the
        # residual process must subsequently be killed to avoid leaking it.
        atomic_json(evidence_path, self.record)
        if self.identity is not None:
            cleanup = self.record['cleanup']
            cleanup.update(attempted=True, timestamp=dt.datetime.now(dt.timezone.utc).isoformat(),
                           start_ns=time.monotonic_ns())
            try:
                if self.path.stat().st_ino != self.identity:
                    raise ValueError('cleanup cgroup identity mismatch')
                if not drained:
                    cleanup['residual_action'] = 'cgroup.kill after persisted final evidence'
                    (self.path/'cgroup.kill').write_text('1')
                self.path.rmdir()
                cleanup['success'] = True
            except (OSError, ValueError) as exc:
                cleanup.update(error=str(exc), errno=getattr(exc, 'errno', None))
                self.fail('cgroup cleanup failed', exc)
            cleanup['end_ns'] = time.monotonic_ns()
        self.record['accounting_complete'] = not self.record['errors']
        atomic_json(evidence_path, self.record)
        return self.record


def compare(first, last, *, known_child_cpu_seconds=()):
    """Frozen no-child check: /proc tick resolution + actual read brackets.

Reads retain the zero-allowance compatibility gate. Task write_bytes count
dirtied pages, not block bios; write equality is diagnostic only (FIX2A policy
C). Cgroup writes are authoritative observed block IO, not all eventual
writeback or scanner-only IO. No empirical allowance or inferred scaling.
"""
    pairs = (first, last)
    previous = None
    for pair in pairs:
        if not pair['before'] or not pair['after'] or not pair['proc']['complete']:
            raise ValueError('incomplete cross-check boundary')
        if len(pair['proc']['processes']) != 1:
            raise ValueError('no-child compatibility check requires one root')
        for sample in (pair['before'], pair['after']):
            # Validate every raw vector and every boundary per device, not only
            # summed endpoints: activity on another disk cannot hide regression.
            for dev, fields in sample['io'].items():
                io_counters(dev+' '+ ' '.join(f'{k}={v}' for k, v in fields.items()))
            if previous is not None:
                for dev, fields in previous['io'].items():
                    for key, value in fields.items():
                        if sample['io'].get(dev, {}).get(key, 0) < value:
                            raise ValueError('per-device IO counter regression')
            previous = sample
    a, b = (pair['proc']['processes'][0] for pair in pairs)
    if (a['pid'], a['starttime']) != (b['pid'], b['starttime']):
        raise ValueError('cross-check root identity mismatch')
    def bounds(metric):
        def value(s):
            if metric == 'cpu':
                return s['cpu']['usage_usec']/1e6
            # A device with slaves is an accounting layer, not another disk.
            # Reject overlap rather than double count device-mapper stacks.
            devs = set(s['io'])
            for dev in devs:
                slave_dir = Path('/sys/dev/block')/dev/'slaves'
                if slave_dir.exists() and any(slave_dir.iterdir()):
                    raise ValueError('stacked IO devices require an explicit topology adapter')
            return sum(v.get(metric, 0) for v in s['io'].values())
        low = max(0, value(last['before'])-value(first['after']))
        high = value(last['after'])-value(first['before'])
        if high < low:
            raise ValueError('cross-check counter regression')
        return low, high
    cpu = b['cpu_seconds']-a['cpu_seconds']
    if cpu < 0:
        raise ValueError('proc CPU counter regression')
    if any(not isinstance(x, (int,float)) or not math.isfinite(x) or x < 0 for x in known_child_cpu_seconds):
        raise ValueError('invalid source-bound child CPU evidence')
    cpu += sum(known_child_cpu_seconds)
    low, high = bounds('cpu')
    # Two fields (utime, stime), two boundaries: difference error <2 ticks.
    tolerance = 2/os.sysconf('SC_CLK_TCK') + len(known_child_cpu_seconds)*2e-6
    result = dict(cpu=dict(proc_seconds=cpu, cgroup_lower_seconds=low, cgroup_upper_seconds=high,
                          tolerance_seconds=tolerance, compatible=low-tolerance <= cpu <= high+tolerance),
                  io=dict(policy=IO_POLICY, compatible=True, tolerance_bytes=0, counters={},
                          proc_fields='read_bytes/write_bytes; rchar/wchar excluded',
                          write_authority='cgroup io.stat wbytes, observed at recorded boundaries',
                          scope='read compatibility gate; task writes/cancellation diagnostic only; not eventual writeback'))
    result['cpu']['scope'] = 'root + matched source-bound wait4 CPU; unmatched reaped CPU excluded'
    result['cpu']['known_child_cpu_seconds'] = list(known_child_cpu_seconds)
    for proc_key, cg_key in (('read_bytes', 'rbytes'), ('write_bytes', 'wbytes')):
        delta = b[proc_key]-a[proc_key]
        if delta < 0:
            raise ValueError('proc IO counter regression')
        low, high = bounds(cg_key)
        ok = low <= delta <= high
        required = proc_key == 'read_bytes'
        result['io']['counters'][proc_key] = dict(proc_bytes=delta, cgroup_lower_bytes=low,
            cgroup_upper_bytes=high, byte_equal=ok, equality_required=required,
            compatible=ok if required else None,
            semantics='storage reads' if required else 'page-dirty task accounting vs block bios')
        if required:
            result['io']['compatible'] &= ok
    cancelled = b['cancelled_write_bytes']-a['cancelled_write_bytes']
    if cancelled < 0:
        raise ValueError('proc cancelled write counter regression')
    result['io']['cancelled_write_bytes'] = cancelled
    result['io']['proc_write_minus_cancelled_bytes'] = b['write_bytes']-a['write_bytes']-cancelled
    result['io']['normalization_applied'] = False
    return result
