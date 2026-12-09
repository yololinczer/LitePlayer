"""UI widgets for LitePlayer."""

from __future__ import annotations

import logging
import os
import re
from functools import partial
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import (
    QEvent,
    QEventLoop,
    QObject,
    QSize,
    QThread,
    QUrl,
    Qt,
    pyqtSignal,
    QTimer,
)
from PyQt6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PyQt6.sip import isdeleted
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.cache import YTMusicAlbum, YTMusicTrack
from ui.elided_label import ElidedLabel
from ui.cover_utils import extract_cover_url, safe_set_cover
from utils.cover_loader import CoverLoader

logger = logging.getLogger(__name__)

try:  # pragma: no cover - optional dependency
    from mutagen import File as _MutagenFile  # type: ignore
    _MUTAGEN_AVAILABLE = True
except Exception:  # pragma: no cover
    _MutagenFile = None  # type: ignore
    _MUTAGEN_AVAILABLE = False


def safe_scaled_pixmap(
    pixmap: QPixmap,
    width: int,
    height: int,
    radius: int = 0,
) -> QPixmap | None:
    """Scale a pixmap only when it is valid and the target size is positive."""
    if pixmap is None or pixmap.isNull():
        return None
    if width <= 0 or height <= 0:
        return None
    scaled = pixmap.scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    if scaled.isNull():
        return None
    if radius <= 0:
        return scaled
    rounded = QPixmap(scaled.size())
    if rounded.isNull():
        return scaled
    rounded.fill(Qt.GlobalColor.transparent)
    painter = QPainter(rounded)
    if not painter.isActive():
        return scaled
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0.0, 0.0, float(scaled.width()), float(scaled.height()), float(radius), float(radius))
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, scaled)
    painter.end()
    return rounded


def apply_cover(label: QLabel, pixmap: QPixmap, size: int, radius: int = 8) -> None:
    """Safely apply a rounded cover pixmap to a QLabel."""
    if label.width() <= 0 or label.height() <= 0:
        return
    rounded = safe_scaled_pixmap(pixmap, size, size, radius)
    if rounded is None:
        return
    label.setPixmap(rounded)
    label.setText("")


def clean_track_metadata(raw_title: str, raw_artist: str = "") -> tuple[str, str, str]:
    """Clean track metadata by removing YouTube suffixes and parsing format.

    Returns:
        tuple: (clean_title, clean_artist, album)
    """
    suffixes = [
        "- youtube",
        "(Official Video)",
        "(Official Audio)",
        "[LYRICS]",
        "(Lyric Video)",
        "(Official Music Video)",
        "(Audio)",
        "(HD)",
        "(4K)",
        "Topic -",
        "- Topic",
        "(Official)",
        "[Official]",
        "(Video)",
        "(MV)",
        "(Music Video)",
        "[Official Music Video]",
        "(Official Music Video)",
        "(Remastered)",
        "[Remastered]",
        "(Remix)",
        "[Remix]",
        "(Radio Edit)",
        "[Radio Edit]",
        "(Extended)",
        "[Extended]",
        "(Explicit)",
        "[Explicit]",
        "(Clean)",
        "[Clean]",
        "(HQ)",
        "[HQ]",
        "(Remaster)",
        "[Remaster]",
    ]

    title = raw_title.strip()
    artist = raw_artist.strip()
    album = ""

    for suffix in suffixes:
        title = title.replace(suffix, "").strip()

    if " - " in title and not artist:
        parts = title.split(" - ", 1)
        if len(parts) == 2:
            artist = parts[0].strip()
            title = parts[1].strip()

    for suffix in suffixes:
        artist = artist.replace(suffix, "").strip()

    if "(" in title and ")" in title:
        album_match = re.search(r"\(([^)]+)\)", title)
        if album_match:
            potential_album = album_match.group(1)
            if len(potential_album) > 3 and not any(
                s.lower() in potential_album.lower()
                for s in ["official", "video", "audio", "lyric", "hd", "4k", "remastered", "remix", "radio", "extended", "explicit", "clean", "hq"]
            ):
                album = potential_album
                title = title.replace(f"({album})", "").strip()

    return title, artist, album


