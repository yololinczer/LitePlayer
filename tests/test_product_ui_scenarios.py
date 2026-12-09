"""Phase 8 product paths: native Qt, isolated storage and fake providers only."""
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QSettings, QTimer, Qt
from PyQt6.QtTest import QTest

import ui.main_window as main
from integrations.search_integration import fetch_artist_details
from ui.spotify_search_widget import SearchResultItemWidget
from utils.cover_loader import CoverLoader
from utils.track_identity import track_id
from test_release_scenarios import SilentEngine, drain


TRACK = {'video_id': 'same-id', 'track_id': 'youtube:same-id', 'title': 'Song',
         'artist': 'Artist', 'duration_ms': 123000, 'type': 'Song'}


@pytest.fixture
def window(qapp, tmp_path):
    db = main.DatabaseManager(tmp_path / 'db.sqlite')
    settings = QSettings(str(tmp_path / 'settings.ini'), QSettings.Format.IniFormat)
    with patch.object(main, 'DatabaseManager', return_value=db), \
         patch.object(main, 'QSettings', return_value=settings), \
         patch.object(main, 'AudioEngine', SilentEngine), \
         patch.object(main, 'GlobalHotkeys', return_value=None), \
         patch.object(CoverLoader, 'load_cover'):
        w = main.MainWindow()
        w._tick.stop()
        yield w
        w._lyrics_manager.clear()
        w._streamer.shutdown(0)
        w._recommendations.shutdown(0)
        w._discord_rpc.cleanup()
        for timer in w.findChildren(QTimer):
            timer.stop()
        w.deleteLater()
        drain()


def rows(window, tag='for_you'):
    layout = window._recommendations_page.sections[tag][1]
    return [layout.itemAt(i).widget() for i in range(layout.count())]


@pytest.mark.parametrize('result,state', [([TRACK], 'READY'), ([], 'EMPTY')])
def test_service_loading_result(window, result, state):
    service = window._recommendations
    with patch.object(service._pool, 'start'):
        service.request_for_you()
    assert window._recommendations_page.states['for_you'] == 'LOADING'
    service._accept_result('for_you', service._generations['for_you'], result)
    assert window._recommendations_page.states['for_you'] == state
    assert len(rows(window)) == len(result)


def test_refresh_error_retains_valid_rows_and_other_sections(window):
    service = window._recommendations
    page = window._recommendations_page
    page.set_results('for_you', [TRACK])
    page.set_results('mix', [TRACK])
    with patch.object(service._pool, 'start'):
        service.request_for_you()
    service._accept_error('for_you', service._generations['for_you'], 'private exception')
    assert page.states['for_you'] == 'ERROR'
    assert len(rows(window)) == len(rows(window, 'mix')) == 1
    assert 'private exception' not in page.sections['for_you'][0].text()
    with patch.object(service._pool, 'start'):
        service.request_for_you()
    service._accept_result('for_you', service._generations['for_you'], [TRACK])
    assert page.states['for_you'] == 'READY'


def test_stale_service_result_does_not_replace_new(window):
    service = window._recommendations
    with patch.object(service._pool, 'start'):
        service.request_for_you()
        old = service._generations['for_you']
        service.request_for_you()
    latest = dict(TRACK, title='B', video_id='B', track_id='youtube:B')
    service._accept_result('for_you', service._generations['for_you'], [latest])
    service._accept_result('for_you', old, [TRACK])
    assert rows(window)[0]._raw_data['title'] == 'B'


def test_track_change_clears_context_and_rejects_old_result(window):
    service = window._recommendations
    page = window._recommendations_page
    page.set_context(TRACK)
    page.set_results('mix', [TRACK])
    with patch.object(service._pool, 'start'):
        service.request_mix(TRACK)
    old = service._generations['mix']
    window._prepare_track_change()
    service._accept_result('mix', old, [TRACK])
    assert page.context is None
    assert rows(window, 'mix') == []
    assert window._recommendation_seed is None


def test_repeated_refresh_canonical_dedup_and_widget_cleanup(window):
    page = window._recommendations_page
    for _ in range(20):
        page.set_results('for_you', [TRACK, dict(TRACK, title='Other display')])
        drain()
    assert len(rows(window)) == 1
    assert len(page.findChildren(SearchResultItemWidget)) == 1


