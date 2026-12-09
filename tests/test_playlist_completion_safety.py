"""Phase 16.3: saved playlist editing and bounded queue recovery, offline."""
import json
import sqlite3
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox

from test_product_ui_scenarios import window
from test_queue_ux_scenarios import track
from ui.main_window import PlaylistManager


def _page(window, names="ABC"):
    manager = window._user_playlist_manager
    playlist_id = manager.create_playlist("editable")
    for name in names:
        assert manager.add_track_to_playlist(playlist_id, {
            "video_id": name, "track_id": "youtube:" + name,
            "title": name, "artist": "Artist", "duration": 180000,
        })
    window._show_playlist_page(manager.get_playlist(playlist_id))
    return playlist_id, window._current_playlist_page


def _titles(items):
    return [item.title for item in items]


def test_remove_middle_occurrence_keeps_media_favorites_and_queue(window):
    playlist_id, page = _page(window)
    rows = page._tracks
    window._db.toggle_favorite({"video_id": "B", "track_id": "youtube:B", "title": "B"})
    window._playlist.set_tracks([track("B")])
    accepted = window._playlist.items[0]
    assert page._remove_track(rows[1].id)
    assert _titles(page._tracks) == ["A", "C"]
    assert _titles(window._user_playlist_manager.get_playlist_tracks(playlist_id)) == ["A", "C"]
    assert window._playlist_list_widget._playlist_widgets[playlist_id]._track_count_label.text() == "2 tracks"
    assert window._db.is_favorite("youtube:B")
    assert window._playlist.items[0] is accepted


def test_remove_uses_row_id_even_when_display_metadata_matches(window):
    playlist_id, page = _page(window, "")
    manager = window._user_playlist_manager
    for identity in ("youtube:version-one", "youtube:version-two"):
        assert manager.add_track_to_playlist(playlist_id, {
            "video_id": "same-video", "track_id": identity,
            "title": "Same", "artist": "Artist", "duration": 180000,
        })
    page.refresh()
    removed_id = page._tracks[1].id
    menu = page._track_menu(removed_id)
    next(a for a in menu.actions() if a.text() == "Удалить из плейлиста").trigger()
    menu.deleteLater()
    assert [row.id for row in manager.get_playlist_tracks(playlist_id)] == [page._tracks[0].id]
    assert page._tracks[0].track_id == "youtube:version-one"


def test_reorder_up_down_persists_and_does_not_restart_playback(window):
    playlist_id, page = _page(window)
    accepted = track("B")
    window._playlist.set_tracks([accepted])
    with patch.object(window._engine, "play_stream") as play:
        row_id = page._tracks[1].id
        assert page._move_track(row_id, -1)
        assert _titles(page._tracks) == ["B", "A", "C"]
        assert page._tracks_list.currentRow() == 0
        assert page._move_track(row_id, 1)
        play.assert_not_called()
    assert _titles(window._user_playlist_manager.get_playlist_tracks(playlist_id)) == ["A", "B", "C"]
    assert window._playlist.items[0] is accepted
    assert page._tracks[1].duration == 180000


def test_reorder_same_display_track_occurrences_by_row_id(window):
    playlist_id, page = _page(window, "")
    for identity in ("youtube:version-one", "youtube:version-two"):
        window._user_playlist_manager.add_track_to_playlist(playlist_id, {
            "video_id": "same-video", "track_id": identity,
            "title": "Same", "artist": "Artist", "duration": 180000,
        })
    page.refresh()
    second = page._tracks[1].id
    assert page._move_track(second, -1)
    assert [row.id for row in window._user_playlist_manager.get_playlist_tracks(playlist_id)][0] == second