_AUDIO_EXT = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma", ".aiff")
_CACHED_PREFIX_RE = re.compile(r"^\s*(?:cached[:\s_-]*)\s*", re.IGNORECASE)
_HASH_TAIL_RE = re.compile(
    r"[\s_-]*(?:\[[A-Fa-f0-9]{6,}\]|\([A-Fa-f0-9]{6,}\)|[_-]{1,3}[A-Fa-f0-9]{8,}|[A-Fa-f0-9]{12,})\s*$"
)
_EXT_RE = re.compile(r"\.(mp3|wav|flac|ogg|m4a|aac|opus|wma|aiff)$", re.IGNORECASE)


def _read_id3_metadata(path_or_url: str) -> Optional[tuple[str, str]]:
    """Try to read ``title``/``artist`` tags from a LOCAL file path via mutagen.

    Returns ``(title, artist)`` if successful else ``None``.
    """
    if not _MUTAGEN_AVAILABLE or not path_or_url:
        return None
    try:
        p = Path(path_or_url)
        if not p.is_absolute():
            # Might be a URL - skip ID3
            if path_or_url.startswith(("http://", "https://")):
                return None
            p = Path.cwd() / p
        if not p.exists() or not p.is_file():
            return None
        audio = _MutagenFile(str(p), easy=True)
        if audio is None:
            return None
        t = ""
        a = ""
        tags = getattr(audio, "tags", None)
        if tags is not None:
            t_val = tags.get("title")
            if isinstance(t_val, (list, tuple)) and t_val:
                t = str(t_val[0]).strip()
            elif isinstance(t_val, str):
                t = t_val.strip()
            a_val = tags.get("artist")
            if isinstance(a_val, (list, tuple)) and a_val:
                a = str(a_val[0]).strip()
            elif isinstance(a_val, str):
                a = a_val.strip()
        if t:
            return t, a
    except Exception as exc:
        logger.debug("[beautify] mutagen read failed for %r: %s", path_or_url, exc)
    return None


def parse_track_display_info(track_data: object | None = None,
                              title_hint: str = "",
                              artist_hint: str = "") -> tuple[str, str, str]:
    """Universal track info parser for ANY input shape.

    YouTube API / ytmusicapi / yt-dlp / dict / dataclass all use different
    key names. This helper:

    1. Accepts either (a) a raw object (dict *or* dataclass/SearchResultItem/YTMusicTrack/etc.)
       AND (b) optional ``title_hint``/``artist_hint`` that the caller may already have.
    2. Probes many aliases for title (title / name / heading / videoTitle / song) and
       for artist (artists / artist / author / subtitle / uploader / channelName).
    3. When ``artists`` is a list of dicts like ``[{"name":"A"},{"name":"B"}]``
       (ytmusicapi standard) or a list of strings, joins them with ``, ``.
    4. Falls back to the caller-provided hints and finally to "Без названия" /
       "Неизвестный исполнитель" so UI labels are never empty.
    5. Returns ``(title, artist, thumbnail_url)``.

    Never raises.
    """

    def _get(obj: object, *keys: str, default: object = "") -> object:
        if obj is None:
            return default
        if isinstance(obj, dict):
            for k in keys:
                if k in obj:
                    v = obj[k]
                    if v is not None and (not isinstance(v, str) or v.strip()):
                        return v
            return default
        for k in keys:
            v = getattr(obj, k, None)
            if v is not None and (not isinstance(v, str) or v.strip()):
                return v
        return default

    # ---- title -----------------------------------------------------------
    title = ""
    if title_hint and str(title_hint).strip():
        title = str(title_hint).strip()
    if not title:
        raw = _get(track_data, "title", "name", "heading", "videoTitle", "song", "track")
        if raw is not None:
            title = str(raw).strip()

    # ---- artist ----------------------------------------------------------
    artist = ""
    if artist_hint and str(artist_hint).strip():
        artist = str(artist_hint).strip()
    if not artist:
        artists_val = _get(track_data, "artists", "artist", "author", "subtitle",
                           "uploader", "channelName", "channel")
        if isinstance(artists_val, list):
            names: list[str] = []
            for a in artists_val:
                if isinstance(a, dict):
                    n = a.get("name") or a.get("title") or ""
                else:
                    n = str(a) if a is not None else ""
                if n and str(n).strip():
                    names.append(str(n).strip())
            artist = ", ".join(names)
        elif isinstance(artists_val, dict):
            n = artists_val.get("name") or artists_val.get("title") or ""
            artist = str(n).strip() if n else ""
        elif artists_val is not None and str(artists_val).strip():
            artist = str(artists_val).strip()

    # ---- thumbnail -------------------------------------------------------
    thumb = ""
    raw_thumb = _get(track_data, "thumbnail", "thumbnail_url", "thumb", "cover_url",
                     "cover", "image", "artwork")
    if raw_thumb is not None and str(raw_thumb).strip():
        thumb = str(raw_thumb).strip()
    elif isinstance(track_data, dict) and "thumbnails" in track_data:
        thumbs = track_data.get("thumbnails")
        if isinstance(thumbs, list) and thumbs:
            last = thumbs[-1]
            if isinstance(last, dict):
                thumb = str(last.get("url", "") or "").strip()
            elif last is not None:
                thumb = str(last).strip()

    # ---- clean common YouTube cruft + final fallbacks --------------------
    if title or artist:
        cleaned_title, cleaned_artist, _ = clean_track_metadata(title, artist)
        if cleaned_title:
            title = cleaned_title
        if cleaned_artist:
            artist = cleaned_artist

    if not title:
        title = "Без названия"
    if not artist:
        artist = "Неизвестный исполнитель"

    return title, artist, thumb


