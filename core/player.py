"""Audio engine: QMediaPlayer / QAudioOutput. No network I/O."""

from __future__ import annotations

import os

os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")

from PyQt6.QtCore import QObject, QUrl, pyqtSignal
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

from core.cache import StreamInfo

STATE_STOPPED = 0
STATE_PLAYING = 1
STATE_PAUSED = 2


def _enum_value(flag: object) -> int:
    """PyQt6 enums are not ints; sip wrappers expose .value."""
    raw = getattr(flag, "value", flag)
    return raw if isinstance(raw, int) else int(raw)


class AudioEngine(QObject):
    """Playback core. UI talks to this object only through signals/slots."""

    position_changed = pyqtSignal(int)
    duration_changed = pyqtSignal(int)
    volume_changed = pyqtSignal(float)
    playback_state_changed = pyqtSignal(int)
    media_status_changed = pyqtSignal(int)
    status_changed = pyqtSignal(int)
    buffering = pyqtSignal(bool)
    stalled = pyqtSignal()
    playback_finished = pyqtSignal()
    error_occurred = pyqtSignal(str)
    log_message = pyqtSignal(str)
    source_changed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._output = QAudioOutput(self)
        self._output.setVolume(0.8)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._current_title = ""
        self._wired = False
        self._connect_player()

    def _connect_player(self) -> None:
        if self._wired:
            return
        p = self._player
        p.positionChanged.connect(self.position_changed.emit)
        p.durationChanged.connect(self.duration_changed.emit)
        p.playbackStateChanged.connect(self._on_playback_state)
        p.mediaStatusChanged.connect(self._on_media_status)
        p.errorOccurred.connect(self._on_error)
        self._output.volumeChanged.connect(self.volume_changed.emit)
        if hasattr(p, "bufferProgressChanged"):
            p.bufferProgressChanged.connect(self._on_buffer_progress)
        self._wired = True

    @property
    def player(self) -> QMediaPlayer:
        return self._player

    @property
    def title(self) -> str:
        return self._current_title

    def has_source(self) -> bool:
        return not self._player.source().isEmpty()

    def position(self) -> int:
        return int(self._player.position())

    def duration(self) -> int:
        return int(self._player.duration())

    def play_stream(self, info: StreamInfo) -> None:
        if not info.url:
            self.error_occurred.emit("Empty stream URL")
            return
        self._current_title = info.title or info.query
        self.source_changed.emit(self._current_title)
        self.log_message.emit(f"Load: {self._current_title}")
        self._player.stop()
        
        # Check if it's a local file path
        if info.url.startswith(("http://", "https://")):
            url = QUrl(info.url)
        else:
            url = QUrl.fromLocalFile(info.url)
        
        if not url.isValid():
            self.error_occurred.emit(f"Invalid URL: {info.url[:80]}")
            return
        self._player.setSource(url)
        self._player.play()

    def play(self) -> None:
        if not self.has_source():
            self.error_occurred.emit("No source loaded")
            return
        self._player.play()

    def pause(self) -> None:
        self._player.pause()

    def toggle(self) -> None:
        if self.is_playing():
            self._player.pause()
        else:
            self.play()

    def stop(self) -> None:
        self._player.stop()

    def seek_ms(self, position_ms: int) -> None:
        self._player.setPosition(max(0, position_ms))

    def set_volume(self, volume: float) -> None:
        self._output.setVolume(max(0.0, min(1.0, volume)))

    def volume(self) -> float:
        return self._output.volume()

    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _on_playback_state(self, state: QMediaPlayer.PlaybackState) -> None:
        self.playback_state_changed.emit(_enum_value(state))
        names = {
            QMediaPlayer.PlaybackState.PlayingState: "playing",
            QMediaPlayer.PlaybackState.PausedState: "paused",
            QMediaPlayer.PlaybackState.StoppedState: "stopped",
        }
        self.log_message.emit(f"State: {names.get(state, state)}")

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        code = _enum_value(status)
        self.media_status_changed.emit(code)
        self.status_changed.emit(code)
        buffering_states = {
            QMediaPlayer.MediaStatus.LoadingMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.StalledMedia,
        }
        self.buffering.emit(status in buffering_states)

        if status == QMediaPlayer.MediaStatus.StalledMedia:
            self.stalled.emit()
            self.log_message.emit("Network stall — buffering")
        elif status == QMediaPlayer.MediaStatus.BufferingMedia:
            self.log_message.emit("Buffering...")
        elif status == QMediaPlayer.MediaStatus.BufferedMedia:
            self.log_message.emit("Buffer ready")
        elif status == QMediaPlayer.MediaStatus.LoadedMedia:
            self.log_message.emit("Media loaded")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.playback_finished.emit()
            self.log_message.emit("End of media")
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self.error_occurred.emit("Invalid media (codec/url)")
        elif status == QMediaPlayer.MediaStatus.NoMedia:
            self.log_message.emit("No media")

    def _on_buffer_progress(self, progress: float) -> None:
        self.buffering.emit(progress < 1.0)

    def _on_error(self, error: QMediaPlayer.Error, error_string: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        detail = error_string or getattr(error, "name", str(error))
        self.error_occurred.emit(detail)
        self.log_message.emit(f"Player error: {detail}")
