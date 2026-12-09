"""Phase 9B: authoritative mutations, native model wiring, no real network/audio."""
import json
import random
import time
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QModelIndex, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtTest import QTest
from PyQt6.sip import delete

import ui.main_window as main
from ui.queue_view import QueueModel
from test_product_ui_scenarios import window  # isolated native Qt/storage fixture
from test_release_scenarios import drain
from utils.cover_loader import CoverLoader


def track(name):
    return main.TrackMetadata(name, 'Artist', '', '', name, 123, '', f'youtube:{name}', 'Album')


def test_queue_navigation_fits_minimum_window(window):
    window.resize(1100, 680)
    window.show()
    drain()
    assert window.minimumSizeHint().height() <= 680
    assert window._queue_page.view.property('queueList') is True
    assert window._queue_widget.property('queueList') is True


def test_failure_restores_accepted_duplicate_occurrence(window):
    first, accepted = track('A'), track('A')
    window._playlist.set_tracks([first, accepted, track('X')])
    window._playlist.play_at_index(2)
    window._playing_queue_key = window._playlist._track_key(accepted)
    window._playing_queue_entry = accepted
    window._pending_playback = True
    window._from_queue = True
    with patch.object(window, '_fetch_lyrics_for_current_track'):
        window._on_resolve_failed('X', 'unavailable')
    assert window._playlist.current_index == 1
    assert window._playlist.get_current() is accepted


def queue(names='ABCD', current=0):
    q = main.PlaylistManager()
    q.set_tracks([track(name) for name in names])
    if names:
        q.play_at_index(current)
    return q


def names(q):
    return ''.join(item.title for item in q.items)


def step(q, direction=1, shuffle=False, repeat=main.REPEAT_OFF, automatic=False):
    index = q.adjacent_index(direction, shuffle=shuffle, repeat=repeat, automatic=automatic)
    return q.play_at_index(index) if index is not None else None


def shuffle(q):
    with patch.object(main.random, 'shuffle', random.Random(4).shuffle):
        q.traversal(shuffle=True)


def test_insert_next_and_batch_order(qapp):
    q = queue('ABC')
    selected = q.get_current()
    q.insert_next(track('X'))
    assert names(q) == 'AXBC'
    assert q.get_current() is selected
    q.insert_next_batch([track('Y'), track('Z')])
    assert names(q) == 'AYZXBC'
    assert [step(q).title for _ in range(3)] == list('YZX')


def test_append_keeps_selected_identity_and_duplicate_moves_tail(qapp):
    q = queue('ABC', 1)
    selected = q.get_current()
    q.add_track(track('X'))
    assert names(q) == 'ABCX' and q.current_index == 1
    q.add_track(q.items[0])
    assert names(q) == 'BCXA' and q.get_current() is selected
    q.add_track(selected)
    assert names(q) == 'CXAB' and q.get_current() is selected


def test_insert_existing_uses_duplicate_policy_and_current_noop(qapp):
    q = queue('ABC')
    q.insert_next(q.items[2])
    assert names(q) == 'ACB'
    q.insert_next(q.get_current())
    assert names(q) == 'ACB'
    q.insert_next_batch([track('X'), track('X'), q.get_current(), track('Y')])
    assert names(q) == 'AXYCB'


@pytest.mark.parametrize('source,target,current,expected', [(0, 3, 2, 1), (2, 0, 2, 0), (3, 1, 2, 3)])
def test_move_preserves_occurrence_and_index(qapp, source, target, current, expected):
    q = queue('ABCD', current)
    selected = q.get_current()
    q.move(source, target)
    assert q.get_current() is selected
    assert q.current_index == expected


@pytest.mark.parametrize('index', [0, 1, 3])
def test_remove_noncurrent_preserves_identity(qapp, index):
    q = queue('ABCD', 2)
    selected = q.get_current()
    q.remove_at(index)
    assert q.get_current() is selected
    assert len(q.items) == 3


def test_remove_current_detaches_selection_next_and_previous(qapp):
    q = queue('ABCD', 1)
    q.remove_at(1)
    assert names(q) == 'ACD' and q.current_index == -1
    assert step(q).title == 'C'
    q = queue('ABCD', 1)
    q.remove_at(1)
    assert step(q, -1).title == 'A'


