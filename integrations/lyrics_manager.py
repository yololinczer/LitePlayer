"""Lyrics manager for fetching synchronized and plain lyrics from various sources."""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal

from integrations.lyrics_providers import LyricsProviderChain, LrclibProvider, SyncedLyricsProvider, GeniusProvider, EmbeddedTagProvider

logger = logging.getLogger(__name__)


class LyricsFetcher(QThread):
    """Background thread for fetching lyrics to avoid UI freezing."""

    lyrics_found = pyqtSignal(dict)  # Signal with result dict
    error_occurred = pyqtSignal(str)  # Signal with error message

    def __init__(self, title: str, artist: str, genius_token: Optional[str] = None, parent: QObject | None = None, **hints) -> None:
        super().__init__(parent)
        self.title = title
        self.artist = artist
        self.genius_token = genius_token
        self._is_interrupted = False
        self._hints = hints

    def stop(self) -> None:
        """Stop the fetch operation."""
        self._is_interrupted = True
        self.quit()

    def run(self) -> None:
        """Fetch lyrics in background thread using the new provider chain."""
        if self._is_interrupted:
            return

        try:
            # Use the new lyrics provider chain
            chain = LyricsProviderChain(
                genius_token=self.genius_token,
                prefer_synced=True
            )
            
            # Check for cancellation between providers
            def is_cancelled() -> bool:
                return self._is_interrupted
            
            result = chain.fetch(
                self.title,
                self.artist,
                is_cancelled=is_cancelled,
                **self._hints
            )
            
            if not self._is_interrupted:
                # Convert Lyrics object to dict format expected by UI
                result_dict = result.to_dict()
                self.lyrics_found.emit(result_dict)
        except Exception as exc:
            if not self._is_interrupted:
                logger.error(f"[LyricsFetcher] Error fetching lyrics: {exc}")
                self.error_occurred.emit(f"Error fetching lyrics: {str(exc)}")


