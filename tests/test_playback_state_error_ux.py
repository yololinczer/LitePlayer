"""Phase 16.1 playback presentation and user-intent regressions (offline)."""
import threading
from unittest.mock import patch

import pytest

from test_appearance_foundation import production_window
from test_playback_fast_start import fast_window, query, track


def test_pending_resolve_shows_cancel_and_click_invalidates_late_result(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        entered.set()
        gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    try:
        window._request_playback(query("A"))
        qtbot.waitUntil(entered.is_set)
        assert "Отменить" in window._player_bar._play_btn.toolTip()
        window._player_bar._play_btn.click()
        assert not window._pending_playback
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    assert not engine.calls


def test_pending_b_cancel_keeps_accepted_a(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        if source == query("B"):
            entered.set()
            gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    try:
        window._play_queue_item(window._playlist.play_at_index(1))
        qtbot.waitUntil(entered.is_set)
        assert "Загрузка" in window._player_bar.playback_status.text()
        window._player_bar._play_btn.click()
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    assert engine.info.query == query("A") and len(engine.calls) == 1
    assert window._playing_queue_key == "youtube:A"


def test_buffering_is_not_rendered_as_play(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    engine._state = 3
    engine.playback_state_changed.emit(3)
    assert "Буферизация" in window._player_bar.playback_status.text()
    assert "Воспроизвести" not in window._player_bar._play_btn.toolTip()


def test_terminal_resolve_failure_is_visible_without_hover(fast_window, tmp_path, qtbot):
    window, _, _, _, _ = fast_window
    window._request_playback(str(tmp_path / "missing.wav"))
    qtbot.waitUntil(lambda: not window._pending_playback)
    assert "Файл не найден" in window._player_bar.playback_status.text()
    assert window._player_bar.retry_button.isVisible() or not window._player_bar.isVisible()


def test_terminal_engine_failure_has_retry_and_skip(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    engine.reject("decoder failed: https://signed.invalid/private?secret=yes")
    assert window._player_bar.playback_status.text()
    assert "signed.invalid" not in window._player_bar.playback_status.text()
    assert window._player_bar.retry_button.isEnabled()
    assert window._player_bar.skip_button.isEnabled()


def test_active_remote_recovery_is_visible(fast_window, qtbot, monkeypatch):
    from test_remote_recovery import prepared
    window, engine, service, _, _, _ = prepared(fast_window, qtbot, monkeypatch)
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        entered.set()
        gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    try:
        engine.remote_stream_failed.emit(engine.gen, "transport")
        qtbot.waitUntil(entered.is_set)
        assert "Восстановление" in window._player_bar.playback_status.text()
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)


@pytest.mark.parametrize(("detail", "expected"), [
    ("TimeoutError", "Проблема с подключением"),
    ("HTTP Error 429", "Проблема с подключением"),
    ("HTTPError 403", "Источник недоступен"),
    ("HTTP Error 403", "Источник недоступен"),
    ("Локальный файл не найден", "Файл не найден"),
    ("Invalid media (codec or URL)", "Не удалось воспроизвести"),
    ("unexpected internal failure", "Не удалось воспроизвести"),
])
def test_error_messages_are_short_and_safe(fast_window, detail, expected):
    from ui.main_window import _playback_failure_message
    assert expected in _playback_failure_message(detail)[1]


def test_retry_after_error_freshly_resolves_same_queue_track(fast_window, qtbot):
    window, engine, service, calls, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    first_url = engine.info.url
    engine.reject("HTTPError 403")
    window._player_bar.retry_button.click()
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    assert engine.info.query == query("A") and engine.info.url != first_url
    assert len(window._playlist.items) == 1 and len(calls) == 2


def test_skip_after_terminal_error_uses_queue_next(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    engine.reject("HTTPError 403")
    window._player_bar.skip_button.click()
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    assert window._playlist.current_index == 1


def test_new_selection_clears_terminal_error(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    engine.reject("HTTPError 403")
    window._play_queue_item(window._playlist.play_at_index(1))
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    assert window._player_bar.playback_state == "PLAYING"
    assert not window._player_bar.retry_button.isVisible() or not window._player_bar.isVisible()


def test_playing_paused_and_ended_are_distinct(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    assert window._player_bar.playback_state == "PLAYING"
    engine.pause()
    assert window._player_bar.playback_state == "PAUSED"
    window._on_playback_finished()
    assert window._player_bar.playback_state == "ENDED"


def test_stale_old_engine_error_does_not_cover_new_track(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    old_generation = engine.gen
    window._play_queue_item(window._playlist.play_at_index(1))
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    window._on_terminal_source_failure(old_generation, "HTTPError 403")
    assert window._player_bar.playback_state == "PLAYING"


def test_no_history_on_failed_attempt_then_one_on_success(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    original = service.resolver
    attempts = [0]
    def flaky(source):
        attempts[0] += 1
        if attempts[0] == 1:
            raise TimeoutError("fixture")
        return original(source)
    monkeypatch.setattr(service, "resolver", flaky)
    with patch.object(window._db, "add_to_history") as history:
        window._play_queue_item(window._playlist.play_at_index(0))
        qtbot.waitUntil(lambda: not window._pending_playback)
        assert history.call_count == 0
        window._player_bar.retry_button.click()
        qtbot.waitUntil(lambda: engine.info is not None)
        assert history.call_count == 1


def test_starting_state_can_be_cancelled_before_confirmed_start(fast_window, qtbot, monkeypatch):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    def delayed_start(info, **_kwargs):
        engine.gen += 1
        engine.info = info
        engine.calls.append(info)
        engine._state = 3
        engine.playback_state_changed.emit(3)
    monkeypatch.setattr(engine, "play_stream", delayed_start)
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    assert window._player_bar.playback_state == "STARTING"
    window._player_bar._play_btn.click()
    assert not engine.has_source() and window._player_bar.playback_state == "IDLE"


def test_pause_while_confirmed_stream_buffers(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    engine._state = 3
    engine.playback_state_changed.emit(3)
    window._player_bar._play_btn.click()
    assert engine._state == 2 and window._player_bar.playback_state == "PAUSED"


def test_failed_b_retry_targets_b_not_sounding_a(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    accepted_title = window._player_bar._title.full_text()
    original = service.resolver
    failures = [0]
    def flaky(source):
        if source == query("B") and failures[0] == 0:
            failures[0] += 1
            raise TimeoutError("fixture")
        return original(source)
    monkeypatch.setattr(service, "resolver", flaky)
    window._play_queue_item(window._playlist.play_at_index(1))
    qtbot.waitUntil(lambda: window._player_bar.playback_state == "ERROR")
    assert engine.info.query == query("A")
    assert "B" in window._player_bar.playback_status.text()
    assert window._player_bar._title.full_text() == accepted_title
    window._player_bar.retry_button.click()
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    assert len(window._playlist.items) == 2


def test_failed_b_skip_reaches_c_without_retrying_b(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B"), track("C")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    original = service.resolver
    def fail_b(source):
        if source == query("B"):
            raise TimeoutError("fixture")
        return original(source)
    monkeypatch.setattr(service, "resolver", fail_b)
    window._play_queue_item(window._playlist.play_at_index(1))
    qtbot.waitUntil(lambda: window._player_bar.playback_state == "ERROR")
    window._player_bar.skip_button.click()
    qtbot.waitUntil(lambda: engine.info.query == query("C"))
    assert window._playlist.current_index == 2


def test_recovery_cancel_from_primary_button_stops_and_ignores_late_result(fast_window, qtbot, monkeypatch):
    from test_remote_recovery import prepared
    window, engine, service, _, _, _ = prepared(fast_window, qtbot, monkeypatch)
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        entered.set()
        gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    try:
        engine.remote_stream_failed.emit(engine.gen, "transport")
        qtbot.waitUntil(entered.is_set)
        window._player_bar._play_btn.click()
        assert window._remote_recovery is None
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    assert not engine.has_source() and window._player_bar.playback_state == "IDLE"


def test_retry_spam_while_new_request_pending_starts_one_request(fast_window, qtbot, monkeypatch):
    window, engine, service, calls, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        entered.set()
        gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    engine.reject("HTTPError 403")
    try:
        window._player_bar.retry_button.click()
        qtbot.waitUntil(entered.is_set)
        for _ in range(20):
            window._player_bar.retry_button.click()
        assert len(calls) == 1
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    assert len(calls) == 2 and engine.info.query == query("A")


def test_rapid_a_b_c_old_resolves_cannot_replace_c(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    gates = {query("A"): threading.Event(), query("B"): threading.Event()}
    original = service.resolver
    def resolve(source):
        if source in gates:
            gates[source].wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", resolve)
    try:
        for name in "ABC":
            window._request_playback(query(name))
        gates[query("B")].set()
        qtbot.waitUntil(lambda: engine.info is not None and engine.info.query == query("C"))
        gates[query("A")].set()
    finally:
        for gate in gates.values():
            gate.set()
    qtbot.waitUntil(service.is_idle)
    assert engine.info.query == query("C") and window._player_bar.playback_state == "PLAYING"


def test_retry_a_then_next_b_ignores_late_a(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        if source == query("A"):
            entered.set()
            gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    engine.reject("HTTPError 403")
    try:
        window._player_bar.retry_button.click()
        qtbot.waitUntil(entered.is_set)
        window.play_next_track()
        qtbot.waitUntil(lambda: engine.info.query == query("B"))
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)
    assert engine.info.query == query("B") and window._player_bar.playback_state == "PLAYING"


def test_recovery_success_returns_to_playing_presentation(fast_window, qtbot, monkeypatch):
    from test_remote_recovery import prepared, recovered
    window, engine, _, _, native, seeks = prepared(fast_window, qtbot, monkeypatch)
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    assert window._player_bar.playback_state == "RECOVERING"
    recovered(window, engine, native, seeks, qtbot)
    assert window._player_bar.playback_state == "PLAYING"


def test_recovery_exhaustion_exposes_terminal_error(fast_window, qtbot, monkeypatch):
    from test_remote_recovery import prepared
    from test_playback_fast_start import payload
    window, engine, service, _, _, _ = prepared(fast_window, qtbot, monkeypatch)
    monkeypatch.setattr(service, "resolver", lambda source: payload(source, "1"))
    engine.remote_stream_failed.emit(engine.gen, "transport")
    qtbot.waitUntil(service.is_idle)
    assert window._player_bar.playback_state == "ERROR"
    assert window._player_bar.playback_status.text()


def test_outgoing_a_error_during_pending_b_cannot_cover_b(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        if source == query("B"):
            entered.set()
            gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    try:
        window._play_queue_item(window._playlist.play_at_index(1))
        qtbot.waitUntil(entered.is_set)
        engine.reject("HTTPError 403")
        assert window._player_bar.playback_state == "RESOLVING"
    finally:
        gate.set()
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    assert window._player_bar.playback_state == "PLAYING"
