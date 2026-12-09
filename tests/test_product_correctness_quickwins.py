"""Phase 16.0: saved-row layout and accepted-track action boundaries."""
import threading
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt

from test_appearance_foundation import production_window
from test_playback_fast_start import fast_window, query, track
from ui.widgets import TrackItemWidget


@pytest.mark.parametrize("width", [380, 500, 700, 1000])
def test_saved_row_text_has_space_and_controls_fit(qapp, width):
    row = TrackItemWidget("A very long song title " * 12, "A long artist " * 12,
                          "A long album " * 12, "03:00")
    row.resize(width, 56)
    row.show()
    qapp.processEvents()
    assert row._title_label.width() > 0
    assert row._artist_label.width() > 0
    assert row._album_label.width() > 0
    assert row._duration_label.geometry().right() < row.width()
    assert row._fav_btn.geometry().right() < row.width()
    assert row._title_label.toolTip() == row._title_label.full_text()
    assert row._artist_label.toolTip() == row._artist_label.full_text()
    assert row._album_label.toolTip() == row._album_label.full_text()
    row.close()


@pytest.mark.parametrize("window_width", [1100, 1200, 1366, 1600])
def test_saved_pages_keep_title_and_artist_visible(production_window, qapp, window_width):
    window, _, _ = production_window
    favorite = {"video_id": "saved-favorite", "track_id": "youtube:saved-favorite",
                "title": "Favorite", "artist": "Artist", "duration": 180}
    window._db.toggle_favorite(favorite)
    window._db.add_to_history(dict(favorite, video_id="saved-history", track_id="youtube:saved-history"))
    playlist_id = window._user_playlist_manager.create_playlist("saved")
    window._user_playlist_manager.add_track_to_playlist(playlist_id, dict(
        favorite, video_id="saved-playlist", track_id="youtube:saved-playlist", duration=180000))
    window.resize(window_width, 720)
    window.show()
    for page, list_widget in ((window._favorites_page, window._favorites_widget),
                              (window._history_page, window._history_widget)):
        if page is window._favorites_page:
            window._load_favorites()
        else:
            window._load_history_from_db()
        window._stacked_widget.setCurrentWidget(page)
        qapp.processEvents()
        row = list_widget.itemWidget(list_widget.item(0))
        assert row._title_label.width() > 0 and row._artist_label.width() > 0
        assert row._fav_btn.geometry().right() <= row.width()
    window._show_playlist_page(window._user_playlist_manager.get_playlist(playlist_id))
    qapp.processEvents()
    page = window._current_playlist_page
    row = page._tracks_list.itemWidget(page._tracks_list.item(0))
    assert row._title_label.width() > 0 and row._artist_label.width() > 0
    assert row._fav_btn.geometry().right() <= row.width()


def test_playerbar_favorite_stays_on_accepted_a_while_b_resolves(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None and engine.info.query == query("A"))
    gate = threading.Event()
    entered = threading.Event()
    original = service.resolver
    def slow(source):
        if source == query("B"):
            entered.set(); gate.wait(3)
        return original(source)
    monkeypatch.setattr(service, "resolver", slow)
    try:
        window._play_queue_item(window._playlist.play_at_index(1))
        qtbot.waitUntil(entered.is_set)
        window._on_fav_clicked()
        assert window._db.is_favorite("youtube:A")
        assert not window._db.is_favorite("youtube:B")
    finally:
        gate.set()
    qtbot.waitUntil(service.is_idle)


