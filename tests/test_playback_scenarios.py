"""Production queue/transport regressions using the existing fake Qt boundary."""
import json
import math
import random
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

import test_critical_scenarios as c


class QueueCycleTests(unittest.TestCase):
    def manager(self, size=3):
        queue = c.ui.PlaylistManager()
        queue.set_tracks([c.ui.TrackMetadata(str(i), "artist", "", "", str(i)) for i in range(size)])
        return queue

    def test_all_shuffle_repeat_combinations_and_manual_next(self):
        for shuffle in (False, True):
            for repeat in (0, 1, 2):
                with self.subTest(shuffle=shuffle, repeat=repeat):
                    queue = self.manager()
                    seen = [queue.current_index]
                    with patch.object(c.ui.random, "shuffle", random.Random(12).shuffle):
                        for _ in range(2):
                            index = queue.adjacent_index(1, shuffle=shuffle, repeat=repeat)
                            self.assertNotIn(index, seen)
                            queue.play_at_index(index)
                            seen.append(index)
                        final = queue.adjacent_index(1, shuffle=shuffle, repeat=repeat)
                        if repeat == 1:
                            self.assertNotEqual(final, queue.current_index)
                        else:
                            self.assertIsNone(final)
                        if repeat == 2:
                            self.assertEqual(queue.adjacent_index(1, shuffle=shuffle, repeat=repeat, automatic=True), queue.current_index)

    def test_previous_retraces_shuffled_session(self):
        queue = self.manager(5)
        played = [0]
        for _ in range(4):
            index = queue.adjacent_index(1, shuffle=True, repeat=0)
            queue.play_at_index(index)
            played.append(index)
        for expected in reversed(played[:-1]):
            index = queue.adjacent_index(-1, shuffle=True, repeat=0)
            self.assertEqual(index, expected)
            queue.play_at_index(index)
        self.assertIsNone(queue.adjacent_index(-1, shuffle=True, repeat=0))

    def test_empty_and_single_item_all_modes(self):
        for size in (0, 1):
            for shuffle in (False, True):
                for repeat in (0, 1, 2):
                    queue = self.manager(size)
                    for direction in (-1, 1):
                        expected = 0 if size and repeat == 1 else None
                        self.assertEqual(queue.adjacent_index(direction, shuffle=shuffle, repeat=repeat), expected)
                    expected = 0 if size and repeat in (1, 2) else None
                    self.assertEqual(queue.adjacent_index(1, shuffle=shuffle, repeat=repeat, automatic=True), expected)

    def test_shuffle_rebuilds_after_queue_mutation(self):
        queue = self.manager()
        queue.play_at_index(queue.adjacent_index(1, shuffle=True, repeat=0))
        queue.set_tracks(queue.items[:1])
        self.assertIsNone(queue.adjacent_index(1, shuffle=True, repeat=0))
        queue.set_tracks([c.ui.TrackMetadata("X", "", "", "", "X"), c.ui.TrackMetadata("Y", "", "", "", "Y")])
        self.assertEqual(queue.adjacent_index(1, shuffle=True, repeat=0), 1)

    def test_duplicate_moves_to_tail_preserving_selected_identity(self):
        queue = self.manager()
        selected = queue.get_current()
        index = queue.add_track(selected)
        self.assertEqual(len(queue.items), 3)
        self.assertEqual(index, 2)
        self.assertIs(queue.get_current(), selected)

    def test_duplicate_keeps_fresh_metadata(self):
        queue = self.manager()
        updated = c.ui.TrackMetadata("updated", "artist", "new-cover", "new-url", "0")
        queue.add_track(updated)
        self.assertIs(queue.get_current(), updated)