@pytest.mark.parametrize("operation", ["remove", "reorder"])
def test_playlist_storage_failure_keeps_visible_order(window, monkeypatch, operation):
    playlist_id, page = _page(window)
    before = [row.id for row in page._tracks]
    method = "remove_track_from_playlist" if operation == "remove" else "reorder_playlist_tracks"
    monkeypatch.setattr(window._db, method, lambda *_: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    if operation == "remove":
        assert not page._remove_track(before[1])
    else:
        assert not page._move_track(before[1], -1)
    assert [row.id for row in page._tracks] == before
    assert [row.id for row in window._user_playlist_manager.get_playlist_tracks(playlist_id)] == before


def test_playlist_keyboard_and_context_actions(window):
    _, page = _page(window)
    page._tracks_list.setCurrentRow(1)
    selected = []
    page.track_selected.connect(selected.append)
    with patch.object(window, "_play_track_from_data") as play:
        QTest.keyClick(page._tracks_list, Qt.Key.Key_Return)
        play.assert_called_once()
    assert selected[-1]["title"] == "B"
    QTest.keyClick(page._tracks_list, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert _titles(page._tracks) == ["B", "A", "C"]
    QTest.keyClick(page._tracks_list, Qt.Key.Key_Delete)
    assert _titles(page._tracks) == ["A", "C"]
    menu = page._track_menu(page._tracks[0].id)
    assert {action.text() for action in menu.actions()} >= {
        "Воспроизвести", "Следующим", "В очередь", "В плейлист",
        "Избранное", "Выше", "Ниже", "Удалить из плейлиста",
    }
    next(action for action in menu.actions() if action.text() == "Избранное").trigger()
    assert window._db.is_favorite("youtube:A")
    menu.deleteLater()


def test_playlist_row_right_click_opens_live_menu(window, qapp, monkeypatch):
    _, page = _page(window)
    window.show()
    qapp.processEvents()
    row = page._tracks_list.itemWidget(page._tracks_list.item(0))
    seen = []
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_: seen.append({a.text() for a in menu.actions()}))
    point = row.rect().center()
    QApplication.sendEvent(row, QContextMenuEvent(QContextMenuEvent.Reason.Mouse,
                                                    point, row.mapToGlobal(point)))
    assert seen and "Удалить из плейлиста" in seen[-1]


def test_playlist_batch_add_and_next_use_queue_contract(window):
    _, page = _page(window)
    window._playlist.set_tracks([track("X"), track("Y")])
    page._next_all_btn.click()
    assert _titles(window._playlist.items) == ["X", "A", "B", "C", "Y"]
    assert window._playlist.traversal(shuffle=False)["upcoming"][:3] == [1, 2, 3]
    page._add_all_btn.click()
    assert _titles(window._playlist.items) == ["X", "Y", "A", "B", "C"]
    assert window._playlist.items[-1].duration_s == 180


def test_empty_playlist_batch_buttons_disabled(window):
    _, page = _page(window, "")
    assert not page._add_all_btn.isEnabled()
    assert not page._next_all_btn.isEnabled()
    assert not page._play_all_btn.isEnabled()


@pytest.mark.parametrize("width", [1100, 1366])
def test_playlist_and_queue_actions_fit_visible_page(window, qapp, width):
    _, page = _page(window)
    window.resize(width, 720)
    window.show()
    qapp.processEvents()
    for button in (page._play_all_btn, page._shuffle_btn, page._add_all_btn, page._next_all_btn):
        assert button.width() > 0
        assert page.rect().contains(page.mapFromGlobal(button.mapToGlobal(button.rect().center())))
    window._stacked_widget.setCurrentWidget(window._queue_page)
    qapp.processEvents()
    for button in window._queue_page.buttons.values():
        assert button.width() > 0
        assert window._queue_page.rect().contains(
            window._queue_page.mapFromGlobal(button.mapToGlobal(button.rect().center())))


def test_append_batch_matches_repeated_add_policy_with_duplicates(qapp):
    first = PlaylistManager(); second = PlaylistManager()
    base = [track("A"), track("B"), track("C")]
    first.set_tracks(base); second.set_tracks(base)
    first.play_at_index(1); second.play_at_index(1)
    incoming = [track("A"), track("X"), track("A"), track("Y")]
    for item in incoming:
        first.add_track(item)
    second.append_batch(incoming)
    assert _titles(first.items) == _titles(second.items)
    assert first.current_index == second.current_index
    assert first.session_snapshot() == second.session_snapshot()


def test_append_batch_empty_and_duplicate_legacy_queue_matches_single_add(qapp):
    for original in ([], [track("A"), track("A"), track("B")]):
        sequential, batch = PlaylistManager(), PlaylistManager()
        sequential.set_tracks(original); batch.set_tracks(original)
        for item in (track("A"), track("C")):
            sequential.add_track(item)
        batch.append_batch([track("A"), track("C")])
        assert _titles(batch.items) == _titles(sequential.items)
        assert batch.current_index == sequential.current_index


def test_playlist_next_batch_respects_shuffle_priority_and_repeat_one(window):
    _, page = _page(window)
    queue = window._playlist
    queue.set_tracks([track("X"), track("Y")])
    window._shuffle = True
    queue.traversal(shuffle=True)
    page._next_all_btn.click()
    assert [queue.items[i].title for i in queue.traversal(shuffle=True)["upcoming"][:3]] == list("ABC")
    assert queue.items[queue.adjacent_index(1, shuffle=True, repeat=2, automatic=True)].title == "A"


def test_save_queue_playlist_deduplicates_without_saving_detached_source(window, monkeypatch):
    window._playlist.set_tracks([track("A"), track("A"), track("B")])
    window._playing_queue_entry = track("DETACHED")
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("saved queue", True))
    window._save_queue_as_playlist()
    saved = window._user_playlist_manager.get_playlist_by_name("saved queue")
    rows = window._user_playlist_manager.get_playlist_tracks(saved.id)
    assert _titles(rows) == ["A", "B"]
    assert all(row.duration == 123000 for row in rows)
    assert all(row.track_id.startswith("youtube:") for row in rows)
    assert "повторы пропущены: 1" in window.statusBar().currentMessage()
    assert window._metadata_from_data({"duration": rows[0].duration}).duration_s == 123


