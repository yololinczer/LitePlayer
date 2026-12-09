"""Repeated mid-stream recovery against the production MainWindow boundary."""

import os
import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject

from test_remote_recovery import prepared
from test_playback_fast_start import fast_window, payload, query, track
from test_appearance_foundation import production_window


def _recover(window, engine, native, seeks, qtbot):
    before = len(engine.calls)
    prior_seeks = len(seeks)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(lambda: len(engine.calls) == before + 1)
    qtbot.waitUntil(lambda: len(seeks) == prior_seeks + 1)
    assert seeks[-1] == (native[0], True)
    native[:] = [native[0] + 100, time.monotonic(), engine.gen]
    engine.position_changed.emit(native[0])
    assert window._remote_recovery.state == "recovered"
    return window._remote_recovery.recovery_id


def _native_progress(window, engine, native, seconds):
    position, observed_at = native[:2]
    for second in range(1, seconds + 1):
        native[:] = [position + second * 1000, observed_at + second, engine.gen]
        engine.position_changed.emit(native[0])


def test_second_independent_failure_after_stable_native_progress_recovers(
        fast_window, qtbot, monkeypatch):
    window, engine, _service, calls, native, seeks = prepared(
        fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 25)
    assert window._remote_recovery is None
    _recover(window, engine, native, seeks, qtbot)
    assert len(calls) == 3
    assert [event["episode"] for event in window._remote_recovery_events
            if event["event"] == "RECOVERY_START"] == [1, 2]


def test_failure_before_rearm_is_same_episode_without_a_retry_loop(fast_window, qtbot, monkeypatch):
    window, engine, _service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 19)
    assert window._remote_recovery.state == "recovered"
    engine.remote_stream_failed.emit(engine.gen, "transport")
    assert len(calls) == 2 and window._remote_recovery is None
    assert [event["reason"] for event in window._remote_recovery_events
            if event["event"] == "RECOVERY_FAILED"][-1] == "second_failure_same_episode"


def test_three_episodes_allowed_then_rolling_circuit_opens(fast_window, qtbot, monkeypatch):
    window, engine, _service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    clock = [100.0]
    window._recovery_clock = lambda: clock[0]
    for _ in range(3):
        _recover(window, engine, native, seeks, qtbot)
        _native_progress(window, engine, native, 20)
        assert window._remote_recovery is None
        clock[0] += 30
    engine.remote_stream_failed.emit(engine.gen, "transport")
    assert len(calls) == 4  # initial source plus exactly three automatic resolves
    assert [event["event"] for event in window._remote_recovery_events].count(
        "RECOVERY_CIRCUIT_OPEN") == 1
    assert window._remote_recovery is None
    assert window._terminal_playback_error is not None
    evidence_dir = os.environ.get("LITEPLAYER_RECOVERY_EVIDENCE")
    if evidence_dir:
        Path(evidence_dir, "circuit_breaker.json").write_text(json.dumps({
            "episode_start_s": [100.0, 130.0, 160.0],
            "circuit_open_s": clock[0],
            "rolling_window_s": 300,
            "automatic_resolves": len(calls) - 1,
            "circuit_open_events": sum(event["event"] == "RECOVERY_CIRCUIT_OPEN"
                                       for event in window._remote_recovery_events),
            "terminal": window._terminal_playback_error is not None,
        }, indent=2) + "\n")


def test_rolling_window_expires_old_episode(fast_window, qtbot, monkeypatch):
    window, engine, _service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    clock = [100.0]
    window._recovery_clock = lambda: clock[0]
    for _ in range(3):
        _recover(window, engine, native, seeks, qtbot)
        _native_progress(window, engine, native, 20)
        clock[0] += 30
    clock[0] = 401.0  # the first episode has left the 300-second rolling window
    _recover(window, engine, native, seeks, qtbot)
    assert len(calls) == 5 and not any(
        event["event"] == "RECOVERY_CIRCUIT_OPEN" for event in window._remote_recovery_events)


def test_circuit_open_uses_existing_canonical_failover(fast_window, qtbot, monkeypatch):
    from core.canonical_store import CanonicalTrackStore
    from test_playback_orchestration import canonical, identity

    window, engine, _service, calls, _ = fast_window
    engine.remote_stream_failed.connect(window._on_remote_stream_failed)
    engine.position_changed.connect(window._on_position)
    native = [0, 0.0, 0]
    seeks = []
    monkeypatch.setattr(engine, "confirmed_position", lambda: tuple(native))
    monkeypatch.setattr(engine, "can_seek_current", lambda: True)
    def seek(value, *, immediate=False):
        seeks.append((value, immediate))
        engine.position_changed.emit(value)
    monkeypatch.setattr(engine, "seek_ms", seek)
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    native[:] = [45000, time.monotonic(), engine.gen]
    for _ in range(3):
        _recover(window, engine, native, seeks, qtbot)
        _native_progress(window, engine, native, 20)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    assert len(calls) == 5  # original, three recovery resolves, canonical fallback
    assert any(event["event"] == "RECOVERY_CIRCUIT_OPEN"
               for event in window._remote_recovery_events)
    assert window._terminal_playback_error is None