def beautify_cached_display_name(
    raw_title: str,
    raw_artist: str = "",
    raw_path_or_url: str = "",
) -> tuple[str, str]:
    """Produce a human-friendly display name for a (possibly cached) track.

    Priority order for the title:
      1. If raw_title looks like a video_id hash, try to get metadata from cache
      2. ID3/mutagen title tag (when the path is a local file).
      3. ``clean_track_metadata`` of existing (title, artist).
      4. Fallback: manual cleanup of "Cached:", hash ids, file extensions, etc.

    Returns:
        ``(pretty_title, pretty_artist)`` - never raises, returns empty strings
        if no data available (NO "Unknown track" / "Unknown artist" fallbacks).
    """
    try:
        raw_title = "" if raw_title is None else str(raw_title)
        raw_artist = "" if raw_artist is None else str(raw_artist)

        # ---- Step 1: if title looks like a video_id, try cache metadata ----
        # Check if raw_title looks like a YouTube video ID (11 chars, alphanumeric)
        if len(raw_title) == 11 and re.match(r'^[A-Za-z0-9_-]+$', raw_title):
            try:
                from services.streamer import _get_track_metadata
                cached_metadata = _get_track_metadata(raw_title)
                if cached_metadata:
                    cached_title = cached_metadata.get("title", "")
                    cached_artist = cached_metadata.get("artist", "")
                    if cached_title:
                        t, a, _ = clean_track_metadata(cached_title, cached_artist or raw_artist)
                        if t:
                            # Return empty string for artist if not found, NOT "Unknown artist"
                            return t, (a or raw_artist.strip() or "")
            except Exception:
                pass  # Fall through to other methods

        # ---- Step 2: try ID3 metadata ----
        if raw_path_or_url:
            id3 = _read_id3_metadata(raw_path_or_url)
            if id3 is not None:
                id3_t, id3_a = id3
                if id3_t:
                    t, a, _ = clean_track_metadata(id3_t, id3_a or raw_artist)
                    if t:
                        # Return empty string for artist if not found, NOT "Unknown artist"
                        return t, (a or raw_artist.strip() or "")

        title = raw_title.strip()
        artist = raw_artist.strip()

        # ---- Step 3: strip "Cached:" / "cached - " prefixes ----
        title = _CACHED_PREFIX_RE.sub("", title)
        artist = _CACHED_PREFIX_RE.sub("", artist)

        # ---- Step 4: strip file extensions ----
        title = _EXT_RE.sub("", title)
        stem_title = title
        if raw_path_or_url and not title:
            stem = Path(raw_path_or_url).name
            stem = _EXT_RE.sub("", stem)
            stem_title = stem
            title = stem_title

        # ---- Step 5: strip trailing hash IDs (e.g. "[abc123def]", "_A1B2C3D4") ----
        title = _HASH_TAIL_RE.sub("", title).strip()
        title = title.strip("_-[]() ")

        # ---- Step 6: use existing clean_track_metadata for YT suffix cleaning ----
        pretty_title, pretty_artist, _ = clean_track_metadata(title or stem_title, artist)

        # ---- Step 7: if title looks like "Artist - Title" but artist is empty, split ----
        if (not pretty_artist) and " - " in pretty_title:
            parts = pretty_title.split(" - ", 1)
            if len(parts) == 2 and parts[0].strip() and parts[1].strip():
                pretty_artist = parts[0].strip()
                pretty_title = parts[1].strip()

        # ---- Step 8: final cleanup underscores -> spaces ----
        pretty_title = re.sub(r"_{2,}", " ", pretty_title).replace("_", " ").strip()
        pretty_artist = re.sub(r"_{2,}", " ", pretty_artist).replace("_", " ").strip()

        # Return empty strings instead of "Unknown track" / "Unknown artist"
        if not pretty_title:
            pretty_title = ""
        if not pretty_artist:
            pretty_artist = ""
        return pretty_title, pretty_artist
    except Exception as exc:
        logger.warning("[beautify] failed (%s); using fallback. raw=%r", exc, raw_title)
        # Return empty strings instead of "Unknown track" / "Unknown artist"
        safe_t = (raw_title or "").strip()
        safe_a = (raw_artist or "").strip()
        return safe_t, safe_a