def test_save_queue_empty_conflict_and_storage_failure(window, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("same", True))
    window._save_queue_as_playlist()
    assert window._user_playlist_manager.get_playlist_by_name("same") is None
    window._playlist.set_tracks([track("A")])
    window._save_queue_as_playlist()
    first = window._user_playlist_manager.get_playlist_by_name("same")
    window._playlist.set_tracks([track("B")])
    window._save_queue_as_playlist()
    assert _titles(window._user_playlist_manager.get_playlist_tracks(first.id)) == ["A"]
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("unwritten", True))
    monkeypatch.setattr(window._db, "create_playlist_with_tracks", lambda *_: (_ for _ in ()).throw(OSError("full")))
    window._save_queue_as_playlist()
    assert window._user_playlist_manager.get_playlist_by_name("unwritten") is None


def test_save_queue_batch_rolls_back_if_a_row_has_no_identity(qapp, tmp_path):
    from core.database import DatabaseManager
    db = DatabaseManager(tmp_path / "db.sqlite")
    with pytest.raises(ValueError):
        db.create_playlist_with_tracks("atomic", [
            {"video_id": "A", "title": "A", "duration": 180000},
            {"title": "broken", "duration": 180000},
        ])
    assert db.get_playlist_by_name("atomic") is None


def test_save_queue_write_lock_fails_with_phase_16_2_budget(qapp, tmp_path):
    import time
    from core.database import DatabaseManager
    db = DatabaseManager(tmp_path / "db.sqlite")
    holder = sqlite3.connect(db.db_path)
    holder.execute("BEGIN IMMEDIATE")
    try:
        start = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            db.create_playlist_with_tracks("busy", [{"video_id": "A", "title": "A"}])
        assert time.monotonic() - start < 1.0
    finally:
        holder.rollback(); holder.close()
    assert db.get_playlist_by_name("busy") is None


def test_save_queue_stores_stable_source_not_transient_backend_url(window, monkeypatch):
    item = track("stable-video")
    item.stream_url = "https://cdn.example.invalid/audio?token=private"
    window._playlist.set_tracks([item])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("stable source", True))
    window._save_queue_as_playlist()
    playlist = window._user_playlist_manager.get_playlist_by_name("stable source")
    saved = window._user_playlist_manager.get_playlist_tracks(playlist.id)[0]
    assert saved.stream_url == "https://www.youtube.com/watch?v=stable-video"


@pytest.mark.parametrize("button", ["Отмена", "Удалить"])
def test_delete_playlist_confirmation_preserves_other_data(window, monkeypatch, button):
    playlist_id, page = _page(window)
    window._playlist.set_tracks([track("A")])
    window._db.toggle_favorite({"video_id": "A", "track_id": "youtube:A", "title": "A"})
    def choose(dialog):
        next(item for item in dialog.buttons() if item.text() == button).click()
        return 0
    monkeypatch.setattr(QMessageBox, "exec", choose)
    with patch.object(window._engine, "clear_source") as stop, patch.object(window._engine, "play_stream") as play:
        window._playlist_list_widget._on_delete_playlist(playlist_id)
        stop.assert_not_called(); play.assert_not_called()
    assert (window._user_playlist_manager.get_playlist(playlist_id) is None) == (button == "Удалить")
    assert window._db.is_favorite("youtube:A")
    assert _titles(window._playlist.items) == ["A"]


def test_delete_playlist_db_failure_does_not_remove_ui(window, monkeypatch):
    playlist_id, _ = _page(window)
    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: (next(
        button for button in dialog.buttons() if button.text() == "Удалить").click(), 0)[1])
    monkeypatch.setattr(window._db, "delete_playlist", lambda *_: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    window._playlist_list_widget._on_delete_playlist(playlist_id)
    assert window._user_playlist_manager.get_playlist(playlist_id) is not None


def test_playlist_rename_control_uses_existing_backend(window, monkeypatch):
    playlist_id, _ = _page(window)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: ("renamed", True))
    window._playlist_list_widget._playlist_widgets[playlist_id]._rename_btn.click()
    assert window._user_playlist_manager.get_playlist(playlist_id).name == "renamed"
    assert window._playlist_list_widget._playlist_widgets[playlist_id]._name_label.text() == "renamed"


