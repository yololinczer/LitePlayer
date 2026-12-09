"""Search/provider regressions: production definitions, fake APIs, no network."""
import logging
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import test_critical_scenarios as c
from integrations.search_integration import SearchCategorizer, convert_to_spotify_format
from core.cache import YTMusicTrack, YTMusicAlbum, YTMusicArtist
from utils.track_identity import track_id

provider = c.source_definitions('services/streamer.py', {'extract_ytmusic_search'}, dict(
    Any=object, YTMusicTrack=YTMusicTrack, YTMusicAlbum=YTMusicAlbum,
    YTMusicArtist=YTMusicArtist, logger=logging.getLogger(__name__),
    raise_if_certificate_error=lambda exc: None))
widgets = c.source_definitions('ui/spotify_search_widget.py', {'SearchResultItem', 'SearchResultItemWidget'}, dict(
    dataclass=dataclass, QWidget=c.Object, pyqtSignal=c.Signal,
    Qt=types.SimpleNamespace(MouseButton=types.SimpleNamespace(LeftButton=1)),
    get_item_attr=lambda item, name, default=None: item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)))


class SearchGenerationTests(unittest.TestCase):
    def setUp(self):
        self.streamer = c.streamer.Streamer()
        self.query = ''
        self.statuses, self.rendered = [], []
        self.window = w = c.ui.MainWindow.__new__(c.ui.MainWindow)
        w._streamer = self.streamer
        w._dashboard_search = types.SimpleNamespace(text=lambda: self.query, setProperty=lambda *args: None)
        w._spotify_search = types.SimpleNamespace(set_search_results=lambda result, *args: self.rendered.append(result),
                                                 set_search_status=self.statuses.append)
        w._db = types.SimpleNamespace(add_search_query=lambda query: None, get_search_suggestions=lambda query: [])
        w._completer_model = types.SimpleNamespace(setStringList=lambda items: None)
        w._search_categorizer = SearchCategorizer()
        w._on_search_completed = lambda tracks: None
        c.ui.convert_to_spotify_format = convert_to_spotify_format
        self.streamer.search_completed.connect(w._on_search_completed_with_categorization)
        self.streamer.search_failed.connect(w._on_search_failed)

    def search(self, text):
        self.query = text
        self.window._on_search_text_changed(text)
        self.window._on_search_triggered()
        return self.streamer._generations['search']

    def test_b_returns_before_a_and_only_b_is_rendered(self):
        a = self.search('A'); b = self.search('B')
        self.streamer._on_search_completed(b, [YTMusicTrack('B', 'B', [])])
        self.streamer._on_search_completed(a, [YTMusicTrack('A', 'A', [])])
        self.assertEqual(self.rendered[-1]['Songs'][0]['video_id'], 'B')
        self.assertFalse(self.window._search_loading)

    def test_edit_invalidates_before_new_query_is_submitted(self):
        a = self.search('A')
        task = self.streamer._pool.tasks[-1]
        self.window._on_search_text_changed('B')
        self.streamer._on_search_completed(a, [YTMusicTrack('A', 'A', [])])
        self.assertEqual(self.rendered[-1], {})
        self.assertTrue(task._cancelled)
        self.assertFalse(self.window._search_loading)

    def test_empty_query_invalidates_without_remote_work_or_playback(self):
        a = self.search('A'); count = len(self.streamer._pool.tasks)
        self.search('   ')
        self.streamer._on_search_completed(a, [])
        self.assertEqual(len(self.streamer._pool.tasks), count)
        self.assertEqual(self.rendered[-1], {})
        self.assertFalse(self.window._search_loading)

    def test_empty_streamer_api_invalidates(self):
        self.streamer.search('A'); a = self.streamer._generations['search']
        self.streamer.search('  ')
        self.streamer._on_search_completed(a, ['old'])
        self.assertEqual(len(self.streamer._pool.tasks), 1)
        self.assertFalse(self.streamer.search_completed.events)

    def test_error_finishes_loading_and_retry_works(self):
        a = self.search('A')
        self.streamer._on_failed(a, 'search', 'A', '429')
        self.assertFalse(self.window._search_loading)
        self.assertIn('Не удалось', self.statuses[-1])
        b = self.search('B')
        self.streamer._on_failed(a, 'search', 'A', 'offline')
        self.assertTrue(self.window._search_loading)
        self.streamer._on_search_completed(b, [])
        self.assertIn('Ничего не найдено по запросу «B»', self.statuses[-1])
        self.assertFalse(self.window._search_loading)

    def test_normalization_preserves_unicode_case_and_special_characters(self):
        token = self.search('  Ёж   A&B  ')
        self.assertEqual(self.streamer._pool.tasks[-1].query, 'Ёж A&B')
        self.streamer._on_search_completed(token, [])
        self.assertFalse(self.window._search_loading)

    def test_search_cancel_does_not_cancel_download(self):
        self.streamer.resolve('track'); generation = self.streamer._generations['download']
        self.streamer.search('A'); self.streamer.cancel_search()
        self.assertEqual(self.streamer._generations['download'], generation)
        self.assertFalse(self.streamer._pool.tasks[0]._cancelled)

    def test_back_invalidates_album_and_artist_results(self):
        w = self.window
        w._album_generation = w._artist_generation = 1
        w._dashboard_page = object()
        w._stacked_widget = types.SimpleNamespace(indexOf=lambda page: 0, setCurrentIndex=lambda index: None)
        w._on_album_back(); w._on_artist_back()
        w._on_album_fetch_completed = w._on_artist_fetch_completed = lambda *args: self.fail('stale screen response accepted')
        w._accept_album_result(1, {}); w._accept_artist_result(1, {})


