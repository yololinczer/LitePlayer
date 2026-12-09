"""Enhanced search integration with categorization for Spotify-style results."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from core.cache import YTMusicTrack, YTMusicAlbum, YTMusicArtist
from core.playback_orchestration import PlaybackSourceContext, live_ytmusic_context

logger = logging.getLogger(__name__)


@dataclass
class CategorizedSearchResult:
    """Categorized search result for Spotify-style display."""
    category: str  # "All", "Albums", "Songs", "Artists", "Playlists"
    title: str
    subtitle: str
    cover_url: str
    video_id: str = ""
    artist: str = ""
    duration_ms: int = 0
    album: str = ""
    browse_id: str = ""  # For artists/albums navigation
    source_context: PlaybackSourceContext | None = None
    is_explicit: bool | None = None


class SearchCategorizer:
    """Categorizes search results into Spotify-style categories."""

    def __init__(self) -> None:
        self._results: dict[str, list[CategorizedSearchResult]] = {
            "All": [],
            "Albums": [],
            "Songs": [],
            "Artists": [],
            "Playlists": [],
            "Genres & Moods": [],
        }
        self._top_artist: dict[str, Any] | None = None

    def categorize_ytmusic_results(self, items: list[Any]) -> dict[str, list[CategorizedSearchResult]]:
        """Categorize MIXED YTMusic search results.

        ``items`` may contain:
          - :class:`YTMusicTrack` — songs/videos
          - :class:`YTMusicArtist` — artists (populates the Artists tab, which was
            previously *always empty* because the old search only fetched songs)
          - :class:`YTMusicAlbum` — albums/singles/playlists (populates Albums tab)

        The list also passes through plain ``YTMusicTrack`` lists for
        backwards compatibility with earlier callers that still only return
        songs.
        """
        self._clear_results()
        seen_artists: set[str] = set()
        seen_albums: set[str] = set()
        seen_songs: set[str] = set()
        first_artist: YTMusicArtist | None = None  # For big hero card

        def _first_nonempty(*vals: Any) -> str:
            for v in vals:
                if v is None:
                    continue
                s = str(v).strip()
                if s:
                    return s
            return ""

        for raw in items:
            if raw is None:
                continue

            # ---- YTMusicTrack (song / video) ----------------------------------
            if isinstance(raw, YTMusicTrack):
                track = raw
                key = track.video_id
                if key and key in seen_songs:
                    continue
                if key:
                    seen_songs.add(key)
                artists_str = ", ".join(track.artists) if getattr(track, "artists", None) else ""
                song_result = CategorizedSearchResult(
                    category="Songs",
                    title=track.title,
                    subtitle=f"Song • {artists_str}" if artists_str else "Song",
                    cover_url=track.thumbnail or "",
                    video_id=track.video_id,
                    artist=artists_str,
                    duration_ms=self._duration_ms(track.duration),
                    album=track.album or "",
                    source_context=track.source_context,
                    is_explicit=getattr(track, "is_explicit", None),
                )
                self._results["Songs"].append(song_result)
                self._results["All"].append(song_result)
                continue

            # ---- YTMusicArtist ------------------------------------------------
            if isinstance(raw, YTMusicArtist):
                artist = raw
                key = artist.browse_id
                if key and key in seen_artists:
                    continue
                seen_artists.add(key)
                if first_artist is None:
                    first_artist = artist
                artist_result = CategorizedSearchResult(
                    category="Artists",
                    title=artist.name,
                    subtitle="Artist",
                    cover_url=artist.thumbnail or "",
                    browse_id=artist.browse_id,
                    artist=artist.name,
                )
                self._results["Artists"].append(artist_result)
                self._results["All"].append(artist_result)
                continue

            # ---- YTMusicAlbum (album / single / playlist) ---------------------
            if isinstance(raw, YTMusicAlbum):
                album = raw
                key = album.browse_id
                if key and key in seen_albums:
                    continue
                seen_albums.add(key)
                album_type = _first_nonempty(album.type, "Album")
                album_result = CategorizedSearchResult(
                    category="Albums",
                    title=album.title,
                    subtitle=f"{album_type} • {album.year}" if album.year else album_type,
                    cover_url=album.thumbnail or "",
                    browse_id=album.browse_id,
                )
                self._results["Albums"].append(album_result)
                self._results["All"].append(album_result)
                if album_type.lower() in {"playlist", "playlists"}:
                    self._results["Playlists"].append(album_result)
                continue

            # ---- Fallback: plain dict (shouldn't happen but defensive) --------
            if isinstance(raw, dict):
                rtype = str(raw.get("resultType") or raw.get("type") or "").lower()
                if rtype in {"song", "video"}:
                    vid = str(raw.get("videoId") or "")
                    if vid and vid not in seen_songs:
                        seen_songs.add(vid)
                        artists = [a.get("name", "") if isinstance(a, dict) else str(a)
                                   for a in raw.get("artists") or [] if a]
                        artists_str = ", ".join(artists)
                        thumbs = raw.get("thumbnails") or []
                        thumb = thumbs[-1].get("url", "") if isinstance(thumbs, list) and thumbs and isinstance(thumbs[-1], dict) else ""
                        result = CategorizedSearchResult(
                            category="Songs",
                            title=str(raw.get("title") or ""),
                            subtitle=f"Song • {artists_str}" if artists_str else "Song",
                            cover_url=thumb,
                            video_id=vid,
                            artist=artists_str,
                            duration_ms=self._duration_ms(raw.get("duration") or ""),
                            source_context=live_ytmusic_context(raw),
                        )
                        self._results["Songs"].append(result)
                        self._results["All"].append(result)

        # Populate the big hero artist-card from the first real artist we saw.
        # (Without this, `get_top_artist()` would keep returning None.)
        if first_artist is not None:
            self._top_artist = {
                "name": first_artist.name,
                "cover_url": first_artist.thumbnail or "",
                "browse_id": first_artist.browse_id or "",
                "thumbnails": [{"url": first_artist.thumbnail or ""}] if first_artist.thumbnail else [],
                "followers": "Artist",  # Fallback text
            }

        return self._results

    @staticmethod
    def _duration_ms(value: str) -> int:
        try:
            seconds = 0
            for part in str(value).split(":"):
                seconds = seconds * 60 + float(part)
            return max(0, int(seconds * 1000))
        except (ValueError, TypeError, OverflowError):
            return 0

    def categorize_artist_search(self, artist: YTMusicArtist) -> dict[str, list[CategorizedSearchResult]]:
        """Categorize artist search results."""
        self._clear_results()

        # Set top artist
        self._top_artist = {
            "name": artist.name,
            "cover_url": artist.thumbnail,
            "browse_id": artist.browse_id,
        }

        # Add to Artists category
        artist_result = CategorizedSearchResult(
            category="Artists",
            title=artist.name,
            subtitle="Artist",
            cover_url=artist.thumbnail,
            browse_id=artist.browse_id,
        )
        self._results["Artists"].append(artist_result)
        self._results["All"].append(artist_result)

        # Add popular tracks to Songs
        for track in artist.popular_tracks[:10]:
            song_result = CategorizedSearchResult(
                category="Songs",
                title=track.title,
                subtitle=f"Song • {artist.name}",
                cover_url=track.thumbnail or artist.thumbnail,
                video_id=track.video_id,
                artist=artist.name,
                duration_ms=track.duration_ms if hasattr(track, 'duration_ms') else 0,
                source_context=track.source_context,
                    is_explicit=getattr(track, "is_explicit", None),
            )
            self._results["Songs"].append(song_result)
            self._results["All"].append(song_result)

        # Add albums to Albums category
        for album in artist.albums[:5]:
            album_result = CategorizedSearchResult(
                category="Albums",
                title=album.title,
                subtitle=f"Album • {artist.name}",
                cover_url=album.thumbnail,
                browse_id=album.browse_id,
                artist=artist.name,
            )
            self._results["Albums"].append(album_result)
            self._results["All"].append(album_result)

        return self._results

    def categorize_album_search(self, album: YTMusicAlbum) -> dict[str, list[CategorizedSearchResult]]:
        """Categorize album search results."""
        self._clear_results()

        # Add album to Albums category
        album_result = CategorizedSearchResult(
            category="Albums",
            title=album.title,
            subtitle=f"Album • {', '.join(album.artists)}",
            cover_url=album.thumbnail,
            browse_id=album.browse_id,
            artist=', '.join(album.artists),
        )
        self._results["Albums"].append(album_result)
        self._results["All"].append(album_result)

        # Add tracks to Songs category
        for track in album.tracks[:10]:
            song_result = CategorizedSearchResult(
                category="Songs",
                title=track.title,
                subtitle=f"Song • {', '.join(album.artists)}",
                cover_url=album.thumbnail,
                video_id=track.video_id,
                artist=', '.join(album.artists),
                duration_ms=track.duration_ms if hasattr(track, 'duration_ms') else 0,
                source_context=track.source_context,
                    is_explicit=getattr(track, "is_explicit", None),
            )
            self._results["Songs"].append(song_result)
            self._results["All"].append(song_result)

        return self._results

    def get_top_artist(self) -> dict[str, Any] | None:
        """Get the top artist from the search."""
        return self._top_artist

    def _clear_results(self) -> None:
        """Clear all categorized results."""
        self._results = {
            "All": [],
            "Albums": [],
            "Songs": [],
            "Artists": [],
            "Playlists": [],
            "Genres & Moods": [],
        }
        self._top_artist = None

    def get_results(self) -> dict[str, list[CategorizedSearchResult]]:
        """Get all categorized results."""
        return self._results


def convert_to_spotify_format(categorized_results: dict[str, list[CategorizedSearchResult]]) -> dict[str, list[dict]]:
    """Convert categorized results to Spotify widget format."""
    spotify_results = {}

    for category, items in categorized_results.items():
        spotify_items = []
        for item in items:
            spotify_item = {
                "title": item.title,
                "subtitle": item.subtitle,
                "type": item.category[:-1] if item.category.endswith("s") else item.category,  # Remove plural 's'
                "cover_url": item.cover_url,
                "video_id": item.video_id,
                "artist": item.artist,
                "duration_ms": item.duration_ms,
                "album": item.album,
                "browse_id": item.browse_id,
                "source_context": item.source_context,
                "is_explicit": item.is_explicit,
            }
            spotify_items.append(spotify_item)
        spotify_results[category] = spotify_items

    return spotify_results


def _classify_album_id(value: str) -> str:
    """Classify an album identifier so it can be resolved the right way.

    YouTube Music hands out three different kinds of identifier and they
    are not interchangeable:

    ``MPREb_...``   a **browse id** from ``ytm.search(filter="albums")``.
                    It is *not* a playlist id and cannot be passed to
                    ``/playlist?list=``; it must be resolved through
                    ``YTMusic.get_album()``.
    ``OLAK5uy_...`` / ``PL...``
                    a real playlist id, usable as ``/playlist?list=``.
    11-char id      a single video id; it identifies a track, not an album.

    Returns one of ``"browse"``, ``"playlist"``, ``"url"``, ``"video"`` or
    ``"unknown"``.
    """
    value = (value or "").strip()
    if not value:
        return "unknown"
    if value.startswith(("http://", "https://")):
        return "url"
    if value.startswith("MPREb"):
        return "browse"
    if value.startswith(("OLAK5uy_", "PL", "RDCLAK", "VL")):
        return "playlist"
    if len(value) == 11:
        return "video"
    return "unknown"


def _album_from_ytmusic(browse_id: str) -> dict:
    """Resolve an ``MPREb_...`` browse id via ytmusicapi.

    Returns the full album payload directly from the YouTube Music API,
    which is both correct and considerably faster than making yt-dlp crawl
    a playlist page.
    """
    from ytmusicapi import YTMusic

    data = YTMusic().get_album(browse_id) or {}

    artists = data.get("artists") or []
    artist = ", ".join(
        str(a.get("name", "")) for a in artists if isinstance(a, dict) and a.get("name")
    ) or "Unknown Artist"
    artist_browse_id = str(next((a.get("id") or a.get("browseId") for a in artists
                                 if isinstance(a, dict) and (a.get("id") or a.get("browseId"))), ""))

    thumbnails = data.get("thumbnails") or []
    cover_url = thumbnails[-1].get("url", "") if thumbnails else ""

    tracks = []
    for entry in data.get("tracks") or []:
        if not isinstance(entry, dict):
            continue
        entry_artists = entry.get("artists") or []
        entry_artist = ", ".join(
            str(a.get("name", "")) for a in entry_artists
            if isinstance(a, dict) and a.get("name")
        ) or artist
        duration_ms = entry.get("duration_seconds")
        tracks.append({
            "title": str(entry.get("title") or "Unknown Track"),
            "artist": entry_artist,
            "video_id": str(entry.get("videoId") or ""),
            "duration_ms": int(duration_ms) * 1000 if duration_ms else 0,
            "source_context": live_ytmusic_context(entry),
            "cover_url": cover_url,
            "artist_browse_id": artist_browse_id,
            "album_browse_id": browse_id,
        })

    return {
        "title": str(data.get("title") or "Unknown Album"),
        "artist": artist,
        "artist_browse_id": artist_browse_id,
        "cover_url": cover_url,
        "year": str(data.get("year") or "Unknown"),
        "track_count": len(tracks),
        "tracks": tracks,
        # Handy for "play all": this *is* a usable playlist id.
        "audio_playlist_id": str(data.get("audioPlaylistId") or ""),
    }


def _empty_album(reason: str) -> dict:
    """Error payload in the shape callers already expect."""
    logger.error("Album load failed: %s", reason)
    return {
        "title": "Error",
        "artist": "Unknown",
        "cover_url": "",
        "year": "Unknown",
        "track_count": 0,
        "tracks": [],
        "error": reason,
    }


def fetch_album_tracks(album_url_or_id: str) -> dict:
    """Fetch album metadata and tracks. Call from a worker thread.

    Dispatches on the identifier type. The previous implementation
    unconditionally built ``https://www.youtube.com/playlist?list={id}``,
    which is wrong for the ``MPREb_...`` browse ids that
    ``ytm.search(filter="albums")`` actually returns — yt-dlp could not
    resolve them, so every album card reported "Failed to load album".

    Args:
        album_url_or_id: A YTMusic browse id, a playlist id, or a URL.

    Returns:
        ``{'title', 'artist', 'cover_url', 'year', 'track_count', 'tracks'}``;
        on failure ``title`` is ``'Error'`` and ``error`` explains why.
    """
    kind = _classify_album_id(album_url_or_id)

    if kind == "unknown":
        return _empty_album(f"unrecognised album identifier: {album_url_or_id!r}")

    if kind == "video":
        # A video id identifies one track. Treating it as a playlist used
        # to produce a silent, confusing failure; say so plainly instead.
        return _empty_album(
            f"{album_url_or_id!r} is a video id, not an album. "
            "The album entry it came from carries no browse id."
        )

    if kind == "browse":
        try:
            return _album_from_ytmusic(album_url_or_id)
        except Exception as exc:
            from utils.network_errors import describe_network_error
            if "сертификата" in describe_network_error(exc):
                return _empty_album(describe_network_error(exc))
            logger.warning("ytmusicapi get_album(%s) failed: %s", album_url_or_id, exc)
            return _empty_album(f"could not resolve album {album_url_or_id!r}: {exc}")

    # Playlist id or full URL -> yt-dlp.
    album_url = (
        album_url_or_id
        if kind == "url"
        else f"https://www.youtube.com/playlist?list={album_url_or_id}"
    )

    try:
        import yt_dlp
    except ImportError:
        return _empty_album("yt-dlp is not installed")

    ydl_opts = {
        "format": "bestaudio",
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",  # metadata only: no per-video extraction
        "ignoreerrors": True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(album_url, download=False)
    except Exception as exc:
        from utils.network_errors import describe_network_error
        return _empty_album(describe_network_error(exc))

    if not info:
        return _empty_album(f"no data returned for {album_url}")

    title = info.get("title") or "Unknown Album"
    artist = info.get("artist") or info.get("uploader") or "Unknown Artist"

    upload_date = info.get("upload_date") or ""
    year = str(info.get("release_year") or (upload_date[:4] if upload_date else "") or "Unknown")

    thumbnails = info.get("thumbnails") or []
    cover_url = thumbnails[-1].get("url", "") if thumbnails else (info.get("thumbnail") or "")

    tracks = []
    for entry in info.get("entries") or []:
        if not entry:
            continue  # ignoreerrors leaves None holes for private/deleted items
        duration = entry.get("duration")
        tracks.append({
            "title": entry.get("title") or "Unknown Track",
            "artist": entry.get("artist") or entry.get("uploader") or artist,
            "video_id": entry.get("id") or "",
            "duration_ms": int(duration * 1000) if duration else 0,
            "cover_url": entry.get("thumbnail") or cover_url,
        })

    return {
        "title": title,
        "artist": artist,
        "cover_url": cover_url,
        "year": year,
        "track_count": len(tracks),
        "tracks": tracks,
    }

def fetch_artist_details(browse_id: str) -> dict:
    """Fetch the installed ytmusicapi get_artist schema off the GUI thread."""
    from ytmusicapi import YTMusic

    if not browse_id:
        raise ValueError("Artist browse ID is required")
    data = YTMusic().get_artist(browse_id)
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
        raise ValueError("Invalid artist response")

    def results(section):
        value = data.get(section) or {}
        rows = value.get("results", []) if isinstance(value, dict) else []
        return [dict(row) for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    tracks = []
    seen = set()
    for row in results("songs"):
        video_id = row.get("videoId") or row.get("video_id")
        if not isinstance(video_id, str) or not video_id or video_id in seen:
            continue
        seen.add(video_id)
        row["video_id"] = video_id
        row["artist_browse_id"] = browse_id
        row["source_context"] = live_ytmusic_context(dict(row, videoId=video_id))
        if not row.get("artist") and not row.get("artists"):
            row["artist"] = data["name"]
        tracks.append(row)
    releases = []
    seen.clear()
    for row in results("albums") + results("singles"):
        key = row.get("browseId") or row.get("browse_id")
        if not isinstance(key, str) or not key or key in seen:
            continue
        seen.add(key)
        row["browse_id"] = key
        releases.append(row)
    return {"name": data["name"], "browse_id": browse_id,
            "thumbnails": data.get("thumbnails") or [],
            "top_tracks": tracks[:10], "albums": releases[:20]}
