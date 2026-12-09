"""Atomic metadata and cross-process leases for completed cached audio."""
from pathlib import Path
import json
import logging
import math
import os
import threading
import time
from utils.config import _locked_config, write_json_atomic

logger = logging.getLogger(__name__)
AUDIO_EXTENSIONS = {'.m4a', '.webm', '.mp3', '.opus', '.ogg', '.flac', '.wav', '.aac'}


def valid_source_file(path):
    try:
        p = Path(path)
        return p.is_file() and p.stat().st_size > 0 and not any(part in p.name.lower() for part in ('.part', '.partial', '.tmp', '.temp', '.ytdl'))
    except OSError:
        return False


_roots = set()

def register_root(root):
    _roots.add(Path(root).resolve())

def pin_if_cached(path):
    candidate = Path(path).resolve()
    return pin(candidate) if candidate.parent in _roots else None


def valid_audio(path):
    try:
        p = Path(path)
        return p.is_file() and not p.is_symlink() and p.suffix.lower() in AUDIO_EXTENSIONS and p.stat().st_size > 0
    except OSError:
        return False


class MetadataStore:
    def __init__(self, path):
        self.path = Path(path)

    @staticmethod
    def validate(value):
        if not isinstance(value, dict):
            raise ValueError('Метаданные кэша должны быть JSON-объектом')
        for key, row in value.items():
            if not isinstance(key, str) or not key or Path(key).name != key or '\\' in key or not isinstance(row, dict):
                raise ValueError('Некорректная запись метаданных')
            for field in ('title', 'artist', 'thumbnail'):
                if not isinstance(row.get(field), str):
                    raise ValueError('Отсутствует текстовое поле метаданных: ' + field)
            duration = row.get('duration')
            if isinstance(duration, bool) or not isinstance(duration, (int,float)) or not math.isfinite(duration) or duration < 0:
                raise ValueError('Некорректная длительность кэша')
        return value

    def _read(self):
        # Staged leftovers never replace the last committed document. The atomic
        # writer uses unique names; a crashed stage is safe to ignore and inspect.
        if not self.path.exists():
            return {}
        try:
            return self.validate(json.loads(self.path.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            logger.exception('Не удалось прочитать metadata.json; оригинал сохранён')
            raise

    def read(self):
        with _locked_config(self.path):
            return self._read()

    def update(self, updates=None, delete=()):
        with _locked_config(self.path):
            data = self._read()
            data.update(updates or {})
            for key in delete:
                data.pop(key, None)
            self.validate(data)
            write_json_atomic(self.path, data)
            return data


# Leases are real OS locks, not PID guesses (PIDs can be reused).
_registry_lock = threading.RLock()
_registry = {}


def _windows_lock(stream, *, unlock=False, probe=False):
    import ctypes
    from ctypes import wintypes
    import msvcrt
    class Overlapped(ctypes.Structure):
        _fields_ = [('Internal',ctypes.c_size_t),('InternalHigh',ctypes.c_size_t),
                    ('Offset',wintypes.DWORD),('OffsetHigh',wintypes.DWORD),('hEvent',wintypes.HANDLE)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    overlap = Overlapped()
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
    if unlock:
        function = kernel.UnlockFileEx
        function.argtypes = [wintypes.HANDLE,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,ctypes.POINTER(Overlapped)]
        function.restype = wintypes.BOOL
        ok = function(handle,0,1,0,ctypes.byref(overlap))
    else:
        function = kernel.LockFileEx
        function.argtypes = [wintypes.HANDLE,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,ctypes.POINTER(Overlapped)]
        # 0 = shared; 3 = exclusive, fail immediately if another owner holds it.
        function.restype = wintypes.BOOL
        ok = function(handle,3 if probe else 0,0,1,0,ctypes.byref(overlap))
    function.restype = wintypes.BOOL
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _lock_file(stream, *, probe=False):
    if os.name == 'nt':
        _windows_lock(stream, probe=probe)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), (fcntl.LOCK_EX | fcntl.LOCK_NB) if probe else fcntl.LOCK_SH)


def _unlock_file(stream):
    if os.name == 'nt':
        _windows_lock(stream, unlock=True)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class Lease:
    def __init__(self, path):
        self.closed = True
        self.path = Path(path).resolve()
        with _registry_lock:
            key = str(self.path)
            if key in _registry:
                _registry[key][1] += 1
            else:
                lock_path = self.path.with_name(self.path.name + '.pin.lock')
                stream = open(lock_path, 'a+b')
                try:
                    _lock_file(stream)
                except BaseException:
                    stream.close()
                    raise
                _registry[key] = [stream, 1]
            self.closed = False

    def close(self):
        with _registry_lock:
            if self.closed:
                return
            self.closed = True
            key = str(self.path)
            row = _registry[key]
            row[1] -= 1
            if row[1] == 0:
                _unlock_file(row[0]); row[0].close(); del _registry[key]

    def __del__(self):
        if not self.closed:
            self.close()


def cache_gate(root):
    return _locked_config(Path(root) / '.cache-operation')


def pin(path):
    # Serializes the check/acquire with cleanup and atomic publication.
    with cache_gate(Path(path).parent):
        if not valid_source_file(path):
            raise FileNotFoundError('Кэшированный аудиофайл отсутствует или повреждён')
        return Lease(path)


def _try_exclusive(path):
    with _registry_lock:
        if str(Path(path).resolve()) in _registry:
            return None
        stream = open(Path(path).with_name(Path(path).name + '.pin.lock'), 'a+b')
        try:
            _lock_file(stream, probe=True)
            return stream
        except OSError:
            stream.close()
            return None


def cleanup(root, *, max_files, max_bytes):
    root = Path(root)
    with cache_gate(root):
        store = MetadataStore(root / 'metadata.json')
        data = store.read()  # A corrupt document blocks destructive cleanup.
        # Recover a crash/error between deleting an audio file and committing
        # its metadata removal. No playable file is removed by this repair.
        missing = [key for key in data if not any(valid_audio(root / (key + ext)) for ext in AUDIO_EXTENSIONS)]
        if missing:
            store.update(delete=missing)
        files = [p for p in root.iterdir() if valid_audio(p)]
        sizes = {p:p.stat().st_size for p in files}
        total, count = sum(sizes.values()), len(files)
        for path in sorted(files, key=lambda p:p.stat().st_mtime):
            if total <= max_bytes and count <= max_files:
                break
            guard = _try_exclusive(path)
            if guard is None:
                continue
            try:
                # Audio first, then the JSON entry: failure never removes metadata
                # for an audio file which still exists.
                path.unlink()
                total -= sizes[path]; count -= 1
                if not any(valid_audio(root / (path.stem + ext)) for ext in AUDIO_EXTENSIONS):
                    store.update(delete=(path.stem,))
            finally:
                _unlock_file(guard); guard.close()
        if total > max_bytes or count > max_files:
            logger.warning('Лимит аудиокэша превышен: все доступные кандидаты закреплены')


def cleanup_partial(root, age_s=24*3600):
    import shutil
    root = Path(root)
    with cache_gate(root):
        for directory in root.glob('.download-*'):
            if not directory.is_dir() or directory.is_symlink() or time.time() - directory.stat().st_mtime < age_s:
                continue
            guard = _try_exclusive(directory)
            if guard is None:
                continue
            try:
                shutil.rmtree(directory)
            finally:
                _unlock_file(guard); guard.close()