class LyricsManager(QObject):
    """Manager for fetching and displaying lyrics."""

    lyrics_loaded = pyqtSignal(dict)  # Signal with lyrics result
    lyrics_failed = pyqtSignal(str)  # Signal with error message

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._current_fetcher: Optional[LyricsFetcher] = None
        self._fetchers = []
        self._pending_fetch = None
        self._genius_token: Optional[str] = None
        self._current_track: tuple[str, str] = ("", "")  # (title, artist)
        self._generation = 0
        self._track_id = ""
        self._current_lyrics_data: dict = {}  # Store current lyrics for validation
        from collections import OrderedDict
        import time
        self._cache = OrderedDict()
        self._clock = time.monotonic
        self._request_key = None
        self._cache_ttl = 3600.0
        self._cache_limit = 32

    def set_genius_token(self, token: str) -> None:
        """Set the Genius API access token."""
        if token != self._genius_token:
            self._cache.clear()
        self._genius_token = token

    def fetch_lyrics(self, title: str, artist: str, **hints) -> None:
        """Fetch lyrics for the given track.
        
        Args:
            title: Track title
            artist: Track artist
            **hints: Additional context (album, duration_seconds, file_path)
        """
        # Cancel any ongoing fetch BEFORE starting new one
        self.cancel_current_fetch()
        
        # Clear current lyrics data immediately
        self._current_lyrics_data = {}
        
        # Update current track info
        self._current_track = (title, artist)
        self._track_id = hints.pop("track_id", "")
        generation, identity = self._generation, self._track_id
        
        self._request_key = self._cache_key(title, artist, hints)
        cached = self._cache.get(self._request_key)
        if cached is not None:
            if self._clock() - cached[0] < self._cache_ttl:
                import copy
                self._cache.move_to_end(self._request_key)
                self._accept_result(generation, identity, copy.deepcopy(cached[1]), cache_result=False)
                return
            del self._cache[self._request_key]

        if not title and not artist and not hints.get("file_path"):
            self.lyrics_failed.emit("Missing title or artist")
            return

        # A cancelled network call may still be running. Keep at most two
        # native workers and coalesce additional requests to the latest track.
        if len(self._fetchers) >= 2:
            self._pending_fetch = (generation, identity, title, artist, dict(hints))
            return

        # Start new fetch in background thread with hints
        fetcher = LyricsFetcher(title, artist, self._genius_token, self, **hints)
        self._current_fetcher = fetcher
        self._fetchers.append(fetcher)
        fetcher.lyrics_found.connect(lambda result, token=generation, key=identity: self._accept_result(token, key, result), Qt.ConnectionType.QueuedConnection)
        fetcher.error_occurred.connect(lambda error, token=generation, key=identity: self._accept_error(token, key, error), Qt.ConnectionType.QueuedConnection)
        fetcher.finished.connect(lambda worker=fetcher: self._finish_fetch(worker), Qt.ConnectionType.QueuedConnection)
        fetcher.finished.connect(fetcher.deleteLater)
        fetcher.start()

    def _finish_fetch(self, fetcher) -> None:
        if self._current_fetcher is fetcher:
            self._current_fetcher = None
        if fetcher in self._fetchers:
            self._fetchers.remove(fetcher)
        pending = self._pending_fetch
        if pending is not None:
            self._pending_fetch = None
            generation, identity, title, artist, hints = pending
            if generation == self._generation and identity == self._track_id:
                self.fetch_lyrics(title, artist, track_id=identity, **hints)

    def _cache_key(self, title, artist, hints):
        import unicodedata
        import math
        def normal(value):
            return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())
        signature = None
        if hints.get("file_path"):
            from pathlib import Path
            try:
                path = Path(hints["file_path"]).expanduser().resolve()
                stat = path.stat()
                signature = (str(path), stat.st_size, stat.st_mtime_ns)
            except (OSError, RuntimeError):
                signature = (str(hints["file_path"]), None)
        try:
            duration = float(hints.get("duration_seconds") or 0)
            duration = round(duration) if math.isfinite(duration) else 0
        except (TypeError, ValueError):
            duration = 0
        return (self._track_id, normal(title), normal(artist), normal(hints.get("album")), duration, signature)

    def cancel_current_fetch(self) -> None:
        self._generation += 1
        self._pending_fetch = None
        fetcher = self._current_fetcher
        self._current_fetcher = None
        if fetcher is not None:
            fetcher.stop()
            # QObject parent retains a still running worker. Full application
            # shutdown waits for it; cancel does not block the GUI event loop.
            # finished cleanup is connected before start, including natural completion.
            if not fetcher.isRunning():
                fetcher.deleteLater()

    def _accept_result(self, generation, identity, result, *, cache_result=True):
        if generation != self._generation or identity != self._track_id:
            return
        self._current_lyrics_data = result
        usable = (result.get("type") == "synced" and bool(result.get("lines"))) or (
            result.get("type") == "plain" and bool(str(result.get("text") or "").strip()))
        if cache_result and self._request_key is not None and usable:
            import copy
            self._cache[self._request_key] = (self._clock(), copy.deepcopy(result))
            self._cache.move_to_end(self._request_key)
            while len(self._cache) > self._cache_limit:
                self._cache.popitem(last=False)
        self.lyrics_loaded.emit(result)

    def _accept_error(self, generation, identity, error):
        if generation == self._generation and identity == self._track_id:
            self._current_lyrics_data = {"type": "error", "message": error}
            self.lyrics_failed.emit(error)

    def get_current_line(self, position_ms: int, lyrics_data: dict) -> Optional[tuple[int, str]]:
        """Get the current line for synced lyrics based on position.
        
        This now uses the LyricsProvider's binary search which is O(log n)
        instead of the old O(n) linear scan.
        """
        if lyrics_data.get("type") != "synced":
            return None
        
        lines = lyrics_data.get("lines", [])
        if not lines:
            return None
        
        import bisect
        # Cache timestamps once per result, including offset. Do not reconstruct
        # an O(n) array on every playback tick.
        if getattr(self, '_timing_data', None) is not lyrics_data:
            self._timing_data = lyrics_data
            self._times = [line[0] for line in lines]
        target = position_ms + int(lyrics_data.get('offset_ms', 0))
        index = bisect.bisect_right(self._times, target) - 1
        return (index, lines[index][1]) if index >= 0 else None

    def clear(self) -> None:
        """Clear current lyrics and cancel any ongoing fetch."""
        self.cancel_current_fetch()
        self._current_track = ("", "")
        self._current_lyrics_data = {}
        self._track_id = ""
        self._request_key = None
        self._timing_data = None

    @property
    def current_track(self) -> tuple[str, str]:
        """Get the current track being processed."""
        return self._current_track