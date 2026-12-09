"""Load detailed instrumentation only at the first natural process API call."""
import os

def install(fd, parent):
    import sys
    sys.path.insert(0, os.environ['PERF0_LEDGER_ROOT'])
    import json
    import subprocess
    import threading
    import time
    from pathlib import Path
    from perf.collectors import _parse_stat
    from perf.spawn import SOURCE, source_contract

    _fd = fd
    _parent = parent
    _sources = source_contract()
    _pending = {}
    _local = threading.local()
    _next = 0

    def group(pid):
        return Path(f'/proc/{pid}/cgroup').read_text().strip()

    def child(pid):
        a = _parse_stat(Path(f'/proc/{pid}/stat').read_text())
        cg = group(pid)
        b = _parse_stat(Path(f'/proc/{pid}/stat').read_text())
        if (a['pid'], a['starttime'], a['ppid']) != (b['pid'], b['starttime'], b['ppid']):
            raise ValueError('child identity changed')
        return dict(pid=pid, starttime=a['starttime'], ppid=a['ppid'], cgroup=cg,
                    state_before=a['state'], state_after=b['state'])

    def emit(event, **fields):
        row = dict(event=event, parent_pid=os.getpid(), parent_starttime=_parent['starttime'], **fields)
        data = (json.dumps(row, ensure_ascii=False)+'\n').encode()
        if os.write(_fd, data) != len(data):
            raise OSError('short spawn ledger write')

    def spawn_identity(args, kwargs):
        argv = args[0] if args else kwargs.get('args')
        if not isinstance(argv, (list, tuple)):
            argv = [argv]
        argv = [os.fsdecode(x) for x in argv]
        requested = os.fsdecode(kwargs.get('executable') or argv[0])
        frames = []
        frame = sys._getframe(2)
        while frame:
            filename, function = frame.f_code.co_filename, frame.f_code.co_name
            if function in ('find_lib', 'find_library', '_findSoname_ldconfig'):
                filename = str(Path(filename).resolve())
                if filename in _sources:
                    frames.append(dict(file=filename, function=function, library_name=frame.f_locals.get('name')))
            frame = frame.f_back
        ctypes_path, vlc_path = list(_sources)[:2]
        bound = (any(f['file'] == ctypes_path and f['function'] == 'find_library' and f['library_name'] == 'vlc' for f in frames)
                 and any(f['file'] == ctypes_path and f['function'] == '_findSoname_ldconfig' and f['library_name'] == 'vlc' for f in frames)
                 and any(f['file'] == vlc_path and f['function'] == 'find_lib' for f in frames)
                 and len(args) <= 1 and not kwargs.get('shell'))
        return dict(requested_executable=requested, executable=str(Path(requested).resolve()),
                    argv=argv, source=SOURCE if bound else 'UNKNOWN', sources=_sources,
                    source_frames=frames)

    _init = subprocess.Popen.__init__
    _wait4 = os.wait4

    def init(self, *args, **kwargs):
        nonlocal _next
        _next += 1
        record = dict(id=_next, spawn_ns=time.monotonic_ns(), parent_cgroup=group(os.getpid()))
        _local.active = record
        try:
            record.update(spawn_identity(args, kwargs))
            _init(self, *args, **kwargs)
            record.update(child=child(self.pid), observed_ns=time.monotonic_ns(), exec_success=True)
            _pending[self.pid] = record
            emit('spawn', **record)
        except BaseException as exc:
            emit('error', detail=type(exc).__name__, id=record['id'])
            raise
        finally:
            _local.active = None

    def waitpid(pid, flags):
        record = _pending.get(pid)
        evidence = None
        if record:
            try:
                evidence = child(pid)
            except (OSError, ValueError):
                pass
        observed = time.monotonic_ns()
        waited_pid, status, usage = _wait4(pid, flags)
        result = (waited_pid, status)
        if result[0]:
            record = _pending.pop(result[0], None)
            if record:
                emit('reap', id=record['id'], child=evidence, observed_ns=observed,
                     reaped_ns=time.monotonic_ns(), parent_cgroup=group(os.getpid()),
                     wait_status=result[1], returncode=os.waitstatus_to_exitcode(result[1]),
                     wait_api='wait4', cpu_seconds=usage.ru_utime+usage.ru_stime,
                     rusage=dict(user_seconds=usage.ru_utime, system_seconds=usage.ru_stime))
            else:
                emit('unsupported', api='waitpid without spawn')
        return result

    def process_api(name, original):
        def call(*args, **kwargs):
            if getattr(_local, 'active', None) is None:
                emit('unsupported', api=name)
            return original(*args, **kwargs)
        return call

    for name in ('fork', 'forkpty', 'posix_spawn', 'posix_spawnp', 'execv', 'execve',
                 'execl', 'execle', 'execlp', 'execlpe', 'execvp', 'execvpe'):
        if hasattr(os, name):
            setattr(os, name, process_api('os.'+name, getattr(os, name)))
    subprocess.Popen.__init__ = init
    os.waitpid = waitpid
    subprocess._del_safe.waitpid = staticmethod(waitpid)