def test_remove_current_shuffle_preserves_boundary(qapp):
    q = queue('ABCDE')
    shuffle(q)
    first = step(q, shuffle=True)
    traversal = q.traversal(shuffle=True)
    next_track = q.items[traversal['upcoming'][0]]
    previous = q.items[traversal['past'][-1]]
    q.remove_at(q.current_index)
    assert step(q, -1, shuffle=True) is previous
    # A fresh equivalent removal tests forward navigation independently.
    q = queue('ABCDE'); shuffle(q); step(q, shuffle=True)
    next_track = q.items[q.traversal(shuffle=True)['upcoming'][0]]
    q.remove_at(q.current_index)
    assert step(q, shuffle=True) is next_track


def test_empty_and_removed_only_item_operations(qapp):
    q = queue('')
    assert q.remove_at(0) is None
    assert not q.move(0, 1)
    q.clear_upcoming(shuffle=True)
    assert step(q) is None and step(q, -1) is None
    q.insert_next(track('X'))
    assert names(q) == 'X' and q.current_index == 0
    q.remove_at(0)
    q.insert_next_batch([track('Y'), track('Z')])
    assert q.current_index == -1
    assert step(q, shuffle=True, repeat=main.REPEAT_ONE, automatic=True).title == 'Y'
    assert step(q, shuffle=True, repeat=main.REPEAT_ONE, automatic=True).title == 'Z'


def test_remove_priority_restores_previous_next(qapp):
    q = queue('ABC')
    q.insert_next(track('X'))
    q.remove_at(1)
    assert step(q).title == 'B'


def test_shuffle_next_batch_and_previous(qapp):
    q = queue('ABCDE')
    shuffle(q)
    first = step(q, shuffle=True)
    before = [q.items[i] for i in q.traversal(shuffle=True)['past']]
    remaining = [q.items[i] for i in q.traversal(shuffle=True)['upcoming']]
    q.insert_next_batch([track('X'), track('Y')])
    assert [q.items[i] for i in q.traversal(shuffle=True)['past']] == before
    assert step(q, shuffle=True).title == 'X'
    assert step(q, shuffle=True).title == 'Y'
    assert step(q, -1, shuffle=True).title == 'X'
    assert step(q, -1, shuffle=True) is first
    assert step(q, shuffle=True).title == 'X'
    assert step(q, shuffle=True).title == 'Y'
    actual = [step(q, shuffle=True) for _ in remaining]
    assert actual == remaining


def test_shuffle_reorder_keeps_history_and_remaining(qapp):
    q = queue('ABCDE'); shuffle(q); step(q, shuffle=True)
    before = q.traversal(shuffle=True)
    history = [q.items[i] for i in before['past']]
    remaining = [q.items[i] for i in before['upcoming']]
    selected = q.get_current()
    q.move(0, 4)
    after = q.traversal(shuffle=True)
    assert [q.items[i] for i in after['past']] == history
    assert [q.items[i] for i in after['upcoming']] == remaining
    assert q.get_current() is selected


def test_explicit_replay_preserves_actual_shuffle_history(qapp):
    q = queue('ABCD'); shuffle(q)
    original = q.get_current()
    current = step(q, shuffle=True)
    q.insert_next(original)
    assert [q.items[i] for i in q.traversal(shuffle=True)['past']] == [original]
    assert step(q, shuffle=True) is original
    assert step(q, -1, shuffle=True) is current
    assert step(q, -1, shuffle=True) is original


@pytest.mark.parametrize('shuffled', [False, True])
def test_explicit_next_overrides_repeat_one_then_repeat_resumes(qapp, shuffled):
    q = queue('ABC'); shuffle(q)
    q.insert_next_batch([track('X'), track('Y')])
    assert step(q, shuffle=shuffled, repeat=main.REPEAT_ONE, automatic=True).title == 'X'
    assert step(q, shuffle=shuffled, repeat=main.REPEAT_ONE, automatic=True).title == 'Y'
    assert step(q, shuffle=shuffled, repeat=main.REPEAT_ONE, automatic=True).title == 'Y'


