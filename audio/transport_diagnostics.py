"""Fixed-schema transport diagnostics; no URLs, headers or exception messages.

Native position is evidence of backend progress, never evidence of audible PCM.
This helper performs no I/O other than bounded existing trace/log publication.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import time
from urllib.parse import parse_qs, urlsplit

logger = logging.getLogger(__name__)


def backend_identity(backend: str) -> str:
    if backend == 'vlc':
        return 'vlc'
    if backend == 'qt':
        return 'qt_ffmpeg' if os.environ.get('QT_MEDIA_BACKEND', 'ffmpeg') == 'ffmpeg' else 'qt_other'
    return 'unknown'


def source_fingerprint(url: str) -> dict:
    """Hash host; extract only numerical representation/expiry metadata.

    itag/clen/dur/expire describe the representation, not an access grant. No
    generic query values are retained. Expiry uses wall time solely for validity,
    while all elapsed-time calculations use the monotonic clock.
    """
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        query = parse_qs(parsed.query, max_num_fields=128)
    except (ValueError, TypeError):
        host, query = '', {}
    result = {'host_fingerprint': hashlib.sha256(host.encode()).hexdigest()[:16] if host else None,
              'ip_family': None, 'expiry_remaining_seconds': None}
    for name, field in (('itag', 'format_id'), ('clen', 'content_length'), ('dur', 'duration_seconds')):
        try:
            number = float(query[name][0])
            if math.isfinite(number) and 0 <= number < 1e15:
                result[field] = number if name == 'dur' else int(number)
        except (KeyError, ValueError, IndexError, OverflowError):
            continue
    try:
        expiry = int(query['expire'][0])
        if 0 < expiry < 1e12:
            result['expiry_remaining_seconds'] = expiry - int(time.time())
    except (KeyError, ValueError, IndexError, OverflowError):
        pass
    return result


def observe_signal(engine, name: str, *, error_code: int = 0) -> None:
    """Call only after the engine's existing active-generation guards."""
    generation = engine._source_generation
    stamp = time.monotonic_ns()
    engine._transport_signal = (generation, name, stamp)
    from core.playback_trace import event
    info = getattr(engine, '_current_info', None)
    event(name, getattr(engine, '_trace_attempt', 0), getattr(info, 'cache_key', ''),
          generation=generation, error_code=error_code,
          backend_code=1 if engine._use_vlc else 2)
    logger.debug('%s backend=%s generation=%s monotonic_ns=%s error_code=%s',
                 name, backend_identity('vlc' if engine._use_vlc else 'qt'), generation, stamp, error_code)


def mark_source(engine) -> None:
    engine._transport_source_ns = time.monotonic_ns()
    engine._transport_signal = None
    engine._transport_failure = {}


def failure_snapshot(engine, reason: str) -> dict:
    generation = engine._source_generation
    stamp = time.monotonic_ns()
    signal = getattr(engine, '_transport_signal', None)
    if not signal or signal[0] != generation:
        signal = None
    position, observed, observed_generation = engine._confirmed_native_position
    accepted = getattr(engine, '_transport_source_ns', 0)
    result = dict(backend=backend_identity('vlc' if engine._use_vlc else 'qt'),
                  generation=generation, failure_detected_ns=stamp,
                  failure_signal_ns=signal[2] if signal else None,
                  failure_signal=signal[1] if signal else None,
                  last_native_progress_ns=int(observed * 1e9) if observed_generation == generation and observed else None,
                  last_native_position_ms=position,
                  source_age_seconds=(stamp - accepted) / 1e9 if accepted else None,
                  source_age_origin='engine_source_acceptance',
                  failure_category={'early_eof': 'EARLY_EOF', 'stall': 'STALL'}.get(reason, 'BACKEND_ERROR_UNKNOWN'))
    result.update(source_fingerprint(getattr(getattr(engine, '_current_info', None), 'url', '')))
    from core.playback_trace import event
    event('NATIVE_PROGRESS_LAST', getattr(engine, '_trace_attempt', 0),
          generation=generation, position_ms=position, observed_ns=result['last_native_progress_ns'] or 0)
    logger.info('TRANSPORT_FAILURE backend=%s generation=%s category=%s monotonic_ns=%s '
                'signal_ns=%s native_progress_ns=%s position_ms=%s source_age_seconds=%s '
                'host_fingerprint=%s expiry_remaining_seconds=%s',
                result['backend'], generation, result['failure_category'], stamp,
                result['failure_signal_ns'], result['last_native_progress_ns'], position,
                result['source_age_seconds'], result['host_fingerprint'], result['expiry_remaining_seconds'])
    return result


def log_backend_selected(backend: str) -> None:
    from PyQt6.QtCore import QT_VERSION_STR
    version = 'not_used'
    if backend == 'vlc':
        try:
            import vlc
            version = vlc.libvlc_get_version().decode('ascii', errors='replace')
        except (ImportError, OSError, AttributeError):
            version = 'not_observable'
    logger.info('AUDIO_BACKEND_SELECTED backend=%s qt_version=%s vlc_version=%s',
                backend_identity(backend), QT_VERSION_STR, version)