class CategorizationTests(unittest.TestCase):
    def test_stable_id_dedup_and_provider_order(self):
        a = YTMusicTrack('A', 'same', ['first']); b = YTMusicTrack('B', 'same', ['second'])
        result = SearchCategorizer().categorize_ytmusic_results([a, b, a])
        self.assertEqual([x.video_id for x in result['Songs']], ['A', 'B'])

    def test_missing_id_does_not_dedup_by_title(self):
        result = SearchCategorizer().categorize_ytmusic_results([
            YTMusicTrack('', 'same', ['one']), YTMusicTrack('', 'same', ['two'])])
        self.assertEqual(len(result['Songs']), 2)

    def test_no_phantom_album_and_duration_album_survive_conversion(self):
        result = SearchCategorizer().categorize_ytmusic_results([
            YTMusicTrack('A', 'song', ['artist'], album='album', duration='1:02:03')])
        self.assertEqual(result['Albums'], [])
        converted = convert_to_spotify_format(result)['Songs'][0]
        self.assertEqual(converted['duration_ms'], 3723000)
        self.assertEqual(converted['album'], 'album')
        self.assertEqual(c.ui.MainWindow._metadata_from_data(converted).duration_s, 3723)

    def test_dict_fallback_consistent_tabs_and_bad_cover(self):
        result = SearchCategorizer().categorize_ytmusic_results([None, {'resultType': 'song',
            'videoId': 'A', 'title': 'song', 'duration': 'bad', 'thumbnails': [42]}])
        self.assertEqual(result['Songs'], result['All'])
        self.assertEqual(result['Songs'][0].cover_url, '')
        self.assertEqual(result['Songs'][0].duration_ms, 0)

    def test_real_album_artist_types_and_ids(self):
        result = SearchCategorizer().categorize_ytmusic_results([
            YTMusicAlbum('MPREb1', 'same', 'Album'), YTMusicAlbum('MPREb2', 'same', 'Album'),
            YTMusicArtist('UC1', 'artist')])
        self.assertEqual([x.browse_id for x in result['Albums']], ['MPREb1', 'MPREb2'])
        self.assertEqual(result['Artists'][0].browse_id, 'UC1')