def test_clear_upcoming_keeps_current_and_history(qapp):
    q = queue('ABCD', 1)
    selected = q.get_current()
    q.clear_upcoming(shuffle=False)
    assert names(q) == 'AB' and q.get_current() is selected
    q = queue('ABCDE'); shuffle(q); step(q, shuffle=True)
    kept = [q.items[i] for i in q.traversal(shuffle=True)['past']] + [q.get_current()]
    q.clear_upcoming(shuffle=True)
    assert set(map(id, q.items)) == set(map(id, kept))
    assert step(q, shuffle=True) is None


def test_new_cycle_resets_history_and_avoids_immediate_repeat(qapp):
    q = queue('ABCD'); shuffle(q)
    for _ in range(3): step(q, shuffle=True)
    last = q.get_current()
    following = step(q, shuffle=True, repeat=main.REPEAT_ALL)
    assert following is not last
    assert len(q._shuffle_order) == 4
    assert len(q.traversal(shuffle=True)['past']) == 1


def test_duplicate_occurrences_survive_reorder(qapp):
    a = track('A'); duplicate = track('A')
    q = queue(''); q.set_tracks([a, duplicate, track('B')]); q.play_at_index(1)
    q.move(0, 2)
    assert q.get_current() is duplicate
    assert len(q.items) == 3


def test_session_restore_preserves_priority_and_shuffle(qapp):
    q = queue('ABCDE'); shuffle(q); step(q, shuffle=True)
    q.insert_next_batch([track('X'), track('Y')]); q.move(0, len(q.items) - 1)
    restored = main.PlaylistManager(); restored.set_tracks(q.items); restored.play_at_index(q.current_index)
    assert restored.restore_session(q.session_snapshot())
    assert restored.session_snapshot() == q.session_snapshot()
    assert step(restored, shuffle=True).title == 'X'


@pytest.mark.parametrize('session', [{'order': [999]}, {'priority': [0, 0]}, {'order': [0], 'cursor': True},
                                      {'order': 'bad'}, {'detached_next': -1}])
def test_bad_session_is_rejected_without_damaging_queue(qapp, session):
    q = queue('ABC')
    assert q.restore_session(session) is False
    assert names(q) == 'ABC'


def test_rapid_mutations_keep_indices_and_order_valid(qapp):
    q = queue('ABCDE'); shuffle(q)
    for i in range(100):
        selected = q.get_current()
        q.insert_next(track('X')); q.remove_at(q.find_index(track('X')))
        q.add_track(track('Y')); q.move(len(q.items) - 1, 0)
        assert q._track_key(q.get_current()) == q._track_key(selected)
        for idx in q._shuffle_order + q._priority_next:
            assert 0 <= idx < len(q.items)
        following = step(q, shuffle=True, repeat=main.REPEAT_ALL)
        assert following is not None


def test_native_model_shared_between_panel_and_screen(window):
    window._playlist.set_tracks([track('A'), track('B')])
    assert window._queue_page.view.model() is window._queue_widget.model() is window._queue_model
    assert window._queue_model.rowCount() == 2
    assert window._queue_model.data(window._queue_model.index(0), Qt.ItemDataRole.UserRole) is window._playlist.items[0]


def test_native_reorder_during_loading_preserves_identity_no_restart(window):
    q = window._playlist; q.set_tracks([track(name) for name in 'ABCD']); q.play_at_index(2)
    window._pending_playback = True; window._from_queue = True
    window._pending_queue_key = q._track_key(q.get_current())
    window._update_queue_widget()
    with patch.object(window._engine, 'play_stream') as play, patch.object(window._lyrics_widget, 'clear') as clear:
        q.move(0, 3); q.move(q.current_index, 0)
        assert q.get_current().title == 'C'
        assert 'Загрузка' in window._queue_model.data(window._queue_model.index(0))
        play.assert_not_called(); clear.assert_not_called()


