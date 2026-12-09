"""Discord Rich Presence integration for LitePlayer."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from utils.paths import config_path
from utils.config import update_config_file

from PyQt6.QtCore import QObject, pyqtSignal

logger = logging.getLogger(__name__)

# Public LitePlayer Discord application id (assets optional).
_DEFAULT_CLIENT_ID = "1137059861363908718"


class DiscordRPC(QObject):
    """Discord Rich Presence manager with safe error handling."""

    presence_updated = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._client = None
        self._connected = False
        self._enabled = False
        self._current_track = None
        self._current_artist = None
        self._cover_url = ""
        self._current_duration = 0
        self._current_position = 0
        self._is_playing = False
        self._start_time = 0
        self._end_time = 0
        self._config_path = config_path()
        self._load_config()
        if self._enabled:
            self._connect()

    def _load_config(self) -> None:
        try:
            if self._config_path.exists():
                with open(self._config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    self._enabled = config.get("discord_rpc_enabled", False)
        except Exception as exc:
            logger.warning("Cannot load Discord preferences: %s", exc)
            self._enabled = False

    def _save_config(self) -> bool:
        try:
            update_config_file(self._config_path, {"discord_rpc_enabled": self._enabled})
            return True
        except Exception as exc:
            logger.warning("Cannot save Discord preferences: %s", exc)
            return False

    def set_enabled(self, enabled: bool) -> bool:
        self._enabled = enabled
        saved = self._save_config()
        if enabled and not self._connected:
            self._connect()
            self._update_rpc()
        elif not enabled and self._connected:
            self._disconnect()
        return saved

    def is_enabled(self) -> bool:
        return self._enabled

    def _connect(self) -> None:
        if not self._enabled:
            return
        try:
            from pypresence import Presence

            self._client = Presence(_DEFAULT_CLIENT_ID)
            self._client.connect()
            self._connected = True
        except Exception as exc:
            logger.debug("[DiscordRPC] connect failed: %s", exc)
            self._connected = False
            self._client = None

    def _disconnect(self) -> None:
        try:
            if self._client:
                self._client.close()
        except Exception:
            pass
        self._connected = False
        self._client = None

    def update_presence(
        self,
        title: str,
        artist: str,
        duration: int,
        position: int,
        is_playing: bool,
        cover_url: str = "",
    ) -> None:
        if not self._enabled:
            return
        self._current_track = title
        self._current_artist = artist
        self._cover_url = cover_url or ""
        self._current_duration = duration
        self._current_position = position
        self._is_playing = is_playing

        if is_playing:
            self._start_time = int(time.time()) - max(0, position // 1000)
            self._end_time = self._start_time + max(0, duration // 1000)
        else:
            self._start_time = 0
            self._end_time = 0

        self._update_rpc()

    def _large_image(self) -> str:
        url = (self._cover_url or "").strip()
        if url.startswith(("http://", "https://")):
            return url
        return "logo"

    def _update_rpc(self) -> None:
        if not self._enabled:
            return
        if not self._connected:
            self._connect()
        if not self._connected or self._client is None:
            return

        try:
            title = (self._current_track or "").strip()
            artist = (self._current_artist or "").strip()
            if not title:
                self._client.clear()
                return

            payload: dict = {
                "details": f"Listening to {title}"[:128],
                "state": (artist or "Unknown artist")[:128],
                "large_image": self._large_image(),
                "large_text": title[:128],
            }
            if self._is_playing:
                payload["small_image"] = "play"
                payload["small_text"] = "Playing"
                if self._end_time > self._start_time > 0:
                    payload["start"] = self._start_time
                    payload["end"] = self._end_time
            else:
                payload["small_image"] = "pause"
                payload["small_text"] = "Paused"

            self._client.update(**payload)
            self.presence_updated.emit()
        except Exception as exc:
            logger.debug("[DiscordRPC] update failed: %s", exc)
            self._connected = False
            self._client = None

    def clear(self) -> None:
        try:
            if self._client:
                self._client.clear()
        except Exception:
            pass
        self._current_track = None
        self._current_artist = None
        self._cover_url = ""
        self._is_playing = False

    def cleanup(self) -> None:
        self.clear()
        self._disconnect()
