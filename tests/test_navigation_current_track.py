"""Phase 16.4 navigation and accepted-current actions, without network/audio."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QWidget

import ui.main_window as main
from test_product_ui_scenarios import window


def _artist(w, name="Artist", browse_id="UC-A"):
    w._artist_origin = w._capture_navigation_entry()
    w._current_artist_data = {"name": name, "browse_id": browse_id}
    w._on_artist_fetch_completed({"name": name, "browse_id": browse_id,
                                  "top_tracks": [], "albums": []})


def _album(w, title="Album", browse_id="MPREb-A", artist_id="UC-A"):
    w._album_origin = w._capture_navigation_entry()
    w._current_album_data = {"title": title, "browse_id": browse_id, "artist": "Artist"}
    w._on_album_fetch_completed({"title": title, "artist": "Artist", "cover_url": "",
                                 "year": "", "track_count": 0, "tracks": [],
                                 "artist_browse_id": artist_id})


def _accepted(w, *tracks, index=0, detached=False, state=main.STATE_PLAYING):
    w._playlist.set_tracks(list(tracks))
    w._playlist.play_at_index(index)
    accepted = w._playlist.items[index]
    w._playing_queue_entry = accepted
    w._playing_queue_key = w._playlist._track_key(accepted)
    w._detached_playing_key = w._playing_queue_key if detached else None
    w._current_track_info = SimpleNamespace(url="https://r1---sn.googlevideo.com/audio",
                                            webpage_url="https://www.youtube.com/watch?v=A")
    w._engine._state = state
    w._queue_is_playing = state == main.STATE_PLAYING
    return accepted


def test_search_artist_album_back_and_forward(window):
    w = window
    w._dashboard_search.setText("  artist  ")
    w._spotify_search._on_tab_clicked("Artists")
    _artist(w)
    _album(w)
    assert w._stacked_widget.currentWidget() is w._album_view_page
    w._on_album_back()
    assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._navigate_back()
    assert w._stacked_widget.currentWidget() is w._dashboard_page
    assert w._dashboard_search.text() == "  artist  "
    assert w._spotify_search._current_tab == "Artists"
    w._navigate_forward()
    assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._navigate_forward()
    assert w._stacked_widget.currentWidget() is w._album_view_page


def test_album_artist_back_returns_album(window):
    _album(window)
    _artist(window)
    window._on_artist_back()
    assert window._stacked_widget.currentWidget() is window._album_view_page


def test_forward_is_cleared_on_new_navigation_and_same_page_deduplicates(window):
    w = window
    w._navigate_to_page(w._library_page)
    w._navigate_to_page(w._settings_page)
    w._navigate_back()
    assert w._nav_forward_button.isEnabled()
    w._navigate_to_page(w._queue_page)
    assert not w._nav_forward_button.isEnabled()
    count = len(w._navigation_history)
    w._navigate_to_page(w._queue_page)
    assert len(w._navigation_history) == count


def test_history_is_bounded_and_holds_no_widgets(window):
    w = window
    before = len(w.findChildren(QWidget))
    for _ in range(1000):
        w._navigate_to_page(w._library_page)
        w._navigate_to_page(w._settings_page)
    assert len(w._navigation_history) == 64
    assert len(w.findChildren(QWidget)) == before
    assert all(not isinstance(value, QWidget) for entry in w._navigation_history
               for _, value in entry.payload)


def test_navigation_keyboard_and_button(window, qtbot):
    w = window
    w.show()
    w._navigate_to_page(w._library_page)
    qtbot.keyClick(w, Qt.Key.Key_Left, modifier=Qt.KeyboardModifier.AltModifier)
    assert w._stacked_widget.currentWidget() is w._dashboard_page
    w._nav_forward_button.click()
    assert w._stacked_widget.currentWidget() is w._library_page
    qtbot.keyClick(w, Qt.Key.Key_Left, modifier=Qt.KeyboardModifier.AltModifier)
    qtbot.keyClick(w, Qt.Key.Key_Right, modifier=Qt.KeyboardModifier.AltModifier)
    assert w._stacked_widget.currentWidget() is w._library_page


def test_search_scroll_and_library_context_restored(window, qtbot):
    w = window
    w.show()
    w._spotify_search._content_widget.setMinimumHeight(1800)
    qtbot.wait(30)
    bar = w._spotify_search._scroll_area.verticalScrollBar()
    if bar.maximum() == 0:
        pytest.skip("Offscreen viewport has no search scroll range")
    bar.setValue(min(250, bar.maximum()))
    value = bar.value()
    _artist(w)
    w._navigate_back()
    qtbot.waitUntil(lambda: abs(bar.value() - value) <= 2)
    w._navigate_to_page(w._library_page)
    w._library_page.tabs.setCurrentIndex(2)
    w._library_page.filter.setText("кириллица")
    w._navigate_to_page(w._settings_page)
    w._navigate_back()
    assert w._library_page.tabs.currentIndex() == 2
    assert w._library_page.filter.text() == "кириллица"


def test_stale_artist_result_does_not_replace_restored_artist(window):
    w = window
    _artist(w, "A", "UC-A")
    old = w._artist_generation
    _album(w)
    w._navigate_back()
    assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._accept_artist_result(old, {"name": "B", "browse_id": "UC-B",
                                  "top_tracks": [], "albums": []})
    assert w._displayed_artist_data["browse_id"] == "UC-A"


def test_back_during_same_kind_reload_rejects_late_previous_result(window):
    w = window
    _artist(w, "A", "UC-A")
    _artist(w, "B", "UC-B")
    stale = w._artist_generation
    with patch.object(main.QThread, "start"):
        w._navigate_back()
        assert w._navigation_pending is not None
        token = w._artist_generation
        w._accept_artist_result(stale, {"name": "B", "browse_id": "UC-B",
                                        "top_tracks": [], "albums": []})
        assert w._displayed_artist_data["browse_id"] == "UC-B"
        w._accept_artist_result(token, {"name": "A", "browse_id": "UC-A",
                                        "top_tracks": [], "albums": []})
    assert w._displayed_artist_data["browse_id"] == "UC-A"
    assert w._navigation_pending is None
    assert w._navigation_index == 1


def test_album_artist_link_uses_known_identity_and_back(window):
    w = window
    _album(w)
    assert w._album_view._artist_label.property("artistNavigable") is True
    with patch.object(main.QThread, "start"):
        QTest.mouseClick(w._album_view._artist_label, Qt.MouseButton.LeftButton)
        w._accept_artist_result(w._artist_generation,
                                {"name": "Artist", "browse_id": "UC-A", "top_tracks": [], "albums": []})
    assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._navigate_back()
    assert w._stacked_widget.currentWidget() is w._album_view_page


def test_saved_playlist_back_forward_keeps_list_and_occurrence(window):
    w = window
    manager = w._user_playlist_manager
    playlist_id = manager.create_playlist("Navigation")
    assert manager.add_track_to_playlist(playlist_id, {"video_id": "A", "title": "A", "artist": "Artist"})
    w._navigate_to_page(w._playlists_page)
    w._on_playlist_selected(playlist_id)
    assert w._stacked_widget.currentWidget() is w._current_playlist_page
    page = w._current_playlist_page
    page._tracks_list.setCurrentRow(0)
    w._on_playlist_back()
    assert w._stacked_widget.currentWidget() is w._playlists_page
    w._navigate_forward()
    assert w._stacked_widget.currentWidget() is page
    assert page._tracks_list.currentRow() == 0


def test_queue_jump_uses_accepted_occurrence_not_first_duplicate(window):
    w = window
    one = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A")
    two = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A")
    _accepted(w, one, two, index=1)
    with patch.object(w._engine, "has_source", return_value=True):
        w._render_playback_presentation()
        w._show_current_in_queue()
        assert w._queue_page.view.currentIndex().row() == 1
        assert w._stacked_widget.currentWidget() is w._queue_page
        w._navigate_back()
        assert w._stacked_widget.currentWidget() is w._dashboard_page


def test_detached_current_opens_queue_without_fake_selection(window):
    w = window
    track = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A")
    _accepted(w, track, detached=True)
    with patch.object(w._engine, "has_source", return_value=True):
        w._render_playback_presentation()
        w._show_current_in_queue()
        assert not w._queue_page.view.currentIndex().isValid()
        assert "вне очереди" in w._queue_page.current_label.full_text()


def test_pending_selection_does_not_change_current_navigation(window):
    w = window
    a = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A",
                           artist_browse_id="UC-A")
    b = main.TrackMetadata("B", "Other", "", "https://youtube.com/watch?v=B", "B",
                           artist_browse_id="UC-B")
    _accepted(w, a, b)
    w._playlist.play_at_index(1)
    w._pending_playback = True
    w._pending_queue_key = w._playlist._track_key(b)
    with patch.object(w._engine, "has_source", return_value=True), \
         patch.object(w, "_on_spotify_artist_selected") as open_artist:
        w._render_playback_presentation()
        w._open_current_artist()
        open_artist.assert_called_once()
        assert open_artist.call_args.args[0] == "UC-A"


@pytest.mark.parametrize("state", [main.STATE_PLAYING, main.STATE_PAUSED])
def test_accepted_playing_or_paused_has_navigation(window, state):
    w = window
    track = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A",
                               artist_browse_id="UC-A", album_browse_id="MPREb-A")
    _accepted(w, track, state=state)
    with patch.object(w._engine, "has_source", return_value=True):
        w._render_playback_presentation()
        assert w._player_bar._show_queue_action.isEnabled()
        assert w._player_bar._open_artist_action.isEnabled()
        assert w._player_bar._open_album_action.isEnabled()
        assert "YouTube" in w._player_bar._source_label.full_text()


def test_missing_artist_album_ids_disable_actions(window):
    w = window
    track = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A")
    _accepted(w, track)
    with patch.object(w._engine, "has_source", return_value=True):
        w._render_playback_presentation()
        assert w._player_bar._show_queue_action.isEnabled()
        assert not w._player_bar._open_artist_action.isEnabled()
        assert not w._player_bar._open_album_action.isEnabled()


def test_recovering_and_ended_keep_accepted_navigation_but_stopped_does_not(window):
    w = window
    track = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A")
    _accepted(w, track)
    with patch.object(w._engine, "has_source", return_value=True):
        w._remote_recovery = SimpleNamespace(state="refreshing")
        w._render_playback_presentation()
        assert w._player_bar.playback_state == "RECOVERING"
        assert w._player_bar._show_queue_action.isEnabled()
        w._remote_recovery = None
        w._playback_ended = True
        w._render_playback_presentation()
        assert w._player_bar._show_queue_action.isEnabled()
    w._playing_queue_entry = None
    w._render_playback_presentation()
    assert not w._player_bar._show_queue_action.isEnabled()


def test_playerbar_artist_navigation_enters_history(window):
    w = window
    track = main.TrackMetadata("A", "Artist", "", "https://youtube.com/watch?v=A", "A",
                               artist_browse_id="UC-A")
    _accepted(w, track)
    w._dashboard_search.setText("query")
    with patch.object(w._engine, "has_source", return_value=True), \
         patch.object(main.QThread, "start"):
        w._open_current_artist()
        w._accept_artist_result(w._artist_generation,
                                {"name": "Artist", "browse_id": "UC-A", "top_tracks": [], "albums": []})
    assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._navigate_back()
    assert w._stacked_widget.currentWidget() is w._dashboard_page
    assert w._dashboard_search.text() == "query"


def test_source_label_distinguishes_local_and_transport(window):
    w = window
    local = main.TrackMetadata("L", "Artist", "", "/tmp/track.mp3", "", track_id="local:/tmp/track.mp3")
    _accepted(w, local)
    with patch.object(w._engine, "has_source", return_value=True):
        assert "локальный файл" in w._accepted_source_label(local)
    remote = main.TrackMetadata("R", "Artist", "", "https://music.youtube.com/watch?v=A", "A")
    _accepted(w, remote)
    assert "YouTube" in w._accepted_source_label(remote)


@pytest.mark.parametrize("page, entity, payload", [
    ("artist", "Missing", (("local_artist", "Missing"),)),
    ("album", "local:Artist\x1fMissing",
     (("local_album_key", ("Artist", "Missing")),)),
])
def test_removed_local_detail_does_not_lock_navigation(window, page, entity, payload):
    w = window
    w._navigate_to_page(w._library_page)
    entry = main._NavigationEntry(page, entity, payload)
    w._restore_navigation_entry(0, entry)
    assert w._navigation_pending is None
    assert w._stacked_widget.currentWidget() is w._library_page
    assert w._nav_back_button.isEnabled()
