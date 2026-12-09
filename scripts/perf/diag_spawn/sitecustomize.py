"""Opt-in DIAG1 source attribution. Never imported by ordinary startup."""
import os

if os.environ.get('PERF0_SPAWN_DIAG_LOG'):
    import json
    import subprocess
    import sys
    import time

    _fd = os.open(os.environ['PERF0_SPAWN_DIAG_LOG'], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    _spent = 0

    def emit(event, **values):
        global _spent
        start = time.monotonic_ns()
        row = dict(event=event, observed_ns=start, pid=os.getpid(), ppid=os.getppid(),
                   diagnostic_only=True, **values)
        os.write(_fd, (json.dumps(row, ensure_ascii=False, default=str)+'\n').encode())
        _spent += time.monotonic_ns()-start

    def audit(event, args):
        if event not in ('subprocess.Popen', 'os.fork', 'os.posix_spawn', 'os.exec'):
            return
        frames = []
        frame = sys._getframe(1)
        while frame:
            frames.append(dict(file=frame.f_code.co_filename, line=frame.f_lineno,
                               function=frame.f_code.co_name,
                               library_name=frame.f_locals.get('name')
                               if frame.f_code.co_name in ('find_library', '_findSoname_ldconfig') else None))
            frame = frame.f_back
        # No environment values are retained.
        emit('python_audit', api=event, executable=args[0] if args else None,
             argv=args[1] if len(args)>1 else None, stack=frames)

    _init = subprocess.Popen.__init__
    _wait = subprocess.Popen._try_wait

    def init(self, *args, **kwargs):
        start = time.monotonic_ns()
        _init(self, *args, **kwargs)
        emit('popen_return', child_pid=self.pid, argv=self.args, call_start_ns=start,
             fork_exec_timestamp=None, note='Popen bounds, not exact fork/exec timestamps')

    def wait(self, flags):
        result = _wait(self, flags)
        if result[0]:
            emit('waitpid_return', child_pid=result[0], wait_status=result[1],
                 returncode=os.waitstatus_to_exitcode(result[1]))
        return result

    sys.addaudithook(audit)
    subprocess.Popen.__init__ = init
    subprocess.Popen._try_wait = wait
    emit('instrumentation_installed')
