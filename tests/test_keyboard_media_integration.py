"""Phase 16.5 keyboard and desktop media contracts; no network or audio device."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget

from integrations.global_hotkeys import (
    APPCOMMAND_MEDIA_NEXTTRACK, APPCOMMAND_MEDIA_PAUSE, APPCOMMAND_MEDIA_PLAY,
    APPCOMMAND_MEDIA_PLAY_PAUSE, APPCOMMAND_MEDIA_PREVIOUSTRACK, APPCOMMAND_MEDIA_STOP,
    GlobalHotkeys,
)
from integrations.mpris import MprisService
from ui.main_window import MainWindow, STATE_BUFFERING, STATE_PAUSED, STATE_PLAYING, STATE_STOPPED
from ui.spotify_search_widget import SearchResultItemWidget
from test_product_ui_scenarios import window
from test_playlist_completion_safety import _page


def test_windows_command_ids_keep_explicit_meaning(qapp):
    calls = []
    hotkeys = GlobalHotkeys(lambda: calls.append("toggle"), lambda: calls.append("next"),
                            lambda: calls.append("previous"), play=lambda: calls.append("play"),
                            pause=lambda: calls.append("pause"), stop=lambda: calls.append("stop"))
    for command in (APPCOMMAND_MEDIA_PLAY, APPCOMMAND_MEDIA_PAUSE,
                    APPCOMMAND_MEDIA_PLAY_PAUSE, APPCOMMAND_MEDIA_STOP,
                    APPCOMMAND_MEDIA_NEXTTRACK, APPCOMMAND_MEDIA_PREVIOUSTRACK):
        assert hotkeys._handle_app_command(command)
    assert calls == ["play", "pause", "toggle", "stop", "next", "previous"]
    hotkeys._registered_ids[:] = [1, 2, 3]
    assert [hotkeys._handle_hotkey(i) for i in (1, 2, 3, 4)] == [True, True, True, False]
    assert calls[-3:] == ["toggle", "next", "previous"]


def test_windows_native_filter_is_installed_once_and_removed(qapp):
    hotkeys = GlobalHotkeys(Mock(), Mock(), Mock())
    with patch("integrations.global_hotkeys.sys.platform", "win32"), \
            patch.object(hotkeys, "_register_win_hotkeys") as register:
        hotkeys.install(123)
        installed = hotkeys._filter
        hotkeys.install(123)
        assert hotkeys._filter is installed
        register.assert_called_once_with(123)
        hotkeys.uninstall()
        assert hotkeys._filter is None


def test_explicit_transport_commands_are_idempotent():
    engine = SimpleNamespace(state=STATE_PLAYING, has_source=lambda: True,
                             play=Mock())
    owner = SimpleNamespace(_engine=engine, _pending_playback=False, _shutdown_started=False,
                            _remote_recovery=None, _terminal_playback_error=None,
                            _playlist=SimpleNamespace(get_current=lambda: None),
                            _on_pause_clicked=Mock(), _restart_current_source=Mock(),
                            _stop_crossfade_timer=Mock(),
                            _on_retry_playback_clicked=Mock(), _play_queue_item=Mock())
    MainWindow._command_play(owner)
    engine.play.assert_not_called()
    MainWindow._command_pause(owner)
    owner._on_pause_clicked.assert_called_once()
    engine.state = STATE_PAUSED
    MainWindow._command_pause(owner)
    owner._on_pause_clicked.assert_called_once()
    MainWindow._command_play(owner)
    engine.play.assert_called_once()
    engine.state = STATE_STOPPED
    MainWindow._command_play(owner)
    owner._restart_current_source.assert_called_once()
    owner._pending_playback = True
    MainWindow._command_play(owner)
    owner._restart_current_source.assert_called_once()


def test_toggle_acts_on_accepted_source_not_pending_selection():
    engine = SimpleNamespace(state=STATE_PLAYING, play=Mock())
    owner = SimpleNamespace(_engine=engine, _playerbar_track=lambda: object(),
                            _on_pause_clicked=Mock(), _pending_playback=True,
                            _playlist=SimpleNamespace(get_current=lambda: object()),
                            _on_play_clicked=Mock(), _restart_current_source=Mock(),
                            _stop_crossfade_timer=Mock())
    MainWindow._command_toggle(owner)
    owner._on_pause_clicked.assert_called_once()
    owner._on_play_clicked.assert_not_called()
    owner._pending_playback = False
    engine.state = STATE_PAUSED
    MainWindow._command_toggle(owner)
    engine.play.assert_called_once()
    owner._on_play_clicked.assert_not_called()


def test_stop_cancels_pending_and_recovery_without_queue_traversal():
    owner = SimpleNamespace(_pending_playback=True, _cancel_pending_playback=Mock(),
                            _cancel_remote_recovery=Mock(), _engine=SimpleNamespace(has_source=lambda: False),
                            _playing_queue_entry=None, _clear_playback_source=Mock())
    MainWindow._command_stop(owner)
    owner._cancel_pending_playback.assert_called_once()
    owner._cancel_remote_recovery.assert_called_once()
    owner._clear_playback_source.assert_called_once()


def test_queue_space_controls_transport_while_enter_plays_row(window, qtbot):
    w = window
    w.show()
    view = w._queue_page.view
    w._navigate_to_page(w._queue_page)
    from ui.main_window import TrackMetadata
    w._playlist.set_tracks([TrackMetadata("One", "Artist", "", "", "A")])
    view.setCurrentIndex(view.model().index(0))
    view.setFocus()
    played = QSignalSpy(view.play_requested)
    with patch.object(w, "_command_toggle") as toggle:
        QTest.keyClick(view, Qt.Key.Key_Space)
        toggle.assert_called_once()
        QTest.keyClick(view, Qt.Key.Key_Return)
        assert len(played) == 1 and played[0] == [0]


def test_text_and_buttons_keep_native_space(window, qtbot):
    w = window
    w.show()
    field = w._dashboard_search
    field.setFocus()
    with patch.object(w, "_command_toggle") as toggle:
        field.setText("ab")
        field.setCursorPosition(1)
        QTest.keyClick(field, Qt.Key.Key_Space)
        assert field.text() == "a b"
        QTest.keyClick(field, Qt.Key.Key_Delete)
        assert field.text() == "a "
        QTest.keyClick(field, Qt.Key.Key_Left)
        assert field.cursorPosition() == 1
        toggle.assert_not_called()
        button = QPushButton("Action", w._dashboard_page)
        button.show()
        clicks = QSignalSpy(button.clicked)
        button.setFocus()
        QApplication.processEvents()
        QTest.keyClick(button, Qt.Key.Key_Space)
        toggle.assert_not_called()
        assert len(clicks) == 1


def test_search_shortcuts_focus_and_select(window, qtbot):
    w = window
    w.show()
    w._navigate_to_page(w._library_page)
    w._dashboard_search.setText("old query")
    w._library_page.setFocus()
    QApplication.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert w._stacked_widget.currentWidget() is w._dashboard_page
    assert w._dashboard_search.hasFocus()
    assert w._dashboard_search.selectedText() == "old query"
    QTest.keyClick(w._dashboard_search, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
    assert w._dashboard_search.hasFocus()


def test_playlist_space_and_keyboard_context_target_selected_occurrence(window):
    _, page = _page(window)
    window.show()
    window._navigate_to_page(page)
    rows = page._tracks_list
    rows.setCurrentRow(1)
    rows.setFocus()
    QApplication.processEvents()
    selected_id = page._tracks[1].id
    with patch.object(window, "_command_toggle") as toggle, patch.object(page, "_show_track_menu") as menu:
        QTest.keyClick(rows, Qt.Key.Key_Space)
        toggle.assert_called_once()
        QTest.keyClick(rows, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        assert menu.call_args.args[0] == selected_id
    assert [track.title for track in page._tracks] == ["A", "B", "C"]


def test_focused_sliders_keep_arrow_keys(window):
    w = window
    w.show()
    with patch.object(w, "_command_toggle") as toggle:
        volume = w._player_bar.volume_slider
        volume.setFocus()
        before = volume.value()
        QTest.keyClick(volume, Qt.Key.Key_Right)
        assert volume.value() >= before
        progress = w._player_bar.progress_slider
        progress.setRange(0, 100000)
        progress.setValue(50000)
        progress.setFocus()
        QApplication.processEvents()
        assert progress.hasFocus()
        QTest.keyClick(progress, Qt.Key.Key_Left)
        assert progress.value() < 50000
        QTest.keyClick(progress, Qt.Key.Key_Space)
        toggle.assert_not_called()


def test_search_result_arrow_enter_and_keyboard_menu(qapp):
    parent = QWidget()
    layout = QVBoxLayout(parent)
    rows = []
    for identifier in ("A", "B"):
        row = SearchResultItemWidget({"title": identifier, "artist": "Artist", "type": "Song",
                                      "video_id": identifier}, parent)
        layout.addWidget(row)
        rows.append(row)
    parent.show()
    QApplication.processEvents()
    rows[0].setFocus()
    QApplication.processEvents()
    QTest.keyClick(rows[0], Qt.Key.Key_Down)
    assert rows[1].hasFocus()
    played = []
    rows[1].play_requested.connect(played.append)
    QTest.keyClick(rows[1], Qt.Key.Key_Return)
    assert len(played) == 1
    with patch.object(rows[1], "_context_menu") as menu:
        QTest.keyClick(rows[1], Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        menu.assert_called_once()
    parent.deleteLater()


class _FakeEngine:
    state = 0
    source = False
    muted = False
    level = 0.8
    position_ms = 12000
    duration_ms = 180000

    def has_source(self): return self.source
    def is_muted(self): return self.muted
    def volume(self): return self.level
    def position(self): return self.position_ms
    def duration(self): return self.duration_ms


class _FakeWindow(QWidget):
    def __init__(self):
        super().__init__()
        self._engine = _FakeEngine()
        self._track = None
        self._playing_queue_entry = None
        self._playing_queue_key = None
        self._playlist = SimpleNamespace(items=[], get_current=lambda: None)
        self._player_bar = SimpleNamespace(set_volume=Mock())
        self.calls = []
        for name in ("play", "pause", "toggle", "stop", "next", "previous"):
            setattr(self, f"_command_{name}", lambda name=name: self.calls.append(name))

    def _playerbar_track(self): return self._track if self._engine.source else None
    def _accepted_queue_index(self): return None
    def _toggle_mute(self): self._engine.muted = False


def test_mpris_commands_and_accepted_metadata(qapp):
    fake = _FakeWindow()
    service = MprisService(fake)
    for command in ("Play", "Pause", "PlayPause", "Stop", "Next", "Previous"):
        getattr(service._player, command)()
    assert fake.calls == ["play", "pause", "toggle", "stop", "next", "previous"]
    assert service._player.PlaybackStatus == "Stopped"
    assert service._root.Identity == "LitePlayer"
    assert service._root.CanSetFullscreen is False
    assert service._player.LoopStatus == "None"
    assert service._player.Metadata == {}
    fake._track = SimpleNamespace(title="Accepted A", artist="Artist A", duration_s=180)
    fake._playing_queue_entry = fake._track
    fake._playing_queue_key = "youtube:A"
    fake._engine.source = True
    fake._engine.state = 1
    fake._engine.duration_ms = 999000  # Old engine duration must not label the new accepted track.
    assert service._player.PlaybackStatus == "Playing"
    assert service.snapshot().title == "Accepted A"
    assert service.snapshot().length_us == 180_000_000
    fake._repeat_mode = 2
    fake._shuffle = True
    assert service._player.LoopStatus == "Track"
    assert service._player.Shuffle is True
    fake._playlist.get_current = lambda: SimpleNamespace(title="Pending B")
    assert service.snapshot().title == "Accepted A"
    fake._engine.state = 2
    assert service._player.PlaybackStatus == "Paused"
    assert service.snapshot().title == "Accepted A"
    fake._engine.source = False
    fake._remote_recovery = SimpleNamespace(playing_key="youtube:A", state="refreshing")
    assert service._player.PlaybackStatus == "Stopped"
    assert service.snapshot().title == "Accepted A"
    assert not service._player.CanPlay
    fake._remote_recovery = None
    fake._engine.source = True
    fake._track = SimpleNamespace(title="Accepted B", artist="Artist B", duration_s=120)
    fake._playing_queue_entry = fake._track
    fake._playing_queue_key = "youtube:B"
    assert service.snapshot().title == "Accepted B"
    fake._track.duration_s = "broken"
    assert service.snapshot().length_us == 999_000_000
    fake._engine.source = False
    assert service._player.PlaybackStatus == "Stopped"
    assert service._player.Metadata == {}
    fake.deleteLater()


def test_mpris_volume_respects_mute_and_clamps(qapp):
    fake = _FakeWindow()
    service = MprisService(fake)
    fake._engine.muted = True
    assert service._player.Volume == 0.0
    service._player.Volume = 1.5
    assert not fake._engine.muted
    fake._player_bar.set_volume.assert_called_once_with(100)
    service._player.Volume = float("nan")
    fake._player_bar.set_volume.assert_called_once_with(100)
    fake.deleteLater()