def test_native_current_indicator_uses_accepted_state(window):
    q = window._playlist; q.set_tracks([track('A'), track('B')])
    window._playing_queue_key = q._track_key(q.items[0]); window._playing_queue_entry = q.items[0]
    with patch.object(window._engine, 'has_source', return_value=True):
        window._queue_is_playing = True; window._update_queue_widget()
        assert 'Играет' in window._queue_model.data(window._queue_model.index(0))
        q.play_at_index(1); window._pending_playback = True; window._pending_queue_key = q._track_key(q.items[1])
        window._update_queue_widget()
        assert 'Загрузка' in window._queue_model.data(window._queue_model.index(1))
        assert 'Играет' in window._queue_model.data(window._queue_model.index(0))
        window._queue_is_playing = False; window._update_queue_widget()
        assert 'Пауза' in window._queue_model.data(window._queue_model.index(0))


def test_queue_keyboard_and_context_actions_use_core(window):
    q = window._playlist; q.set_tracks([track(name) for name in 'ABC'])
    view = window._queue_page.view
    view.setCurrentIndex(window._queue_model.index(1))
    with patch.object(window, '_play_queue_item') as play, patch.object(window, '_command_toggle') as toggle:
        QTest.keyClick(view, Qt.Key.Key_Space)
        toggle.assert_called_once(); play.assert_not_called()
        QTest.keyClick(view, Qt.Key.Key_Return)
        play.assert_called_once_with(q.items[1])
    view.setCurrentIndex(window._queue_model.index(2))
    QTest.keyClick(view, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert names(q) == 'ACB'
    QTest.keyClick(view, Qt.Key.Key_Delete)
    assert names(q) == 'AB'
    menu = view.context_menu(window._queue_model.index(0))
    assert {a.text() for a in menu.actions()} >= {'Воспроизвести', 'Следующим', 'Удалить', 'Выше', 'Ниже'}
    menu.deleteLater()


def test_model_native_drop_move_and_stale_mime(window):
    q = window._playlist; q.set_tracks([track(name) for name in 'ABCD']); q.play_at_index(2)
    selected = q.get_current(); model = window._queue_model
    mime = model.mimeData([model.index(0)])
    assert model.dropMimeData(mime, Qt.DropAction.MoveAction, 4, 0, QModelIndex())
    assert names(q) == 'BCDA' and q.get_current() is selected
    assert not model.dropMimeData(mime, Qt.DropAction.MoveAction, 0, 0, QModelIndex())


def test_snapshot_roundtrip_order_album_and_no_autoplay(window):
    q = window._playlist; q.set_tracks([track(name) for name in 'ABC']); q.play_at_index(1)
    window._shuffle = True; window._on_shuffle_toggled(True)
    q.insert_next_batch([track('X'), track('Y')]); q.move(0, 4)
    window._save_queue_state(); raw = window._settings.value('queue_state')
    expected = names(q); selected = q.get_current().track_id
    q.clear(); window._settings.setValue('queue_state', raw)
    with patch.object(window._engine, 'play_stream') as play:
        window._restore_queue_state()
        play.assert_not_called()
    assert names(q) == expected and q.get_current().track_id == selected
    assert q.get_current().album == 'Album'
    assert step(q, shuffle=True).title == 'X'


@pytest.mark.parametrize('source', ['search', 'artist', 'album', 'recommendation'])
def test_play_next_handoff_all_sources_no_prefetch(window, source):
    window._playlist.set_tracks([track('A'), track('B')])
    data = dict(title='X', artist='Artist', video_id='X', track_id='youtube:X', duration_ms=123000, album='Album')
    with patch.object(window._streamer, 'resolve') as resolve, patch.object(window._engine, 'play_stream') as play:
        if source == 'search':
            from ui.spotify_search_widget import SearchResultItemWidget
            window._spotify_search.set_search_results({'Songs': [data]})
            window._spotify_search.findChildren(SearchResultItemWidget)[0]._next_btn.click()
        elif source == 'recommendation':
            window._recommendations_page.set_results('for_you', [data])
            window._recommendations_page.sections['for_you'][1].itemAt(0).widget()._next_btn.click()
        elif source == 'artist':
            window._on_artist_fetch_completed({'name': 'Artist', 'top_tracks': [data], 'albums': []})
            window._artist_view.next_track_btn.click()
        else:
            window._on_album_fetch_completed({'title': 'Album', 'artist': 'Artist', 'cover_url': '', 'year': '',
                                             'track_count': 1, 'tracks': [data]})
            menu = window._album_view._track_items[0].track_menu()
            next(a for a in menu.actions() if a.text() == 'Следующим').trigger()
            menu.deleteLater()
        assert names(window._playlist) == 'AXB'
        assert window._playlist.items[1].album == 'Album'
        resolve.assert_not_called(); play.assert_not_called()


def test_album_batch_action_preserves_track_order(window):
    window._playlist.set_tracks([track('A'), track('B')])
    data = [dict(video_id=name, title=name) for name in 'XYZ']
    window._on_album_fetch_completed({'title': 'Album', 'artist': 'Artist', 'cover_url': '', 'year': '',
                                     'track_count': 3, 'tracks': data})
    window._album_view._next_btn.click()
    assert names(window._playlist) == 'AXYZB'


def test_ui_clear_upcoming_preserves_audio_and_stop_clear_stops(window):
    window._playlist.set_tracks([track(name) for name in 'ABC'])
    window._playing_queue_key = 'youtube:A'; window._playing_queue_entry = window._playlist.items[0]
    with patch.object(window._engine, 'clear_source') as clear:
        window._queue_page.buttons['Очистить далее'].click()
        assert names(window._playlist) == 'A'; clear.assert_not_called()
        window._queue_page.buttons['Остановить и очистить'].click()
        assert names(window._playlist) == ''; clear.assert_called_once()


def test_cover_callback_model_destroyed_and_no_position_rebuild(window):
    saved = []
    model = QueueModel(queue('A'))
    model.queue.items[0].cover_url = 'https://example.invalid/cover'
    with patch.object(CoverLoader, 'load_cover', side_effect=lambda url, callback: saved.append(callback)):
        model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
    delete(model)
    saved[0](QPixmap(10, 10))
    with patch.object(window._queue_model, '_queue_changed') as rebuild:
        for position in range(0, 10000, 100): window._on_position(position)
        rebuild.assert_not_called()


def test_remove_loading_cancels_only_pending_and_preserves_old_source(window):
    q = window._playlist; q.set_tracks([track('A'), track('B'), track('C')]); q.play_at_index(1)
    window._playing_queue_key = 'youtube:A'; window._playing_queue_entry = q.items[0]
    window._pending_playback = True; window._from_queue = True; window._pending_queue_key = 'youtube:B'
    with patch.object(window._engine, 'clear_source') as stop, \
         patch.object(window._streamer, 'cancel_current_resolve') as cancel, \
         patch.object(window, '_fetch_lyrics_for_current_track'):
        window._remove_queue_item(1)
        assert q.get_current().title == 'A'
        assert window._pending_playback is False
        assert names(q) == 'AC'
        cancel.assert_called_once(); stop.assert_not_called()


def test_repeat_one_explicit_next_does_not_restart_outgoing_audio(window):
    q = window._playlist; q.set_tracks([track('A'), track('B')])
    window._playing_queue_key = 'youtube:A'; window._repeat_mode = main.REPEAT_ONE
    q.insert_next(track('X'))
    with patch.object(window._engine, 'has_source', return_value=True), \
         patch.object(window._engine, 'restart') as restart, patch.object(window, '_play_queue_item') as play:
        window.play_next_track(automatic=True)
        assert q.get_current().title == 'X'
        play.assert_called_once_with(q.get_current()); restart.assert_not_called()


def test_failed_priority_uses_phase3_rollback_then_skips_failed_next():
    import test_playback_scenarios as playback
    case = playback.WindowPlaybackTests(); case.setUp(); case.resolve_current()
    w = case.window
    w._playlist.insert_next(playback.c.ui.TrackMetadata('X', 'Artist', '', '', 'X'))
    w.play_next_track()
    w._on_resolve_failed('https://www.youtube.com/watch?v=X', 'unavailable')
    assert w._playlist.get_current().title == 'A'
    assert w._engine.title == 'A'
    w.play_next_track()
    assert w._playlist.get_current().title == 'B'
    assert w._pending_playback


def test_remove_accepted_source_then_eof_uses_actual_remaining_queue():
    import test_playback_scenarios as playback
    case = playback.WindowPlaybackTests(); case.setUp(); case.resolve_current()
    w = case.window
    generation = w._engine.source_generation()
    w._remove_queue_item(0)
    assert w._engine.has_source() and w._engine.source_generation() == generation
    assert w._playlist.current_index == -1
    w._playlist.move(1, 0)
    # Linear reorder means the new first upcoming item is the user-chosen C.
    w._on_playback_finished()
    assert w._playlist.get_current().title == 'C'
    before = len(w._streamer._pool.tasks)
    w._on_playback_finished()
    assert len(w._streamer._pool.tasks) == before


def test_remove_priority_near_eof_transitions_once_to_latest_queue():
    import test_playback_scenarios as playback
    case = playback.WindowPlaybackTests(); case.setUp(); case.resolve_current()
    w = case.window
    w._playlist.insert_next(playback.c.ui.TrackMetadata('X', '', '', '', 'X'))
    w._remove_queue_item(1)
    w._playlist.move(2, 1)
    w._on_playback_finished()
    assert w._playlist.get_current().title == 'C'
    before = len(w._streamer._pool.tasks)
    w._on_playback_finished()
    assert len(w._streamer._pool.tasks) == before


def test_detached_source_failure_does_not_stop_it():
    import test_playback_scenarios as playback
    case = playback.WindowPlaybackTests(); case.setUp(); case.resolve_current()
    w = case.window; w._remove_queue_item(0)
    w._playlist.insert_next(playback.c.ui.TrackMetadata('X', '', '', '', 'X'))
    w.play_next_track(); w._on_resolve_failed('X', 'unavailable')
    assert w._engine.has_source() and w._engine.title == 'A'
    assert w._playlist.current_index == -1
    w.play_next_track()
    assert w._playlist.get_current().title == 'B'


def test_restored_detached_selection_next_without_autoplay(window):
    q = window._playlist; q.set_tracks([track('A'), track('B')]); q.remove_at(0)
    window._save_queue_state(); raw = window._settings.value('queue_state')
    q.clear(); window._settings.setValue('queue_state', raw)
    with patch.object(window._engine, 'play_stream') as play:
        window._restore_queue_state()
        assert q.current_index == -1
        assert step(q).title == 'B'
        play.assert_not_called()


def test_duplicate_accepted_occurrence_removed_is_not_relabelled(window):
    first, second = track('A'), track('A')
    q = window._playlist; q.set_tracks([first, second, track('B')])
    window._playing_queue_key = first.track_id; window._playing_queue_entry = first
    with patch.object(window._engine, 'has_source', return_value=True), patch.object(window._engine, 'clear_source') as stop:
        window._remove_queue_item(0)
        assert window._accepted_queue_index() is None
        assert 'Играет' not in window._queue_model.data(window._queue_model.index(0))
        stop.assert_not_called()


def test_album_actions_fill_missing_metadata_without_overwriting_provider(window):
    window._playlist.set_tracks([track('A')])
    data = [{'title': 'X', 'video_id': 'X'}, {'title': 'Y', 'video_id': 'Y', 'artist': 'Guest', 'album': 'Own'}]
    window._on_album_fetch_completed({'title': 'Release', 'artist': 'Artist', 'cover_url': '', 'year': '',
                                     'track_count': 2, 'tracks': data})
    window._album_view._next_btn.click()
    x, y = window._playlist.items[1:]
    assert (x.album, x.artist) == ('Release', 'Artist')
    assert (y.album, y.artist) == ('Own', 'Guest')


def test_role_decorations_bounded_and_reorder_does_not_redownload(window):
    pixmap = QPixmap(10, 10)
    saved = []
    q = window._playlist
    q.set_tracks([main.TrackMetadata(str(i), '', f'https://example.invalid/{i}', '', str(i)) for i in range(50)])
    model = window._queue_model
    with patch.object(CoverLoader, 'load_cover', side_effect=lambda url, cb: (saved.append(url), cb(pixmap))):
        for i in range(50): model.data(model.index(i), Qt.ItemDataRole.DecorationRole)
        assert len(model._decorations) == 32
        latest = q.items[-1]
        q.move(49, 0)
        before = len(saved)
        model.data(model.index(0), Qt.ItemDataRole.DecorationRole)
        assert q.items[0] is latest and len(saved) == before
