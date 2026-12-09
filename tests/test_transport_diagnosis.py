"""Offline transport observability without changing certified recovery decisions."""
from dataclasses import replace
import json
import logging
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtMultimedia import QMediaPlayer

from audio.engine import AudioEngine
from audio.transport_diagnostics import (backend_identity, failure_snapshot,
                                          mark_source, observe_signal, source_fingerprint)
from core.cache import StreamInfo
from test_playback_fast_start import fast_window, query
from test_appearance_foundation import production_window
from test_remote_recovery import prepared, recovered


def owner(backend):
    info = StreamInfo(query='logical_A', url='https://secret-host.invalid/audio?sig=SECRET_SIG&expire=9999999999',
                      transient_url=True, duration_s=180)
    engine = SimpleNamespace(_use_vlc=backend == 'vlc', _source_generation=7,
                             _current_info=info, _closed=False, _switching_source=False,
                             _transport_stopped=False, _active_failure_reported=False,
                             _confirmed_native_position=(45000, time.monotonic(), 7),
                             _transport_source_ns=time.monotonic_ns() - 3_000_000_000)
    calls = []
    engine.stop = lambda: calls.append('stop')
    engine.remote_stream_failed = SimpleNamespace(emit=lambda *args: calls.append(args))
    engine._emit_active_remote_failure = lambda reason: AudioEngine._emit_active_remote_failure(engine, reason)
    return engine, calls


@pytest.mark.parametrize('backend', ['qt', 'vlc'])
def test_primary_backend_error_keeps_identity_and_stop_order(backend, caplog):
    engine, calls = owner(backend)
    caplog.set_level(logging.DEBUG, logger='audio.transport_diagnostics')
    if backend == 'qt':
        engine._player = SimpleNamespace(error=lambda: QMediaPlayer.Error.NetworkError)
        AudioEngine._on_qt_error(engine, QMediaPlayer.Error.NetworkError, 'SECRET_SIG')
    else:
        AudioEngine._on_vlc_error(engine, 7)
    record = engine._transport_failure
    assert record['backend'] == ('qt_ffmpeg' if backend == 'qt' else 'vlc')
    assert record['generation'] == 7
    assert record['failure_signal'] == 'BACKEND_ERROR_SIGNAL'
    assert record['failure_signal_ns'] <= record['failure_detected_ns']
    assert record['source_age_seconds'] >= 3
    assert record['failure_category'] == 'BACKEND_ERROR_UNKNOWN'  # NetworkError != proven TCP RST.
    assert calls[0] == 'stop' and calls[1][0] == 7
    assert 'SECRET_SIG' not in json.dumps(record) + caplog.text
    assert 'secret-host' not in json.dumps(record) + caplog.text


@pytest.mark.parametrize('reason,category', [('early_eof', 'EARLY_EOF'), ('stall', 'STALL'),
                                           ('transport', 'BACKEND_ERROR_UNKNOWN')])
def test_failure_taxonomy_does_not_invent_evidence(reason, category):
    engine, _ = owner('qt')
    assert failure_snapshot(engine, reason)['failure_category'] == category


@pytest.mark.parametrize('backend', ['qt', 'vlc'])
def test_stale_backend_signal_never_records_current_generation(backend):
    engine, calls = owner(backend)
    if backend == 'vlc':
        AudioEngine._on_vlc_error(engine, 6)
    else:
        engine._player = SimpleNamespace(error=lambda: QMediaPlayer.Error.NoError)
        AudioEngine._on_qt_error(engine, QMediaPlayer.Error.NetworkError, 'old error')
    assert not calls and not hasattr(engine, '_transport_signal')


def test_source_change_clears_failure_snapshot_and_returned_record_is_a_copy():
    engine, _ = owner('qt')
    engine.source_generation = lambda: engine._source_generation
    engine._transport_failure = failure_snapshot(engine, 'stall')
    copy = AudioEngine.transport_diagnostics(engine)
    copy['backend'] = 'wrong'
    assert AudioEngine.transport_diagnostics(engine)['backend'] == 'qt_ffmpeg'
    engine._source_generation += 1
    assert AudioEngine.transport_diagnostics(engine) == {}
    mark_source(engine)
    assert engine._transport_failure == {} and engine._transport_signal is None


def test_fingerprint_has_only_allowlisted_numeric_values(monkeypatch):
    monkeypatch.setattr('audio.transport_diagnostics.time.time', lambda: 1000)
    record = source_fingerprint('https://cdn.invalid/audio?itag=140&clen=123456&dur=180.5'
                                '&expire=2000&sig=SECRET&lsig=SECRET&token=SECRET&mime=SECRET')
    assert record['format_id'] == 140 and record['content_length'] == 123456
    assert record['duration_seconds'] == 180.5 and record['expiry_remaining_seconds'] == 1000
    assert record['ip_family'] is None
    assert 'SECRET' not in json.dumps(record) and 'cdn.invalid' not in json.dumps(record)


@pytest.mark.parametrize('url', ['http://[malformed', '', 'https://cdn.invalid/?dur=nan&itag=bad&expire=huge'])
def test_bad_optional_url_metadata_is_nonfatal(url):
    record = source_fingerprint(url)
    assert record['expiry_remaining_seconds'] is None
    assert 'duration_seconds' not in record


@pytest.mark.parametrize('backend,expected', [('vlc', 'vlc'), ('qt', 'qt_ffmpeg')])
def test_recovery_events_are_monotonic_private_and_keep_backend(
        fast_window, qtbot, monkeypatch, backend, expected):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    monkeypatch.setattr(type(engine), 'backend', property(lambda self: backend))
    engine.remote_stream_failed.emit(engine.gen, 'transport')
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    recovered(window, engine, native, seeks, qtbot)
    rows = list(window._remote_recovery_events)
    assert all(row['backend'] == expected for row in rows)
    ticks = [row['monotonic_ns'] for row in rows]
    assert ticks == sorted(ticks)
    assert all(row['elapsed_ms'] >= 0 for row in rows)
    assert all(row.get('resolve_delivery_ms', 0) >= 0 for row in rows)
    assert {'RECOVERY_RESOLVE_START', 'RECOVERY_CONFIRMED', 'RECOVERY_SUCCESS'} <= {row['event'] for row in rows}
    assert 'https://' not in json.dumps(rows) and 'signature' not in json.dumps(rows)
    before = list(rows)
    engine.remote_stream_failed.emit(engine.gen - 1, 'backend')
    assert list(window._remote_recovery_events) == before
    assert window._remote_recovery_events.maxlen == 64


def test_runtime_auth_or_availability_does_not_change_backend_name(monkeypatch):
    monkeypatch.setenv('QT_MEDIA_BACKEND', 'ffmpeg')
    assert backend_identity('qt') == 'qt_ffmpeg'
    monkeypatch.setenv('QT_MEDIA_BACKEND', 'other')
    assert backend_identity('qt') == 'qt_other'
    assert backend_identity('future') == 'unknown'