class WindowPlaybackTests(unittest.TestCase):
    def setUp(self):
        case = c.QueueTests()
        case.setUp()
        case.queue()
        self.window = window = case.window
        window._current_track_info = None
        self.history, self.stats = [], []
        window._db = types.SimpleNamespace(add_to_history=self.history.append)
        window._load_history_from_db = lambda: None
        window._record_play_for_recommendations = self.stats.append
        window._on_show_track_title_from_metadata = lambda track: None
        window._fetch_lyrics_for_current_track = lambda: None
        window._update_fav_button = lambda: None
        window._update_queue_widget = lambda: None
        window._update_tray_play_pause_state = lambda state: None
        window._player_bar.set_playing = lambda state: None
        window._player_bar.set_track_info = lambda *args: None
        window._now_title = window._now_artist = types.SimpleNamespace(setText=lambda text: None)
        self.patches = patch.dict(c.ui.__dict__, json=json, math=math, STATE_STOPPED=0, STATE_PLAYING=1, STATE_PAUSED=2,
            _get_track_metadata=lambda video: None, clean_track_metadata=lambda t, a: (t, a, ""))
        self.patches.start()
        self.addCleanup(self.patches.stop)
        window._engine.playback_state_changed.connect(window._on_state)
        window._engine.source_started.connect(window._record_started_track)

    def resolve_current(self):
        window = self.window
        track = window._playlist.get_current()
        window._pending_playback = True
        window._from_queue = True
        window._pending_queue_key = window._playlist._track_key(track)
        info = c.cache.StreamInfo(track.title, "https://audio/" + track.video_id, title=track.title, video_id=track.video_id)
        window._on_track_found(info)
        return info

    def test_stats_record_playing_once_resume_seek_and_repeat_restart(self):
        self.resolve_current()
        engine = self.window._engine
        self.assertEqual(self.stats, [])
        engine.source_started.emit(engine.source_generation() - 1)
        self.assertEqual(self.stats, [])
        engine.source_started.emit(engine.source_generation())
        self.assertEqual(len(self.stats), 1)
        engine._set_state(c.eng.PlaybackState.PLAYING, from_backend=True)
        self.assertEqual(len(self.history), 1)
        engine._set_state(c.eng.PlaybackState.PAUSED, from_backend=True)
        engine.seek_ms(5000, immediate=True)
        engine._set_state(c.eng.PlaybackState.PLAYING, from_backend=True)
        self.assertEqual(len(self.stats), 1)
        self.window._repeat_mode = 2
        self.window._on_playback_finished()
        engine._set_state(c.eng.PlaybackState.PLAYING, from_backend=True)
        self.assertEqual(len(self.stats), 2)

    def test_duplicate_resolved_result_does_not_reload(self):
        info = self.resolve_current()
        generation = self.window._engine.source_generation()
        self.window._on_track_found(info)
        self.assertEqual(self.window._engine.source_generation(), generation)

    def test_play_after_eof_reloads_source(self):
        self.resolve_current()
        engine = self.window._engine
        engine._set_state(c.eng.PlaybackState.STOPPED, from_backend=True)
        generation = engine.source_generation()
        self.window._on_play_clicked()
        self.assertEqual(engine.source_generation(), generation + 1)

    def test_rapid_next_then_late_eof_and_play_does_not_skip_or_resolve_twice(self):
        self.resolve_current()
        self.window.play_next_track()
        count = len(self.window._streamer._pool.tasks)
        self.window._on_playback_finished()
        self.window._on_play_clicked()
        self.assertEqual(self.window._playlist.current_index, 1)
        self.assertEqual(len(self.window._streamer._pool.tasks), count)
        self.window.play_next_track()
        self.assertEqual(self.window._playlist.current_index, 2)

    def test_pause_cancels_pending_next_and_keeps_actual_track_selected(self):
        self.resolve_current()
        self.window._engine._set_state(c.eng.PlaybackState.PLAYING, from_backend=True)
        self.window.play_next_track()
        self.window._on_pause_clicked()
        self.assertFalse(self.window._pending_playback)
        self.assertEqual(self.window._playlist.current_index, 0)

    def test_remove_playing_keeps_source_until_end_and_stop_clear_stops(self):
        self.resolve_current()
        self.window._remove_queue_item(0)
        self.assertTrue(self.window._engine.has_source())
        self.assertEqual(self.window._playing_queue_key, "youtube:A")
        self.assertEqual(self.window._playlist.current_index, -1)
        self.assertEqual([t.title for t in self.window._playlist.items], ["B", "C"])
        self.window._on_clear_queue()
        self.assertEqual(self.window._playlist.items, [])
        self.assertEqual(self.window._playlist.current_index, -1)

    def test_qsettings_disk_roundtrip_restores_selection_without_autoplay(self):
        try:
            from PyQt6.QtCore import QSettings
        except ImportError:
            self.skipTest("PyQt6 missing")
        with tempfile.TemporaryDirectory() as directory:
            filename = str(Path(directory) / "settings.ini")
            self.window._settings = QSettings(filename, QSettings.Format.IniFormat)
            self.window._playlist.play_at_index(1)
            self.window._save_queue_state()
            self.window._settings.sync()
            self.window._playlist.set_tracks([])
            self.window._settings = QSettings(filename, QSettings.Format.IniFormat)
            self.window._restore_queue_state()
            self.assertEqual([t.title for t in self.window._playlist.items], list("ABC"))
            self.assertEqual(self.window._playlist.current_index, 1)
            self.assertFalse(self.window._engine.has_source())
            self.assertEqual(self.window._engine.source_generation(), 0)

    def test_corrupt_snapshot_preserves_queue(self):
        self.window._settings = types.SimpleNamespace(value=lambda *args, **kwargs: '{"version":1,"items":[],"index":99}')
        self.window._restore_queue_state()
        self.assertEqual(len(self.window._playlist.items), 3)

    def test_backend_rejection_restores_sounding_track_without_stats(self):
        self.resolve_current()
        self.window.play_next_track()
        with patch.object(self.window._engine, "play_stream", return_value=None):
            self.resolve_current()
        self.assertEqual(self.window._playlist.current_index, 0)
        self.assertEqual(self.window._engine.title, "A")
        self.assertEqual(self.stats, [])

    def test_ui_drag_and_time_tick_do_not_bypass_seek_position_guard(self):
        updates = []
        dragging = [True]
        slider = types.SimpleNamespace(isSliderDown=lambda: dragging[0], value=lambda: 5000,
                                       setValue=updates.append)
        self.window._seeking = False
        self.window._player_bar.progress_slider = slider
        self.window._player_bar.set_progress = lambda pos, dur: updates.append(pos)
        self.window._on_position(0)
        self.window._sync_time_label()
        self.assertEqual(updates, [])
        dragging[0] = False
        self.window._sync_time_label()
        self.assertEqual(updates, [5000])

    def test_seek_no_media_unknown_duration_paused_end_and_stopped(self):
        engine = self.window._engine
        engine.seek_ms(5000, immediate=True)
        self.assertEqual(engine._player.calls, [])
        self.resolve_current()
        engine._player.dur = 0
        engine.seek_ms(5000, immediate=True)
        self.assertEqual(engine._player.pos, 5000)
        engine._player.dur = 10000
        engine._set_state(c.eng.PlaybackState.PAUSED, from_backend=True)
        for requested, expected in ((-1, 0), (20000, 10000), (0, 0)):
            engine.seek_ms(requested, immediate=True)
            self.assertEqual(engine._player.pos, expected)
            self.assertEqual(engine.state, c.eng.PlaybackState.PAUSED)
        self.assertEqual(engine.playback_finished.events, [])
        engine.stop()
        engine.seek_ms(9000, immediate=True)
        self.assertEqual(engine._player.pos, 0)

    def test_qt_eof_cannot_advance_source_replaced_by_state_consumer(self):
        self.resolve_current()
        engine = self.window._engine
        engine.playback_state_changed.connect(lambda state: engine.play_stream(c.cache.StreamInfo("B", "https://audio/B"))
            if state == 0 and engine.title == "A" else None)
        engine._player.status = 6
        engine._on_qt_media_status(6)
        self.assertEqual(engine.title, "B")
        self.assertEqual(engine.playback_finished.events, [])
        self.assertFalse(engine._eof_emitted)


