"""Minimal bootstrap: defer detailed imports until a natural process call."""
import os
import sys

if os.environ.get('PERF0_SPAWN_LEDGER') and not sys.argv[0].endswith('/cgroup_gate.py'):
    import builtins

    _fd = os.open(os.environ['PERF0_SPAWN_LEDGER'], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open('/proc/self/stat') as _stat_file:
        _starttime = int(_stat_file.read().rsplit(')', 1)[1].split()[19])
    # Sources are verified by the runner; defer JSON and all detailed imports.
    _marker = ('{"event":"installed","parent_pid":%d,"parent_starttime":%d,"sources":'
               % (os.getpid(), _starttime)).encode() + os.environ['PERF0_LEDGER_SOURCES'].encode() + b'}\n'
    if os.write(_fd, _marker) != len(_marker):
        raise OSError('short installation marker write')
    _original_import = builtins.__import__
    _original_apis = {name: getattr(os, name) for name in (
        'fork', 'forkpty', 'posix_spawn', 'posix_spawnp', 'execv', 'execve',
        'execl', 'execle', 'execlp', 'execlpe', 'execvp', 'execvpe') if hasattr(os, name)}
    _module = None
    _lock = None
    _installed = False

    def patch(module):
        global _module, _lock
        if _module is not None:
            return
        _module = module
        _lock = module.threading.RLock()
        original = module.Popen.__init__

        def lazy_init(self, *args, **kwargs):
            initialize()
            return module.Popen.__init__(self, *args, **kwargs)

        module.Popen.__init__ = lazy_init
        module._perf0_original_init = original
        builtins.__import__ = _original_import

    def importing(*args, **kwargs):
        result = _original_import(*args, **kwargs)
        module = sys.modules.get('subprocess')
        if module is not None and hasattr(module, 'Popen'):
            patch(module)
        return result

    def initialize():
        global _installed
        if _module is None:
            module = _original_import('subprocess')
            patch(module)
        with _lock:
            if not _installed:
                _module.Popen.__init__ = _module._perf0_original_init
                for name, original in _original_apis.items():
                    setattr(os, name, original)
                sys.path.insert(0, os.environ['PERF0_LEDGER_ROOT'])
                try:
                    from ledger import install
                    install(_fd, dict(starttime=_starttime))
                except BaseException:
                    os.write(_fd, ('{"event":"error","parent_pid":%d,"parent_starttime":%d,"detail":"lazy install failed"}\n'
                                   % (os.getpid(), _starttime)).encode())
                    raise
                _installed = True

    def process_api(name):
        def call(*args, **kwargs):
            initialize()
            return getattr(os, name)(*args, **kwargs)
        return call

    for _name in _original_apis:
        setattr(os, _name, process_api(_name))
    builtins.__import__ = importing
    if 'subprocess' in sys.modules and hasattr(sys.modules['subprocess'], 'Popen'):
        patch(sys.modules['subprocess'])