def test_empty_history_actual_engine(window, qtbot):
    window._navigate_to_page(window._recommendations_page)
    qtbot.waitUntil(lambda: window._recommendations_page.states.get('for_you') == 'EMPTY')
    assert rows(window) == []
    assert window._recommendations_page.states['mix'] == 'EMPTY'
    assert 'Послушайте' in window._recommendations_page.sections['for_you'][0].text()


def test_open_and_explicit_refresh_request_real_modes(window):
    window._recommendation_seed = TRACK
    window._recommendations_page.set_context(TRACK)
    with patch.object(window._recommendations, 'request_for_you') as personal, \
         patch.object(window._recommendations, 'request_similar_to') as similar, \
         patch.object(window._recommendations, 'request_mix') as mix:
        window._navigate_to_page(window._recommendations_page)
        window._recommendations_page.refresh_button.click()
        assert personal.call_count == similar.call_count == mix.call_count == 2
        similar.assert_called_with('Artist', limit=20)
        mix.assert_called_with(TRACK, limit=20)


@pytest.mark.parametrize('source', ['search', 'artist', 'album', 'recommendation'])
def test_all_sources_queue_and_play_same_identity(window, source):
    with patch.object(window, '_play_queue_item') as play:
        if source == 'search':
            window._spotify_search.set_search_results({'Songs': [TRACK]})
            row = window._spotify_search.findChildren(SearchResultItemWidget)[0]
            QTest.mouseClick(row._queue_btn, Qt.MouseButton.LeftButton)
            QTest.mouseClick(row._play_btn, Qt.MouseButton.LeftButton)
        elif source == 'recommendation':
            window._recommendations_page.set_results('for_you', [TRACK])
            row = rows(window)[0]
            QTest.mouseClick(row._queue_btn, Qt.MouseButton.LeftButton)
            QTest.mouseClick(row._play_btn, Qt.MouseButton.LeftButton)
        elif source == 'artist':
            window._on_artist_fetch_completed({'name': 'Artist', 'top_tracks': [TRACK], 'albums': []})
            view = window._artist_view
            QTest.mouseClick(view.add_track_btn, Qt.MouseButton.LeftButton)
            view._on_track_double_clicked(0, 0)
        else:
            window._on_album_fetch_completed({'title': 'Album', 'artist': 'Artist', 'cover_url': '',
                                             'year': '', 'track_count': 1, 'tracks': [TRACK]})
            window._album_view.add_track_requested.emit(TRACK)
            window._album_view.track_selected.emit(TRACK)
        assert len(window._playlist.items) == 1
        metadata = window._playlist.get_current()
        assert window._playlist._track_key(metadata) == track_id(TRACK)
        assert metadata.duration_s == 123
        play.assert_called_once_with(metadata)


def test_album_add_all_uses_existing_queue_without_autoplay(window):
    with patch.object(window, '_play_queue_item') as play:
        window._on_album_add_all([TRACK, dict(TRACK, video_id='B', track_id='youtube:B')])
    assert len(window._playlist.items) == 2
    assert window._playlist.current_index == 0
    play.assert_not_called()


def test_artist_api_shape_dedup_limits_and_partial_fields():
    data = {'name': 'Artist', 'songs': {'results': [dict(videoId='A', title='Title', duration='2:03')] * 2},
            'albums': {'results': [{'browseId': 'MPRE1', 'title': 'Album'}]},
            'singles': {'results': [{'browseId': 'MPRE1', 'title': 'Duplicate'}, None]}}
    with patch('ytmusicapi.YTMusic') as client:
        client.return_value.get_artist.return_value = data
        result = fetch_artist_details('UC1')
        client.return_value.get_artist.assert_called_once_with('UC1')
    assert len(result['top_tracks']) == len(result['albums']) == 1
    assert result['top_tracks'][0]['video_id'] == 'A'
    assert result['top_tracks'][0]['artist'] == 'Artist'
    assert main.MainWindow._metadata_from_data(result['top_tracks'][0]).duration_s == 123


@pytest.mark.parametrize('response', [None, [], {}, {'name': ''}])
def test_bad_artist_response_is_error_not_placeholder(response):
    with patch('ytmusicapi.YTMusic') as client:
        client.return_value.get_artist.return_value = response
        with pytest.raises(ValueError):
            fetch_artist_details('UC1')