class VLCPollTests(unittest.TestCase):
    def setUp(self):
        case = c.AudioTests()
        case.setUp()
        self.engine, self.mp = case.engine, case.vlc()
        state = types.SimpleNamespace(Playing="Playing", Paused="Paused", Ended="Ended", Error="Error")
        self.patches = patch.dict(c.eng.__dict__, _vlc=types.SimpleNamespace(State=state),
            _VLC_STATE_MAP={"Playing": c.eng.PlaybackState.PLAYING, "Paused": c.eng.PlaybackState.PAUSED,
                            "Ended": c.eng.PlaybackState.STOPPED})
        self.patches.start()
        self.addCleanup(self.patches.stop)
        self.engine.play_stream(c.cache.StreamInfo("A", "https://audio/A"))

    def test_manual_switch_ignores_old_ended_until_new_source_plays(self):
        self.engine._poll_vlc()
        self.engine.play_stream(c.cache.StreamInfo("B", "https://audio/B"))
        self.mp.state = "Ended"
        self.engine._poll_vlc()
        self.assertEqual(self.engine.playback_finished.events, [])
        self.assertEqual(self.engine.state, c.eng.PlaybackState.BUFFERING)
        self.mp.state = "Playing"
        self.engine._poll_vlc()
        self.mp.state = "Ended"
        self.engine._poll_vlc()
        self.engine._poll_vlc()
        self.assertEqual(len(self.engine.playback_finished.events), 1)

    def test_synchronous_eof_restart_cannot_repeat_outgoing_eof(self):
        self.engine._poll_vlc()
        self.engine.playback_finished.connect(self.engine.restart)
        self.mp.state = "Ended"
        self.engine._poll_vlc()
        self.engine._poll_vlc()
        self.assertEqual(len(self.engine.playback_finished.events), 1)

    def test_reentrant_position_consumer_cannot_publish_outgoing_state(self):
        self.engine.position_changed.connect(lambda pos: self.engine.play_stream(c.cache.StreamInfo("B", "https://audio/B")) if self.engine.title == "A" else None)
        self.engine._poll_vlc()
        self.assertEqual(self.engine.title, "B")
        self.assertEqual(self.engine.state, c.eng.PlaybackState.BUFFERING)

    def test_stop_cannot_be_undone_by_late_poll(self):
        self.engine._poll_vlc()
        self.engine.stop()
        self.mp.state = "Playing"
        self.engine._poll_vlc()
        self.assertEqual(self.engine.state, c.eng.PlaybackState.STOPPED)

    def test_reentrant_stop_from_position_consumer_cannot_be_undone(self):
        self.engine.position_changed.connect(lambda pos: self.engine.stop())
        self.engine._poll_vlc()
        self.assertEqual(self.engine.state, c.eng.PlaybackState.STOPPED)

    def test_native_start_generation_supports_short_tracks_and_drops_old_callbacks(self):
        callbacks, detached = {}, []
        manager = types.SimpleNamespace(
            event_attach=lambda event, callback: callbacks.__setitem__(event, callback) or 0,
            event_detach=detached.append)
        self.mp.event_manager = lambda: manager
        with patch.object(c.eng._vlc, "EventType", types.SimpleNamespace(MediaPlayerPlaying=1, MediaPlayerEncounteredError=2), create=True):
            self.engine.play_stream(c.cache.StreamInfo("B", "https://audio/B"))
            old_callback = callbacks[1]
            self.engine.play_stream(c.cache.StreamInfo("C", "https://audio/C"))
            old_callback(None)
            self.assertFalse(self.engine._vlc_eof_armed)
            callbacks[1](None)
            self.assertTrue(self.engine._vlc_eof_armed)
            self.mp.state = "Ended"
            self.engine._poll_vlc()
            self.assertEqual(len(self.engine.playback_finished.events), 1)
            self.engine._detach_vlc_start_event()
            self.assertEqual(detached, [1, 2, 1, 2])

    def test_new_load_never_controls_stopped_vlc_using_outgoing_playing_state(self):
        self.engine._poll_vlc()
        writes, stopped = [], [False]
        with patch.object(self.mp, "audio_set_volume", side_effect=lambda level: writes.append((stopped[0], level))), \
             patch.object(self.mp, "stop", side_effect=lambda: stopped.__setitem__(0, True)):
            self.engine.play_stream(c.cache.StreamInfo("B", "https://audio/B"))
            self.assertFalse(any(after_stop for after_stop, _level in writes))
            writes.clear()
            stopped[0] = False
            self.engine._poll_vlc()
            self.assertNotEqual(writes, [])


