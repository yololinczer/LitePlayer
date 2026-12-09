"""Deterministic, offline recovery tests at the real window/preparation boundary."""
import threading
import time
import os
from unittest.mock import patch

import pytest

from services.playback_preparation import source_key
from PyQt6.QtCore import QObject
from test_appearance_foundation import production_window
from test_playback_fast_start import fast_window, payload, query, track, preparation


def prepared(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, _ = fast_window
    engine.remote_stream_failed.connect(window._on_remote_stream_failed)
    engine.position_changed.connect(window._on_position)
    native = [0, 0.0, 0]
    seeks = []
    monkeypatch.setattr(engine, "confirmed_position", lambda: tuple(native))
    monkeypatch.setattr(engine, "can_seek_current", lambda: True)
    def seek(value, *, immediate=False):
        seeks.append((value, immediate))
        engine.position_changed.emit(value)  # synthetic UI update: not confirmation
    monkeypatch.setattr(engine, "seek_ms", seek)
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    native[:] = [45000, time.monotonic(), engine.gen]
    return window, engine, service, calls, native, seeks


def recovered(window, engine, native, seeks, qtbot):
    qtbot.waitUntil(lambda: len(seeks) == 1)
    assert seeks[0] == (45000, True)
    assert window._remote_recovery.state == "seeking"
    native[:] = [45100, time.monotonic(), engine.gen]
    engine.position_changed.emit(45100)
    assert window._remote_recovery.state == "recovered"


def test_one_failure_fresh_url_resumes_without_queue_or_stats(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    before_queue = window._playlist.session_snapshot()
    old_url = engine.info.url
    with patch.object(window._db, "add_to_history") as history, patch.object(
            window, "_record_play_for_recommendations") as stats:
        engine.remote_stream_failed.emit(engine.gen, "transport")
        qtbot.waitUntil(lambda: len(engine.calls) == 2)
        assert engine.info.url != old_url and len(calls) == 2
        assert service.cache.entries[source_key(query("A"), service.profile)].info.url == engine.info.url
        recovered(window, engine, native, seeks, qtbot)
        assert history.call_count == stats.call_count == 0
    assert window._playlist.session_snapshot() == before_queue
    assert not window._pending_playback


def test_same_failed_url_never_restarts(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    old = engine.info.url
    monkeypatch.setattr(service, "resolver", lambda source: payload(source, "1"))
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(service.is_idle)
    assert len(engine.calls) == 1 and not window._pending_playback
    assert window._remote_recovery is None
    assert old == engine.info.url
    assert any(e["event"] == "RECOVERY_FAILED" for e in window._remote_recovery_events)


def test_second_failure_is_bounded(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    recovered(window, engine, native, seeks, qtbot)
    before = len(calls)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.wait(50)
    assert len(calls) == before and window._remote_recovery is None
    assert sum(e["event"] == "RECOVERY_START" for e in window._remote_recovery_events) == 1


@pytest.mark.parametrize("action", ["next", "previous", "pause", "selection"])
def test_user_intent_cancels_pending_refresh(fast_window, qtbot, monkeypatch, action):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    gate = threading.Event()
    entered = threading.Event()
    def slow(source):
        entered.set(); gate.wait(3)
        return payload(source, "replacement")
    monkeypatch.setattr(service, "resolver", slow)
    try:
        engine.remote_stream_failed.emit(engine.gen, "transport")
        qtbot.waitUntil(entered.is_set)
        if action == "next":
            window.play_next_track()
        elif action == "previous":
            window.play_prev_track()
        elif action == "pause":
            window._on_pause_clicked()
        else:
            window._request_playback(query("B"))
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    if action == "selection":
        qtbot.waitUntil(lambda: engine.info.query == query("B"))
    else:
        assert len(engine.calls) == 1
    assert engine.info.query == (query("B") if action == "selection" else query("A"))
    assert window._remote_recovery is None


def test_stale_generation_and_local_source_are_ignored(fast_window, qtbot, monkeypatch, tmp_path):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    engine.remote_stream_failed.emit(engine.gen - 1, "transport")
    assert len(engine.calls) == 1 and window._remote_recovery is None
    local = tmp_path / "local.wav"; local.write_bytes(b"fixture")
    window._request_playback(str(local))
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    native[:] = [1000, time.monotonic(), engine.gen]
    engine.remote_stream_failed.emit(engine.gen, "transport")
    assert len(engine.calls) == 2 and window._remote_recovery is None


def test_normal_eof_retains_queue_contract(fast_window, qtbot):
    window, engine, service, calls, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._playlist.play_at_index(0)
    window._play_queue_item(window._playlist.get_current())
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    window._on_playback_finished()
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    assert len(engine.calls) == 2 and window._remote_recovery is None


def test_force_refresh_does_not_join_or_publish_running_stale_job(preparation, qtbot):
    stale_gate = threading.Event()
    entered = threading.Event()
    calls = []
    def resolver(source):
        calls.append(source)
        if len(calls) == 1:
            entered.set(); stale_gate.wait(3)
            return payload(source, "stale")
        return payload(source, "fresh")
    service = preparation(resolver)
    received = []
    service.resolved.connect(lambda token, info: received.append((token, info)))
    try:
        service.request(query("A"), 1)
        qtbot.waitUntil(entered.is_set)
        service.request(query("A"), 2, force=True)
        qtbot.waitUntil(lambda: len(received) == 1)
        assert received[0][0] == 2 and "fresh" in received[0][1].url
    finally:
        stale_gate.set()
    qtbot.waitUntil(service.is_idle)
    assert len(calls) == 2 and len(received) == 1
    assert "fresh" in service.cache.get(source_key(query("A"), service.profile)).url


def test_seek_during_refresh_changes_resume_target(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    window._on_seek_changed(60000)
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    qtbot.waitUntil(lambda: bool(seeks))
    assert seeks == [(60000, True)]
    native[:] = [60100, time.monotonic(), engine.gen]
    engine.position_changed.emit(60100)
    assert window._remote_recovery.state == "recovered"


def test_normal_remote_eof_uses_last_native_position(fast_window):
    from audio.engine import AudioEngine
    window, engine, *_ = fast_window
    engine._source_generation = 5
    engine._current_info = payload(query("A"))
    engine._confirmed_native_position = (179500, time.monotonic(), 5)
    assert not AudioEngine._unexpected_remote_eof(engine, 0, 180000)
    engine._confirmed_native_position = (40000, time.monotonic(), 5)
    assert AudioEngine._unexpected_remote_eof(engine, 0, 180000)


def test_hundred_recoveries_leave_workers_and_qobjects_bounded(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    baseline_threads = threading.active_count()
    baseline_objects = len(window.findChildren(QObject))
    baseline_fds = len(os.listdir('/proc/self/fd')) if os.path.isdir('/proc/self/fd') else None
    for index in range(100):
        if index:
            prior = len(engine.calls)
            window._request_playback(query('A'))
            qtbot.waitUntil(lambda: len(engine.calls) == prior + 1)
        native[:] = [45000, time.monotonic(), engine.gen]
        prior = len(engine.calls)
        engine.remote_stream_failed.emit(engine.gen, 'transport')
        qtbot.waitUntil(lambda: len(engine.calls) == prior + 1)
        qtbot.waitUntil(lambda: len(seeks) == index + 1)
        native[:] = [45100, time.monotonic(), engine.gen]
        engine.position_changed.emit(45100)
        assert window._remote_recovery.state == 'recovered'
    qtbot.waitUntil(service.is_idle)
    assert not service.jobs and not service.retired
    assert threading.active_count() <= baseline_threads + 2
    assert len(window.findChildren(QObject)) <= baseline_objects + 4
    if baseline_fds is not None:
        assert len(os.listdir('/proc/self/fd')) <= baseline_fds + 8
    assert len(window._remote_recovery_events) <= 64


def test_two_hundred_force_refreshes_keep_only_last_result(preparation, qtbot):
    release = threading.Event()
    started = threading.Event()
    count = [0]
    def resolver(source):
        count[0] += 1
        if count[0] == 1:
            started.set(); release.wait(4)
        return payload(source, str(count[0]))
    service = preparation(resolver)
    received = []
    service.resolved.connect(lambda token, info: received.append((token,info.url)))
    try:
        service.request(query('A'), 0, force=True)
        qtbot.waitUntil(started.is_set)
        for token in range(1,201):
            service.request(query('A'), token, force=True)
    finally:
        release.set()
    qtbot.waitUntil(service.is_idle, timeout=7000)
    qtbot.waitUntil(lambda: len(received) == 1)
    assert received[0][0] == 200
    assert not service.jobs and not service.retired
    assert service.telemetry['peak_active'] <= 2


def test_explicit_stop_cancels_recovery_without_restart(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    gate=threading.Event();entered=threading.Event()
    def slow(source):
        entered.set();gate.wait(3);return payload(source,'replacement')
    monkeypatch.setattr(service,'resolver',slow)
    try:
        engine.remote_stream_failed.emit(engine.gen,'transport')
        qtbot.waitUntil(entered.is_set)
        engine._transport_stopped=True
        engine.playback_state_changed.emit(0)
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    assert window._remote_recovery is None and len(engine.calls)==1


def test_rapid_a_b_c_during_recovery_keeps_c(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    gate=threading.Event();entered=threading.Event()
    def resolver(source):
        if source==query('A'):
            entered.set();gate.wait(3)
        return payload(source,'fresh')
    monkeypatch.setattr(service,'resolver',resolver)
    try:
        engine.remote_stream_failed.emit(engine.gen,'transport')
        qtbot.waitUntil(entered.is_set)
        window._request_playback(query('B'))
        window._request_playback(query('C'))
    finally:
        gate.set()
    qtbot.waitUntil(lambda:engine.info.query==query('C'))
    qtbot.waitUntil(service.is_idle)
    assert window._remote_recovery is None and engine.info.query==query('C')
    assert all(info.query!=query('B') for info in engine.calls)


def test_exhausted_recovery_uses_existing_canonical_failover(fast_window, qtbot, monkeypatch):
    from core.canonical_store import CanonicalTrackStore
    from test_playback_orchestration import canonical, identity
    window, engine, service, calls, _ = fast_window
    engine.remote_stream_failed.connect(window._on_remote_stream_failed)
    engine.position_changed.connect(window._on_position)
    native=[0,0.0,0]
    monkeypatch.setattr(engine,'confirmed_position',lambda:tuple(native))
    monkeypatch.setattr(engine,'can_seek_current',lambda:True)
    seeks=[]
    monkeypatch.setattr(engine,'seek_ms',lambda value,immediate=False:seeks.append(value))
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(),identity(value='B')))
    window._request_playback(query('A'))
    qtbot.waitUntil(lambda:len(engine.calls)==1)
    queue_before=window._playlist.session_snapshot()
    native[:]=[45000,time.monotonic(),engine.gen]
    with patch.object(window._db,'add_to_history') as history,patch.object(
            window,'_record_play_for_recommendations') as stats:
        engine.remote_stream_failed.emit(engine.gen,'transport')
        qtbot.waitUntil(lambda:len(engine.calls)==2)
        qtbot.waitUntil(lambda:bool(seeks))
        native[:]=[45100,time.monotonic(),engine.gen]
        engine.position_changed.emit(45100)
        assert window._remote_recovery.state=='recovered'
        engine.remote_stream_failed.emit(engine.gen,'transport')
        qtbot.waitUntil(lambda:engine.info.query==query('B'))
        assert history.call_count==stats.call_count==0
    assert window._playlist.session_snapshot()==queue_before
    assert window._playing_queue_key=='youtube:A'