def test_native_artist_worker_real_helper_and_back_invalidation(window, qtbot):
    with patch.object(main, 'fetch_artist_details', return_value={'name': 'Real', 'top_tracks': [TRACK],
                                                                'albums': []}) as fetch:
        window._on_spotify_artist_selected('UC1', {'name': 'Search label'})
        qtbot.waitUntil(lambda: not window._worker_threads)
        assert window._artist_view._artist_data['name'] == 'Real'
        assert len(window._artist_view._top_tracks) == 1
        fetch.assert_called_once_with('UC1')
    old = window._artist_generation
    window._on_artist_back()
    window._accept_artist_result(old, {'name': 'Stale'})
    assert window._stacked_widget.currentWidget() is window._dashboard_page


def test_search_categories_partial_results_limits_history(window):
    window._spotify_search.set_search_results({'Songs': [TRACK] * 100, 'Artists': [], 'Albums': []})
    window._spotify_search._on_tab_clicked('Songs')
    drain()
    assert len(window._spotify_search.findChildren(SearchResultItemWidget)) == 20
    assert 'Genres & Moods' not in window._spotify_search._tabs
    window._db.add_search_query('Artist Song')
    with patch.object(window._streamer, 'search') as search:
        window._on_search_text_changed('')
        search.assert_not_called()
    assert window._completer_model.stringList()


def test_shared_cover_loader_and_focus_controls(window):
    with patch.object(CoverLoader, 'load_cover') as cover:
        window._recommendations_page.set_results('for_you', [dict(TRACK, thumbnail='https://example.invalid/image')])
        assert cover.call_count == 1
    for button in (rows(window)[0]._queue_btn, rows(window)[0]._play_btn,
                   window._recommendations_page.refresh_button, window._nav_recommendations):
        assert button.accessibleName()
        assert button.focusPolicy() != Qt.FocusPolicy.NoFocus
    window._stacked_widget.setCurrentWidget(window._recommendations_page)
    window.show()
    with patch.object(window._engine, 'toggle') as toggle:
        button = rows(window)[0]._queue_btn
        button.setFocus()
        QTest.keyClick(button, Qt.Key.Key_Space)
        toggle.assert_not_called()
        assert len(window._playlist.items) == 1
    for width in (1100, 1600):
        window.resize(width, 800)
        drain()
        assert window._recommendations_page.width() <= window._stacked_widget.width()


def test_row_preserves_source_identity_and_duration(window):
    data = dict(TRACK, track_id='local:/tmp/a.mp3', stream_url='/tmp/a.mp3', duration_seconds=123)
    data.pop('duration_ms')
    window._spotify_search.set_search_results({'Songs': [data]})
    row = window._spotify_search.findChildren(SearchResultItemWidget)[0]
    with patch.object(window, '_play_queue_item'):
        row._play_btn.click()
    metadata = window._playlist.get_current()
    assert metadata.track_id == data['track_id']
    assert metadata.duration_s == 123


def test_confirmed_start_refreshes_after_stats_write_once(window):
    metadata = window._metadata_from_data(TRACK)
    window._playlist.add_track(metadata)
    window._playing_queue_key = window._playlist._track_key(metadata)
    window._stacked_widget.setCurrentWidget(window._recommendations_page)
    with patch.object(window._engine, 'source_generation', return_value=77), \
         patch.object(window, '_refresh_recommendations') as refresh, \
         patch.object(window._play_stats, 'record_play') as record:
        refresh.side_effect = lambda: record.assert_called_once()
        window._record_started_track(77)
        window._record_started_track(77)
        refresh.assert_called_once()
        record.assert_called_once()
    assert window._recommendations_page.context == track_id(TRACK)
    assert window._recommendation_seed['title'] == 'Song'


def test_favorite_refresh_visible_screen_only(window):
    with patch.object(window, '_refresh_recommendations') as refresh:
        window._refresh_favorites_ui()
        refresh.assert_not_called()
        window._stacked_widget.setCurrentWidget(window._recommendations_page)
        window._refresh_favorites_ui()
        refresh.assert_called_once()


def test_artist_failure_does_not_hide_search_results(window, qtbot):
    window._spotify_search.set_search_results({'Songs': [TRACK]})
    with patch.object(main, 'fetch_artist_details', side_effect=TimeoutError('private timeout')):
        window._on_spotify_artist_selected('UC1', {'name': 'Artist'})
        qtbot.waitUntil(lambda: not window._worker_threads)
    assert window._stacked_widget.currentWidget() is window._dashboard_page
    assert window._search_loading is False
    assert len(window._spotify_search._search_results['Songs']) == 1
    assert 'private timeout' not in window._spotify_search._search_status.text()


