"""In-memory LRU cache for temporary stream URLs with TTL."""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Mapping, TYPE_CHECKING

if TYPE_CHECKING:
    from core.playback_orchestration import PlaybackSourceContext
from urllib.parse import parse_qs, urlparse


_EXPIRE_RE = re.compile(r"(?:[?&]expire=|/expire/)(\d+)")
_DEFAULT_TTL_S = 3 * 60 * 60
_SAFETY_MARGIN_S = 90.0


@dataclass(slots=True, frozen=True)
class SearchResult:
    """Search result from yt-dlp before download."""

    title: str
    video_id: str
    webpage_url: str
    uploader: str = ""
    duration_s: float = 0.0
    thumbnail: str = ""
    extractor: str = ""
    is_artist: bool = False


@dataclass(slots=True, frozen=True)
class ArtistInfo:
    """Artist/channel information with tracks."""

    name: str
    channel_id: str
    channel_url: str
    avatar: str = ""
    tracks: list[SearchResult] = field(default_factory=list)


@dataclass(slots=True, frozen=True)
class YTMusicTrack:
    """Track from ytmusicapi search."""

    video_id: str
    title: str
    artists: list[str]
    album: str = ""
    duration: str = ""
    thumbnail: str = ""
    is_explicit: bool | None = None  # Missing provider fact is UNKNOWN, never clean.
    source_context: PlaybackSourceContext | None = field(default=None, repr=False, compare=False)


@dataclass(slots=True, frozen=True)
class YTMusicArtist:
    """Artist from ytmusicapi search."""

    browse_id: str
    name: str
    thumbnail: str = ""


@dataclass(slots=True, frozen=True)
class YTMusicAlbum:
    """Album/single from artist releases."""

    browse_id: str
    title: str
    type: str  # "Album" or "Single"
    year: str = ""
    thumbnail: str = ""


@dataclass(slots=True, frozen=True)
class ArtistProfile:
    """Complete artist profile from ytmusicapi."""

    browse_id: str
    name: str
    avatar: str = ""
    description: str = ""
    popular_tracks: list[YTMusicTrack] = field(default_factory=list)
    albums: list[YTMusicAlbum] = field(default_factory=list)
    singles: list[YTMusicAlbum] = field(default_factory=list)


@dataclass(slots=True, frozen=True)
class StreamInfo:
    """Resolved playback payload. Safe to pass across threads via queued signals."""

    query: str
    url: str = field(repr=False)
    title: str = ""
    duration_s: float = 0.0
    webpage_url: str = ""
    extractor: str = ""
    video_id: str = ""
    http_headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    thumbnail: str = ""
    resolve_token: int = 0
    cache_lease: object = field(default=None, repr=False, compare=False)
    track_id: str = ""
    play_request_id: int = 0
    transient_url: bool = False
    resolution_cache_hit: bool = False
    source_context: PlaybackSourceContext | None = field(default=None, repr=False, compare=False)

    remote_source: object = field(default=None, repr=False, compare=False)

    @property
    def cache_key(self) -> str:
        from utils.track_identity import track_id
        return track_id({'track_id':self.track_id, 'video_id':self.video_id,
                         'url':self.url, 'query':self.query})


class StreamCache:
    """Thread-safe LRU of direct stream URLs.

    YouTube signed URLs typically live ~6h; we honour ``expire=`` when present
    and otherwise fall back to a conservative TTL.
    """

    __slots__ = ("_max_size", "_default_ttl", "_lock", "_data")

    def __init__(self, max_size: int = 64, default_ttl_s: float = _DEFAULT_TTL_S) -> None:
        self._max_size = max(1, max_size)
        self._default_ttl = max(30.0, default_ttl_s)
        self._lock = threading.Lock()
        self._data: OrderedDict[str, tuple[StreamInfo, float]] = OrderedDict()

    @staticmethod
    def normalize_key(raw: str) -> str:
        from utils.track_identity import track_id, PREFIXES
        text = (raw or '').strip()
        if not text:
            return ''
        if text.startswith(PREFIXES):
            return text
        return track_id({'query':text})

    def get(self, query: str) -> StreamInfo | None:
        key = self.normalize_key(query)
        if not key:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            info, expires_at = item
            from utils.audio_cache import valid_source_file
            local = not info.url.startswith(('http://', 'https://'))
            if expires_at <= now or (local and not valid_source_file(info.url)):
                for alias in [alias for alias, (entry, _) in self._data.items() if entry is info]:
                    del self._data[alias]
                return None
            self._data.move_to_end(key)
            return info

    def put(self, info: StreamInfo) -> StreamInfo:
        if not info.url:
            return info
        keys = []
        for raw in (info.cache_key, self.normalize_key(info.query)):
            if raw and raw not in keys:
                keys.append(raw)
        if not keys:
            return info
        expires_at = time.monotonic() + self._ttl_for(info.url)
        with self._lock:
            for key in keys:
                if key in self._data:
                    del self._data[key]
                self._data[key] = (info, expires_at)
                self._data.move_to_end(key)
            while len(self._data) > self._max_size:
                self._data.popitem(last=False)
        return info

    def invalidate(self, query: str) -> None:
        key = self.normalize_key(query)
        if not key:
            return
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def _ttl_for(self, url: str) -> float:
        match = _EXPIRE_RE.search(url)
        if match:
            remaining = int(match.group(1)) - time.time() - _SAFETY_MARGIN_S
            return max(0.0, remaining)
        return self._default_ttl
