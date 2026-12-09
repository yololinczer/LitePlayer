"""PERF0 backend terminal boundary. This is measurement infrastructure only.

ACK protects a live capture, not arbitrary descendant lifetime accounting.
No missing counter is reconstructed, and clean exit is a separate assertion.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import selectors
import sys
import time

from perf.collectors import _METRICS, _parse_stat, process_details, tree_delta

PROTOCOL = 'PERF0-terminal-v1'


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    temporary.replace(path)


def publish_terminal(config, result):
    """Publish after timing, then wait for an identity-bound ACK with a deadline."""
    handshake = config.get('terminal_handshake')
    if not handshake:  # Standalone functional worker invocations, not PERF0 runs.
        atomic_json(config['output'], result)
        return 0 if result['status'] == 'DONE' else 1
    identity = _parse_stat(Path('/proc/self/stat').read_text())
    ready = dict(protocol=PROTOCOL, state='TERMINAL_READY', token=handshake['token'],
                 pid=os.getpid(), ppid=os.getppid(), starttime=identity['starttime'],
                 ready_ns=time.monotonic_ns())
    result['terminal'] = ready
    atomic_json(config['output'], result)
    receipt = dict(protocol=PROTOCOL, pid=ready['pid'], starttime=ready['starttime'],
                   token=ready['token'], ready_ns=ready['ready_ns'], ack_received_ns=None)
    deadline = time.monotonic() + handshake['ack_timeout_seconds']
    data = b''
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(sys.stdin.buffer, selectors.EVENT_READ)
            while b'\n' not in data:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(timeout=max(0, remaining)):
                    raise TimeoutError('collector ACK timed out')
                chunk = os.read(sys.stdin.fileno(), 4096)
                if not chunk:
                    raise ValueError('collector closed ACK channel before ACK')
                data += chunk
                if len(data) > 4096:
                    raise ValueError('oversized ACK')
        ack = json.loads(data.decode())
        if not isinstance(ack, dict):
            raise ValueError('ACK must be an object')
        if any(ack.get(k) != ready[k] for k in ('protocol', 'token', 'pid', 'starttime')):
            raise ValueError('ACK identity/token mismatch')
        if ack.get('state') != 'ACK':
            raise ValueError('invalid ACK state')
        receipt.update(outcome='ACKNOWLEDGED', ack_received_ns=time.monotonic_ns(),
                       collector_ack_ns=ack['ack_ns'])
        code = 0 if result['status'] == 'DONE' else 1
    except (OSError, ValueError, KeyError, TimeoutError) as exc:
        receipt.update(outcome='ACK_TIMEOUT' if isinstance(exc, TimeoutError) else 'ACK_FAILED',
                       error=f'{type(exc).__name__}: {exc}')
        code = 70
    receipt['receipt_ns'] = time.monotonic_ns()
    atomic_json(handshake['receipt'], receipt)
    return code


class TerminalAccounting:
    """Fail-closed checks and retained lifecycle evidence for one backend root."""

    def __init__(self, process, command, handshake):
        self.process = process
        self.handshake = handshake
        self.record = dict(protocol=PROTOCOL, pid=process.pid,
                           requested_executable=command[0], requested_cmdline=command,
                           first_observation=process_details(process.pid),
                           final_live_observation=None, terminal_ready_ns=None, ack_ns=None,
                           exit_timestamp_ns=None, wait_observed_ns=None, returncode=None,
                           signal=None, normal_exit=False, wait_timeout=False,
                           cleanup_actions=[], clean_observed_exit=False,
                           accounting_complete=False, final_capture_complete=False,
                           accounting_scope='observed tree through final live capture, including pre-capture terminal wait; post-capture ACK/shutdown tail unavailable',
                           child_accounting=dict(observed_descendants=[], independent_cross_check=False,
                               requirement='cgroup accounting cross-check or demonstrated no-child workload remains required'),
                           errors=[])
        self.command = command
        self.previous = None
        self.expected = self.record['first_observation'].get('identity')
        if self.expected is None:
            self.fail('initial root identity unavailable')

    def fail(self, reason):
        message = 'STOP-7: ' + reason
        if message not in self.record['errors']:
            self.record['errors'].append(message)

    def same(self, identity):
        return (self.expected is not None and identity is not None
                and (identity.get('pid'), identity.get('starttime')) ==
                    (self.process.pid, self.expected['starttime']))

    def note_ready(self, probe):
        ready = probe.get('terminal')
        self.record['terminal_ready'] = ready
        self.record['terminal_ready_ns'] = ready.get('ready_ns') if isinstance(ready, dict) else None

    def observe(self, snapshot):
        if self.previous is not None and self.previous['monotonic_ns'] != snapshot['monotonic_ns']:
            try:
                if tree_delta(self.previous, snapshot)['incomplete_accounting']:
                    self.fail('process tree lifecycle or counters incomplete')
            except ValueError as exc:
                self.fail(str(exc))
        self.previous = snapshot
        if not snapshot.get('complete'):
            self.fail('incomplete live snapshot: ' + '; '.join(snapshot.get('errors', [])))
        if snapshot.get('root_pid') != self.process.pid:
            self.fail('snapshot root PID mismatch')
        root = next((p for p in snapshot['processes'] if p['pid'] == self.process.pid), None)
        if not self.same(root) or not self.same((root or {}).get('identity_after')):
            self.fail('root PID/starttime mismatch or identity lost during metric read')
        if root:
            if root.get('state') not in ('R', 'S', 'D', 'I') or root.get('identity_after', {}).get('state') not in ('R', 'S', 'D', 'I'):
                self.fail('root not live/runnable during capture')
            if any(root.get(field) is None for field in _METRICS):
                self.fail('mandatory live resource field unavailable')
        children = [dict(pid=p['pid'], ppid=p['ppid'], starttime=p['starttime'])
                    for p in snapshot['processes'] if p['pid'] != self.process.pid]
        if children:
            self.record['child_accounting']['observed_descendants'].extend(children)
            self.fail('unexpected backend descendant; independent accounting required')
        self.record['child_accounting']['observed_descendants'].extend(
            snapshot.get('observed_descendants', []) if snapshot.get('memory_scope') == 'root process only' else [])

    def acknowledge(self, probe, snapshot):
        """Only a complete snapshot taken after READY can authorize ACK."""
        self.note_ready(probe)
        self.observe(snapshot)
        ready = probe.get('terminal', {})
        if not isinstance(ready, dict):
            self.fail('terminal READY must be an object')
            return False
        self.record['terminal_ready_ns'] = ready.get('ready_ns')
        if (ready.get('protocol') != PROTOCOL or ready.get('state') != 'TERMINAL_READY'
                or ready.get('token') != self.handshake['token'] or not self.same(ready)
                or not isinstance(ready.get('ready_ns'), int)
                or ready['ready_ns'] > snapshot['monotonic_ns']):
            self.fail('terminal READY missing, late, or identity/token mismatch')
        details = process_details(self.process.pid)
        self.record['terminal_identity_observation'] = details
        if (details['errors'] or not self.same(details['identity']) or not self.same(details['identity_after'])
                or details['identity_after']['state'] not in ('R', 'S', 'D', 'I')):
            self.fail('terminal observed identity/command unreadable or not live')
        if (details.get('executable') != str(Path(self.command[0]).resolve())
                or details.get('cmdline') != self.command):
            self.fail('observed executable/cmdline differs from requested worker')
        if self.process.poll() is not None:
            self.fail('worker exited before ACK')
        if self.record['errors']:
            return False
        self.record['final_live_observation'] = snapshot
        self.record['final_capture_complete'] = True
        self.record['ack_ns'] = time.monotonic_ns()
        ack = dict(protocol=PROTOCOL, state='ACK', token=self.handshake['token'],
                   pid=self.process.pid, starttime=self.expected['starttime'], ack_ns=self.record['ack_ns'])
        self.process.stdin.write((json.dumps(ack) + '\n').encode())
        self.process.stdin.flush()
        self.process.stdin.close()
        self.record['ack_sent_ns'] = time.monotonic_ns()
        return True

    def finish(self):
        """Called after wait/cleanup, retaining exit independently of accounting."""
        code = self.process.returncode
        self.record.update(returncode=code, wait_observed_ns=self.record['wait_observed_ns'] or time.monotonic_ns(),
                           signal=-code if code is not None and code < 0 else None,
                           normal_exit=code is not None and code >= 0)
        self.record['clean_observed_exit'] = (code == 0 and not self.record['wait_timeout']
                                             and not self.record['cleanup_actions'])
        if not self.record['clean_observed_exit']:
            self.fail('worker exit was nonzero, signalled, timed out, or forced')
        try:
            receipt = json.loads(Path(self.handshake['receipt']).read_text())
            self.record['worker_receipt'] = receipt
            if not isinstance(receipt, dict):
                raise ValueError('worker ACK receipt must be an object')
            if (receipt.get('outcome') != 'ACKNOWLEDGED' or not self.same(receipt)
                    or receipt.get('protocol') != PROTOCOL
                    or receipt.get('token') != self.handshake['token']
                    or receipt.get('ready_ns') != self.record['terminal_ready_ns']
                    or self.record['ack_ns'] is None or receipt.get('collector_ack_ns') != self.record['ack_ns']
                    or not isinstance(receipt.get('ack_received_ns'), int)
                    or receipt['ack_received_ns'] < self.record['ack_ns']):
                self.fail('worker ACK receipt missing or invalid')
        except (OSError, ValueError) as exc:
            self.record['worker_receipt'] = None
            self.fail(f'worker ACK receipt unavailable: {exc}')
        if not self.record['final_capture_complete'] or self.record['ack_ns'] is None:
            self.fail('no acknowledged complete final live snapshot')
        self.record['accounting_complete'] = not self.record['errors']
        return self.record