@pytest.mark.parametrize("new_query", [query("B"), query("A")])
def test_new_logical_request_resets_circuit_even_for_manual_replay(
        fast_window, qtbot, monkeypatch, new_query):
    window, engine, _service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    clock = [100.0]
    window._recovery_clock = lambda: clock[0]
    for _ in range(3):
        _recover(window, engine, native, seeks, qtbot)
        _native_progress(window, engine, native, 20)
        clock[0] += 30
    before = len(engine.calls)
    window._request_playback(new_query)
    qtbot.waitUntil(lambda: len(engine.calls) == before + 1)
    assert not window._recovery_episode_times and window._recovery_episode_number == 0
    assert not window._recovery_failed_fingerprints
    native[:] = [45000, time.monotonic(), engine.gen]
    _recover(window, engine, native, seeks, qtbot)
    assert window._remote_recovery.episode_number == 1


@pytest.mark.parametrize("action", ["pause", "buffering", "seek_forward", "seek_backward"])
def test_pause_buffering_and_seek_do_not_fake_stable_progress(
        fast_window, qtbot, monkeypatch, action):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 5)
    if action == "pause":
        window._on_pause_clicked()
        assert window._remote_recovery.state == "recovered"
        engine.toggle()
    elif action == "buffering":
        engine._state = 3
        engine.playback_state_changed.emit(3)
        engine._state = 1
        engine.playback_state_changed.emit(1)
    else:
        position = 110000 if action == "seek_forward" else 10000
        window._on_seek_changed(position)
        native[:] = [position, native[1] + 1, engine.gen]
        engine.position_changed.emit(position)
    _native_progress(window, engine, native, 19)
    assert window._remote_recovery.state == "recovered"
    _native_progress(window, engine, native, 2)
    assert window._remote_recovery is None


def test_implausible_native_position_jump_cannot_rearm(fast_window, qtbot, monkeypatch):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    native[:] = [native[0] + 30000, native[1] + 1, engine.gen]
    engine.position_changed.emit(native[0])
    assert window._remote_recovery.state == "recovered"
    assert window._remote_recovery.stable_progress_ms == 0
    _native_progress(window, engine, native, 20)
    assert window._remote_recovery is None


def test_repeated_vlc_native_position_polls_do_not_reset_or_fake_rearm(
        fast_window, qtbot, monkeypatch):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    start_position, start_observed = native[:2]
    for second in range(1, 21):
        for poll in range(4):
            native[:] = [start_position + second * 1000,
                         start_observed + second + poll * .2, engine.gen]
            engine.position_changed.emit(native[0])
        if second < 20:
            assert window._remote_recovery is not None
    assert window._remote_recovery is None
    assert [event["event"] for event in window._remote_recovery_events].count(
        "RECOVERY_REARMED") == 1


def test_previous_failed_url_is_rejected_in_later_episode(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    first_url = engine.info.url
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 20)
    monkeypatch.setattr(service, "resolver", lambda source: payload(source, "1"))
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(lambda: window._remote_recovery is None)
    assert engine.info.url != first_url and len(calls) == 2
    assert [event["reason"] for event in window._remote_recovery_events
            if event["event"] == "RECOVERY_FAILED"][-1] == "same_failed_url"


def test_resolve_error_in_second_episode_is_terminal_without_loop(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 20)
    def unavailable(_source):
        raise ConnectionError("offline")
    monkeypatch.setattr(service, "resolver", unavailable)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(lambda: window._remote_recovery is None)
    assert len(calls) == 2 and window._terminal_playback_error is not None
    assert [event["reason"] for event in window._remote_recovery_events
            if event["event"] == "RECOVERY_FAILED"][-1] == "resolve_failed"


def test_late_first_episode_payload_cannot_cancel_second_episode(fast_window, qtbot, monkeypatch):
    window, engine, service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    old_id = _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 20)
    gate, entered = threading.Event(), threading.Event()
    def slow(source):
        entered.set()
        gate.wait(3)
        return payload(source, "third")
    monkeypatch.setattr(service, "resolver", slow)
    try:
        engine.remote_stream_failed.emit(engine.gen, "transport")
        qtbot.waitUntil(entered.is_set)
        active = window._remote_recovery
        assert active is not None and active.episode_number == 2
        window._accept_recovered_source(replace(payload(query("A"), "stale"),
                                                 play_request_id=old_id))
        window._try_recovery_seek(old_id)
        assert window._remote_recovery is active and len(engine.calls) == 2
    finally:
        gate.set()
    qtbot.waitUntil(lambda: len(engine.calls) == 3)