class ProviderTests(unittest.TestCase):
    def call(self, response=None, error=None):
        calls = []
        class Client:
            def search(self, query, **kwargs):
                calls.append(kwargs)
                if error is not None:
                    raise error
                return response
        with patch.dict(sys.modules, {'ytmusicapi': types.SimpleNamespace(YTMusic=Client)}):
            return provider.extract_ytmusic_search('query'), calls

    def test_offline_status_errors_are_not_empty_success(self):
        for message in ('timeout', '401', '403', '429', '500', 'offline'):
            with self.subTest(message=message), self.assertRaises(RuntimeError):
                self.call(error=RuntimeError(message))

    def test_empty_valid_response(self):
        result, calls = self.call(response=[])
        self.assertEqual(result, [])
        self.assertEqual(len(calls), 3)

    def test_invalid_response_is_error(self):
        with self.assertRaises(RuntimeError):
            self.call(response={'error': 'invalid response'})

    def test_bad_rows_isolated_and_duplicate_id_keeps_first(self):
        result, calls = self.call(response=[None, 42, {'resultType':'song', 'videoId':'A',
            'title':'first', 'duration_seconds':'broken', 'thumbnails':[42]},
            {'resultType':'song', 'videoId':'A', 'title':'duplicate'}])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].title, 'first')
        self.assertEqual(result[0].duration, '')

    def test_partial_category_success_survives_other_failure(self):
        class Client:
            def search(self, query, **kwargs):
                if kwargs.get('filter') == 'artists':
                    return [{'browseId':'UC1', 'name':'artist'}]
                raise RuntimeError('offline')
        with patch.dict(sys.modules, {'ytmusicapi':types.SimpleNamespace(YTMusic=Client)}):
            result = provider.extract_ytmusic_search('query')
        self.assertEqual(result[0].browse_id, 'UC1')


class QueueHandoffTests(unittest.TestCase):
    def test_play_and_add_preserve_source_and_units(self):
        item = widgets.SearchResultItem('song', 'Song', 'Song', '', 'A', 'artist', 192000)
        widget = widgets.SearchResultItemWidget.__new__(widgets.SearchResultItemWidget)
        widget._item = item
        widget._raw_data = {'album':'album', 'stream_url':'https://audio/A', 'track_id':'youtube:A'}
        widget._on_clicked(types.SimpleNamespace(button=lambda:1)); widget._on_add_clicked()
        played = widget.play_requested.events[0][0]; added = widget.add_to_playlist_requested.events[0][0]
        for data in (played, added):
            self.assertEqual(data['stream_url'], 'https://audio/A')
            self.assertEqual(data['album'], 'album')
            self.assertEqual(c.ui.MainWindow._metadata_from_data(data).duration_s, 192)
        queue = c.ui.PlaylistManager()
        w = c.ui.MainWindow.__new__(c.ui.MainWindow)
        w._playlist = queue; accepted = []
        w._play_queue_item = accepted.append
        w._play_track_from_data(played); w._play_track_from_data(played)
        self.assertEqual(len(queue.items), 1)
        self.assertIs(queue.get_current(), accepted[-1])

    def test_same_file_symlink_dedup_and_different_files_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            a = Path(directory)/'a.flac'; b = Path(directory)/'b.flac'; link = Path(directory)/'link.flac'
            a.write_bytes(b'fake'); b.write_bytes(b'fake'); link.symlink_to(a)
            self.assertEqual(track_id({'stream_url':str(a)}), track_id({'stream_url':str(link)}))
            self.assertNotEqual(track_id({'stream_url':str(a)}), track_id({'stream_url':str(b)}))
            q = c.ui.PlaylistManager()
            for path in (a, link, b):
                q.add_track(c.ui.TrackMetadata('same', 'artist', '', str(path), ''))
            self.assertEqual(len(q.items), 2)

    def test_deleted_file_queue_request_is_safe_without_remote_fallback(self):
        case = c.QueueTests(); case.setUp(); w = case.window
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'deleted.flac'; path.write_bytes(b'fake')
            track = c.ui.TrackMetadata('local', '', '', str(path), '')
            w._playlist.add_track(track)
            path.unlink()
            w._play_queue_item(track)
        self.assertFalse(w._streamer._pool.tasks)
        self.assertFalse(w._pending_playback)


class NativeBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_search_signal_from_worker_delivered_on_gui_thread(self):
        import threading
        from services.streamer import Streamer
        s = Streamer()
        s.cancel_search(); token = s._generations['search']
        received = []
        s.search_completed.connect(lambda result: received.append((result, threading.get_ident())))
        worker = threading.Thread(target=lambda: s._bridge.search_ok.emit(token, ['new']))
        worker.start(); worker.join()
        self.assertEqual(received, [])
        self.app.processEvents()
        self.assertEqual(received, [(['new'], threading.get_ident())])
        s.shutdown(0)

    def test_search_status_widget_without_network(self):
        from ui.spotify_search_widget import SpotifySearchWidget
        widget = SpotifySearchWidget()
        widget.set_search_results({})
        widget.set_search_status('Поиск…')
        self.assertEqual(widget._search_status.text(), 'Поиск…')
        self.assertFalse(widget._search_status.isHidden())
        widget.set_search_status('')
        self.assertTrue(widget._search_status.isHidden())
        widget.deleteLater()
        self.app.processEvents()

    def test_corrupt_metadata_isolated_and_fresh_tags_read_again(self):
        import wave
        from audio.engine import _MetadataTask
        from mutagen.wave import WAVE
        signals = types.SimpleNamespace(failed=c.Signal(), finished=c.Signal())
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory)/'bad.flac'; bad.write_bytes(b'corrupt header')
            good = Path(directory)/'good.wav'
            with wave.open(str(good), 'wb') as output:
                output.setnchannels(1); output.setsampwidth(2); output.setframerate(8000)
                output.writeframes(b'\0\0' * 8000)
            _MetadataTask(str(bad), signals, cache_covers=False).run()
            _MetadataTask(str(good), signals, cache_covers=False).run()
            self.assertEqual(len(signals.failed.events), 1)
            self.assertEqual(signals.finished.events[-1][1]['duration_ms'], 1000)
            audio = WAVE(str(good)); audio.add_tags()
            from mutagen.id3 import TIT2
            audio.tags.add(TIT2(encoding=3, text=['new title'])); audio.save()
            _MetadataTask(str(good), signals, cache_covers=False).run()
            self.assertEqual(signals.finished.events[-1][1]['title'], 'new title')


class WorkerLifetimeTests(unittest.TestCase):
    def test_cancelled_search_finishes_and_releases_busy(self):
        s = c.streamer.Streamer(); s.search('A'); s.cancel_search()
        s._pool.tasks[0].run()
        self.assertEqual(s._inflight, 0)
        self.assertEqual(s._tasks, {})
        self.assertFalse(s.search_completed.events)
        self.assertEqual(s.busy_changed.events[-1], (False,))

    def test_sidebar_navigation_invalidates_pending_detail_results(self):
        w = c.ui.MainWindow.__new__(c.ui.MainWindow)
        w._album_generation = w._artist_generation = 1
        w._playlists_page = object(); w._current_playlist_page = None
        shown = []
        w._stacked_widget = types.SimpleNamespace(setCurrentWidget=shown.append)
        target = object(); w._navigate_to_page(target)
        w._on_album_fetch_completed = w._on_artist_fetch_completed = lambda *args: self.fail('stale detail accepted')
        w._accept_album_result(1, {}); w._accept_artist_result(1, {})
        self.assertEqual(shown, [target])
