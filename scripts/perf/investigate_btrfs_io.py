#!/usr/bin/env python3
"""FIX2A disposable accounting investigation. Never a product sample.

No mount/property changes, global sync or cache drop. Pipes define every
boundary. Per-file fsync is diagnostic only. All original kernel text retained.
"""
import argparse
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from perf.cgroup import WorkloadCgroup, integers
from perf.evidence import command, provenance
from perf.terminal import atomic_json

SIZE = 8 * 1024 * 1024


def receive(process):
    data = b''
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while not data.endswith(b'\n'):
            if not selector.select(30):
                raise RuntimeError('diagnostic boundary timeout')
            char = os.read(process.stdout.fileno(), 1)
            if not char:
                raise RuntimeError('worker exited: ' + process.stderr.read().decode())
            data += char
    return json.loads(data)


def send(process, value):
    process.stdin.write(value)
    process.stdin.flush()


def capture(group, process, stage):
    before = group.capture(stage+'_before')
    raw = Path(f'/proc/{process.pid}/io').read_text()
    after = group.capture(stage+'_after')
    return dict(stage=stage, before=before, after=after, proc_raw=raw,
                proc=integers(raw.replace(':', '')), monotonic_ns=time.monotonic_ns())


def allocation(path):
    return dict(logical_size=path.stat().st_size, st_blocks_bytes=path.stat().st_blocks*512,
                compsize=command(['compsize', '-b', str(path)]),
                flags=command(['lsattr', str(path)]),
                fiemap=command(['filefrag', '-v', str(path)]),
                compression_property=command(['btrfs', 'property', 'get', str(path), 'compression']))


def worker(path, content, chunk, cancel, read_case, child):
    # Payload generated before READY; child uses fork and inherited FD/buffer,
    # without interpreter startup or deliberately added CPU work.
    return f'''
import os, sys, json, random, mmap
from pathlib import Path
path = {str(path)!r}
content = {content!r}
payload = b'A' * {SIZE} if content == 'compressible' else random.Random(20261027).randbytes({SIZE})
fd = os.open(path, os.O_RDONLY | os.O_DIRECT) if {read_case!r} else os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
buffer = mmap.mmap(-1, 1024*1024) if {read_case!r} else None
def report(stage, **extra):
    print(json.dumps(dict(stage=stage, own_proc_raw=Path('/proc/self/io').read_text(),
        file_logical_size=os.fstat(fd).st_size if fd is not None else None,
        file_exists=os.path.exists(path), **extra)), flush=True)
def wait():
    assert sys.stdin.buffer.read(1)
report('READY')
wait()
actual = 0
child_pid = None
if {read_case!r} and {child!r}:
    child_pid = os.fork()
    if child_pid == 0:
        for _ in range(4):
            assert os.readv(fd, [buffer]) == len(buffer)
        os._exit(0)
    assert os.waitpid(child_pid, 0)[1] == 0
    actual = 4*1024*1024
elif {read_case!r}:
    for _ in range(4):
        actual += os.readv(fd, [buffer])
else:
    for offset in range(0, len(payload), {chunk}):
        block = memoryview(payload)[offset:offset+{chunk}]
        while block:
            written = os.write(fd, block)
            actual += written
            block = block[written:]
report('WROTE', actual_syscall_bytes=actual, child_pid=child_pid)
wait()
if {cancel!r} == 'truncate':
    os.ftruncate(fd, 0)
elif {cancel!r} == 'delete':
    os.unlink(path)
    os.close(fd)
    fd = None
report('TERMINAL')
action = sys.stdin.buffer.read(1)
if action == b'F':
    if fd is not None:
        os.fsync(fd)
    report('FSYNC')
    wait()
if fd is not None:
    os.close(fd)
'''


