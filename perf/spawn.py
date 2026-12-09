"""Frozen source-bound dependency spawn contract; no executable-only allowlist."""
import hashlib
import json
import math
from pathlib import Path

POLICY = 'PERF0-STARTUP-CHILD-FIX1-v1'
SOURCE = 'python-vlc/ctypes.util.find_library(vlc)/ldconfig'
FROZEN_SOURCES = {
    'util.py': 'ca7a95e1850500f469d2a1b45b908163ead044d1ac1f156d68b973972cd793d6',
    'vlc.py': '1aa1bf54f96ac3f335cafcf6672f6474590d6bcee5903b04eea81df828841fc9',
    'subprocess.py': '7fa4af83422024a19e64a80937f6c8094244c3397372a495b348dfbe44a5dd72',
}


def source_contract():
    import ctypes.util
    import importlib.util
    import subprocess
    vlc = importlib.util.find_spec('vlc')
    if vlc is None or not vlc.origin:
        raise ValueError('frozen python-vlc source unavailable')
    paths = [Path(ctypes.util.__file__).resolve(), Path(vlc.origin).resolve()]
    paths.append(Path(subprocess.__file__).resolve())
    result = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    if any(result[str(p)] != FROZEN_SOURCES[p.name] for p in paths):
        raise ValueError('installed spawn source differs from frozen contract')
    return result


def validate(events, *, root_pid, root_starttime, cgroup, observed=(), drained=None,
             sources=None):
    errors, children = [], []
    def fail(reason):
        errors.append('STOP-7: ' + reason)
    if not all(isinstance(event, dict) for event in events):
        raise ValueError('spawn ledger rows must be objects')
    starts, waits = {}, {}
    if not events or events[0].get('event') != 'installed':
        fail('spawn ledger installation missing')
    if sum(event.get('event') == 'installed' for event in events) != 1:
        fail('spawn ledger must contain exactly one installation')
    for event in events:
        if event.get('event') not in ('installed', 'spawn', 'reap', 'unsupported', 'error'):
            fail('unknown spawn ledger event')
        if (event.get('parent_pid'), event.get('parent_starttime')) != (root_pid, root_starttime):
            fail('spawn ledger wrong parent identity')
        if event.get('event') in ('unsupported', 'error'):
            fail('unaccounted process API or instrumentation error')
        if event.get('event') == 'installed' and event.get('sources') != sources:
            fail('ledger installed source contract mismatch')
        if event.get('event') == 'spawn':
            key = event.get('id')
            if key in starts:
                fail('duplicate spawn event')
            starts[key] = event
        elif event.get('event') == 'reap':
            key = event.get('id')
            if key not in starts:
                fail('reap precedes spawn event')
            if key in waits:
                fail('duplicate reap event')
            waits[key] = event
    identities = set()
    for key, event in starts.items():
        child, wait = event.get('child') or {}, waits.get(key)
        identity = (child.get('pid'), child.get('starttime'))
        if None in identity or identity in identities:
            fail('missing/duplicate child PID/starttime')
        identities.add(identity)
        argv = event.get('argv', [])
        paths = list(sources or {})
        frames = event.get('source_frames', [])
        required_frames = [] if len(paths) < 2 else [
            (paths[0], '_findSoname_ldconfig', 'vlc'),
            (paths[0], 'find_library', 'vlc'),
            (paths[1], 'find_lib', None)]
        actual_frames = [(f.get('file'), f.get('function'), f.get('library_name')) for f in frames]
        if (event.get('source') != SOURCE or event.get('sources') != sources
                or not required_frames or actual_frames != required_frames
                or event.get('executable') != str(Path('/usr/bin/ldconfig').resolve())
                or len(argv) != 2 or argv[1] != '-p'
                or str(Path(argv[0]).resolve()) != str(Path('/usr/bin/ldconfig').resolve())
                or event.get('requested_executable') != argv[0]
                or not event.get('exec_success')):
            fail('unexpected source/executable/argv spawn identity')
        if (child.get('ppid') != root_pid or child.get('cgroup') != cgroup
                or event.get('parent_cgroup') != cgroup):
            fail('child containment not proven at spawn')
        if not wait:
            fail('missing child wait/reap evidence')
        else:
            end = wait.get('child') or {}
            if ((end.get('pid'), end.get('starttime')) != identity
                    or end.get('ppid') != root_pid or end.get('cgroup') != cgroup
                    or wait.get('parent_cgroup') != cgroup):
                fail('child identity/containment lost before reap')
            if not (event.get('spawn_ns', 0) <= event.get('observed_ns', 0)
                    <= wait.get('observed_ns', 0) <= wait.get('reaped_ns', 0)):
                fail('spawn-before-reap lifecycle order missing')
            if wait.get('returncode') != 0 or wait.get('wait_status') != 0:
                fail('child nonzero/signal termination')
            cpu = wait.get('cpu_seconds')
            if wait.get('wait_api') != 'wait4' or not isinstance(cpu, (int,float)) or not math.isfinite(cpu) or cpu < 0:
                fail('matched child wait4 CPU evidence unavailable')
        children.append(dict(pid=identity[0], starttime=identity[1], pss_bytes=None,
                             pss='UNKNOWN', cpu_seconds=wait.get('cpu_seconds') if wait else None, io_bytes=None,
                             individual_cpu='direct wait4 observation' if wait else 'UNKNOWN',
                             individual_io='UNKNOWN unless directly observed'))
    if waits.keys() - starts.keys():
        fail('reap without spawn event')
    for item in observed:
        if (item.get('pid'), item.get('starttime')) not in identities:
            fail('UNKNOWN DESCENDANT without matching spawn ledger')
    if drained is False:
        fail('workload cgroup not drained after root exit')
    return dict(policy=POLICY, complete=not errors, errors=list(dict.fromkeys(errors)),
                count=len(starts), children=children, observed_count=len({
                    (x.get('pid'), x.get('starttime')) for x in children}),
                independent_snapshot_count=len({(x.get('pid'), x.get('starttime')) for x in observed}),
                memory_scope='root process PSS at defined final live boundary; tree peak unavailable')


def read_events(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]
