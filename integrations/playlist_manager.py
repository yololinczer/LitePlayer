"""Playlist manager for LitePlayer - high-level interface for playlist operations."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QObject, pyqtSignal

from core.database import DatabaseManager

logger = logging.getLogger(__name__)


@dataclass
class Playlist:
    """Data class representing a playlist."""
    id: int
    name: str
    cover_path: Optional[str] = None
    created_at: Optional[str] = None


@dataclass
class PlaylistTrack:
    """Data class representing a track in a playlist."""
    id: int
    video_id: str
    title: str
    artist: str
    thumbnail: Optional[str] = None
    duration: int = 0
    stream_url: Optional[str] = None
    position: int = 0
    added_at: Optional[str] = None
    track_id: str = ""
    canonical_id: str | None = None
    original_source_identity: dict | None = None
    selected_source_identity: dict | None = None
    persistent_source: dict | None = None
    metadata_authority: str = 'original_selection'
    requires_resolution: bool = False


class PlaylistManager(QObject):
    """High-level manager for playlist operations with Qt signals."""

    # Signals
    playlist_created = pyqtSignal(int)  # playlist_id
    playlist_deleted = pyqtSignal(int)  # playlist_id
    playlist_renamed = pyqtSignal(int, str)  # playlist_id, new_name
    track_added = pyqtSignal(int, int)  # playlist_id, track_id
    track_removed = pyqtSignal(int, int)  # playlist_id, track_id
    tracks_reordered = pyqtSignal(int)  # playlist_id
    playlists_changed = pyqtSignal()
    storage_failed = pyqtSignal(str)

    def __init__(self, db_manager: Optional[DatabaseManager] = None, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._db = db_manager if db_manager is not None else DatabaseManager()
        self._favorite_ids_cache: set[str] = set()

    def create_playlist(self, name: str, cover_path: Optional[str] = None) -> Optional[int]:
        """Create a new playlist. Returns playlist ID or None if failed."""
        try:
            playlist_id = self._db.create_playlist(name, cover_path)
            if playlist_id:
                self.playlist_created.emit(playlist_id)
                self.playlists_changed.emit()
                logger.info(f"Created playlist: {name} (ID: {playlist_id})")
                return playlist_id
        except Exception as exc:
            logger.error(f"Failed to create playlist '{name}': {exc}")
            self.storage_failed.emit("Создать плейлист не удалось: хранилище недоступно.")
        return None

    def create_playlist_with_tracks(self, name: str, tracks: list[dict[str, Any]]) -> tuple[int, int] | None:
        """Create a playlist and add a queue snapshot in one transaction."""
        try:
            playlist_id, saved = self._db.create_playlist_with_tracks(name, tracks)
        except sqlite3.IntegrityError as exc:
            if "playlists.name" in str(exc):
                logger.info("Playlist name already exists: %s", name)
                self.storage_failed.emit("Плейлист с таким именем уже существует.")
            else:
                logger.error("Failed to save queue as playlist: %s", exc)
                self.storage_failed.emit("Сохранить очередь не удалось: хранилище недоступно.")
            return None
        except Exception as exc:
            logger.error("Failed to save queue as playlist: %s", exc)
            self.storage_failed.emit("Сохранить очередь не удалось: хранилище недоступно.")
            return None
        self.playlist_created.emit(playlist_id)
        self.playlists_changed.emit()
        logger.info("Saved queue as playlist id=%s rows=%s", playlist_id, saved)
        return playlist_id, saved

    def delete_playlist(self, playlist_id: int) -> bool:
        """Delete a playlist. Returns True if successful."""
        try:
            success = self._db.delete_playlist(playlist_id)
            if success:
                self.playlist_deleted.emit(playlist_id)
                self.playlists_changed.emit()
                logger.info(f"Deleted playlist ID: {playlist_id}")
                return True
        except Exception as exc:
            logger.error(f"Failed to delete playlist ID {playlist_id}: {exc}")
            self.storage_failed.emit("Удалить плейлист не удалось: хранилище недоступно.")
        return False

    def rename_playlist(self, playlist_id: int, new_name: str) -> bool:
        """Rename a playlist. Returns True if successful."""
        try:
            success = self._db.rename_playlist(playlist_id, new_name)
            if success:
                self.playlist_renamed.emit(playlist_id, new_name)
                self.playlists_changed.emit()
                logger.info(f"Renamed playlist ID {playlist_id} to '{new_name}'")
                return True
        except Exception as exc:
            logger.error(f"Failed to rename playlist ID {playlist_id}: {exc}")
            self.storage_failed.emit("Переименовать плейлист не удалось: хранилище недоступно.")
        return False

    def get_all_playlists(self) -> list[Playlist]:
        """Get all playlists as Playlist objects."""
        try:
            playlists_data = self._db.get_all_playlists()
            return [
                Playlist(
                    id=p["id"],
                    name=p["name"],
                    cover_path=p.get("cover_path"),
                    created_at=p.get("created_at"),
                )
                for p in playlists_data
            ]
        except Exception as exc:
            logger.error(f"Failed to get playlists: {exc}")
            self.storage_failed.emit("Не удалось загрузить плейлисты из хранилища.")
            return []

    def get_playlist(self, playlist_id: int) -> Optional[Playlist]:
        """Get a specific playlist by ID."""
        playlists = self.get_all_playlists()
        for playlist in playlists:
            if playlist.id == playlist_id:
                return playlist
        return None

    def favorite_ids(self) -> set[str]:
        try:
            self._favorite_ids_cache = {row["track_id"] for row in self._db.get_favorites()}
        except Exception as exc:
            logger.error("Failed to read playlist favorite states: %s", exc)
            self.storage_failed.emit("Не удалось обновить избранное: хранилище недоступно.")
        return set(self._favorite_ids_cache)

    def add_track_to_playlist(self, playlist_id: int, track_data: dict[str, Any]) -> bool:
        """Add a track to a playlist. Returns True if successful."""
        try:
            success = self._db.add_track_to_playlist(playlist_id, track_data)
            if success:
                # Get the track ID that was just added
                tracks = self.get_playlist_tracks(playlist_id)
                if tracks:
                    track_id = tracks[-1].id
                    self.track_added.emit(playlist_id, track_id)
                logger.info(f"Added track to playlist {playlist_id}: {track_data.get('title', 'Unknown')}")
                return True
            else:
                logger.warning(f"Track already in playlist {playlist_id}")
        except Exception as exc:
            logger.error(f"Failed to add track to playlist {playlist_id}: {exc}")
            self.storage_failed.emit("Добавить трек не удалось: хранилище недоступно.")
        return False

    def remove_track_from_playlist(self, playlist_id: int, track_id: int) -> bool:
        """Remove a track from a playlist by track ID. Returns True if successful."""
        try:
            success = self._db.remove_track_from_playlist(playlist_id, track_id)
            if success:
                self.track_removed.emit(playlist_id, track_id)
                logger.info(f"Removed track {track_id} from playlist {playlist_id}")
                return True
        except Exception as exc:
            logger.error(f"Failed to remove track {track_id} from playlist {playlist_id}: {exc}")
            self.storage_failed.emit("Удалить трек не удалось: хранилище недоступно.")
        return False

    def remove_track_from_playlist_by_video_id(self, playlist_id: int, video_id: str) -> bool:
        """Remove a track from a playlist by video_id. Returns True if successful."""
        try:
            success = self._db.remove_track_from_playlist_by_video_id(playlist_id, video_id)
            if success:
                self.track_removed.emit(playlist_id, 0)  # 0 since we don't have the track ID
                logger.info(f"Removed track {video_id} from playlist {playlist_id}")
                return True
        except Exception as exc:
            logger.error(f"Failed to remove track {video_id} from playlist {playlist_id}: {exc}")
            self.storage_failed.emit("Удалить трек не удалось: хранилище недоступно.")
        return False

    def get_playlist_tracks(self, playlist_id: int) -> list[PlaylistTrack]:
        """Get all tracks in a playlist as PlaylistTrack objects."""
        try:
            tracks_data = self._db.get_playlist_tracks(playlist_id)
            return [
                PlaylistTrack(
                    id=t["id"],
                    video_id=t["video_id"],
                    title=t["title"],
                    artist=t["artist"],
                    thumbnail=t.get("thumbnail"),
                    duration=t["duration"],
                    stream_url=t.get("stream_url"),
                    position=t["position"],
                    added_at=t.get("added_at"),
                    track_id=t.get("track_id", ""),
                    canonical_id=t.get("canonical_id"),
                    original_source_identity=t.get('original_source_identity'),
                    selected_source_identity=t.get('selected_source_identity'),
                    persistent_source=t.get('persistent_source'),
                    metadata_authority=t.get('metadata_authority', 'original_selection'),
                    requires_resolution=t.get('requires_resolution', False),
                )
                for t in tracks_data
            ]
        except Exception as exc:
            logger.error(f"Failed to get tracks for playlist {playlist_id}: {exc}")
            self.storage_failed.emit("Не удалось загрузить треки плейлиста.")
            return []

    def reorder_playlist_tracks(self, playlist_id: int, new_order: list[int]) -> bool:
        """Reorder tracks in a playlist. new_order is list of track IDs in new order."""
        try:
            success = self._db.reorder_playlist_tracks(playlist_id, new_order)
            if success:
                self.tracks_reordered.emit(playlist_id)
                logger.info(f"Reordered tracks in playlist {playlist_id}")
                return True
        except Exception as exc:
            logger.error(f"Failed to reorder tracks in playlist {playlist_id}: {exc}")
            self.storage_failed.emit("Изменить порядок треков не удалось: хранилище недоступно.")
        return False

    def get_playlist_by_name(self, name: str) -> Optional[Playlist]:
        """Get playlist by name."""
        try:
            playlist_data = self._db.get_playlist_by_name(name)
            if playlist_data:
                return Playlist(
                    id=playlist_data["id"],
                    name=playlist_data["name"],
                    cover_path=playlist_data.get("cover_path"),
                    created_at=playlist_data.get("created_at"),
                )
        except Exception as exc:
            logger.error(f"Failed to get playlist by name '{name}': {exc}")
            self.storage_failed.emit("Не удалось загрузить плейлист из хранилища.")
        return None

    def is_track_in_playlist(self, playlist_id: int, video_id: str) -> bool:
        """Check if a track is in a playlist."""
        tracks = self.get_playlist_tracks(playlist_id)
        from utils.track_identity import compatible_id
        return any(track.track_id == compatible_id(video_id) for track in tracks)
