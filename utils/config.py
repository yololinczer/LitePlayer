"""Configuration management for LitePlayer."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from utils.paths import config_path


logger = logging.getLogger(__name__)
_CONFIG_LOCK = threading.RLock()


@contextmanager
def _locked_config(path: Path):
    """Serialize threads and separate player processes without extra dependencies."""
    with _CONFIG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            if os.name == "nt":
                import msvcrt
                if lock.seek(0, os.SEEK_END) == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def write_json_atomic(path: Path, value: dict) -> None:
    """Replace a complete JSON document; failed writes keep the old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        fd, name = tempfile.mkstemp(prefix=".config-", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        # Verify the staged document before publishing it.
        json.loads(temporary.read_text(encoding="utf-8"))
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def update_config_file(path: Path, updates: dict) -> None:
    """Serialize updates and refuse to overwrite invalid settings."""
    with _locked_config(path):
        config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(config, dict):
            raise ValueError("Конфигурация должна содержать JSON-объект")
        config.update(updates)
        write_json_atomic(path, config)


class ConfigManager:
    """Manages application configuration loading and saving."""

    def __init__(self, config_path_arg: Path | None = None) -> None:
        """Initialize config manager with optional custom path."""
        if config_path_arg is None:
            config_path_arg = config_path()
        self._config_path = config_path_arg
        self._config: dict[str, Any] = {}
        self._load_failed = False
        self._load_config()

    def _load_config(self) -> None:
        """Load configuration from file."""
        try:
            if self._config_path.exists():
                with open(self._config_path, "r", encoding="utf-8") as f:
                    self._config = json.load(f)
                    if not isinstance(self._config, dict):
                        raise ValueError("Configuration must be a JSON object")
            else:
                self._config = self._get_default_config()
                self._save_config()
        except Exception as exc:
            logger.warning("Cannot read config %s; original preserved: %s", self._config_path, exc)
            self._load_failed = True
            self._config = self._get_default_config()

    def _get_default_config(self) -> dict[str, Any]:
        """Get default configuration."""
        return {
            "volume": 80,
            "dark_mode": True,
            "muted": False,
            "volume_before_mute": 0.8,
            "position_ms": 0,
            "restore_playback": True,
            "last_queue": [],
            "playlist": {
                "items": [],
                "current_index": 0,
                "shuffle": False,
                "repeat": 0,  # REPEAT_OFF
            },
            "equalizer": {
                "bands": [0.0] * 10,
                "preamp": 0.0,
                "enabled": False,
            },
            "discord_rpc_enabled": False,
            "crossfade": {
                "enabled": False,
                "duration": 3.0,
            },
        }

    def _save_config(self) -> None:
        if self._load_failed:
            logger.error("Refusing to overwrite unreadable config %s", self._config_path)
            return
        try:
            with _locked_config(self._config_path):
                # This method initializes defaults. set() handles subsequent
                # updates; another process may have initialized in between.
                if self._config_path.exists():
                    latest = json.loads(self._config_path.read_text(encoding="utf-8"))
                    if not isinstance(latest, dict):
                        raise ValueError("Configuration must be a JSON object")
                    self._config = latest
                else:
                    write_json_atomic(self._config_path, self._config)
        except Exception as exc:
            logger.error("Cannot save config %s; previous version preserved: %s", self._config_path, exc)

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value by key (supports nested keys with dots)."""
        keys = key.split(".")
        value = self._config
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        return value

    def set(self, key: str, value: Any) -> None:
        """Reload under the shared file lock so other writers keep their keys."""
        if self._load_failed:
            logger.error("Refusing to update unreadable config %s", self._config_path)
            return
        try:
            with _locked_config(self._config_path):
                config = (json.loads(self._config_path.read_text(encoding="utf-8"))
                          if self._config_path.exists() else self._get_default_config())
                if not isinstance(config, dict):
                    raise ValueError("Configuration must be a JSON object")
                keys = key.split(".")
                branch = config
                for part in keys[:-1]:
                    if not isinstance(branch.get(part), dict):
                        branch[part] = {}
                    branch = branch[part]
                branch[keys[-1]] = value
                write_json_atomic(self._config_path, config)
                self._config = config
        except Exception as exc:
            logger.error("Cannot update config %s; original preserved: %s", self._config_path, exc)

    def get_volume(self) -> int:
        """Get volume setting."""
        return self.get("volume", 80)

    def set_volume(self, volume: int) -> None:
        """Set volume setting."""
        self.set("volume", volume)

    def get_discord_rpc_enabled(self) -> bool:
        """Get Discord RPC enabled setting."""
        return self.get("discord_rpc_enabled", False)

    def set_discord_rpc_enabled(self, enabled: bool) -> None:
        """Set Discord RPC enabled setting."""
        self.set("discord_rpc_enabled", enabled)

    def get_equalizer_settings(self) -> dict[str, Any]:
        """Get equalizer settings."""
        return self.get("equalizer", {
            "bands": [0.0] * 10,
            "preamp": 0.0,
            "enabled": False,
        })

    def set_equalizer_settings(self, settings: dict[str, Any]) -> None:
        """Set equalizer settings."""
        self.set("equalizer", settings)

    def get_crossfade_settings(self) -> dict[str, Any]:
        """Get crossfade settings."""
        return self.get("crossfade", {
            "enabled": False,
            "duration": 3.0,
        })

    def set_crossfade_settings(self, settings: dict[str, Any]) -> None:
        """Set crossfade settings."""
        self.set("crossfade", settings)

    def get_playlist_config(self) -> dict[str, Any]:
        """Get playlist configuration."""
        return self.get("playlist", {
            "items": [],
            "current_index": 0,
            "shuffle": False,
            "repeat": 0,
        })

    def set_playlist_config(self, config: dict[str, Any]) -> None:
        """Set playlist configuration."""
        self.set("playlist", config)

    @property
    def config_path(self) -> Path:
        """Get the configuration file path."""
        return self._config_path

    @property
    def config(self) -> dict[str, Any]:
        """Get the full configuration dictionary."""
        return self._config.copy()