def test_queue_remove_and_clear_upcoming_undo_restores_session(window):
    queue = window._playlist
    queue.set_tracks([track(name) for name in "ABCD"])
    queue.play_at_index(0)
    window._shuffle = True
    queue.traversal(shuffle=True)
    before = queue.session_snapshot()
    window._repeat_mode = 2
    window._remove_queue_item(2)
    assert _titles(queue.items) == ["A", "B", "D"]
    assert window._queue_page.buttons["Отменить"].isEnabled()
    with patch.object(window._engine, "play_stream") as play:
        window._undo_queue_action()
        play.assert_not_called()
    assert _titles(queue.items) == list("ABCD")
    assert queue.session_snapshot() == before
    assert window._shuffle is True and window._repeat_mode == 2
    window._on_clear_upcoming()
    assert len(queue.items) == 1
    window._undo_queue_action()
    assert _titles(queue.items) == list("ABCD")
    assert queue.session_snapshot() == before
    window._flush_queue_side_effects()  # Coalesced durable/view side effects, core state above is synchronous.
    persisted = json.loads(window._settings.value("queue_state"))
    assert [row["title"] for row in persisted["items"]] == list("ABCD")


def test_queue_undo_restores_play_next_priority_and_shared_views(window):
    queue = window._playlist
    queue.set_tracks([track("A"), track("B"), track("C")])
    queue.insert_next_batch([track("X"), track("Y")])
    before = queue.session_snapshot()
    window._remove_queue_item(2)
    window._undo_queue_action()
    assert queue.session_snapshot() == before
    assert [queue.items[i].title for i in queue.traversal(shuffle=False)["upcoming"][:2]] == ["X", "Y"]
    assert window._queue_widget.model() is window._queue_page.view.model()
    assert window._queue_model.rowCount() == len(queue.items) == 5


def test_rapid_remove_undo_then_new_mutations_are_consistent(window):
    queue = window._playlist
    queue.set_tracks([track("A"), track("B"), track("C")])
    window._remove_queue_item(1)
    window._undo_queue_action()
    window._remove_queue_item(2)
    queue.add_track(track("X"))
    queue.move(2, 1)
    window._undo_queue_action()
    assert _titles(queue.items) == ["A", "X", "B"]
    assert 0 <= queue.current_index < len(queue.items)


def test_remove_current_then_undo_reattaches_without_audio_restart(window):
    queue = window._playlist
    queue.set_tracks([track("A"), track("B")])
    accepted = queue.items[0]
    window._playing_queue_entry = accepted
    window._playing_queue_key = queue._track_key(accepted)
    with patch.object(window._engine, "has_source", return_value=True), patch.object(window._engine, "play_stream") as play:
        window._remove_queue_item(0)
        assert queue.current_index == -1
        assert window._detached_playing_key == "youtube:A"
        window._undo_queue_action()
        play.assert_not_called()
    assert queue.items[0] is accepted
    assert queue.current_index == 0
    assert window._detached_playing_key is None


def test_new_queue_mutation_invalidates_old_undo(window):
    queue = window._playlist
    queue.set_tracks([track("A"), track("B")])
    window._remove_queue_item(1)
    queue.add_track(track("X"))
    assert not window._queue_page.buttons["Отменить"].isEnabled()
    window._undo_queue_action()
    assert _titles(queue.items) == ["A", "X"]


def test_play_all_replacement_undo_keeps_new_accepted_source_detached(window):
    queue = window._playlist
    queue.set_tracks([track("A"), track("B")])
    with patch.object(window, "_play_queue_item"), patch.object(window._engine, "has_source", return_value=True), \
         patch.object(window._engine, "play_stream") as play:
        window._play_all_tracks([{"video_id": "X", "title": "X", "duration_ms": 180000}])
        accepted = queue.items[0]
        window._playing_queue_entry = accepted
        window._playing_queue_key = queue._track_key(accepted)
        window._undo_queue_action()
        play.assert_not_called()
    assert _titles(queue.items) == ["A", "B"]
    assert queue.current_index == -1
    assert window._detached_playing_key == "youtube:X"
    assert queue.adjacent_index(1, shuffle=False, repeat=0) == 0


def test_stop_clear_undo_restores_queue_without_restarting(window):
    queue = window._playlist
    queue.set_tracks([track("A"), track("B")])
    with patch.object(window._engine, "play_stream") as play:
        window._on_clear_queue()
        assert not queue.items
        window._undo_queue_action()
        play.assert_not_called()
    assert _titles(queue.items) == ["A", "B"]
    assert window._playing_queue_entry is None