def _start_download_thread(host: QObject, thread: QThread) -> QThread:
    """Keep a strong ref on host and drop it only after the thread finishes."""
    if not hasattr(host, "_download_threads"):
        host._download_threads: list[QThread] = []
    threads: list[QThread] = getattr(host, "_download_threads", [])
    if not isinstance(threads, list):
        threads = []
        setattr(host, "_download_threads", threads)
    threads.append(thread)
    thread.finished.connect(lambda t=thread, h=host: _on_download_thread_finished(h, t))
    thread.start()
    return thread


def _on_download_thread_finished(host: QObject, thread: QThread) -> None:
    threads = getattr(host, "_download_threads", None)
    if threads is not None:
        try:
            threads.remove(thread)
        except ValueError:
            pass
    try:
        thread.deleteLater()
    except RuntimeError:
        pass


def _stop_download_threads(host: QObject, timeout_ms: int = 2000) -> bool:
    """Cooperate with workers; retain timed-out threads until native finished."""
    threads = list(getattr(host, "_download_threads", []))
    complete = True
    for thread in threads:
        try:
            if thread.isRunning():
                stop = getattr(thread, "stop", None)
                if callable(stop):
                    stop()
                thread.requestInterruption()
                thread.quit()
                if not thread.wait(max(0, timeout_ms)):
                    complete = False
                    logger.debug("Image worker still running after cancellation")
            if not thread.isRunning():
                _on_download_thread_finished(host, thread)
        except RuntimeError as exc:
            logger.debug("Image worker already released: %s", exc)
    # Running threads stay on host; native finished removes/releases each one.
    return complete


