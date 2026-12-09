"""Small MPRIS projection of LitePlayer's accepted playback state.

This module owns only the session-bus object. Playback decisions remain in
MainWindow and AudioEngine; a pending replacement never becomes MPRIS metadata.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QMetaType, pyqtClassInfo, pyqtProperty, pyqtSlot
from PyQt6.QtDBus import (
    QDBusAbstractAdaptor,
    QDBusArgument,
    QDBusConnection,
    QDBusMessage,
    QDBusObjectPath,
)

from audio.engine import STATE_BUFFERING, STATE_PAUSED, STATE_PLAYING

SERVICE = "org.mpris.MediaPlayer2.LitePlayer"
PATH = "/org/mpris/MediaPlayer2"
ROOT = "org.mpris.MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"


def _long_long(value: int) -> QDBusArgument:
    argument = QDBusArgument()
    argument.add(value, QMetaType.Type.LongLong.value)
    return argument


def _string_array(values: list[str]) -> QDBusArgument:
    argument = QDBusArgument()
    argument.beginArray(QMetaType.Type.QString.value)
    for value in values:
        argument.add(value, QMetaType.Type.QString.value)
    argument.endArray()
    return argument


@dataclass(frozen=True)
class _Snapshot:
    status: str
    loop_status: str
    shuffle: bool
    track_key: str
    title: str
    artist: str
    length_us: int
    volume: float
    can_play: bool
    can_pause: bool
    can_next: bool
    can_previous: bool


@pyqtClassInfo("D-Bus Interface", ROOT)
class _RootAdaptor(QDBusAbstractAdaptor):
    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)

    @pyqtProperty(bool)
    def CanQuit(self) -> bool:
        return False

    @pyqtProperty(bool)
    def CanRaise(self) -> bool:
        return False

    @pyqtProperty(bool)
    def Fullscreen(self) -> bool:
        return False

    @pyqtProperty(bool)
    def CanSetFullscreen(self) -> bool:
        return False

    @pyqtProperty(bool)
    def HasTrackList(self) -> bool:
        return False

    @pyqtProperty(str)
    def Identity(self) -> str:
        return "LitePlayer"

    @pyqtProperty(str)
    def DesktopEntry(self) -> str:
        return ""

    @pyqtProperty('QStringList')
    def SupportedUriSchemes(self) -> list[str]:
        return []

    @pyqtProperty('QStringList')
    def SupportedMimeTypes(self) -> list[str]:
        return []

    @pyqtSlot()
    def Raise(self) -> None:
        return

    @pyqtSlot()
    def Quit(self) -> None:
        return


@pyqtClassInfo("D-Bus Interface", PLAYER)
class _PlayerAdaptor(QDBusAbstractAdaptor):
    def __init__(self, parent: QObject, service: "MprisService") -> None:
        super().__init__(parent)
        self._service = service

    @pyqtSlot()
    def Play(self) -> None:
        self._service.window._command_play()

    @pyqtSlot()
    def Pause(self) -> None:
        self._service.window._command_pause()

    @pyqtSlot()
    def PlayPause(self) -> None:
        self._service.window._command_toggle()

    @pyqtSlot()
    def Stop(self) -> None:
        self._service.window._command_stop()

    @pyqtSlot()
    def Next(self) -> None:
        self._service.window._command_next()

    @pyqtSlot()
    def Previous(self) -> None:
        self._service.window._command_previous()

    @pyqtProperty(str)
    def PlaybackStatus(self) -> str:
        return self._service.snapshot().status

    @pyqtProperty(str)
    def LoopStatus(self) -> str:
        return self._service.snapshot().loop_status

    @pyqtProperty(bool)
    def Shuffle(self) -> bool:
        return self._service.snapshot().shuffle

    @pyqtProperty('QVariantMap')
    def Metadata(self) -> dict:
        return self._service.metadata()

    @pyqtProperty('qlonglong')
    def Position(self) -> int:
        window = self._service.window
        if self._service._accepted_track() is None or not window._engine.has_source():
            return 0
        return max(0, int(window._engine.position())) * 1000

    @pyqtProperty(float)
    def Rate(self) -> float:
        return 1.0

    @pyqtProperty(float)
    def MinimumRate(self) -> float:
        return 1.0

    @pyqtProperty(float)
    def MaximumRate(self) -> float:
        return 1.0

    @pyqtProperty(float)
    def Volume(self) -> float:
        return self._service.snapshot().volume

    @Volume.setter
    def Volume(self, value: float) -> None:
        window = self._service.window
        if not math.isfinite(value):
            return
        target = round(max(0.0, min(1.0, value)) * 100)
        if target > 0 and window._engine.is_muted():
            window._toggle_mute()
        window._player_bar.set_volume(target)
        self._service.refresh()

    @pyqtProperty(bool)
    def CanPlay(self) -> bool:
        return self._service.snapshot().can_play

    @pyqtProperty(bool)
    def CanPause(self) -> bool:
        return self._service.snapshot().can_pause

    @pyqtProperty(bool)
    def CanGoNext(self) -> bool:
        return self._service.snapshot().can_next

    @pyqtProperty(bool)
    def CanGoPrevious(self) -> bool:
        return self._service.snapshot().can_previous

    @pyqtProperty(bool)
    def CanSeek(self) -> bool:
        return False

    @pyqtProperty(bool)
    def CanControl(self) -> bool:
        return True


class MprisService(QObject):
    """Expose one accepted source on the Linux session bus, without polling."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self.window = window
        self._object = QObject(self)
        self._root = _RootAdaptor(self._object)
        self._player = _PlayerAdaptor(self._object, self)
        self._bus: QDBusConnection | None = None
        self._last: _Snapshot | None = None

    def start(self) -> bool:
        if self._bus is not None:
            return True
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected() or not bus.registerService(SERVICE):
            return False
        if not bus.registerObject(PATH, self._object, QDBusConnection.RegisterOption.ExportAdaptors):
            bus.unregisterService(SERVICE)
            return False
        self._bus = bus
        self._last = self.snapshot()
        return True

    def stop(self) -> None:
        if self._bus is None:
            return
        self._bus.unregisterObject(PATH)
        self._bus.unregisterService(SERVICE)
        self._bus = None
        self._last = None

    def _accepted_track(self):
        track = self.window._playerbar_track()
        if track is not None:
            return track
        recovery = getattr(self.window, "_remote_recovery", None)
        if (recovery is not None and recovery.playing_key
                and recovery.playing_key == getattr(self.window, "_playing_queue_key", None)):
            return getattr(self.window, "_playing_queue_entry", None)
        return None

    def snapshot(self) -> _Snapshot:
        window = self.window
        track = self._accepted_track()
        state = window._engine.state
        if track is None:
            status = "Stopped"
        elif state == STATE_PLAYING and window._engine.has_source():
            status = "Playing"
        elif state == STATE_PAUSED and window._engine.has_source():
            status = "Paused"
        elif state == STATE_BUFFERING and window._engine.has_source():
            status = "Playing"
        else:
            status = "Stopped"
        try:
            duration_s = float(track.duration_s or 0) if track is not None else 0.0
        except (TypeError, ValueError):
            duration_s = 0.0
        duration_ms = int(duration_s * 1000) if math.isfinite(duration_s) and duration_s > 0 else 0
        if track is not None and duration_ms <= 0:
            duration_ms = int(window._engine.duration())
        items = window._playlist.items
        index = window._accepted_queue_index() if track is not None else None
        if hasattr(window._playlist, "peek_next_index"):
            next_available = window._playlist.peek_next_index(
                shuffle=window._shuffle, repeat=window._repeat_mode) is not None
        else:
            next_available = index is not None and index + 1 < len(items)
        if getattr(window, "_shuffle", False):
            previous_available = bool(getattr(window._playlist, "_shuffle_cursor", 0) > 0)
        else:
            previous_available = index is not None and index > 0
        return _Snapshot(
            status=status,
            loop_status={0: "None", 1: "Playlist", 2: "Track"}.get(
                getattr(window, "_repeat_mode", 0), "None"),
            shuffle=bool(getattr(window, "_shuffle", False)),
            track_key=str(window._playing_queue_key or "") if track is not None else "",
            title=str(track.title or "") if track is not None else "",
            artist=str(track.artist or "") if track is not None else "",
            length_us=max(0, duration_ms) * 1000,
            volume=0.0 if window._engine.is_muted() else window._engine.volume(),
            can_play=bool((track or window._playlist.get_current())
                          and not getattr(window, "_pending_playback", False)
                          and getattr(getattr(window, "_remote_recovery", None), "state", "")
                          not in ("refreshing", "starting", "seeking")),
            can_pause=bool(track and window._engine.has_source()
                           and state in (STATE_PLAYING, STATE_BUFFERING)),
            can_next=bool(next_available),
            can_previous=bool(previous_available),
        )

    def metadata(self) -> dict:
        state = self.snapshot()
        if not state.track_key:
            return {}
        # Object paths must not contain arbitrary provider IDs or file paths.
        digest = hashlib.sha256(state.track_key.encode("utf-8")).hexdigest()[:24]
        path = f"/com/liteplayer/Track/t{digest}"
        result = {
            "mpris:trackid": QDBusObjectPath(path),
            "xesam:title": state.title,
            "xesam:artist": _string_array([state.artist] if state.artist else []),
        }
        if state.length_us:
            result["mpris:length"] = _long_long(state.length_us)
        return result

    def refresh(self) -> None:
        if self._bus is None:
            return
        current = self.snapshot()
        previous = self._last
        if previous == current:
            return
        changed: dict = {}
        if previous is None or previous.status != current.status:
            changed["PlaybackStatus"] = current.status
        if previous is None or previous.loop_status != current.loop_status:
            changed["LoopStatus"] = current.loop_status
        if previous is None or previous.shuffle != current.shuffle:
            changed["Shuffle"] = current.shuffle
        if previous is None or (previous.track_key, previous.title, previous.artist,
                                 previous.length_us) != (current.track_key, current.title,
                                                         current.artist, current.length_us):
            changed["Metadata"] = self.metadata()
        for name, field in (("Volume", "volume"), ("CanPlay", "can_play"),
                            ("CanPause", "can_pause"), ("CanGoNext", "can_next"),
                            ("CanGoPrevious", "can_previous")):
            if previous is None or getattr(previous, field) != getattr(current, field):
                changed[name] = getattr(current, field)
        self._last = current
        if changed:
            signal = QDBusMessage.createSignal(PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged")
            signal.setArguments([PLAYER, changed, []])
            self._bus.send(signal)
