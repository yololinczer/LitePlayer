"""Background stream URL extraction via yt-dlp Python API (no subprocess)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import replace
from utils.network_errors import raise_if_certificate_error
from utils.audio_cache import MetadataStore, cleanup, cleanup_partial, pin, Lease, cache_gate, valid_audio, register_root
from pathlib import Path
from typing import Any, Optional

from PyQt6 import sip
from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, pyqtSignal, pyqtSlot

from core.cache import (
    ArtistInfo,
    ArtistProfile,
    SearchResult,
    StreamCache,
    StreamInfo,
    YTMusicAlbum,
    YTMusicArtist,
    YTMusicTrack,
)
from utils.paths import tracks_cache_dir

logger = logging.getLogger(__name__)

# Keep QObject parents alive when cooperative workers outlast shutdown timeout.
_DRAINING_STREAMERS: set = set()

_TEMP_DIR = Path(tempfile.gettempdir()) / "liteplayer"
_TEMP_DIR.mkdir(parents=True, exist_ok=True)

_AUDIO_CACHE_DIR = tracks_cache_dir()
register_root(_AUDIO_CACHE_DIR)

_METADATA_FILE = _AUDIO_CACHE_DIR / "metadata.json"

_MAX_TEMP_FILES = 20
_MAX_TEMP_AGE_HOURS = 24
_MAX_AUDIO_CACHE_SIZE_GB = 1.0
_MAX_AUDIO_CACHE_FILES = 50

_URL_RE = re.compile(r"^https?://", re.I)
_YTSEARCH_RE = re.compile(r"^ytsearch(\d+)?:", re.I)

def _get_ydl_opts() -> dict[str, Any]:
    return {
        "format": "bestaudio[ext=m4a]/140/bestaudio",
        "quiet": True,
        "no_warnings": True,
        "extract_flat": False,
        "noplaylist": True,
        "noprogress": True,
        "ignoreerrors": False,
        "cachedir": False,
        "socket_timeout": 12,
        "retries": 3,
        "extractor_retries": 3,
        "fragment_retries": 3,
        "skip_unavailable_fragments": True,
        "nocheckcertificate": False,
        "prefer_insecure": False,
        "writesubtitles": False,
        "writeautomaticsub": False,
        "writethumbnail": False,
        "writeinfojson": False,
        "buffersize": 1024 * 1024,
        "http_chunk_size": 1048576,
        "outtmpl": str(_TEMP_DIR / "%(id)s.%(ext)s"),
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                " (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            ),
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "keep-alive",
        },
    }


class _Bridge(QObject):
    """Owned by Streamer (GUI thread). Workers only emit; slots run on GUI."""

    ok = pyqtSignal(int, object)
    err = pyqtSignal(int, str, str, str)
    finished = pyqtSignal(int, str)
    search_ok = pyqtSignal(int, list)
    artist_ok = pyqtSignal(int, object)
    profile_ok = pyqtSignal(int, object)


class _ResolveTask(QRunnable):
    __slots__ = ("query", "token", "bridge", "mode", "browse_id", "_cancelled")

    def __init__(self, query: str, token: int, bridge: _Bridge, mode: str = "download", browse_id: str = "") -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.query = query
        self.token = token
        self.bridge = bridge
        self.mode = mode  # "download", "search", "artist", or "profile"
        self.browse_id = browse_id
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            if self._cancelled:
                return
            if self.mode == "search":
                results = extract_ytmusic_search(self.query)
                if not self._cancelled:
                    self.bridge.search_ok.emit(self.token, results)
            elif self.mode == "artist":
                artist = extract_ytmusic_artist(self.query)
                if not self._cancelled:
                    self.bridge.artist_ok.emit(self.token, artist)
            elif self.mode == "profile":
                profile = extract_ytmusic_profile(self.browse_id)
                if not self._cancelled:
                    self.bridge.profile_ok.emit(self.token, profile)
            else:
                info = extract_stream(self.query)
                if not self._cancelled:
                    self.bridge.ok.emit(self.token, info)
                elif info.cache_lease is not None:
                    info.cache_lease.close()
        except Exception as exc:  # noqa: BLE001 — surface extractor failures to UI
            from utils.network_errors import describe_network_error
            error = describe_network_error(exc)
            logger.debug("Background %s request failed: %s", self.mode, exc)
            if not self._cancelled:
                self.bridge.err.emit(self.token, self.mode, self.query, error)
        finally:
            self.bridge.finished.emit(self.token, self.mode)


class Streamer(QObject):
    """Resolves search queries / URLs to direct stream links.

    Cache hits emit ``resolved`` synchronously (still via signal). Network
    work is always queued on QThreadPool.
    """

    resolved = pyqtSignal(object)
    search_failed = pyqtSignal(str, str)
    search_completed = pyqtSignal(list)
    artist_search_completed = pyqtSignal(object)
    artist_profile_completed = pyqtSignal(object)
    failed = pyqtSignal(str, str)
    playback_failed = pyqtSignal(str, str)
    log_message = pyqtSignal(str)
    busy_changed = pyqtSignal(bool)

    def __init__(self, cache: StreamCache | None = None,
                 parent: QObject | None = None, max_workers: int = 2, preparation=None) -> None:
        super().__init__(parent)
        self._cache = cache if cache is not None else StreamCache()
        self.preparation = preparation
        if preparation is not None:
            preparation.setParent(self)
            preparation.resolved.connect(self._on_resolved)
            preparation.failed.connect(self._on_preparation_failed)
            preparation.busy_changed.connect(self.busy_changed.emit)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, max_workers))
        self._generations = {mode: 0 for mode in ("download", "search", "artist", "profile")}
        self._inflight = 0
        self._closed = False
        self._tasks: dict[tuple[str, int], _ResolveTask] = {}
        self._retired_tasks: list[_ResolveTask] = []
        self._current_resolve_task = None
        self._bridge = _Bridge(self)
        for signal, slot in (
            (self._bridge.ok, self._on_resolved),
            (self._bridge.search_ok, self._on_search_completed),
            (self._bridge.artist_ok, self._on_artist_completed),
            (self._bridge.profile_ok, self._on_profile_completed),
            (self._bridge.err, self._on_failed),
            (self._bridge.finished, self._job_done),
        ):
            signal.connect(slot, Qt.ConnectionType.QueuedConnection)

    @property
    def cache(self) -> StreamCache:
        return self._cache

    def _advance(self, mode: str) -> int:
        self._generations[mode] += 1
        for (task_mode, _), task in self._tasks.items():
            if task_mode == mode:
                task.cancel()
        return self._generations[mode]

    def _submit(self, text: str, mode: str, token: int, browse_id: str = "") -> None:
        self._release_finished_tasks()
        task = _ResolveTask(text, token, self._bridge, mode=mode, browse_id=browse_id)
        key = (mode, token)
        self._tasks[key] = task
        if mode == "download":
            self._current_resolve_task = task
        was_idle = self._inflight == 0
        self._inflight += 1
        if was_idle:
            self.busy_changed.emit(True)
        if self._closed:
            self._job_done(token, mode)
            return
        try:
            self._pool.start(task)
        except Exception as exc:
            logger.exception("Cannot submit background task")
            self._on_failed(token, mode, text, str(exc))
            self._job_done(token, mode)

    def _request(self, text: str, mode: str) -> None:
        if self._closed:
            return
        text = (text or "").strip()
        if not text:
            self.failed.emit(text, "Пустой запрос")
            return
        token = self._advance(mode)
        self._submit(text, mode, token, browse_id=text if mode == "profile" else "")

    def cancel_search(self) -> None:
        """Invalidate search only; running provider calls finish cooperatively."""
        self._advance("search")

    def search(self, query: str) -> None:
        query = " ".join((query or "").split())
        if not query:
            self.cancel_search()
            return
        self._request(query, "search")

    def search_artist(self, artist_name: str) -> None:
        self._request(artist_name, "artist")

    def get_artist_profile(self, browse_id: str) -> None:
        self._request(browse_id, "profile")

    def resolve(self, query: str, *, force: bool = False, attempt: int = 0) -> None:
        """A new playback request invalidates playback only, including cache hits."""
        if self._closed:
            return
        text = (query or "").strip()
        token = self._advance("download")
        self._current_resolve_task = None
        if not text:
            self.playback_failed.emit(text, "Пустой запрос")
            self.failed.emit(text, "Пустой запрос")
            return
        if self.preparation is not None:
            self.preparation.cancel_waiters()
            # Preserve the existing completed-media fast path. Only transient
            # remote URLs belong to the new expiry-aware preparation cache.
            cached = None if force else self._cache.get(text)
            if cached is not None and not cached.url.startswith(("http://", "https://")):
                from utils.audio_cache import pin
                try:
                    cached = replace(cached, cache_lease=pin(cached.url), play_request_id=attempt)
                except (OSError, ValueError):
                    self._cache.invalidate(text)
                else:
                    from core.playback_trace import event
                    event("RESOLVE_CACHE_HIT", attempt, cached.cache_key)
                    self._on_resolved(token, cached)
                    return
            self.preparation.request(text, token, attempt, force=force)
            return
        if not force:
            cached = self._cache.get(text)
            if cached is not None:
                if cached.url.startswith(("http://", "https://")):
                    self._on_resolved(token, cached)
                    return
                from utils.audio_cache import pin
                try:
                    cached = replace(cached, cache_lease=pin(cached.url))
                except (OSError, ValueError):
                    self._cache.invalidate(text)
                    logger.info('Файл cache hit исчез до закрепления; источник будет разрешён заново')
                else:
                    self._on_resolved(token, cached)
                    return
        self.log_message.emit(f"Загрузка: {text}")
        self._submit(text, "download", token)

    def cancel_current_resolve(self) -> None:
        """Suppress playback publication; an ongoing network call may still run."""
        self._advance("download")
        if self.preparation is not None:
            self.preparation.cancel_waiters()
        lease = getattr(self, "_pending_cache_lease", None)
        if lease is not None:
            lease.close()
            self._pending_cache_lease = None
        self._current_resolve_task = None

    def prefetch(self, query: str) -> None:
        if self.preparation is not None and not self._closed:
            self.preparation.prefetch(query)

    def invalidate_prepared(self, query: str, failed_url: str | None = None) -> None:
        if self.preparation is not None:
            from services.playback_preparation import source_key
            key = source_key(query, self.preparation.profile)
            if failed_url is None:
                self.preparation.cache.invalidate(key)
            else:
                self.preparation.cache.invalidate_if_url(key, failed_url)

    def can_restart_prepared(self, info: object) -> bool:
        """Restart a signed URL only while the same payload is still valid.

        Local/legacy playback preserves the existing restart fast path. The
        controller asks a readiness question, without owning cache details.
        """
        if self.preparation is None or not isinstance(info, StreamInfo) or not info.transient_url:
            return True
        from services.playback_preparation import source_key
        cached = self.preparation.cache.get(source_key(info.query, self.preparation.profile))
        return cached is not None and cached.url == info.url

    def _on_preparation_failed(self, token, query, error):
        self._on_failed(token, "download", query, error)

    def _cancel_current_resolve(self) -> None:
        self.cancel_current_resolve()

    def _accepts(self, mode: str, token: int) -> bool:
        return not self._closed and token == self._generations[mode]

    @pyqtSlot(int, object)
    def _on_resolved(self, token: int, info: object) -> None:
        if not self._accepts("download", token):
            if isinstance(info, StreamInfo) and info.cache_lease is not None:
                info.cache_lease.close()
            return
        if not isinstance(info, StreamInfo):
            self._on_failed(token, "download", "", "Некорректный результат загрузки")
            return
        previous = getattr(self, '_pending_cache_lease', None)
        if previous is not None and previous is not info.cache_lease:
            previous.close()
        self._pending_cache_lease = info.cache_lease
        info = replace(info, resolve_token=token)
        if not info.transient_url:
            self._cache.put(replace(info, cache_lease=None))
        self.log_message.emit(f"Загружен трек: {info.title or info.query}")
        self.resolved.emit(info)

    @pyqtSlot(int, list)
    def _on_search_completed(self, token: int, results: list) -> None:
        if self._accepts("search", token):
            self.search_completed.emit(results)

    @pyqtSlot(int, object)
    def _on_artist_completed(self, token: int, artist: object) -> None:
        if self._accepts("artist", token):
            self.artist_search_completed.emit(artist)

    @pyqtSlot(int, object)
    def _on_profile_completed(self, token: int, profile: object) -> None:
        if self._accepts("profile", token):
            self.artist_profile_completed.emit(profile)

    @pyqtSlot(int, str, str, str)
    def _on_failed(self, token: int, mode: str, query: str, error: str) -> None:
        if self._accepts(mode, token):
            self.log_message.emit(f"Ошибка {mode}: {error}")
            if mode == "download":
                self.playback_failed.emit(query, error)
            elif mode == "search":
                self.search_failed.emit(query, error)
            self.failed.emit(query, error)

    @pyqtSlot(int, str)
    def _job_done(self, token: int, mode: str) -> None:
        task = self._tasks.pop((mode, token), None)
        if task is None:
            return  # duplicate completion cannot decrement twice
        # finished is emitted just before run() returns. Keep ownership until
        # waitForDone confirms that the C++ runnable is no longer executing.
        self._retired_tasks.append(task)
        if task is self._current_resolve_task:
            self._current_resolve_task = None
        self._inflight -= 1
        if self._inflight == 0:
            self.busy_changed.emit(False)
        self._release_finished_tasks()

    def _release_finished_tasks(self) -> None:
        if self._pool.waitForDone(0):
            remaining = []
            for task in self._retired_tasks:
                try:
                    if not sip.isdeleted(task):
                        sip.delete(task)
                except RuntimeError as exc:
                    logger.warning("Cannot release completed runnable: %s", exc)
                    remaining.append(task)
            self._retired_tasks = remaining
            if self._closed and self.is_idle():
                _DRAINING_STREAMERS.discard(self)

    def is_idle(self) -> bool:
        """True only after every native runnable has returned."""
        orchestration = getattr(self, "orchestration", None)
        return (self._pool.waitForDone(0) and (self.preparation is None or self.preparation.is_idle())
                and (orchestration is None or orchestration.is_idle()))

    def shutdown(self, timeout_ms: int = 3000) -> bool:
        """Close publication immediately; retain workers if cooperative stop times out."""
        self._closed = True
        orchestration = getattr(self, "orchestration", None)
        context_done = orchestration is None or orchestration.shutdown()
        prepared_done = self.preparation is None or self.preparation.shutdown()
        lease = getattr(self, '_pending_cache_lease', None)
        if lease is not None:
            lease.close()
            self._pending_cache_lease = None
        for mode in self._generations:
            self._advance(mode)
        done = self._pool.waitForDone(max(0, timeout_ms)) and prepared_done and context_done
        if done:
            # The GUI may not have dispatched queued finished signals yet.
            for mode, token in list(self._tasks):
                self._job_done(token, mode)
            self._release_finished_tasks()
        else:
            logger.warning("Streamer shutdown timed out; network workers still running; results suppressed")
            self.setParent(None)
            _DRAINING_STREAMERS.add(self)
            # The QObject/pool must survive the owning window. App destruction
            # can still wait for the network timeout; cancellation is cooperative.
            QTimer.singleShot(100, self._drain_after_shutdown)
        return done

    def _drain_after_shutdown(self) -> None:
        if self.is_idle():
            for mode, token in list(self._tasks):
                self._job_done(token, mode)
            self._release_finished_tasks()
        else:
            QTimer.singleShot(100, self._drain_after_shutdown)



def prepare_query(raw: str, count: int = 1) -> str:
    """Turn a free-text track/artist name or URL into a yt-dlp target."""
    text = " ".join((raw or "").split())
    if not text:
        raise ValueError("Пустой запрос")
    if _URL_RE.match(text) or _YTSEARCH_RE.match(text):
        return text
    return f"ytsearch{count}:{text}"


def _unwrap_search_result(data: dict[str, Any]) -> dict[str, Any]:
    entries = data.get("entries")
    if entries is None and data.get("_type") != "playlist":
        return data
    for entry in entries or ():
        if entry:
            return entry
    raise RuntimeError("Поиск не дал результатов")


def _cleanup_temp_files() -> None:
    cleanup_partial(_AUDIO_CACHE_DIR)


def _cleanup_audio_cache() -> None:
    cleanup(_AUDIO_CACHE_DIR, max_files=_MAX_AUDIO_CACHE_FILES,
            max_bytes=int(_MAX_AUDIO_CACHE_SIZE_GB * 1024 ** 3))


def _get_cached_audio_path(video_id: str) -> Path | None:
    if not video_id or Path(video_id).name != video_id:
        return None
    for ext in ('m4a','webm','mp3','opus'):
        path = _AUDIO_CACHE_DIR / f'{video_id}.{ext}'
        if valid_audio(path):
            return path
    return None


def _load_metadata() -> dict:
    return MetadataStore(_METADATA_FILE).read()


def _save_metadata(metadata: dict) -> None:
    MetadataStore(_METADATA_FILE).update(metadata)


def _get_track_metadata(video_id: str) -> dict | None:
    try:
        return _load_metadata().get(video_id)
    except (OSError, ValueError):
        logger.warning('Метаданные кэша недоступны; файл сохранён для диагностики')
        return None


def _save_track_metadata(video_id: str, title: str, artist: str, thumbnail: str, duration: float) -> None:
    MetadataStore(_METADATA_FILE).update({video_id: {
        'title': title, 'artist': artist, 'thumbnail': thumbnail,
        'duration': duration, 'updated_at': time.time()}})


def extract_ytmusic_search(query: str) -> list[Any]:
    """Worker-call compatibility API over provider-neutral search candidates."""
    from core.search_contracts import MAX_SEARCH_LIMIT, SearchRequest
    from integrations.ytmusic_search_adapter import YTMusicSearchProvider, to_legacy_ytmusic_results

    response = YTMusicSearchProvider().search(SearchRequest(query, limit=MAX_SEARCH_LIMIT))
    return to_legacy_ytmusic_results(response)


def extract_ytmusic_artist(query: str) -> YTMusicArtist:
    """Search for artist and return browseId. Call from worker thread."""
    from ytmusicapi import YTMusic

    ytm = YTMusic()
    results = ytm.search(query, filter="artists", limit=1)
    
    if not results:
        raise RuntimeError(f"Артист не найден: {query}")
    
    artist = results[0]
    browse_id = artist.get("browseId", "")
    name = artist.get("name", "")
    
    thumbnails = artist.get("thumbnails", [])
    thumbnail = thumbnails[-1].get("url", "") if thumbnails else ""
    
    return YTMusicArtist(
        browse_id=browse_id,
        name=name,
        thumbnail=thumbnail,
    )


def extract_ytmusic_profile(browse_id: str) -> ArtistProfile:
    """Get full artist profile by browseId. Call from worker thread."""
    from ytmusicapi import YTMusic
    from core.playback_orchestration import live_ytmusic_context

    ytm = YTMusic()
    artist_data = ytm.get_artist(browse_id)
    
    name = artist_data.get("name", "")
    description = artist_data.get("description", {}).get("runs", [{}])[0].get("text", "") if artist_data.get("description") else ""
    
    # Avatar
    thumbnails = artist_data.get("thumbnails", [])
    avatar = thumbnails[-1].get("url", "") if thumbnails else ""
    
    # Popular tracks
    popular_tracks = []
    views_section = artist_data.get("views", {}).get("items", [])
    for item in views_section[:10]:
        if not item:
            continue
        video_id = item.get("videoId", "")
        title = item.get("title", "")
        artists = [a.get("name", "") for a in item.get("artists", [])]
        duration = item.get("duration_seconds", 0)
        duration_str = f"{duration // 60}:{duration % 60:02d}" if duration else ""
        
        item_thumbnails = item.get("thumbnails", [])
        thumbnail = item_thumbnails[-1].get("url", "") if item_thumbnails else ""
        
        popular_tracks.append(YTMusicTrack(
            video_id=video_id,
            title=title,
            artists=artists,
            duration=duration_str,
            thumbnail=thumbnail,
            is_explicit=item.get("isExplicit") if type(item.get("isExplicit")) is bool else None,
            source_context=live_ytmusic_context(item),
        ))
    
    # Albums
    albums = []
    albums_section = artist_data.get("albums", {}).get("results", {}).get("items", [])
    for item in albums_section:
        if not item:
            continue
        album_browse_id = item.get("browseId", "")
        title = item.get("title", "")
        year = item.get("year", "")
        
        item_thumbnails = item.get("thumbnails", [])
        thumbnail = item_thumbnails[-1].get("url", "") if item_thumbnails else ""
        
        albums.append(YTMusicAlbum(
            browse_id=album_browse_id,
            title=title,
            type="Album",
            year=year,
            thumbnail=thumbnail,
        ))
    
    # Singles
    singles = []
    singles_section = artist_data.get("singles", {}).get("results", {}).get("items", [])
    for item in singles_section:
        if not item:
            continue
        single_browse_id = item.get("browseId", "")
        title = item.get("title", "")
        year = item.get("year", "")
        
        item_thumbnails = item.get("thumbnails", [])
        thumbnail = item_thumbnails[-1].get("url", "") if item_thumbnails else ""
        
        singles.append(YTMusicAlbum(
            browse_id=single_browse_id,
            title=title,
            type="Single",
            year=year,
            thumbnail=thumbnail,
        ))
    
    return ArtistProfile(
        browse_id=browse_id,
        name=name,
        avatar=avatar,
        description=description,
        popular_tracks=popular_tracks,
        albums=albums,
        singles=singles,
    )


def extract_artist_tracks(artist_name: str) -> ArtistInfo:
    """Extract artist info and popular tracks. Call from worker thread."""
    import yt_dlp

    target = f"ytsearch10:{artist_name} official audio"
    opts = _get_ydl_opts()
    opts["download"] = False
    opts["extract_flat"] = True
    opts["noplaylist"] = False
    opts["playlistend"] = 10

    with yt_dlp.YoutubeDL(opts) as ydl:
        data = ydl.extract_info(target, download=False)
        if not data:
            raise RuntimeError("yt-dlp не вернул данные")
        
        entries = data.get("entries", [])
        if not entries:
            raise RuntimeError("Поиск артиста не дал результатов")
        
        # Get artist info from first result
        first = entries[0] if entries else {}
        artist_name = str(first.get("uploader") or first.get("channel") or artist_name)
        channel_id = str(first.get("channel_id") or first.get("uploader_id") or "")
        channel_url = str(first.get("channel_url") or first.get("uploader_url") or "")
        avatar = str(first.get("uploader_avatar") or first.get("thumbnail") or "")
        
        # Extract tracks
        tracks = []
        for entry in entries[:10]:
            if not entry:
                continue
            tracks.append(SearchResult(
                title=str(entry.get("title") or "").strip(),
                video_id=str(entry.get("id") or ""),
                webpage_url=str(entry.get("webpage_url") or entry.get("original_url") or ""),
                uploader=artist_name,
                duration_s=float(entry.get("duration") or 0),
                thumbnail=str(entry.get("thumbnail") or ""),
                extractor=str(entry.get("extractor") or ""),
                is_artist=False,
            ))
        
        return ArtistInfo(
            name=artist_name,
            channel_id=channel_id,
            channel_url=channel_url,
            avatar=avatar,
            tracks=tracks,
        )


def extract_stream(query: str) -> StreamInfo:
    """Download privately, publish atomically, return a lease until handoff."""
    import yt_dlp
    _cleanup_temp_files()
    _cleanup_audio_cache()
    target = prepare_query(query, count=1)
    from utils.track_identity import track_id
    identity = track_id({'query':query})
    video_id = identity.removeprefix('youtube:') if identity.startswith('youtube:') else ''
    if video_id:
        with cache_gate(_AUDIO_CACHE_DIR):
            cached_path = _get_cached_audio_path(video_id)
            if cached_path:
                lease = Lease(cached_path)
                os.utime(cached_path, None)
                metadata = _get_track_metadata(video_id) or {}
                return StreamInfo(query=query, url=str(cached_path),
                    title=metadata.get('title',video_id), extractor=metadata.get('artist','cached'),
                    duration_s=float(metadata.get('duration',0)), thumbnail=metadata.get('thumbnail',''),
                    webpage_url=f'https://www.youtube.com/watch?v={video_id}', video_id=video_id,
                    cache_lease=lease)
    # Publish the private directory and its lease atomically with cleanup.
    with cache_gate(_AUDIO_CACHE_DIR):
        directory = Path(tempfile.mkdtemp(prefix='.download-', dir=_AUDIO_CACHE_DIR))
        active = Lease(directory)
    result_lease = None
    try:
        opts = _get_ydl_opts()
        opts['outtmpl'] = str(directory / '%(id)s.%(ext)s')
        if target.lower().startswith('ytsearch'):
            opts.update(noplaylist=False, playlistend=1)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                data = ydl.extract_info(target, download=True)
        except Exception as exc:
            if any(text in str(exc).lower() for text in ('certificate', 'ssl', 'tls')):
                raise RuntimeError('Ошибка проверки TLS-сертификата. Проверьте системное время и доверенные сертификаты') from exc
            raise
        if not data:
            raise RuntimeError('yt-dlp не вернул данные')
        entry = _unwrap_search_result(data)
        video_id, ext = str(entry.get('id') or ''), str(entry.get('ext') or 'm4a')
        if not video_id or Path(video_id).name != video_id or '.' + ext not in {'.m4a','.webm','.mp3','.opus','.ogg','.aac','.flac','.wav'}:
            raise RuntimeError('Некорректное имя аудиофайла')
        downloaded = directory / f'{video_id}.{ext}'
        if not valid_audio(downloaded):
            raise RuntimeError('Файл не был скачан или пуст')
        title = str(entry.get('title') or entry.get('fulltitle') or query).strip()
        artist = str(entry.get('artist') or entry.get('uploader') or entry.get('channel') or '').strip()
        thumbnail, duration = str(entry.get('thumbnail') or ''), float(entry.get('duration') or 0)
        youtube_source = not identity.startswith('url:') or 'youtube' in str(entry.get('extractor_key') or entry.get('extractor') or '').lower()
        if youtube_source:
            cache_id, source_id, youtube_id = video_id, 'youtube:' + video_id, video_id
        else:
            import hashlib
            cache_id = 'url-' + hashlib.sha256(identity.encode('utf-8')).hexdigest()
            source_id, youtube_id = identity, ''
        destination = _AUDIO_CACHE_DIR / f'{cache_id}.{ext}' 
        with cache_gate(_AUDIO_CACHE_DIR):
            with open(downloaded, 'r+b') as stream:
                os.fsync(stream.fileno())
            if not valid_audio(destination):
                os.replace(downloaded, destination)
            result_lease = Lease(destination)
            os.utime(destination, None)
            _save_track_metadata(cache_id,title,artist,thumbnail,duration)
        _cleanup_audio_cache()
        return StreamInfo(query=query,url=str(destination),title=title,duration_s=duration,
            webpage_url=str(entry.get('webpage_url') or entry.get('original_url') or target),
            extractor=artist or str(entry.get('extractor') or ''),video_id=youtube_id,
            track_id=source_id,thumbnail=thumbnail,cache_lease=result_lease)
    except BaseException:
        if result_lease is not None:
            result_lease.close()
        raise
    finally:
        with cache_gate(_AUDIO_CACHE_DIR):
            active.close()
            shutil.rmtree(directory)
            # This directory name belongs to this one download and is never
            # reused; unlike permanent audio locks its sidecar can be removed.
            directory.with_name(directory.name + '.pin.lock').unlink(missing_ok=True)


def resolve_playable_stream(query: str, *, representation_id=None, cancelled=None, deadline=None, fresh=False) -> StreamInfo:
    """Resolve without downloading bytes; reuse existing completed disk media.

    The download/publish API above stays intact for explicit downloads. Network
    metadata and signed URLs from this path never enter metadata.json.
    """
    import yt_dlp
    from utils.track_identity import track_id
    identity = track_id({'query': query})
    video_id = identity.removeprefix('youtube:') if identity.startswith('youtube:') else ''
    if video_id and representation_id is None and not fresh:
        with cache_gate(_AUDIO_CACHE_DIR):
            cached = _get_cached_audio_path(video_id)
            if cached:
                metadata = _get_track_metadata(video_id) or {}
                return StreamInfo(query=query, url=str(cached), cache_lease=Lease(cached),
                    title=metadata.get('title', video_id), extractor=metadata.get('artist', ''),
                    duration_s=float(metadata.get('duration') or 0),
                    thumbnail=metadata.get('thumbnail', ''), video_id=video_id,
                    track_id=identity, webpage_url=f'https://www.youtube.com/watch?v={video_id}')
    target = prepare_query(query, count=1)
    opts = _get_ydl_opts()
    if representation_id is not None:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', representation_id):
            raise ValueError('InvalidRepresentation')
        opts['format'] = representation_id  # exact renewal, never a new quality ranking
    if representation_id is not None or cancelled is not None or deadline is not None:
        from services.playback_source_refresh import SourceRefreshError, SourceRefreshCode
        class RenewalGuard:
            def debug(self, *args, **kwargs):
                if cancelled is not None and cancelled.is_set():
                    raise SourceRefreshError(SourceRefreshCode.CANCELLED)
                if deadline is not None and time.monotonic() >= deadline:
                    raise SourceRefreshError(SourceRefreshCode.TIMEOUT)
            warning = error = info = debug
        opts.update(logger=RenewalGuard(), socket_timeout=4, retries=0, extractor_retries=0)
        opts['logger'].debug()
    if target.lower().startswith('ytsearch'):
        opts.update(noplaylist=False, playlistend=1)
    with yt_dlp.YoutubeDL(opts) as ydl:
        data = ydl.extract_info(target, download=False)
    if not data:
        raise RuntimeError('yt-dlp не вернул источник')
    entry = _unwrap_search_result(data)
    url = str(entry.get('url') or '')
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        raise ValueError('Resolver не вернул HTTP audio source')
    headers = dict(entry.get('http_headers') or {})
    # HTTP framing and compression are owned by the native transport. Preserve
    # provider credentials; Legacy pre-Open routing rejects unsupported secrets.
    reserved = {'host','range','if-range','content-length','transfer-encoding','accept-encoding','connection','proxy-authorization'}
    headers = {k:v for k,v in headers.items() if k.lower() not in reserved}
    youtube = identity.startswith('youtube:') or 'youtube' in str(entry.get('extractor_key') or entry.get('extractor') or '').lower()
    resolved_id = str(entry.get('id') or '') if youtube else ''
    from core.playback_orchestration import source_context
    from core.canonical_tracks import Provider, ProviderIdentity
    context = source_context(ProviderIdentity(Provider.YOUTUBE, resolved_id), entry) if resolved_id else None
    logical = None
    representation = str(entry.get('format_id') or '')
    if context is not None and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', representation):
        from services.playback_source_refresh import LogicalPlaybackSource
        facts = tuple((k, str(entry[k])) for k in ('ext','acodec','asr','audio_channels') if entry.get(k) is not None)
        logical = LogicalPlaybackSource(context.identity, representation, facts)
    return StreamInfo(query=query, url=url, transient_url=True, remote_source=logical,
        title=str(entry.get('title') or query),
        extractor=str(entry.get('artist') or entry.get('uploader') or entry.get('channel') or ''),
        duration_s=float(entry.get('duration') or 0), thumbnail=str(entry.get('thumbnail') or ''),
        webpage_url=str(entry.get('webpage_url') or query), video_id=resolved_id,
        track_id='youtube:' + resolved_id if resolved_id else identity,
        http_headers=headers, source_context=context)


def renew_playback_source(source, reason, *, cancelled, deadline):
    """Renew the exact selected provider representation on the existing pool."""
    from services.playback_source_refresh import RefreshedPlaybackSource, SourceRefreshError, SourceRefreshCode
    from core.canonical_tracks import Provider
    if source.identity.provider not in (Provider.YOUTUBE, Provider.YTMUSIC):
        raise SourceRefreshError(SourceRefreshCode.SAME_SOURCE_UNAVAILABLE)
    info = resolve_playable_stream('https://www.youtube.com/watch?v=' + source.identity.provider_id,
        representation_id=source.representation, cancelled=cancelled, deadline=deadline)
    if info.remote_source != source:
        raise SourceRefreshError(SourceRefreshCode.REPRESENTATION_MISMATCH)
    return RefreshedPlaybackSource(source, info.url, tuple(info.http_headers.items()))