@pytest.mark.usefixtures("qapp")
class QtDispatchTests(unittest.TestCase):
    def test_native_notification_waits_for_qt_thread_dispatch(self):
        try:
            from PyQt6.QtCore import QCoreApplication, QObject, Qt
            from PyQt6.QtWidgets import QApplication
            from PyQt6.sip import delete
            from audio.engine import AudioEngine
        except ImportError:
            self.skipTest("Qt/audio import dependency missing")
        # Share pytest-qt's session application with subsequent GUI fixtures.
        # A local QCoreApplication must not die and be replaced by QApplication.
        app = QCoreApplication.instance()
        self.assertIsInstance(app, QApplication)
        # Create only the QObject boundary, without an audio device or decoder.
        engine = AudioEngine.__new__(AudioEngine)
        QObject.__init__(engine)
        self.addCleanup(delete, engine)
        engine._source_generation = 7
        engine._closed = engine._transport_stopped = engine._vlc_eof_armed = False
        engine._use_vlc = True
        engine._vlc_started.connect(engine._on_vlc_started, Qt.ConnectionType.QueuedConnection)
        worker = threading.Thread(target=lambda: engine._vlc_started.emit(7))
        worker.start()
        worker.join()
        self.assertFalse(engine._vlc_eof_armed)
        app.processEvents()
        self.assertTrue(engine._vlc_eof_armed)
