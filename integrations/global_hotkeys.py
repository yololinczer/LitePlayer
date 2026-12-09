"""OS media-key handling so playback works while the window is in the tray."""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Optional

from PyQt6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject

APPCOMMAND_MEDIA_NEXTTRACK = 11
APPCOMMAND_MEDIA_PREVIOUSTRACK = 12
APPCOMMAND_MEDIA_STOP = 13
APPCOMMAND_MEDIA_PLAY_PAUSE = 14
APPCOMMAND_MEDIA_PLAY = 46
APPCOMMAND_MEDIA_PAUSE = 47

WM_APPCOMMAND = 0x0319
WM_HOTKEY = 0x0312
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
MOD_NOREPEAT = 0x4000


class _MediaCommandFilter(QAbstractNativeEventFilter):
    def __init__(self, on_command: Callable[[int], bool], on_hotkey: Callable[[int], bool]) -> None:
        super().__init__()
        self._on_command = on_command
        self._on_hotkey = on_hotkey

    def nativeEventFilter(self, eventType, message):  # type: ignore[override]
        if sys.platform != "win32":
            return False, 0
        if eventType not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0
        try:
            import ctypes
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_APPCOMMAND and self._on_command((int(msg.lParam) >> 16) & 0x0FFF):
                return True, 0
            if msg.message == WM_HOTKEY and self._on_hotkey(int(msg.wParam)):
                return True, 0
        except Exception:
            return False, 0
        return False, 0


class GlobalHotkeys(QObject):
    """Listen for media keys globally (Windows) and dispatch to the player."""

    def __init__(
        self,
        play_pause: Callable[[], None],
        next_track: Callable[[], None],
        prev_track: Callable[[], None],
        parent: Optional[QObject] = None,
        *,
        play: Callable[[], None] | None = None,
        pause: Callable[[], None] | None = None,
        stop: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._play_pause = play_pause
        self._next_track = next_track
        self._prev_track = prev_track
        self._play = play
        self._pause = pause
        self._stop = stop
        self._filter: Optional[_MediaCommandFilter] = None
        self._hotkey_hwnd = 0
        self._registered_ids: list[int] = []

    def install(self, win_id: int | None = None) -> None:
        if sys.platform != "win32" or self._filter is not None:
            return
        app = QCoreApplication.instance()
        if app is None:
            return
        self._filter = _MediaCommandFilter(self._handle_app_command, self._handle_hotkey)
        app.installNativeEventFilter(self._filter)
        if sys.platform == "win32" and win_id:
            self._register_win_hotkeys(int(win_id))

    def uninstall(self) -> None:
        app = QCoreApplication.instance()
        if app is not None and self._filter is not None:
            try:
                app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
        self._filter = None
        self._unregister_win_hotkeys()

    def _handle_app_command(self, cmd: int) -> bool:
        if cmd == APPCOMMAND_MEDIA_PLAY_PAUSE:
            self._play_pause()
            return True
        if cmd == APPCOMMAND_MEDIA_PLAY and self._play is not None:
            self._play()
            return True
        if cmd == APPCOMMAND_MEDIA_PAUSE and self._pause is not None:
            self._pause()
            return True
        if cmd == APPCOMMAND_MEDIA_NEXTTRACK:
            self._next_track()
            return True
        if cmd == APPCOMMAND_MEDIA_PREVIOUSTRACK:
            self._prev_track()
            return True
        if cmd == APPCOMMAND_MEDIA_STOP and self._stop is not None:
            self._stop()
            return True
        return False

    def _handle_hotkey(self, hotkey_id: int) -> bool:
        command = {1: self._play_pause, 2: self._next_track, 3: self._prev_track}.get(hotkey_id)
        if command is None or hotkey_id not in self._registered_ids:
            return False
        command()
        return True

    def _register_win_hotkeys(self, hwnd: int) -> None:
        try:
            import ctypes

            user32 = ctypes.windll.user32
            self._hotkey_hwnd = hwnd
            bindings = (
                (1, VK_MEDIA_PLAY_PAUSE),
                (2, VK_MEDIA_NEXT_TRACK),
                (3, VK_MEDIA_PREV_TRACK),
            )
            for hotkey_id, vk in bindings:
                if user32.RegisterHotKey(hwnd, hotkey_id, MOD_NOREPEAT, vk):
                    self._registered_ids.append(hotkey_id)
        except Exception:
            self._registered_ids.clear()

    def _unregister_win_hotkeys(self) -> None:
        if sys.platform != "win32" or not self._hotkey_hwnd:
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            for hotkey_id in self._registered_ids:
                user32.UnregisterHotKey(self._hotkey_hwnd, hotkey_id)
        except Exception:
            pass
        self._registered_ids.clear()
        self._hotkey_hwnd = 0
