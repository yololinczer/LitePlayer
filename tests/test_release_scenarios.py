"""Release checks with native Qt widgets, fake audio/providers and temporary data."""
import gc
import json
import os
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QSettings, Qt, QTimer
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLineEdit, QMenu, QWidget
from PyQt6.sip import isdeleted

import ui.main_window as main
from utils.paths import asset_path


class SilentEngine(main.AudioEngine):
    """Preserve Qt signals while avoiding native audio devices in headless CI."""
    def __init__(self, parent=None, equalizer_controller=None):
        QObject.__init__(self, parent)
        self._volume = 0.8
        self._muted = False
        self._closed = False
    def set_volume(self, value): self._volume = value
    def volume(self): return self._volume
    def set_muted(self, value): self._muted = value
    def is_muted(self): return self._muted
    def has_source(self): return False
    def stop(self): pass
    def cancel_fade(self): pass
    def cleanup(self): self._closed = True
    def position_ms(self): return 0
    def duration_ms(self): return 0
    @property
    def backend(self): return 'qt'


def drain():
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'), QSettings.Format.IniFormat)
        self.db = main.DatabaseManager(Path(self.temp.name) / 'db.sqlite')
        self.patchers = [patch.object(main, 'DatabaseManager', return_value=self.db),
                         patch.object(main, 'QSettings', return_value=self.settings),
                         patch.object(main, 'AudioEngine', SilentEngine),
                         patch.object(main, 'GlobalHotkeys', return_value=None),
                         patch.object(main.MainWindow, '_on_spotify_track_selected')]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = main.MainWindow()
        self.window._tick.stop()  # Avoid unrelated presence updates during measurement.

    def tearDown(self):
        self.window._lyrics_manager.clear()
        self.window._streamer.shutdown(0)
        self.window._recommendations.shutdown(0)
        self.window._discord_rpc.cleanup()
        for timer in self.window.findChildren(QTimer): timer.stop()
        self.window.deleteLater()
        drain()

    def test_corrupt_settings_and_queue_safe_defaults(self):
        for key, value in {'volume': 'bad', 'muted': 'nonsense', 'shuffle': [],
                           'repeat_mode': 'wrong', 'close_to_tray': 'invalid', 'queue_state': 7}.items():
            self.settings.setValue(key, value)
        self.window._load_settings()
        self.assertEqual(self.window._engine.volume(), 0.8)
        self.assertFalse(self.window._is_muted)
        self.assertFalse(self.window._shuffle)
        self.assertEqual(self.window._repeat_mode, main.REPEAT_OFF)
        self.assertEqual(self.window._playlist.items, [])
        self.assertTrue(self.window._close_to_tray)

    def test_volume_bounds_bool_and_unknown_enum(self):
        self.settings.setValue('volume', -300)
        self.settings.setValue('muted', 'false')
        self.settings.setValue('shuffle', 'true')
        self.settings.setValue('repeat_mode', 999)
        self.window._load_settings()
        self.assertEqual(self.window._engine.volume(), 0)
        self.assertFalse(self.window._is_muted)
        self.assertTrue(self.window._shuffle)
        self.assertEqual(self.window._repeat_mode, main.REPEAT_OFF)
        self.settings.setValue('volume', 500)
        self.window._load_settings()
        self.assertEqual(self.window._engine.volume(), 1)

    def test_space_in_search_is_text_not_playback(self):
        self.window.show()
        editor = self.window._dashboard_search
        editor.setFocus()
        drain()
        with patch.object(self.window._engine, 'has_source', return_value=True), patch.object(self.window._engine, 'toggle') as toggle:
            QTest.keyClicks(editor, 'hello world')
            self.assertEqual(editor.text(), 'hello world')
            toggle.assert_not_called()

    def test_long_titles_resize_and_tab_focus(self):
        self.window.show()
        text = 'Очень длинная композиция 音楽 🎵 ' * 100
        self.window._player_bar._title.setText(text)
        self.window._player_bar._artist.setText(text)
        for width, height in [(1100, 680), (1600, 1000), (1200, 720)]:
            self.window.resize(width, height)
            drain()
            for button in (self.window._player_bar.play_button, self.window._player_bar._next_btn,
                           self.window._player_bar._prev_btn):
                self.assertTrue(button.isVisible())
                self.assertTrue(self.window.rect().contains(button.mapTo(self.window, QPoint(0, 0))))
                self.assertNotEqual(button.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertEqual(self.window._player_bar._title.full_text(), text)
        self.assertEqual(self.window._player_bar._title.toolTip(), text)
        self.window._dashboard_search.setFocus()
        QTest.keyClick(self.window._dashboard_search, Qt.Key.Key_Tab)
        self.assertIsNotNone(self.window.focusWidget())

    def test_context_menus_do_not_accumulate(self):
        self.db.create_playlist('Existing')
        before = len(self.window.findChildren(QMenu))
        with patch.object(QMenu, 'exec', return_value=None):
            for _ in range(100):
                self.window._on_spotify_add_to_playlist({'video_id': 'A', 'title': 'A'})
                drain()
        self.assertEqual(len(self.window.findChildren(QMenu)), before)

    def cycle(self, number):
        w = self.window
        w._spotify_search.set_search_results({'Songs': [{'video_id': 'A', 'title': 'Song', 'artist': 'Artist'}]})
        w._on_artist_fetch_completed({'name': 'Artist', 'cover_url': '', 'top_tracks': [], 'albums': []})
        w._on_artist_back()
        w._on_album_fetch_completed({'title': 'Album', 'artist': 'Artist', 'cover_url': '',
                                     'year': '2026', 'track_count': 1,
                                     'tracks': [{'video_id': 'A', 'title': 'Song', 'artist': 'Artist'}]})
        w._on_album_back()
        w._lyrics_widget.set_lyrics({'type': 'plain', 'text': 'Lyrics ' + str(number)})
        drain()

    def test_repeated_navigation_objects_and_signal_count(self):
        for index in range(20): self.cycle(index)
        gc.collect()
        before = len(self.window.findChildren(QObject))
        tracemalloc.start()
        initial, _ = tracemalloc.get_traced_memory()
        samples = []
        durations = []
        import time
        for index in range(200):
            started = time.perf_counter()
            self.cycle(index)
            durations.append((time.perf_counter() - started) * 1000)
            if (index + 1) % 50 == 0:
                gc.collect()
                samples.append((len(self.window.findChildren(QObject)), tracemalloc.get_traced_memory()[0]))
        after, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertLessEqual(samples[-1][0], before + 5)
        self.assertLess(after - initial, 2 * 1024 * 1024)
        calls = []
        self.window._on_spotify_track_selected.reset_mock()
        self.window._album_view.track_selected.connect(calls.append)
        self.window._album_view.track_selected.emit({'video_id': 'A'})
        self.assertEqual(len(calls), 1)
        self.window._on_spotify_track_selected.assert_called_once_with({'video_id': 'A'})
        result = {'iterations': 200, 'warmup': 20, 'objects_before': before,
                  'samples': samples, 'memory_before': initial, 'memory_after': after, 'memory_peak': peak,
                  'cycle_ms_mean': sum(durations) / len(durations), 'cycle_ms_max': max(durations)}
        Path('/tmp/liteplayer-phase7-stress.json').write_text(json.dumps(result))

    def test_shutdown_stops_timers_and_late_publications(self):
        self.window._tick.start()
        self.window._recommendations.request_for_you()
        with patch.object(QCoreApplication, 'quit') as quit_app:
            self.window._quit_application()
            for _ in range(10): drain()
            self.assertTrue(self.window._shutdown_started)
            self.assertFalse(any(t.isActive() for t in self.window.findChildren(QTimer)))
            self.assertTrue(self.window._engine._closed)
            self.assertTrue(self.window._streamer.is_idle())
            self.assertTrue(self.window._recommendations._closed)
            self.assertTrue(quit_app.called)

    def test_rapid_album_requests_coalesce_while_provider_is_blocked(self):
        import threading
        import time
        release = threading.Event()
        fetched = []
        def fetch(identity):
            fetched.append(identity)
            release.wait(2)
            return {'title': identity, 'artist': 'Artist', 'cover_url': '',
                    'year': '', 'track_count': 0, 'tracks': []}
        with patch.object(main, 'fetch_album_tracks', side_effect=fetch):
            try:
                for index in range(8):
                    self.window._on_spotify_album_selected({'browse_id': str(index), 'title': str(index)})
                peak = len(self.window._worker_threads)
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while self.window._worker_threads and time.monotonic() < deadline:
                drain()
                QTest.qWait(5)
            self.assertEqual(self.window._worker_threads, [])
            self.assertLessEqual(peak, 1)
            self.assertEqual(fetched, ['0', '7'])
            self.assertEqual(self.window._album_view._album_info.title, '7')

    def test_rapid_lyrics_requests_bound_active_workers_and_keep_latest(self):
        import threading
        import time
        from integrations import lyrics_manager as lyrics
        release = threading.Event()
        def run(worker):
            release.wait(2)
            worker.lyrics_found.emit({'type': 'plain', 'text': worker.title})
        manager = self.window._lyrics_manager
        received = []
        manager.lyrics_loaded.connect(received.append)
        with patch.object(lyrics.LyricsFetcher, 'run', run):
            try:
                for index in range(8):
                    manager.fetch_lyrics(str(index), 'Artist', track_id=str(index))
                peak = len(manager.findChildren(lyrics.LyricsFetcher))
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while manager.findChildren(lyrics.LyricsFetcher) and time.monotonic() < deadline:
                drain()
                QTest.qWait(5)
            self.assertEqual(manager.findChildren(lyrics.LyricsFetcher), [])
            self.assertLessEqual(peak, 2)
            self.assertEqual(received, [{'type': 'plain', 'text': '7'}])

    def test_back_discards_waiting_album_without_starting_it(self):
        import threading
        import time
        release = threading.Event()
        fetched = []
        def fetch(identity):
            fetched.append(identity)
            release.wait(2)
            return {}
        with patch.object(main, 'fetch_album_tracks', side_effect=fetch):
            try:
                self.window._on_spotify_album_selected({'browse_id': 'first'})
                self.window._on_spotify_album_selected({'browse_id': 'waiting'})
                self.window._on_album_back()
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while self.window._worker_threads and time.monotonic() < deadline:
                drain(); QTest.qWait(5)
        self.assertEqual(fetched, ['first'])
        self.assertEqual(self.window._pending_detail_requests, {})

    def test_errors_are_short_and_accessible_controls_named(self):
        raw = 'HTTP 403 Internal Traceback secret-detail'
        self.window._on_playback_error(raw)
        self.assertNotIn(raw, self.window._player_bar._error_indicator.toolTip())
        self.window._on_lyrics_failed(raw)
        self.assertNotIn(raw, self.window._lyrics_widget._placeholder.text())
        self.assertEqual(self.window._current_lyrics_data['message'], raw)
        self.window._on_album_fetch_completed({})
        self.assertIn('Не удалось', self.window._spotify_search._search_status.text())
        self.assertFalse(self.window._search_loading)
        for control in (self.window._player_bar._play_btn, self.window._player_bar._volume,
                        self.window._player_bar._progress):
            self.assertTrue(control.accessibleName())

    def test_combined_shutdown_waits_native_workers_and_discards_pending(self):
        import threading
        import time
        from integrations import lyrics_manager as lyrics
        from services import streamer
        from PyQt6.QtNetwork import QNetworkReply
        from utils.cover_loader import CoverLoader
        release = threading.Event()
        started = [threading.Event() for _ in range(3)]
        received = []
        def search(query):
            started[0].set(); release.wait(2); return []
        def recommend(limit):
            started[1].set(); release.wait(2); return []
        def lyric_run(worker):
            started[2].set(); release.wait(2)
            worker.lyrics_found.emit({'type': 'plain', 'text': 'late'})
        def album(identity):
            release.wait(2); return {}
        class Reply(QNetworkReply):
            def abort(self): self.finished.emit()
        loader = CoverLoader(self.window)
        reply = Reply(loader._nam)
        loader._pending['cover'] = [received.append]
        reply.finished.connect(lambda: loader._on_finished(reply, 'cover', None))
        self.window._streamer.search_completed.connect(lambda _: received.append('search'))
        self.window._recommendations.recommendations_ready.connect(lambda *_: received.append('recommendations'))
        self.window._lyrics_manager.lyrics_loaded.connect(lambda _: received.append('lyrics'))
        with patch.object(streamer, 'extract_ytmusic_search', side_effect=search), \
             patch.object(self.window._recommendation_engine, 'recommend_for_you', side_effect=recommend), \
             patch.object(lyrics.LyricsFetcher, 'run', lyric_run), \
             patch.object(main, 'fetch_album_tracks', side_effect=album), \
             patch.object(CoverLoader, '_instance', loader), \
             patch.object(QCoreApplication, 'quit') as quit_app:
            try:
                self.window._streamer.search('query')
                self.window._recommendations.request_for_you()
                for index in range(3):
                    self.window._lyrics_manager.fetch_lyrics(str(index), 'Artist', track_id=str(index))
                self.window._on_spotify_album_selected({'browse_id': 'first'})
                self.window._on_spotify_album_selected({'browse_id': 'waiting'})
                self.assertTrue(all(event.wait(1) for event in started))
                self.window._quit_application()
                self.assertFalse(quit_app.called)
                self.assertEqual(loader._pending, {})
                self.assertEqual(self.window._pending_detail_requests, {})
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while not quit_app.called and time.monotonic() < deadline:
                drain(); QTest.qWait(10)
            self.assertTrue(quit_app.called)
            self.assertEqual(received, [])
            self.assertEqual(self.window._lyrics_manager._fetchers, [])
        drain()
        self.assertTrue(isdeleted(reply))

    def test_native_queue_restore_missing_file_without_autoplay(self):
        missing = str(Path(self.temp.name) / 'missing.mp3')
        tracks = [main.TrackMetadata('First', 'Artist', '', missing, ''),
                  main.TrackMetadata('Second', 'Artist', '', missing + '.flac', '')]
        snapshot = {'version': 1, 'index': 1, 'items': [{key: value for key, value in vars(track).items() if key in ("title", "artist", "cover_url", "stream_url", "video_id", "duration_s", "webpage_url", "track_id", "album")} for track in tracks]}
        self.settings.setValue('queue_state', json.dumps(snapshot))
        self.settings.setValue('volume', 0)
        self.settings.setValue('muted', True)
        with patch.object(self.window._engine, 'play') as play:
            self.window._load_settings()
        self.assertEqual(self.window._playlist.current_index, 1)
        self.assertEqual(len(self.window._playlist.items), 2)
        self.assertEqual(self.window._engine.volume(), 0)
        self.assertTrue(self.window._engine.is_muted())
        play.assert_not_called()

    def test_space_uses_queue_handoff_for_restored_source(self):
        from PyQt6.QtGui import QKeyEvent
        track = main.TrackMetadata('Restored', 'Artist', '', '/missing.flac', '')
        self.window._playlist.set_tracks([track])
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
        with patch.object(self.window, 'focusWidget', return_value=None), \
             patch.object(self.window, '_play_queue_item') as play:
            self.window.keyPressEvent(event)
        play.assert_called_once_with(track)
        self.assertTrue(event.isAccepted())

    def test_keyboard_slider_seek_emits_once_without_programmatic_seek(self):
        self.window.show()
        slider = self.window._player_bar.progress_slider
        seen = []
        self.window._player_bar.seek_changed.connect(seen.append)
        slider.setRange(0, 10000)
        slider.setValue(1000)
        self.assertEqual(seen, [])
        slider.setFocus()
        drain()
        QTest.keyClick(slider, Qt.Key.Key_Right)
        self.assertEqual(seen, [6000])

    def test_global_arrow_seek_respects_pending_source_guard(self):
        from PyQt6.QtGui import QKeyEvent
        self.window._pending_playback = True
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
        with patch.object(self.window, 'focusWidget', return_value=None), \
             patch.object(self.window._engine, 'has_source', return_value=True), \
             patch.object(self.window._engine, 'seek_ms') as seek:
            self.window.keyPressEvent(event)
        seek.assert_not_called()

    def test_resource_path_works_outside_repository(self):
        previous = Path.cwd()
        try:
            os.chdir(self.temp.name)
            self.assertIn('Q', asset_path('style.qss').read_text())
            self.assertTrue(asset_path('style.qss').is_absolute())
        finally:
            os.chdir(previous)


class CoverResourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_cover_cache_bounded_and_hit_updates_recency(self):
        from PyQt6.QtGui import QPixmap
        from utils.cover_loader import CoverLoader
        loader = CoverLoader()
        image = QPixmap(4, 4)
        image.fill(Qt.GlobalColor.red)
        for index in range(64): loader._resolve(str(index), image)
        seen = []
        loader.load_cover('0', seen.append)
        loader._resolve('new', image)
        self.assertEqual(len(loader._cache), 64)
        self.assertIn('0', loader._cache)
        self.assertNotIn('1', loader._cache)
        with patch.object(loader, '_load_from_disk', return_value=image):
            for index in range(100): loader.load_cover('disk-' + str(index), seen.append)
        self.assertEqual(len(loader._cache), 64)
        loader.deleteLater()
        drain()

    def test_cancel_cover_replies_releases_callbacks_without_fallback(self):
        from PyQt6.QtNetwork import QNetworkReply
        from utils.cover_loader import CoverLoader
        class Reply(QNetworkReply):
            def abort(self):
                self.aborted = True
                self.finished.emit()
        loader = CoverLoader()
        reply = Reply(loader._nam)
        observed = []
        requests = []
        def get(request):
            requests.append(request)
            return reply
        with patch.object(loader._nam, 'get', side_effect=get):
            loader.load_cover('https://example.test/hqdefault.jpg', observed.append)
            self.assertEqual(requests[0].transferTimeout(), 10000)
            self.assertTrue(loader._pending)
            loader.cancel_pending()
            self.assertEqual(loader._pending, {})
            self.assertEqual(len(requests), 1)
            self.assertEqual(observed, [])
            self.assertTrue(reply.aborted)
        drain()
        self.assertTrue(isdeleted(reply))
        loader.deleteLater()
        drain()
