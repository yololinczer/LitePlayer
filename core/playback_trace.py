"""Opt-in, bounded diagnostics. Never record URLs, headers, titles or errors."""
from collections import deque
import hashlib
import itertools
import os
import threading
import time

_ENABLED = os.environ.get('LITEPLAYER_PLAYBACK_TRACE') == '1'
_EVENTS = deque(maxlen=4096)
_IDS = itertools.count(1)
_LOCK = threading.Lock()


def request_id():
    return next(_IDS)


def identity(source):
    from utils.track_identity import track_id, PREFIXES
    source = str(source)
    if source:
        try:
            source = track_id(source) if source.startswith(PREFIXES) else track_id({'query': source})
        except ValueError:
            pass
    return hashlib.sha256(str(source).encode('utf-8')).hexdigest()[:16]


def event(name, attempt=0, source='', **fields):
    if not _ENABLED:
        return
    # Only fixed vocabulary and numeric values reach diagnostics.
    row = {'event': name, 'play_request_id': attempt, 'source': identity(source),
           'monotonic_ns': time.perf_counter_ns()}
    row.update({k: v for k, v in fields.items() if isinstance(v, (int, float, bool))})
    with _LOCK:
        _EVENTS.append(row)


def snapshot():
    with _LOCK:
        return list(_EVENTS)
