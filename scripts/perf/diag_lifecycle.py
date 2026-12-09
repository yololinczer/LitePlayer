#!/usr/bin/env python3
"""DIAG1 only: non-root ptrace lifecycle events; no syscall stepping or polling.

Attach while the benchmark gate is closed. The tracer remains outside the
workload cgroup. Times are event-observation times while tracees are stopped,
not exact kernel event times. Every stop adds latency; never certify timings.
"""
import argparse
import ctypes
import errno
import json
import os
from pathlib import Path
import signal
import time

PTRACE_CONT = 7
PTRACE_GETEVENTMSG = 0x4201
PTRACE_SEIZE = 0x4206
OPTIONS = 2 | 4 | 8 | 16 | 64  # TRACEFORK/VFORK/CLONE/EXEC/EXIT
EVENTS = {1: 'fork', 2: 'vfork', 3: 'clone', 4: 'exec', 6: 'exit_stop', 128: 'initial_stop'}


def observe(pid, memory=False):
    base = Path('/proc')/str(pid)
    row = dict(pid=pid, read_start_ns=time.monotonic_ns(), errors={})
    for name in ('stat', 'status', 'cmdline', 'cgroup', 'io') + (('smaps_rollup',) if memory else ()):
        try:
            raw = (base/name).read_bytes()
            row[name] = raw.decode(errors='replace') if name != 'cmdline' else raw.rstrip(b'\0').decode(errors='replace').split('\0')
        except OSError as exc:
            row['errors'][name] = str(exc)
    try:
        row['exe'] = os.readlink(base/'exe')
    except OSError as exc:
        row['errors']['exe'] = str(exc)
    if 'stat' in row:
        raw = row['stat']; end = raw.rfind(')'); fields = raw[end+2:].split()
        row.update(comm=raw[raw.find('(')+1:end], state=fields[0], ppid=int(fields[1]),
                   starttime=int(fields[19]), utime_ticks=int(fields[11]), stime_ticks=int(fields[12]))
    if 'status' in row:
        row['tgid'] = int(next(x.split()[1] for x in row['status'].splitlines() if x.startswith('Tgid:')))
    row['read_end_ns'] = time.monotonic_ns()
    return row


def trace(pid, output):
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ptrace.restype = ctypes.c_long
    def ptrace(request, target, data=0):
        value = libc.ptrace(ctypes.c_uint(request), ctypes.c_uint(target), None,
                            ctypes.c_void_p(data) if isinstance(data, int) else data)
        if value == -1:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return value
    start_cpu = time.process_time_ns()
    stops = 0
    handler_ns = 0
    with Path(output).open('x') as stream:
        def emit(row):
            stream.write(json.dumps(dict(diagnostic_only=True, **row), ensure_ascii=False)+'\n')
            stream.flush()
        ptrace(PTRACE_SEIZE, pid, OPTIONS)
        emit(dict(event='attached', observed_ns=time.monotonic_ns(), root=observe(pid),
                  tracer=observe(os.getpid()), options=OPTIONS))
        print('READY', flush=True)
        while True:
            try:
                target, status, usage = os.wait4(-1, 0x40000000)  # __WALL: also traced threads
            except ChildProcessError:
                break
            observed = time.monotonic_ns()
            if os.WIFEXITED(status) or os.WIFSIGNALED(status):
                emit(dict(event='wait_exit', pid=target, observed_ns=observed, status=status,
                          returncode=os.waitstatus_to_exitcode(status),
                          rusage=dict(user_seconds=usage.ru_utime, system_seconds=usage.ru_stime,
                                      maxrss_kib=usage.ru_maxrss, inblock=usage.ru_inblock, oublock=usage.ru_oublock)))
                continue
            event = status >> 16
            sig = os.WSTOPSIG(status)
            msg = ctypes.c_ulong()
            if event in (1, 2, 3, 4, 6):
                ptrace(PTRACE_GETEVENTMSG, target, ctypes.byref(msg))
            row = dict(event=EVENTS.get(event, 'signal_stop'), pid=target,
                       observed_ns=observed, status=status, signal=sig, event_message=msg.value)
            if event in (1, 2, 3):
                row['parent'] = observe(target)
                row['child_pid'] = msg.value
                row['child'] = observe(msg.value)
            elif event in (4, 6):
                row['process'] = observe(target, memory=True)
            # Record only time spent in the handler. Kernel-to-handler scheduling
            # delay and tracer attachment are additional unmeasured perturbation.
            try:
                ptrace(PTRACE_CONT, target, 0 if event or sig == signal.SIGSTOP else sig)
            except OSError as exc:
                # A sibling's exit_group can remove a traced thread between
                # wait notification and CONT. Preserve that gap, then drain the
                # remaining wait statuses. Never discard already read evidence.
                row['resume_error'] = dict(errno=exc.errno, message=str(exc))
                emit(row)
                if exc.errno != errno.ESRCH:
                    raise
                continue
            row['resume_ns'] = time.monotonic_ns()
            handler_ns += row['resume_ns']-observed
            stops += 1
            emit(row)
        emit(dict(event='tracer_complete', observed_ns=time.monotonic_ns(), stops=stops,
                  handler_ns=handler_ns, tracer_cpu_ns=time.process_time_ns()-start_cpu,
                  timing_certification=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attach', type=int, required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    trace(args.attach, args.output)