def run_case(directory, name, content='compressible', chunk=SIZE, cancel=None,
             fsync=True, read_target=None, child=True):
    if (directory/(name+'.json')).exists():
        raise FileExistsError('retained diagnostic evidence must not be overwritten')
    path = read_target or directory/(name+'.bin')
    group = WorkloadCgroup()
    record = dict(name=name, diagnostic_only=True, certification_sample=False,
                  content=content, chunk=chunk, cancel=cancel, fsync_before_exit=fsync,
                  observations=[], worker_reports=[], provenance=provenance())
    process = None
    try:
        process = group.launch([sys.executable, '-u', '-c', worker(path, content, chunk, cancel, bool(read_target), child)],
            env=os.environ.copy(), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.PIPE)
        report = receive(process)
        assert report['stage'] == 'READY'
        record['worker_reports'].append(report)
        record['observations'].append(capture(group, process, 'ready'))
        send(process, b'W')
        report = receive(process)
        assert report['stage'] == 'WROTE'
        record['worker_reports'].append(report)
        record['observations'].append(capture(group, process, 'immediate_after_io'))
        if report['child_pid']:
            record['child'] = dict(pid=report['child_pid'], reaped=True,
                absent_from_proc=not Path(f"/proc/{report['child_pid']}").exists(),
                pss_bytes=None, uss_bytes=None, context_switches=None)
        send(process, b'T')
        record['worker_reports'].append(receive(process))
        record['observations'].append(capture(group, process, 'terminal'))
        if fsync:
            send(process, b'F')
            record['worker_reports'].append(receive(process))
            record['observations'].append(capture(group, process, 'diagnostic_fsync'))
        send(process, b'X')
        assert process.wait(timeout=30) == 0
        record['after_exit'] = group.capture('diagnostic_after_exit')
        if path.exists():
            # Retain the original cgroup while the inode's writeback is flushed,
            # even when the worker has exited. Never call system-wide sync.
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            record['after_external_fsync'] = group.capture('diagnostic_external_fsync')
            record['allocation'] = allocation(path)
        # This independent investigation does NOT call the old comparator or
        # assert product validity. finish() still retains lifecycle/read errors.
        group.record['cross_check'] = dict(diagnostic_only=True, product_policy_evaluated=False)
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()
        record['cgroup'] = group.finish(process, directory/(name+'-cgroup.json'))
        atomic_json(directory/(name+'.json'), record)
    print(name, 'saved', flush=True)
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT/'perf/results/perf0-cgroup-fix2a-investigation/matrix')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    # Same mount and unmodified directory semantics as benchmark private copies.
    scratch = ROOT/'perf/work'/args.output.name
    scratch.mkdir(exist_ok=False)
    atomic_json(args.output/'host.json', dict(provenance=provenance(),
        page_size=os.sysconf('SC_PAGESIZE'), statvfs=list(os.statvfs(scratch)),
        commands=[command(x) for x in [
            ['uname', '-a'], ['findmnt', '-T', str(scratch), '-J'],
            ['lsblk', '-J', '-o', 'NAME,MAJ:MIN,TYPE,FSTYPE,PKNAME,MOUNTPOINTS,LOG-SEC,PHY-SEC'],
            ['stat', '-f', str(scratch)], ['lsattr', '-d', str(scratch), str(ROOT/'perf/work/datasets/DS-1000')],
            ['btrfs', 'filesystem', 'show', str(scratch)],
            ['btrfs', 'property', 'get', str(scratch), 'compression']]],
        btrfs_sysfs={str(p):p.read_text() for p in Path('/sys/fs/btrfs').glob('*/sectorsize')},
        device_mapping={str(p):str(p.resolve()) for p in Path('/sys/fs/btrfs').glob('*/devices/*')}))
    try:
        for repeat in range(3):
            for content in ('compressible', 'random'):
                run_case(args.output, f'{content}-fsync-{repeat}', content=content)
        run_case(args.output, 'small-buffered', chunk=257, fsync=False)
        run_case(args.output, 'large-buffered', content='random', fsync=False)
        run_case(args.output, 'truncate', cancel='truncate')
        run_case(args.output, 'delete', cancel='delete')
        # Read positive control: use the existing diagnostic-only NOCOW scratch
        # fixture. This never changes compression on any benchmark file.
        import importlib.util
        spec = importlib.util.spec_from_file_location('fixture', ROOT/'tests/test_perf0_cgroup.py')
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        target = fixture.scratch(scratch)
        try:
            run_case(args.output, 'pure-io-child', content='random', fsync=False, read_target=target)
        finally:
            target.unlink(missing_ok=True)
    finally:
        # Data files kept beside raw evidence for read-only allocation analysis.
        # Worker file paths reside in output (same filesystem); scratch is empty.
        scratch.rmdir()


if __name__ == '__main__':
    main()