class AlbumArtLabel(QLabel):
    """Cover widget that never calls QPixmap.scaled() on a null or zero-size surface.
    
    Features:
    - Beautiful dark placeholder with music note icon
    - Smooth rounded corners (border-radius: 8px)
    - Asynchronous image loading
    - Fade-in effect for loaded images
    """

    def __init__(self, radius: int = 16, placeholder: str = "♪", parent=None) -> None:
        super().__init__(parent)
        self._source = QPixmap()
        self._radius = radius
        self._placeholder = placeholder
        self._opacity = 0.0  # For fade-in effect
        self._target_opacity = 1.0
        self._animations_enabled = True
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(16)  # ~60fps
        self._fade_timer.timeout.connect(self._update_fade)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setScaledContents(False)

    def set_animations_enabled(self, enabled: bool) -> None:
        """Apply the existing cover-fade preference without changing cover loading."""
        self._animations_enabled = bool(enabled)
        if not enabled:
            self._fade_timer.stop()
            self._opacity = 0.0 if self._source.isNull() else 1.0
            self.update()

    def set_source(self, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            self._source = QPixmap()
            self._opacity = 0.0
        else:
            self._source = QPixmap(pixmap)
            self._fade_timer.stop()
            self._opacity = 0.0 if self._animations_enabled else 1.0
            if self._animations_enabled:
                self._target_opacity = 1.0
                self._fade_timer.start()
        self.update()

    def clear_art(self) -> None:
        self._source = QPixmap()
        self._opacity = 0.0
        self._fade_timer.stop()
        self.update()

    def _update_fade(self) -> None:
        """Update fade-in animation."""
        if self._opacity < self._target_opacity:
            self._opacity = min(self._target_opacity, self._opacity + 0.1)
            self.update()
        else:
            self._fade_timer.stop()

    def paintEvent(self, event) -> None:
        w = self.width()
        h = self.height()
        if w <= 0 or h <= 0:
            return
        painter = QPainter(self)
        if not painter.isActive():
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        # Draw rounded background
        path = QPainterPath()
        path.addRoundedRect(0.0, 0.0, float(w), float(h), float(self._radius), float(self._radius))
        painter.setClipPath(path)
        
        # Dark gradient background for placeholder
        if self._source.isNull():
            gradient = QColor("#1A1A1A")
            painter.fillRect(self.rect(), gradient)
            
            # Draw stylish music note placeholder
            painter.setPen(QColor("#4A4A4A"))
            font = painter.font()
            font.setPixelSize(min(w, h) // 3)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._placeholder)
            painter.end()
            return

        # Draw image with fade-in effect
        painter.setOpacity(self._opacity)
        scaled = self._source.scaled(
            w,
            h,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        if scaled.isNull():
            painter.end()
            return
        x = max(0, (scaled.width() - w) // 2)
        y = max(0, (scaled.height() - h) // 2)
        painter.drawPixmap(0, 0, scaled, x, y, w, h)
        painter.end()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.width() > 0 and self.height() > 0:
            self.update()


class TrackItemWidget(QWidget):
    """Custom widget for displaying track items in lists."""

    play_clicked = pyqtSignal()
    fav_clicked = pyqtSignal()
    add_to_playlist_requested = pyqtSignal()  # New signal for playlist context menu

    def __init__(
        self,
        title: str,
        artist: str,
        album: str,
        duration: str,
        thumbnail: str = "",
        is_favorite: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._title = title
        self._artist = artist
        self._album = album
        self._duration = duration
        self._thumbnail = thumbnail
        self._current_cover_url = thumbnail  # Track current cover URL to prevent race conditions
        self._cover_callback_active = True
        self._is_favorite = is_favorite
        self._is_playing = False
        self._image_loader = None
        self._download_threads: list[QThread] = []

        self.setFixedHeight(56)
        self.setProperty("trackItem", True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self._play_icon = QLabel("▶", parent=self)
        self._play_icon.setProperty("playIcon", True)
        self._play_icon.setFixedWidth(24)
        self._play_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._play_icon.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._play_icon.mousePressEvent = lambda e: self.play_clicked.emit()
        layout.addWidget(self._play_icon)

        self._cover = QLabel(parent=self)
        self._cover.setFixedSize(48, 48)
        self._cover.setProperty("trackCover", True)
        self._cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if thumbnail:
            self._load_cover(thumbnail)
        else:
            self._cover.setText("🎵")
        layout.addWidget(self._cover)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(3)  # Increased spacing to prevent text overlap
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        # Robust fallback: use parse_track_display_info to fill in names
        # even if title/artist arrived empty (e.g. caller only had thumbnail
        # key in dict), plus expose a single public update helper below.
        _t, _a, _ = parse_track_display_info(
            None, title_hint=title, artist_hint=artist,
        )

        self._title_label = ElidedLabel(_t, parent=self)
        self._title_label.setProperty("trackTitle", True)
        self._title_label.setWordWrap(False)
        self._title_label.setVisible(True)
        info_layout.addWidget(self._title_label)

        self._artist_label = ElidedLabel(_a, parent=self)
        self._artist_label.setProperty("trackArtist", True)
        self._artist_label.setWordWrap(False)
        self._artist_label.setHidden(not bool(_a))
        info_layout.addWidget(self._artist_label)

        layout.addLayout(info_layout, 1)

        if album:
            self._album_label = ElidedLabel(album, parent=self)
            self._album_label.setProperty("trackAlbum", True)
            self._album_label.setWordWrap(False)
            self._album_label.setMinimumWidth(70)
            self._album_label.setMaximumWidth(180)
            self._album_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            layout.addWidget(self._album_label)

        self._duration_label = QLabel(duration, parent=self)
        self._duration_label.setProperty("trackDuration", True)
        self._duration_label.setFixedWidth(50)
        self._duration_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._duration_label)

        self._fav_btn = QPushButton("🤍" if not is_favorite else "❤️", parent=self)
        self._fav_btn.setProperty("trackFav", True)
        self._fav_btn.setFixedSize(28, 28)
        self._fav_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._fav_btn.clicked.connect(self.fav_clicked.emit)
        layout.addWidget(self._fav_btn)

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), 56)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 56)

    def _load_cover(self, url: str) -> None:
        self._current_cover_url = url
        CoverLoader.instance().load_cover(url, partial(self._on_cover_loaded, source_url=url))

    def _on_cover_loaded(self, pixmap: QPixmap, source_url: str = "") -> None:
        try:
            # Check the wrapper before reading any Python-side widget state:
            # the C++ QWidget may have been deleted while this callback was queued.
            if isdeleted(self):
                return
            if not self._cover_callback_active:
                return
            if source_url and source_url != self._current_cover_url:
                return
            if pixmap is None or pixmap.isNull():
                return
            cover = self._cover
            if cover is None or isdeleted(cover):
                return
            if cover.width() <= 0 or cover.height() <= 0:
                return
            apply_cover(cover, pixmap, 48, 6)
        except (RuntimeError, ReferenceError):
            # Keep the callback safe if Qt destroys either wrapper between
            # the validity check and the following QWidget operation.
            return

    def set_playing(self, is_playing: bool, *, pause_action: bool = True) -> None:
        self._is_playing = is_playing
        if is_playing:
            self.setProperty("playing", True)
            self._play_icon.setText("⏸" if pause_action else "▶")
        else:
            self.setProperty("playing", False)
            self._play_icon.setText("▶")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_favorite(self, is_favorite: bool) -> None:
        self._is_favorite = is_favorite
        self._fav_btn.setText("❤️" if is_favorite else "🤍")

    def enterEvent(self, event) -> None:
        self.setProperty("hovered", True)
        self.style().unpolish(self)
        self.style().polish(self)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setProperty("hovered", False)
        self.style().unpolish(self)
        self.style().polish(self)
        super().leaveEvent(event)

    def cleanup(self) -> None:
        self._cover_callback_active = False
        self._current_cover_url = ""
        _stop_download_threads(self, 1000)
        self._image_loader = None

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self.cleanup()
        return super().event(event)

    def contextMenuEvent(self, event) -> None:
        """Show context menu with add to playlist option."""
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: 1px solid #3a3a3a;
            }
            QMenu::item {
                padding: 8px 20px;
            }
            QMenu::item:selected {
                background-color: #3ddc84;
                color: #141414;
            }
        """)

        add_to_playlist_action = menu.addAction("📁 Add to Playlist")
        add_to_playlist_action.triggered.connect(self.add_to_playlist_requested.emit)

        try:
            menu.exec(self.mapToGlobal(event.pos()))
        finally:
            menu.deleteLater()


class ImageLoader(QThread):
    """Async thumbnail loader with improved error handling and retry logic.
    
    Features:
    - Network timeout handling
    - Better error recovery
    - Support for various image formats
    - Memory-efficient loading
    """

    loaded = pyqtSignal(QPixmap)
    failed = pyqtSignal()

    def __init__(self, url: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = url
        self._url = url  # Store URL for race condition checking
        self._loop: QEventLoop | None = None
        self._timeout_ms = 10000  # 10 second timeout

    def stop(self) -> None:
        self.requestInterruption()
        loop = self._loop
        if loop is not None and loop.isRunning():
            loop.quit()
        self.quit()

    def run(self) -> None:
        if not self.url or self.isInterruptionRequested():
            return
        try:
            nam = QNetworkAccessManager()
            request = QNetworkRequest(QUrl(self.url))
            # Set reasonable timeout and user agent
            request.setRawHeader(b"User-Agent", b"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
            reply = nam.get(request)

            loop = QEventLoop()
            self._loop = loop
            reply.finished.connect(loop.quit)
            
            # These timers live in run()'s thread; QThread itself belongs to GUI.
            timeout_timer = QTimer()
            timeout_timer.setSingleShot(True)
            timeout_timer.timeout.connect(lambda: (reply.abort(), loop.quit()))
            timeout_timer.start(self._timeout_ms)
            
            # Poll cooperative cancellation on the worker event loop.
            ticker = QTimer()
            ticker.setInterval(50)
            ticker.timeout.connect(lambda: loop.quit() if self.isInterruptionRequested() else None)
            ticker.start()
            
            loop.exec()
            ticker.stop()
            timeout_timer.stop()
            self._loop = None

            if self.isInterruptionRequested():
                reply.abort()
                return

            if reply.error() or timeout_timer.isActive():
                self.failed.emit()
                return

            data = reply.readAll()
            if data.isEmpty():
                self.failed.emit()
                return
            
            pixmap = QPixmap()
            # Try loading with different formats for better compatibility
            if not pixmap.loadFromData(data):
                # Try with specific format hints
                for format_hint in ["JPG", "PNG", "WEBP"]:
                    if pixmap.loadFromData(data, format_hint.encode()):
                        break
            
            if not pixmap.isNull():
                self.loaded.emit(pixmap)
            else:
                self.failed.emit()
        except Exception as exc:
            logger.debug("Image download failed: %s", exc)
            if not self.isInterruptionRequested():
                self.failed.emit()
        finally:
            self._loop = None


class SearchResultsWidget(QWidget):
    """Widget displaying ytmusicapi search results."""

    track_selected = pyqtSignal(YTMusicTrack)
    close_requested = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.setProperty("searchResults", True)
        self._results: list[YTMusicTrack] = []
        self._download_threads: list[QThread] = []

        # Use proper window flags to avoid ghost window issues
        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setFixedSize(500, 400)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self._header_label = QLabel("Search Results", parent=self)
        self._header_label.setProperty("sectionHeader", True)
        layout.addWidget(self._header_label)

        self._tracks_list = QListWidget(parent=self)
        self._tracks_list.setProperty("songsList", True)
        self._tracks_list.itemClicked.connect(self._on_track_clicked)
        layout.addWidget(self._tracks_list)

        self.hide()

    def set_results(self, results: list[YTMusicTrack]) -> None:
        self._results = results

        _stop_download_threads(self, 1000)

        self._tracks_list.clear()

        for track in results:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, track)

            item_widget = QWidget(self._tracks_list)
            item_layout = QHBoxLayout(item_widget)
            item_layout.setContentsMargins(8, 6, 8, 6)
            item_layout.setSpacing(10)
            item_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

            cover = QLabel(parent=item_widget)
            cover.setFixedSize(48, 48)
            cover.setProperty("miniCover", True)
            cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cover.setText("♪")
            cover.setVisible(True)

            title_val, artists_val, _ = parse_track_display_info(
                track,
                title_hint=getattr(track, "title", ""),
                artist_hint="",
            )

            info = QVBoxLayout()
            info.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            title = QLabel(title_val)
            title.setProperty("songTitle", True)
            title.setVisible(True)
            track_artists = getattr(track, "artists", None)
            if isinstance(track_artists, list) and track_artists:
                artists_display = ", ".join(track_artists)
            else:
                artists_display = artists_val
            artists = QLabel(artists_display)
            artists.setProperty("songArtist", True)
            artists.setVisible(True)
            duration_val = getattr(track, "duration", "") or ""
            duration = QLabel(duration_val)
            duration.setProperty("songDuration", True)
            duration.setVisible(True)

            info.addWidget(title)
            info.addWidget(artists)
            info.addWidget(duration)

            item_layout.addWidget(cover)
            item_layout.addLayout(info)
            item_layout.addStretch()

            item.setSizeHint(item_widget.sizeHint())
            self._tracks_list.addItem(item)
            self._tracks_list.setItemWidget(item, item_widget)

            thumbnail = getattr(track, "thumbnail", "") or ""
            if thumbnail:
                loader = ImageLoader(thumbnail)
                loader.loaded.connect(lambda p, c=cover: apply_cover(c, p, 48, 6))
                _start_download_thread(self, loader)

        self.show()
        self.raise_()

    def _on_track_clicked(self, item: QListWidgetItem) -> None:
        track = item.data(Qt.ItemDataRole.UserRole)
        if track:
            self.track_selected.emit(track)
            self.hide()

    def hideEvent(self, event) -> None:
        _stop_download_threads(self, 1000)
        super().hideEvent(event)