def test_new_selection_after_rearm_rejects_late_old_failure(fast_window, qtbot, monkeypatch):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 20)
    old_generation = engine.gen
    window._request_playback(query("B"))
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    engine.remote_stream_failed.emit(old_generation, "transport")
    assert engine.info.query == query("B") and window._remote_recovery is None
    assert window._recovery_episode_number == 0


@pytest.mark.parametrize("action", ["stop", "next", "previous"])
def test_user_navigation_during_stabilization_cancels_old_episode(
        fast_window, qtbot, monkeypatch, action):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    window._playlist.add_track(track("B"))
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 5)
    old_generation = engine.gen
    if action == "stop":
        window._clear_playback_source()
    elif action == "next":
        window.play_next_track()
        qtbot.waitUntil(lambda: engine.info.query == query("B"))
    else:
        window._playlist.play_at_index(1)
        window.play_prev_track()
        qtbot.waitUntil(lambda: engine.gen != old_generation)
    assert window._remote_recovery is None
    engine.remote_stream_failed.emit(old_generation, "transport")
    assert window._remote_recovery is None


def test_detached_playing_track_can_recover_again(fast_window, qtbot, monkeypatch):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    _recover(window, engine, native, seeks, qtbot)
    _native_progress(window, engine, native, 20)
    window._remove_queue_item(0)
    assert window._detached_playing_key == window._playing_queue_key
    _recover(window, engine, native, seeks, qtbot)
    assert window._remote_recovery.episode_number == 2


def test_two_recoveries_preserve_history_stats_and_queue_session(fast_window, qtbot, monkeypatch):
    window, engine, _service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    window._shuffle = True
    window._repeat_mode = 1
    window._playlist._ensure_shuffle()
    queue_before = window._playlist.session_snapshot()
    with patch.object(window._db, "add_to_history") as history, patch.object(
            window, "_record_play_for_recommendations") as stats:
        _recover(window, engine, native, seeks, qtbot)
        _native_progress(window, engine, native, 20)
        _recover(window, engine, native, seeks, qtbot)
        assert history.call_count == stats.call_count == 0
    assert window._playlist.session_snapshot() == queue_before
    assert window._shuffle and window._repeat_mode == 1


def test_hundred_repeated_episodes_keep_workers_and_resources_bounded(
        fast_window, qtbot, monkeypatch):
    window, engine, service, _calls, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    baseline_threads = threading.active_count()
    baseline_objects = len(window.findChildren(QObject))
    baseline_fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    clock = [100.0]
    window._recovery_clock = lambda: clock[0]
    for episode in range(100):
        if episode and episode % 3 == 0:
            prior = len(engine.calls)
            window._request_playback(query("A"))
            qtbot.waitUntil(lambda: len(engine.calls) == prior + 1)
            native[:] = [45000, time.monotonic(), engine.gen]
        _recover(window, engine, native, seeks, qtbot)
        _native_progress(window, engine, native, 20)
        assert window._remote_recovery is None
        clock[0] += 1
    qtbot.waitUntil(service.is_idle)
    assert len(engine.calls) == 134  # initial + 33 explicit replays + 100 recoveries
    assert not service.jobs and not service.retired
    ending_threads = threading.active_count()
    ending_objects = len(window.findChildren(QObject))
    ending_fds = len(os.listdir("/proc/self/fd")) if baseline_fds is not None else None
    assert ending_threads <= baseline_threads + 2
    assert ending_objects <= baseline_objects + 4
    if baseline_fds is not None:
        assert ending_fds <= baseline_fds + 8
    assert len(window._remote_recovery_events) == 64
    assert len(window._recovery_episode_times) <= 3
    assert len(window._recovery_failed_fingerprints) <= 8
    evidence_dir = os.environ.get("LITEPLAYER_RECOVERY_EVIDENCE")
    if evidence_dir:
        Path(evidence_dir, "resource_cleanup.json").write_text(json.dumps({
            "episodes": 100,
            "threads": {"before": baseline_threads, "after": ending_threads},
            "qobjects": {"before": baseline_objects, "after": ending_objects},
            "fds": {"before": baseline_fds, "after": ending_fds},
            "resolver_jobs": len(service.jobs),
            "retired_jobs": len(service.retired),
            "telemetry_records": len(window._remote_recovery_events),
            "episode_timestamps": len(window._recovery_episode_times),
            "failed_url_fingerprints": len(window._recovery_failed_fingerprints),
        }, indent=2) + "\n")