def test_playerbar_favorite_works_for_detached_paused_track(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    window._remove_queue_item(0)
    engine.pause()
    window._on_fav_clicked()
    assert window._db.is_favorite("youtube:A")
    assert window._player_bar._fav_btn.active


def test_playerbar_favorite_write_failure_does_not_change_state(fast_window, qtbot, monkeypatch):
    window, engine, _, _, _ = fast_window
    window._playlist.set_tracks([track("A")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None)
    monkeypatch.setattr(window._db, "toggle_favorite", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    window._on_fav_clicked()
    assert not window._db.is_favorite("youtube:A")
    assert not window._player_bar._fav_btn.active


def test_playerbar_favorite_survives_failed_replacement_then_switches_on_accept(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    window._playlist.set_tracks([track("A"), track("B")])
    window._play_queue_item(window._playlist.play_at_index(0))
    qtbot.waitUntil(lambda: engine.info is not None and engine.info.query == query("A"))
    original = service.resolver
    monkeypatch.setattr(service, "resolver", lambda source: (_ for _ in ()).throw(RuntimeError("offline"))
                        if source == query("B") else original(source))
    window._play_queue_item(window._playlist.play_at_index(1))
    qtbot.waitUntil(lambda: not window._pending_playback)
    window._on_fav_clicked()
    assert window._db.is_favorite("youtube:A")
    assert not window._db.is_favorite("youtube:B")
    monkeypatch.setattr(service, "resolver", original)
    window._play_queue_item(window._playlist.play_at_index(1))
    qtbot.waitUntil(lambda: engine.info.query == query("B"))
    window._update_fav_button()
    assert not window._player_bar._fav_btn.active
    window._on_fav_clicked()
    assert window._db.is_favorite("youtube:B")
    assert window._player_bar._fav_btn.active


@pytest.mark.parametrize("origin", ["favorite", "history"])
@pytest.mark.parametrize("seconds", [0, 1, 180, 3600])
def test_saved_duration_transfer_uses_milliseconds(production_window, origin, seconds):
    window, _, _ = production_window
    playlist_id = window._user_playlist_manager.create_playlist(f"transfer-{origin}-{seconds}")
    entry = {"video_id": f"{origin}-{seconds}", "track_id": f"youtube:{origin}-{seconds}",
             "title": "Duration", "artist": "Artist", "duration": seconds}
    if origin == "favorite":
        window._add_fav_to_playlist(playlist_id, entry)
    else:
        window._add_history_to_playlist(playlist_id, entry)
    saved = window._user_playlist_manager.get_playlist_tracks(playlist_id)
    assert len(saved) == 1
    assert saved[0].duration == seconds * 1000
    assert window._metadata_from_data({"duration": saved[0].duration}).duration_s == seconds


def test_history_click_does_not_write_before_confirmed_start(production_window):
    window, _, _ = production_window
    entry = {"video_id": "history-a", "track_id": "youtube:history-a",
             "title": "History A", "artist": "Artist", "duration": 180}
    with patch.object(window, "_request_playback") as request, patch.object(window._db, "add_to_history") as write:
        window._on_history_play_clicked(entry)
    request.assert_called_once()
    write.assert_not_called()


def test_history_replay_writes_once_on_confirmed_start(fast_window, qtbot):
    window, engine, _, _, _ = fast_window
    entry = {"video_id": "A", "track_id": "youtube:A", "query": query("A"),
             "title": "History A", "artist": "Artist", "duration": 180}
    with patch.object(window._db, "add_to_history", wraps=window._db.add_to_history) as write:
        window._on_history_play_clicked(entry)
        qtbot.waitUntil(lambda: engine.info is not None and engine.info.query == query("A"))
        assert write.call_count == 1
    assert len(window._db.get_history()) == 1
    window._load_history_from_db()
    row = window._history_widget.itemWidget(window._history_widget.item(0))
    assert row._play_icon.text() == "▶"
    assert row.property("playing") is True


def test_history_failed_attempts_then_start_write_once(fast_window, qtbot, monkeypatch):
    window, engine, service, _, _ = fast_window
    entry = {"video_id": "A", "track_id": "youtube:A", "query": query("A"),
             "title": "History A", "artist": "Artist", "duration": 180}
    original = service.resolver
    calls = [0]
    def fail_twice(source):
        calls[0] += 1
        if calls[0] <= 2:
            raise RuntimeError("offline")
        return original(source)
    monkeypatch.setattr(service, "resolver", fail_twice)
    with patch.object(window._db, "add_to_history", wraps=window._db.add_to_history) as write:
        for _ in range(2):
            window._on_history_play_clicked(entry)
            qtbot.waitUntil(lambda: not window._pending_playback)
        assert write.call_count == 0
        window._on_history_play_clicked(entry)
        qtbot.waitUntil(lambda: engine.info is not None and engine.info.query == query("A"))
        assert write.call_count == 1


def test_playlist_row_actions_have_live_side_effects(production_window, monkeypatch):
    window, _, _ = production_window
    source = window._user_playlist_manager.create_playlist("source")
    target = window._user_playlist_manager.create_playlist("target")
    data = {"video_id": "playlist-a", "track_id": "youtube:playlist-a",
            "title": "Playlist A", "artist": "Artist", "duration": 180000}
    assert window._user_playlist_manager.add_track_to_playlist(source, data)
    page = window._current_playlist_page = None
    window._show_playlist_page(window._user_playlist_manager.get_playlist(source))
    page = window._current_playlist_page
    item = page._tracks_list.item(0)
    row = page._tracks_list.itemWidget(item)
    row.fav_clicked.emit()
    assert window._db.is_favorite("youtube:playlist-a")
    assert row._is_favorite

    from PyQt6.QtWidgets import QMenu
    def choose_target(menu, *_):
        action = next(action for action in menu.actions() if action.text() == "target")
        action.trigger()
    monkeypatch.setattr(QMenu, "exec", choose_target)
    row.add_to_playlist_requested.emit()
    assert len(window._user_playlist_manager.get_playlist_tracks(target)) == 1


def test_playlist_row_favorite_loads_state_and_keeps_it_on_write_failure(production_window, monkeypatch):
    window, _, _ = production_window
    playlist_id = window._user_playlist_manager.create_playlist("source")
    data = {"video_id": "already-liked", "track_id": "youtube:already-liked",
            "title": "Liked", "artist": "Artist", "duration": 180000}
    assert window._user_playlist_manager.add_track_to_playlist(playlist_id, data)
    window._db.toggle_favorite(dict(data, duration=180))
    window._show_playlist_page(window._user_playlist_manager.get_playlist(playlist_id))
    page = window._current_playlist_page
    row = page._tracks_list.itemWidget(page._tracks_list.item(0))
    assert row._is_favorite
    monkeypatch.setattr(window._db, "toggle_favorite", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    row.fav_clicked.emit()
    assert row._is_favorite
    assert window._db.is_favorite("youtube:already-liked")


def test_playlist_add_failure_does_not_claim_success(production_window, monkeypatch):
    window, _, _ = production_window
    source = window._user_playlist_manager.create_playlist("source")
    target = window._user_playlist_manager.create_playlist("target")
    data = {"video_id": "failed-copy", "track_id": "youtube:failed-copy",
            "title": "Failed copy", "artist": "Artist", "duration": 180000}
    window._user_playlist_manager.add_track_to_playlist(source, data)
    window._show_playlist_page(window._user_playlist_manager.get_playlist(source))
    row = window._current_playlist_page._tracks_list.itemWidget(
        window._current_playlist_page._tracks_list.item(0))
    from PyQt6.QtWidgets import QMenu
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_: next(
        action for action in menu.actions() if action.text() == "target").trigger())
    monkeypatch.setattr(window._user_playlist_manager, "add_track_to_playlist", lambda *_: False)
    messages = []
    monkeypatch.setattr(window, "_append_log", messages.append)
    row.add_to_playlist_requested.emit()
    assert not window._user_playlist_manager.get_playlist_tracks(target)
    assert any("Не удалось добавить" in message for message in messages)
    assert not any(message.startswith("Added") for message in messages)


def test_existing_playlist_milliseconds_are_not_reconverted(production_window):
    window, _, _ = production_window
    playlist_id = window._user_playlist_manager.create_playlist("already-correct")
    data = {"video_id": "correct-ms", "track_id": "youtube:correct-ms", "duration": 180000}
    assert window._user_playlist_manager.add_track_to_playlist(playlist_id, data)
    assert window._user_playlist_manager.get_playlist_tracks(playlist_id)[0].duration == 180000