def test_search_and_artist_album_cards_keyboard_and_resize(window):
    from ui.spotify_search_widget import AlbumCard
    albums = [{'title': f'Album {i}', 'browse_id': f'MPRE{i}', 'type': 'Album'} for i in range(8)]
    window._spotify_search.set_search_results({'Albums': albums})
    window._spotify_search._on_tab_clicked('Albums')
    window.show()
    drain()
    grid = window._spotify_search._result_grids[0]
    for width in (1600, 1100):
        window.resize(width, 800)
        drain()
        columns = max(grid.getItemPosition(i)[1] for i in range(grid.count())) + 1
        assert columns <= max(1, min(4, (window._spotify_search.width() - 64) // 200))
    card = window._spotify_search.findChildren(AlbumCard)[0]
    with patch.object(window._streamer, 'search'), patch.object(main, 'fetch_album_tracks', return_value={}):
        received = []
        card.album_selected.connect(received.append)
        card.setFocus()
        QTest.keyClick(card, Qt.Key.Key_Return)
        assert received[0]['browse_id'] == card._album_data['browse_id']
    # Drain the fake detail worker before fixture destroys its QThread owner.
    for worker in list(window._worker_threads):
        worker.wait(2000)
    drain()


def test_artist_top_track_keyboard_once_and_scrollable_releases(window):
    window._on_artist_fetch_completed({'name': 'Artist', 'top_tracks': [TRACK] * 10,
                                      'albums': [{'browse_id': 'MPRE1', 'title': 'Album'}]})
    view = window._artist_view
    window.show()
    window.resize(1100, 680)
    drain()
    received = []
    view.play_song.disconnect()
    view.play_song.connect(received.append)
    view.track_table.setFocus()
    QTest.keyClick(view.track_table, Qt.Key.Key_Return)
    assert len(received) == 1
    assert view.content_scroll.verticalScrollBar().maximum() > 0


def test_artist_large_response_is_bounded_and_bad_section_isolated():
    data = {'name': 'Artist', 'songs': {'results': [{'videoId': str(i)} for i in range(500)]},
            'albums': {'results': 'malformed'},
            'singles': {'results': [{'browseId': str(i)} for i in range(100)]}}
    with patch('ytmusicapi.YTMusic') as client:
        client.return_value.get_artist.return_value = data
        result = fetch_artist_details('UC1')
    assert len(result['top_tracks']) == 10
    assert len(result['albums']) == 20


def test_same_seed_restart_preserves_rows_but_invalidates_inflight(window):
    page = window._recommendations_page
    window._recommendation_seed = dict(TRACK)
    page.set_context(TRACK)
    page.set_results('mix', [TRACK])
    metadata = window._metadata_from_data(TRACK)
    window._playlist.add_track(metadata)
    with patch.object(window._recommendations._pool, 'start'):
        window._recommendations.request_mix(TRACK)
    old = window._recommendations._generations['mix']
    with patch.object(window._streamer, 'resolve'), patch.object(window, '_start_crossfade_fade_out'):
        window._request_playback(window._stream_query(metadata), from_queue=True)
    assert page.context == track_id(TRACK)
    assert len(rows(window, 'mix')) == 1
    window._recommendations._accept_result('mix', old, [])
    assert len(rows(window, 'mix')) == 1


def test_generic_ytmusic_track_row_queue_payload(qapp):
    from core.cache import YTMusicTrack
    row = SearchResultItemWidget(YTMusicTrack('A', 'Song', ['Artist'], duration='2:03'))
    received = []
    row.queue_requested.connect(received.append)
    row._queue_btn.click()
    metadata = main.MainWindow._metadata_from_data(received[0])
    assert metadata.video_id == 'A'
    assert metadata.artist == 'Artist'
    assert metadata.duration_s == 123
    row.deleteLater()
    drain()


def test_artist_collaboration_metadata_is_not_replaced_by_page_artist():
    data = {'name': 'Page Artist', 'songs': {'results': [
        {'videoId': 'A', 'title': 'Song', 'artists': [{'name': 'One'}, {'name': 'Two'}]}]}}
    with patch('ytmusicapi.YTMusic') as client:
        client.return_value.get_artist.return_value = data
        result = fetch_artist_details('UC1')
    assert main.MainWindow._metadata_from_data(result['top_tracks'][0]).artist == 'One, Two'
