"""Spotify-style search widget for LitePlayer."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Any

from PyQt6.QtCore import Qt, pyqtSignal, QThread, QEvent, QSize, pyqtSlot
from PyQt6.QtGui import QCursor, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QMenu,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.cache import YTMusicTrack
from ui.widgets import _stop_download_threads, apply_cover, parse_track_display_info  # imports from ui/widgets.py
from ui.cover_utils import make_rounded_pixmap
from ui.elided_label import ElidedLabel
from utils.cover_loader import CoverLoader
from ui.appearance.search import apply_search_theme, tab_style, paint_focus
from ui.appearance.states import StateBlock

logger = logging.getLogger(__name__)


def get_item_attr(item: Any, attr_name: str, default: Any = "") -> Any:
    """
    Универсальный безопасный доступ к полю данных результата поиска,
    независимо от того, пришёл ли item как dict (обычный JSON от API)
    или как объект/датакласс.

    Это и есть исправление AttributeError из ТЗ: раньше код где-то
    делал item.get("title"), считая item словарём, хотя туда мог
    прилететь произвольный объект (в т.ч. сам SearchResultItem).

        get_item_attr(track, "title")       -> "Song Name"
        get_item_attr(track, "artists", []) -> [...]
    """
    if item is None:
        return default
    if isinstance(item, dict):
        return item.get(attr_name, default)
    return getattr(item, attr_name, default)


# Spotify color palette
SPOTIFY_BG = "#121212"
SPOTIFY_CARD_BG = "#181818"
SPOTIFY_HOVER = "#282828"
SPOTIFY_TEXT = "#FFFFFF"
SPOTIFY_SUBTEXT = "#B3B3B3"
SPOTIFY_GREEN = "#1DB954"
SPOTIFY_GREEN_HOVER = "#1ED760"
SPOTIFY_BORDER = "#282828"


@dataclass
class SearchResultItem:
    """Data class for search result items."""
    title: str
    subtitle: str
    type: str  # "Album", "Song", "Artist", "Playlist"
    cover_url: str
    video_id: str = ""
    artist: str = ""
    duration_ms: int = 0


class SearchTabButton(QPushButton):
    """Spotify-style tab button for search filters."""

    def __init__(self, text: str, active: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self._active = active
        self._update_style()
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

    def set_active(self, active: bool) -> None:
        """Set the active state of the tab."""
        self._active = active
        self._update_style()

    def _update_style(self) -> None:
        """Update the button style based on active state."""
        theme = getattr(self, '_appearance_theme', None)
        if theme is not None:
            self.setProperty('appearanceSearch', True)
            style = tab_style(theme, self._active)
            if self.styleSheet() != style:
                self.setStyleSheet(style)
            self.update()
            return
        if self._active:
            self.setStyleSheet(f"""
                QPushButton {{
                    background-color: {SPOTIFY_TEXT};
                    color: {SPOTIFY_BG};
                    border: none;
                    border-radius: 16px;
                    padding: 8px 16px;
                    font-size: 13px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background-color: {SPOTIFY_TEXT};
                }}
            """)
        else:
            self.setStyleSheet(f"""
                QPushButton {{
                    background-color: transparent;
                    color: {SPOTIFY_TEXT};
                    border: none;
                    border-radius: 16px;
                    padding: 8px 16px;
                    font-size: 13px;
                    font-weight: 500;
                }}
                QPushButton:hover {{
                    background-color: {SPOTIFY_HOVER};
                }}
            """)


    def paintEvent(self, event):
        super().paintEvent(event)
        if getattr(self, '_appearance_theme', None) is not None:
            paint_focus(self, active=self._active)


class ArtistCard(QFrame):
    """Spotify-style artist card for top result and grid display."""

    play_requested = pyqtSignal(str)  # artist name
    artist_selected = pyqtSignal(str, dict)  # artist_id, artist_data - NEW signal for artist navigation

    def __init__(self, artist_name: str = "", cover_url: str = "", artist_data: dict = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._download_threads: list[QThread] = []
        self._artist_name = artist_name
        self._cover_url = cover_url
        self._artist_data = artist_data or {}
        self._compact_mode = False
        self._setup_ui()

    @classmethod
    def from_dict(cls, artist_data: dict, parent: Optional[QWidget] = None, compact: bool = False) -> 'ArtistCard':
        """Create ArtistCard from dict with universal extraction."""
        title = (
            artist_data.get("name") or
            artist_data.get("title") or
            artist_data.get("heading") or
            "Без названия"
        )
        cover = (
            artist_data.get("cover_url") or
            artist_data.get("thumbnail") or
            artist_data.get("cover") or
            ""
        )
        if not cover and isinstance(artist_data.get("thumbnails"), list) and artist_data["thumbnails"]:
            last = artist_data["thumbnails"][-1]
            if isinstance(last, dict):
                cover = last.get("url", "")
            elif last is not None:
                cover = str(last)
        card = cls(
            artist_name=title,
            cover_url=cover,
            artist_data=artist_data,
            parent=parent,
        )
        card._compact_mode = compact
        if compact:
            card._make_compact()
        return card

    def _setup_ui(self) -> None:
        """Setup the artist card UI.

        SAFETY: every child widget is created with parent=self so even if
        layout.addWidget() fails (exceptions etc.), NO widget ever becomes
        a top-level OS window / "white ghost window".
        """
        self.setStyleSheet(f"""
            QFrame {{
                background-color: {SPOTIFY_CARD_BG};
                border-radius: 8px;
                padding: 24px;
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setSpacing(24)
        layout.setContentsMargins(0, 0, 0, 0)

        self._avatar_label = QLabel(parent=self)
        self._avatar_label.setFixedSize(180, 180)
        self._avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._avatar_label.setStyleSheet(f"""
            QLabel {{
                background-color: {SPOTIFY_HOVER};
                border-radius: 90px;
                font-size: 60px;
            }}
        """)
        self._avatar_label.setText("♪")
        self._avatar_label.setVisible(True)

        if self._cover_url:
            self._load_cover(self._cover_url)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(8)
        info_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        type_label = QLabel("Artist", parent=self)
        type_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 14px; font-weight: 600;")
        type_label.setVisible(True)

        self._name_label = ElidedLabel(self._artist_name if self._artist_name else "Без названия", parent=self)
        self._name_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 48px; font-weight: 700;")
        self._name_label.setWordWrap(False)
        self._name_label.setToolTip(self._artist_name or "")
        self._name_label.setVisible(True)

        followers_text = self._artist_data.get("followers", "Artist")
        if not followers_text or followers_text == "0 followers":
            followers_text = "Artist"
        self._followers_label = ElidedLabel(followers_text, parent=self)
        self._followers_label.setToolTip(followers_text)
        self._followers_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 14px;")
        self._followers_label.setVisible(True)

        self._play_btn = QPushButton("▶", parent=self)
        self._play_btn.setFixedSize(56, 56)
        self._play_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {SPOTIFY_GREEN};
                color: {SPOTIFY_TEXT};
                border: none;
                border-radius: 28px;
                font-size: 24px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {SPOTIFY_GREEN_HOVER};
            }}
        """)
        self._play_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._play_btn.clicked.connect(lambda: self.play_requested.emit(self._artist_name))
        self._play_btn.setVisible(True)

        info_layout.addWidget(type_label)
        info_layout.addWidget(self._name_label)
        info_layout.addWidget(self._followers_label)
        info_layout.addStretch()

        layout.addWidget(self._avatar_label)
        layout.addLayout(info_layout, 1)
        layout.addWidget(self._play_btn)

        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Открыть: " + str(getattr(self, "_artist_name", getattr(self, "_title", ""))))
        self.mousePressEvent = self._on_card_clicked

    def _make_compact(self) -> None:
        """Make a compact grid card (square avatar + name below).

        IMPORTANT SAFETY RULE:
        NEVER call widget.setParent(None) — an orphaned QWidget becomes
        a top-level Windows window (white "ghost window"). Instead, we
        transfer ALL removed widgets/layouts into a hidden 'trash' QWidget
        whose parent is self, so nothing ever escapes into the OS window
        list.
        """
        old_layout = self.layout()
        if old_layout is not None:
            trash_owner = QWidget(self)
            trash_owner.hide()
            trash_layout = QVBoxLayout(trash_owner)
            trash_layout.setContentsMargins(0, 0, 0, 0)
            while old_layout.count():
                item = old_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    trash_layout.addWidget(w)  # Safe re-parent inside hidden widget
                    w.hide()
                else:
                    child_layout = item.layout()
                    if child_layout is not None:
                        # Move nested layout + its widgets into the trash owner
                        temp_wrap = QWidget(trash_owner)
                        temp_wrap.hide()
                        temp_wrap.setLayout(child_layout)
                        trash_layout.addWidget(temp_wrap)
            temp_owner = QWidget(self)
            temp_owner.hide()
            temp_owner.setLayout(old_layout)

        self.setProperty("compactArtistCard", True)
        self.setStyleSheet(f"""
            QFrame {{
                background-color: {SPOTIFY_CARD_BG};
                border-radius: 8px;
                padding: 16px;
            }}
            QFrame:hover {{
                background-color: {SPOTIFY_HOVER};
            }}
        """)
        self.setFixedSize(180, 240)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._avatar_label.setFixedSize(148, 148)
        self._avatar_label.setStyleSheet(f"""
            QLabel {{
                background-color: {SPOTIFY_HOVER};
                border-radius: 74px;
                font-size: 50px;
            }}
        """)
        layout.addWidget(self._avatar_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._name_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 14px; font-weight: 600;")
        self._name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._name_label.setFixedHeight(22)
        self._name_label.setWordWrap(False)
        layout.addWidget(self._name_label)

        self._followers_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 12px;")
        self._followers_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._followers_label.setVisible(True)
        layout.addWidget(self._followers_label)

        layout.addStretch()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            event.accept()
            self._on_card_clicked(None)
        else:
            super().keyPressEvent(event)

    def set_data(self, data: dict) -> None:
        """Universal set_data for reusing card widgets."""
        title = (
            data.get("name") or
            data.get("title") or
            data.get("heading") or
            "Без названия"
        )
        self._artist_name = title
        self._artist_data = data
        self._name_label.setText(title)
        self._name_label.setVisible(True)
        cover = (
            data.get("cover_url") or
            data.get("thumbnail") or
            data.get("cover") or
            ""
        )
        if not cover and isinstance(data.get("thumbnails"), list) and data["thumbnails"]:
            last = data["thumbnails"][-1]
            if isinstance(last, dict):
                cover = last.get("url", "")
            elif last is not None:
                cover = str(last)
        if cover:
            self._cover_url = cover
            self._load_cover(cover)

    def _load_cover(self, url: str) -> None:
        """Load artist cover image using CoverLoader singleton."""
        try:
            def on_cover_loaded(pixmap: QPixmap) -> None:
                if pixmap is None or pixmap.isNull():
                    return
                if not hasattr(self, '_avatar_label') or self._avatar_label is None:
                    return
                size = self._avatar_label.width()
                radius = size // 2
                apply_cover(self._avatar_label, pixmap, size, radius)

            CoverLoader.instance().load_cover(url, on_cover_loaded)
        except Exception as e:
            logger.error(f"Failed to load artist cover: {e}")

    def _on_card_clicked(self, event) -> None:
        """Handle click on the artist card for navigation."""
        if event is None or event.button() == Qt.MouseButton.LeftButton:
            artist_id = (
                self._artist_data.get("browse_id") or
                self._artist_data.get("browseId") or
                self._artist_data.get("id") or
                ""
            )
            self.artist_selected.emit(artist_id, self._artist_data)

    def cleanup(self) -> None:
        """Clean up download threads safely."""
        _stop_download_threads(self, 1000)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self.cleanup()
        return super().event(event)

    def deleteLater(self) -> None:
        """Override deleteLater to ensure cleanup."""
        self.cleanup()
        super().deleteLater()

    def sizeHint(self) -> QSize:
        if self._compact_mode:
            return QSize(180, 240)
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        if self._compact_mode:
            return QSize(180, 240)
        return super().minimumSizeHint()


    def paintEvent(self, event):
        super().paintEvent(event)
        if getattr(self, '_appearance_theme', None) is not None:
            paint_focus(self)


class AlbumCard(QFrame):
    """Spotify-style album card for grid display in search results."""

    album_selected = pyqtSignal(dict)  # album_data

    def __init__(self, title: str = "", cover_url: str = "", album_data: dict = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._download_threads: list[QThread] = []
        self._title = title
        self._cover_url = cover_url
        self._album_data = album_data or {}
        self._setup_ui()

    @classmethod
    def from_dict(cls, album_data: dict, parent: Optional[QWidget] = None) -> 'AlbumCard':
        """Create AlbumCard from dict with universal field extraction."""
        title = (
            album_data.get("title") or
            album_data.get("name") or
            album_data.get("heading") or
            "Без названия"
        )
        cover = (
            album_data.get("cover_url") or
            album_data.get("thumbnail") or
            album_data.get("cover") or
            ""
        )
        if not cover and isinstance(album_data.get("thumbnails"), list) and album_data["thumbnails"]:
            last = album_data["thumbnails"][-1]
            if isinstance(last, dict):
                cover = last.get("url", "")
            elif last is not None:
                cover = str(last)
        return cls(
            title=title,
            cover_url=cover,
            album_data=album_data,
            parent=parent,
        )

    def _setup_ui(self) -> None:
        """Setup album card UI - compact square card for grid layouts.

        SAFETY: every child widget is created with parent=self so that no
        widget ever becomes a top-level OS window (white ghost window),
        even if an exception fires before layout.addWidget runs.
        """
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedSize(180, 260)
        self.setStyleSheet(f"""
            QFrame {{
                background-color: {SPOTIFY_CARD_BG};
                border-radius: 8px;
                padding: 16px;
            }}
            QFrame:hover {{
                background-color: {SPOTIFY_HOVER};
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        self._cover_label = QLabel(parent=self)
        self._cover_label.setFixedSize(148, 148)
        self._cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover_label.setStyleSheet(f"""
            QLabel {{
                background-color: {SPOTIFY_HOVER};
                border-radius: 6px;
                font-size: 48px;
            }}
        """)
        self._cover_label.setText("♪")
        self._cover_label.setVisible(True)
        layout.addWidget(self._cover_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        # Same overflow problem as the subtitle below: an unbounded
        # word-wrapped title grew the card past its fixed 260 px height.
        self._title_label = ElidedLabel(self._title if self._title else "Без названия", parent=self)
        self._title_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 14px; font-weight: 600;")
        self._title_label.setFixedHeight(20)
        self._title_label.setToolTip(self._title or "")
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._title_label.setVisible(True)
        layout.addWidget(self._title_label)

        artists_raw = (
            self._album_data.get("artists") or
            self._album_data.get("artist") or
            self._album_data.get("author") or
            self._album_data.get("subtitle") or
            ""
        )
        if isinstance(artists_raw, list):
            artist = ", ".join([a.get("name", "") if isinstance(a, dict) else str(a) for a in artists_raw])
        elif isinstance(artists_raw, dict):
            artist = artists_raw.get("name", "")
        else:
            artist = str(artists_raw) if artists_raw else ""

        year = (
            self._album_data.get("year") or
            self._album_data.get("release_year") or
            ""
        )
        type_text = (
            self._album_data.get("type") or
            self._album_data.get("item_type") or
            "Album"
        )
        subtitle_parts = [p for p in [str(type_text), str(year), artist] if p]
        subtitle_text = " • ".join(subtitle_parts) if subtitle_parts else "Album"

        # The card is setFixedSize(180, 260). With setWordWrap(True) and no
        # line cap, a long "Album • 2021 • Some Very Long Artist" wrapped to
        # three or four lines, overflowed the fixed height and collided with
        # the cover above it. ElidedLabel keeps it to one line with an
        # ellipsis and exposes the full string as a tooltip.
        self._subtitle_label = ElidedLabel(subtitle_text, parent=self)
        self._subtitle_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 12px;")
        self._subtitle_label.setFixedHeight(16)
        self._subtitle_label.setToolTip(subtitle_text)
        self._subtitle_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._subtitle_label.setVisible(True)
        layout.addWidget(self._subtitle_label)

        layout.addStretch()

        if self._cover_url:
            self._load_cover(self._cover_url)

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Открыть: " + str(getattr(self, "_artist_name", getattr(self, "_title", ""))))
        self.mousePressEvent = self._on_card_clicked

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            event.accept()
            self._on_card_clicked(None)
        else:
            super().keyPressEvent(event)

    def set_data(self, data: dict) -> None:
        """Universal set_data for reusing album card widgets."""
        title = (
            data.get("title") or
            data.get("name") or
            data.get("heading") or
            "Без названия"
        )
        self._title = title
        self._album_data = data
        self._title_label.setText(title)
        self._title_label.setVisible(True)

        artists_raw = (
            data.get("artists") or
            data.get("artist") or
            data.get("author") or
            data.get("subtitle") or
            ""
        )
        if isinstance(artists_raw, list):
            artist = ", ".join([a.get("name", "") if isinstance(a, dict) else str(a) for a in artists_raw])
        elif isinstance(artists_raw, dict):
            artist = artists_raw.get("name", "")
        else:
            artist = str(artists_raw) if artists_raw else ""

        year = data.get("year") or data.get("release_year") or ""
        type_text = data.get("type") or data.get("item_type") or "Album"
        subtitle_parts = [p for p in [str(type_text), str(year), artist] if p]
        subtitle_text = " • ".join(subtitle_parts) if subtitle_parts else "Album"
        self._subtitle_label.setText(subtitle_text)
        self._subtitle_label.setVisible(True)

        cover = (
            data.get("cover_url") or
            data.get("thumbnail") or
            data.get("cover") or
            ""
        )
        if not cover and isinstance(data.get("thumbnails"), list) and data["thumbnails"]:
            last = data["thumbnails"][-1]
            if isinstance(last, dict):
                cover = last.get("url", "")
            elif last is not None:
                cover = str(last)
        if cover:
            self._cover_url = cover
            self._load_cover(cover)

    def _load_cover(self, url: str) -> None:
        """Load album cover via CoverLoader singleton with rounded corners."""
        try:
            def on_cover_loaded(pixmap: QPixmap) -> None:
                if pixmap is None or pixmap.isNull():
                    return
                if not hasattr(self, '_cover_label') or self._cover_label is None:
                    return
                apply_cover(self._cover_label, pixmap, 148, 8)

            CoverLoader.instance().load_cover(url, on_cover_loaded)
        except Exception as e:
            logger.error(f"Failed to load album cover: {e}")

    def _on_card_clicked(self, event) -> None:
        """Handle click to emit album_selected signal."""
        if event is None or event.button() == Qt.MouseButton.LeftButton:
            self.album_selected.emit(self._album_data)

    def cleanup(self) -> None:
        """Clean up download threads safely."""
        _stop_download_threads(self, 1000)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self.cleanup()
        return super().event(event)

    def deleteLater(self) -> None:
        """Override deleteLater to ensure cleanup."""
        self.cleanup()
        super().deleteLater()

    def sizeHint(self) -> QSize:
        return QSize(180, 260)

    def minimumSizeHint(self) -> QSize:
        return QSize(180, 260)


    def paintEvent(self, event):
        super().paintEvent(event)
        if getattr(self, '_appearance_theme', None) is not None:
            paint_focus(self)


class SearchResultItemWidget(QWidget):
    """Spotify-style search result item widget."""

    next_requested = pyqtSignal(dict)
    queue_requested = pyqtSignal(dict)
    play_requested = pyqtSignal(dict)  # track_data
    add_to_playlist_requested = pyqtSignal(dict)  # track_data
    album_requested = pyqtSignal(dict)  # album_data - NEW signal for album clicks
    artist_requested = pyqtSignal(str, dict)  # artist_id, artist_data - NEW signal for artist navigation

    def __init__(self, item: SearchResultItem | dict | Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._download_threads: list[QThread] = []
        self._raw_data: Any = None

        if isinstance(item, dict):
            self._raw_data = item
            self._item = SearchResultItem(
                title=item.get("title", ""),
                subtitle=item.get("subtitle", ""),
                type=item.get("type", ""),
                cover_url=item.get("cover_url", ""),
                video_id=item.get("video_id", ""),
                artist=item.get("artist", ""),
                duration_ms=item.get("duration_ms", 0),
            )
        elif isinstance(item, SearchResultItem):
            self._item = item
            self._raw_data = {
                "title": item.title,
                "subtitle": item.subtitle,
                "type": item.type,
                "cover_url": item.cover_url,
                "video_id": item.video_id,
                "artist": item.artist,
                "duration_ms": item.duration_ms,
                "browse_id": getattr(item, "browse_id", ""),
            }
        else:
            self._item = SearchResultItem(
                title=str(getattr(item, "title", "") or ""),
                subtitle=str(getattr(item, "subtitle", "") or ""),
                type=str(getattr(item, "type", "") or ""),
                cover_url=str(getattr(item, "cover_url", "") or ""),
                video_id=str(getattr(item, "video_id", "") or ""),
                artist=str(getattr(item, "artist", "") or ""),
                duration_ms=int(getattr(item, "duration_ms", 0) or 0),
            )
            self._raw_data = item
        if isinstance(item, SearchResultItem) and hasattr(item, "_raw_payload"):
            self._raw_data = item._raw_payload
        self._setup_ui()

    def _setup_ui(self) -> None:
        """Setup the search result item UI with robust text extraction.

        SAFETY: every child widget is created with parent=self so that no
        widget ever becomes a top-level OS window (white ghost window),
        even if an exception fires before layout.addWidget runs.
        """
        self.setFixedHeight(64)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"{self._item.title} — {self._item.artist or self._item.subtitle}")
        self.setStyleSheet(f"""
            QWidget {{
                background-color: transparent;
                border-radius: 4px;
            }}
            QWidget:hover {{
                background-color: {SPOTIFY_HOVER};
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(16)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self._cover_label = QLabel(parent=self)
        self._cover_label.setFixedSize(48, 48)
        self._cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover_label.setStyleSheet(f"""
            QLabel {{
                background-color: {SPOTIFY_HOVER};
                border-radius: 6px;
                font-size: 20px;
            }}
        """)
        self._cover_label.setText("♪")
        self._cover_label.setVisible(True)

        cover_url = (
            get_item_attr(self._item, "cover_url", "") or
            get_item_attr(self._raw_data, "thumbnail", "") or
            get_item_attr(self._raw_data, "cover", "")
        )
        if not cover_url and isinstance(self._raw_data, dict):
            thumbs = self._raw_data.get("thumbnails") or []
            if isinstance(thumbs, list) and thumbs:
                last = thumbs[-1]
                if isinstance(last, dict):
                    cover_url = last.get("url", "")
                elif last is not None:
                    cover_url = str(last)
        if cover_url:
            self._load_cover(cover_url)

        info_layout = QVBoxLayout()
        info_layout.setSpacing(2)
        info_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        title = (
            get_item_attr(self._item, "title", "") or
            get_item_attr(self._raw_data, "name", "") or
            get_item_attr(self._raw_data, "heading", "") or
            "Без названия"
        )
        self._title_label = ElidedLabel(title if title else "Без названия", parent=self)
        self._title_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 16px; font-weight: 500;")
        self._title_label.setWordWrap(False)
        self._title_label.setVisible(True)

        subtitle = (
            get_item_attr(self._item, "subtitle", "") or
            ""
        )
        if not subtitle:
            artists_raw = (
                get_item_attr(self._raw_data, "artists", "") or
                get_item_attr(self._raw_data, "artist", "") or
                get_item_attr(self._raw_data, "author", "") or
                get_item_attr(self._item, "artist", "")
            )
            if isinstance(artists_raw, list):
                subtitle = ", ".join([a.get("name", "") if isinstance(a, dict) else str(a) for a in artists_raw])
            elif isinstance(artists_raw, dict):
                subtitle = artists_raw.get("name", "")
            elif artists_raw:
                subtitle = str(artists_raw)
        self._subtitle_label = ElidedLabel(subtitle if subtitle else "", parent=self)
        self._subtitle_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 14px;")
        self._subtitle_label.setWordWrap(False)
        self._subtitle_label.setVisible(True)

        info_layout.addWidget(self._title_label)
        info_layout.addWidget(self._subtitle_label)

        item_type = (
            get_item_attr(self._item, "type", "") or
            get_item_attr(self._raw_data, "resultType", "") or
            get_item_attr(self._raw_data, "item_type", "") or
            ""
        )
        self._type_label = QLabel(item_type if item_type else "", parent=self)
        self._type_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 13px;")
        self._type_label.setFixedWidth(80)
        self._type_label.setVisible(True)

        self._add_btn = QPushButton("+", parent=self)
        self._add_btn.setFixedSize(32, 32)
        self._add_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {SPOTIFY_TEXT};
                border: 1px solid {SPOTIFY_BORDER};
                border-radius: 16px;
                font-size: 18px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                border-color: {SPOTIFY_TEXT};
            }}
        """)
        self._add_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._add_btn.clicked.connect(self._on_add_clicked)
        self._add_btn.setVisible(True)

        layout.addWidget(self._cover_label)
        layout.addLayout(info_layout, 1)
        layout.addWidget(self._type_label)
        layout.addWidget(self._add_btn)
        self._add_btn.setToolTip("Добавить в плейлист")
        self._add_btn.setAccessibleName("Добавить в плейлист")
        playable = item_type.lower() not in {"album", "albums", "artist", "artists", "playlist", "playlists"}
        self._playable = playable
        self._next_btn = QPushButton("↪", self)
        self._next_btn.setFixedSize(32, 32)
        self._next_btn.setAccessibleName("Воспроизвести следующим")
        self._next_btn.setToolTip("Воспроизвести следующим")
        self._next_btn.setVisible(playable)
        self._next_btn.clicked.connect(lambda: self.next_requested.emit(self._queue_payload()))
        layout.addWidget(self._next_btn)
        self._queue_btn = QPushButton("≡+", parent=self)
        self._queue_btn.setToolTip("Добавить в очередь")
        self._queue_btn.setAccessibleName("Добавить в очередь")
        self._queue_btn.setFixedSize(36, 32)
        self._queue_btn.setVisible(playable)
        self._queue_btn.clicked.connect(self._on_queue_clicked)
        layout.addWidget(self._queue_btn)
        self._play_btn = QPushButton("▶", parent=self)
        self._play_btn.setAccessibleName("Воспроизвести трек")
        self._play_btn.setToolTip("Воспроизвести трек")
        self._play_btn.setFixedSize(32, 32)
        self._play_btn.setVisible(playable)
        self._play_btn.clicked.connect(lambda: self._on_clicked(None))
        layout.addWidget(self._play_btn)
        # Keep long labels from imposing a minimum width on the whole page.
        for label in (self._title_label, self._subtitle_label):
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setToolTip(label.full_text())

        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.mousePressEvent = self._on_clicked
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)

    def set_data(self, data: dict | Any) -> None:
        """Universal set_data with robust field extraction."""
        if isinstance(data, dict):
            self._raw_data = data
            title = (
                data.get("title") or
                data.get("name") or
                data.get("heading") or
                "Без названия"
            )
            artists_raw = (
                data.get("artists") or
                data.get("artist") or
                data.get("author") or
                data.get("subtitle") or
                ""
            )
            if isinstance(artists_raw, list):
                artist = ", ".join([a.get("name", "") if isinstance(a, dict) else str(a) for a in artists_raw])
            elif isinstance(artists_raw, dict):
                artist = artists_raw.get("name", "")
            else:
                artist = str(artists_raw) if artists_raw else ""

            self._title_label.setText(title if title else "Без названия")
            self._title_label.setVisible(True)
            self._subtitle_label.setText(artist if artist else "")
            self._subtitle_label.setVisible(True)

            cover_url = (
                data.get("cover_url") or
                data.get("thumbnail") or
                data.get("cover") or
                ""
            )
            if not cover_url and isinstance(data.get("thumbnails"), list) and data["thumbnails"]:
                last = data["thumbnails"][-1]
                if isinstance(last, dict):
                    cover_url = last.get("url", "")
                elif last is not None:
                    cover_url = str(last)
            if cover_url:
                self._load_cover(cover_url)

    def _load_cover(self, url: str) -> None:
        """Load cover image using CoverLoader singleton with rounded corners."""
        try:
            def on_cover_loaded(pixmap: QPixmap) -> None:
                if pixmap is None or pixmap.isNull():
                    return
                if not hasattr(self, '_cover_label') or self._cover_label is None:
                    return
                apply_cover(self._cover_label, pixmap, 48, 6)

            CoverLoader.instance().load_cover(url, on_cover_loaded)
        except Exception as e:
            logger.error(f"Failed to load cover: {e}")

    def _on_clicked(self, event) -> None:
        """Handle click on the item with robust type routing."""
        if event is None or event.button() == Qt.MouseButton.LeftButton:
            raw_type = (
                get_item_attr(self._item, "type", "")
                or get_item_attr(self._raw_data, "type", "")
                or get_item_attr(self._raw_data, "item_type", "")
                or get_item_attr(self._raw_data, "resultType", "")
                or ""
            )
            item_type = str(raw_type).strip().lower()
            singular_type = item_type.rstrip("s") if item_type.endswith("s") and len(item_type) > 1 else item_type

            title = (
                get_item_attr(self._item, "title", "") or
                get_item_attr(self._raw_data, "name", "") or
                ""
            )
            artists_raw = (
                get_item_attr(self._raw_data, "artists", []) or
                get_item_attr(self._item, "artist", "")
            )
            thumbnail = (
                get_item_attr(self._item, "cover_url", "") or
                get_item_attr(self._raw_data, "thumbnail", "") or
                get_item_attr(self._raw_data, "cover", "")
            )
            if not thumbnail and isinstance(self._raw_data, dict):
                thumbs = self._raw_data.get("thumbnails") or []
                if isinstance(thumbs, list) and thumbs:
                    last = thumbs[-1]
                    if isinstance(last, dict):
                        thumbnail = last.get("url", "")
                    elif last is not None:
                        thumbnail = str(last)

            browse_id = (
                get_item_attr(self._raw_data, "browse_id", "") or
                get_item_attr(self._raw_data, "browseId", "") or
                get_item_attr(self._raw_data, "id", "") or
                get_item_attr(self._item, "video_id", "")
            )

            data = {
                "video_id": get_item_attr(self._item, "video_id", ""),
                "title": title,
                "name": title,
                "artist": get_item_attr(self._item, "artist", ""),
                "artists": artists_raw if isinstance(artists_raw, list) else [],
                "thumbnail": thumbnail,
                "cover_url": thumbnail,
                "duration": get_item_attr(self._item, "duration_ms", 0),
                "duration_ms": get_item_attr(self._item, "duration_ms", 0),
                "stream_url": get_item_attr(self._raw_data, "stream_url", ""),
                "browse_id": browse_id,
                "browseId": browse_id,
                "type": str(raw_type),
                "year": get_item_attr(self._raw_data, "year", ""),
                "release_year": get_item_attr(self._raw_data, "release_year", ""),
            }

            if isinstance(self._raw_data, dict):
                data.update(self._raw_data)
                if "duration_ms" not in self._raw_data and any(
                    key in self._raw_data for key in ("duration", "duration_seconds", "duration_s")):
                    data.pop("duration_ms", None)
                    if "duration" not in self._raw_data:
                        data.pop("duration", None)

            if singular_type in {"album", "playlist", "playlisttype", "playlistrelease"}:
                self.album_requested.emit(data)
            elif singular_type in {"artist", "channel", "profile"}:
                artist_id = browse_id or data.get("video_id") or ""
                artist_data = dict(data)
                artist_data["cover_url"] = thumbnail
                artist_data["name"] = title
                self.artist_requested.emit(artist_id, artist_data)
            else:
                self.play_requested.emit(data)

    def _queue_payload(self) -> dict:
        if isinstance(self._raw_data, dict):
            data = dict(self._raw_data)
        else:
            keys = ("video_id", "videoId", "track_id", "title", "name", "artist", "artists",
                    "thumbnail", "cover_url", "stream_url", "duration", "duration_seconds", "duration_s")
            data = {key: value for key in keys
                    if (value := get_item_attr(self._raw_data, key, None)) is not None}
        return data

    def _on_queue_clicked(self) -> None:
        self.queue_requested.emit(self._queue_payload())

    def track_menu(self):
        menu = QMenu(self)
        for text, callback in (("Воспроизвести", lambda: self._on_clicked(None)),
                               ("Следующим", lambda: self.next_requested.emit(self._queue_payload())),
                               ("В очередь", self._on_queue_clicked)):
            menu.addAction(text).triggered.connect(callback)
        return menu

    def _context_menu(self, point):
        if not self._playable:
            return
        menu = self.track_menu()
        try:
            menu.exec(self.mapToGlobal(point))
        finally:
            menu.deleteLater()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._on_clicked(None)
            event.accept()
            return
        if key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self._context_menu(self.rect().center())
            event.accept()
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            parent = self.parentWidget()
            if parent is not None:
                rows = [row for row in parent.findChildren(SearchResultItemWidget)
                        if row.isVisible()]
                if self in rows:
                    index = rows.index(self) + (-1 if key == Qt.Key.Key_Up else 1)
                    if 0 <= index < len(rows):
                        rows[index].setFocus(Qt.FocusReason.TabFocusReason)
                        event.accept()
                        return
        super().keyPressEvent(event)

    def _on_add_clicked(self) -> None:
        """Handle add button click."""
        track_data = {
            "video_id": get_item_attr(self._item, "video_id", ""),
            "title": get_item_attr(self._item, "title", ""),
            "artist": get_item_attr(self._item, "artist", ""),
            "thumbnail": get_item_attr(self._item, "cover_url", ""),
            "duration": get_item_attr(self._item, "duration_ms", 0),
            "stream_url": get_item_attr(self._raw_data, "stream_url", ""),
        }
        if isinstance(self._raw_data, dict):
            for key, value in self._raw_data.items():
                track_data.setdefault(key, value)
        track_data["duration_ms"] = track_data["duration"]
        self.add_to_playlist_requested.emit(track_data)

    def cleanup(self) -> None:
        """Clean up download threads safely."""
        _stop_download_threads(self, 1000)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self.cleanup()
        return super().event(event)

    def deleteLater(self) -> None:
        """Override deleteLater to ensure cleanup."""
        self.cleanup()
        super().deleteLater()


    def paintEvent(self, event):
        super().paintEvent(event)
        if getattr(self, '_appearance_theme', None) is not None:
            paint_focus(self)


class SpotifySearchWidget(QWidget):
    """Spotify-style search widget with tabs and results."""

    next_requested = pyqtSignal(dict)
    queue_requested = pyqtSignal(dict)
    search_requested = pyqtSignal(str)  # search query
    track_selected = pyqtSignal(dict)  # track_data
    add_to_playlist_requested = pyqtSignal(dict)  # track_data
    artist_play_requested = pyqtSignal(str)  # artist name
    artist_selected = pyqtSignal(str, dict)  # artist_id, artist_data - NEW signal for artist navigation
    album_selected = pyqtSignal(dict)  # album_data - NEW signal for album clicks

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._download_threads: list[QThread] = []
        self._current_tab = "All"
        self._search_results: dict[str, list[SearchResultItem]] = {}
        self._search_raw_results: dict[str, list[dict]] = {}
        self._top_artist: Optional[dict] = None
        self._result_grids = []
        self._theme = None
        self._setup_ui()
        owner = parent
        while owner is not None and not hasattr(owner, '_appearance'):
            owner = owner.parent()
        if owner is not None:
            owner._appearance.themeChanged.connect(self.apply_theme)
            self.apply_theme(owner._appearance.theme)

    @pyqtSlot(object)
    def apply_theme(self, theme):
        self._theme = theme
        apply_search_theme(self, theme)

    def _setup_ui(self) -> None:
        """Setup the Spotify-style search UI.

        SAFETY: every child widget is explicitly created with parent=self so
        that even if layout.addWidget() fails or an exception is thrown, NO
        widget becomes a top-level OS window (white "ghost window").
        """
        self.setStyleSheet(f"background-color: {SPOTIFY_BG};")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 24, 32, 24)
        layout.setSpacing(24)

        tabs_layout = QHBoxLayout()
        tabs_layout.setSpacing(8)

        self._tabs = {}
        tab_names = ["All", "Local", "Albums", "Songs", "Artists", "Playlists"]

        for i, tab_name in enumerate(tab_names):
            tab_btn = SearchTabButton(tab_name, active=(i == 0))
            tab_btn.clicked.connect(lambda checked, name=tab_name: self._on_tab_clicked(name))
            tab_btn.setAccessibleName(tab_name)
            tabs_layout.addWidget(tab_btn)
            self._tabs[tab_name] = tab_btn

        tabs_layout.addStretch()
        layout.addLayout(tabs_layout)

        self._search_status = StateBlock(parent=self)
        self._search_status.setWordWrap(True)
        self._search_status.setStyleSheet(f"color: {SPOTIFY_SUBTEXT};")
        self._search_status.hide()
        layout.addWidget(self._search_status)

        scroll = QScrollArea(parent=self)
        self._scroll_area = scroll
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(f"""
            QScrollArea {{
                background-color: {SPOTIFY_BG};
                border: none;
            }}
        """)

        self._content_widget = QWidget(parent=self)
        self._content_layout = QVBoxLayout(self._content_widget)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(24)
        self._content_layout.addStretch()

        scroll.setWidget(self._content_widget)
        layout.addWidget(scroll)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cols = max(1, min(4, (self.width() - 64) // 200))
        for grid in self._result_grids:
            widgets = []
            while grid.count():
                widgets.append(grid.takeAt(0).widget())
            for index, widget in enumerate(widgets):
                grid.addWidget(widget, index // cols, index % cols,
                               Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

    def _on_tab_clicked(self, tab_name: str) -> None:
        """Handle tab click."""
        self._current_tab = tab_name
        for name, btn in self._tabs.items():
            btn.set_active(name == tab_name)
        self._update_content()

    def set_search_status(self, message: str) -> None:
        self._search_status.setText(message)
        self._search_status.setVisible(bool(message))

    def set_search_results(self, results: dict[str, list[SearchResultItem] | list[dict]], top_artist: Optional[dict] = None) -> None:
        """Set search results and update the UI.

        Stores BOTH converted SearchResultItem objects (for list views)
        AND raw dict data (for ArtistCard/AlbumCard grid rendering with
        robust field extraction via from_dict constructors).
        """
        converted_results: dict[str, list[SearchResultItem]] = {}
        raw_results: dict[str, list[dict]] = {}
        for category, items in results.items():
            converted_items: list[SearchResultItem] = []
            raw_items: list[dict] = []
            for item in items[:20]:
                if isinstance(item, dict):
                    raw_items.append(item)
                    converted_item = SearchResultItem(
                        title=item.get("title", ""),
                        subtitle=item.get("subtitle", ""),
                        type=item.get("type", ""),
                        cover_url=item.get("cover_url", ""),
                        video_id=item.get("video_id", ""),
                        artist=item.get("artist", ""),
                        duration_ms=item.get("duration_ms", 0),
                    )
                    for extra_key in ("browse_id", "browseId", "id", "year", "release_year", "thumbnails", "artists", "item_type", "resultType"):
                        if extra_key in item and not hasattr(converted_item, extra_key):
                            setattr(converted_item, extra_key, item[extra_key])
                    converted_item._raw_payload = dict(item)
                    converted_items.append(converted_item)
                else:
                    raw_dict = {
                        "title": getattr(item, "title", ""),
                        "subtitle": getattr(item, "subtitle", ""),
                        "type": getattr(item, "type", ""),
                        "cover_url": getattr(item, "cover_url", ""),
                        "video_id": getattr(item, "video_id", ""),
                        "artist": getattr(item, "artist", ""),
                        "duration_ms": getattr(item, "duration_ms", 0),
                        "browse_id": getattr(item, "browse_id", ""),
                    }
                    raw_items.append(raw_dict)
                    converted_items.append(item)
            converted_results[category] = converted_items
            raw_results[category] = raw_items

        self._search_results = converted_results
        self._search_raw_results = raw_results
        self._top_artist = top_artist
        self._update_content()

    def _update_content(self) -> None:
        """Update the content based on current tab and results."""
        self._result_grids.clear()
        for i in reversed(range(self._content_layout.count() - 1)):
            item = self._content_layout.takeAt(i)
            if item and item.widget():
                item.widget().hide()
                item.widget().deleteLater()

        if self._top_artist and self._current_tab in ["All", "Artists"]:
            artist_card = ArtistCard.from_dict(self._top_artist, parent=self)
            artist_card.play_requested.connect(self.artist_play_requested.emit)
            artist_card.artist_selected.connect(self.artist_selected.emit)
            self._content_layout.insertWidget(0, artist_card)

        if self._current_tab == "All":
            self._show_all_results()
        elif self._current_tab in self._search_results:
            self._show_category_results(self._current_tab)
        if self._theme is not None:
            self.apply_theme(self._theme)

    def _show_all_results(self) -> None:
        """Show all results mixed together."""
        local_items = self._search_results.get("Local", [])
        if local_items:
            self._add_results_section("Локальная библиотека", local_items[:5])
        all_items: list[SearchResultItem] = []
        for category, items in self._search_results.items():
            if category in {"All", "Genres & Moods", "Local"}:
                continue
            all_items.extend(items[:5])

        if all_items:
            self._add_results_section("Top Results", all_items[:10])

    def _show_category_results(self, category: str) -> None:
        """Show results for a specific category with specialized layouts."""
        items = self._search_results.get(category, [])
        raw_items = self._search_raw_results.get(category, [])
        if not items:
            return

        if category == "Artists":
            self._show_artist_results(items, raw_items)
        elif category in {"Albums", "Playlists"}:
            self._show_album_results(items, raw_items, category_title=category)
        else:
            self._add_results_section(category, items)

    def _show_artist_results(self, items: list[SearchResultItem], raw_items: list[dict]) -> None:
        """Show artist results in a REAL QGridLayout (4 columns).

        SAFETY: every intermediate widget is created with parent=self so
        nothing ever becomes a top-level OS window.
        """
        if not items:
            return

        header = QLabel("Artists", parent=self)
        header.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 24px; font-weight: 700;")
        self._content_layout.insertWidget(self._content_layout.count() - 1, header)

        grid_widget = QWidget(parent=self)
        grid = QGridLayout(grid_widget)
        self._result_grids.append(grid)
        grid.setContentsMargins(0, 12, 0, 12)
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(24)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        COLS = max(1, min(4, (self.width() - 64) // 200))
        for idx, item in enumerate(items):
            if idx < len(raw_items) and raw_items[idx]:
                artist_data = dict(raw_items[idx])
            else:
                artist_data = {
                    "name": item.title,
                    "cover_url": item.cover_url,
                    "browse_id": getattr(item, "browse_id", item.video_id or ""),
                    "followers": "Artist",
                }
            if "name" not in artist_data or not artist_data["name"]:
                artist_data["name"] = item.title
            if "cover_url" not in artist_data or not artist_data["cover_url"]:
                artist_data["cover_url"] = item.cover_url
            if "browse_id" not in artist_data or not artist_data["browse_id"]:
                artist_data["browse_id"] = getattr(item, "browse_id", item.video_id or "")

            artist_card = ArtistCard.from_dict(artist_data, parent=self, compact=True)
            artist_card.play_requested.connect(self.artist_play_requested.emit)
            artist_card.artist_selected.connect(self.artist_selected.emit)
            row = idx // COLS
            col = idx % COLS
            grid.addWidget(artist_card, row, col, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self._content_layout.insertWidget(self._content_layout.count() - 1, grid_widget)

    def _show_album_results(self, items: list[SearchResultItem], raw_items: list[dict], category_title: str = "Albums") -> None:
        """Show albums/playlists in a QGridLayout (4 columns) with AlbumCard widgets.

        SAFETY: every intermediate widget is created with parent=self so
        nothing ever becomes a top-level OS window.
        """
        if not items:
            return

        header = QLabel(category_title, parent=self)
        header.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 24px; font-weight: 700;")
        self._content_layout.insertWidget(self._content_layout.count() - 1, header)

        grid_widget = QWidget(parent=self)
        grid = QGridLayout(grid_widget)
        self._result_grids.append(grid)
        grid.setContentsMargins(0, 12, 0, 12)
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(24)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        COLS = max(1, min(4, (self.width() - 64) // 200))
        for idx, item in enumerate(items):
            if idx < len(raw_items) and raw_items[idx]:
                album_data = dict(raw_items[idx])
            else:
                album_data = {
                    "title": item.title,
                    "subtitle": item.subtitle,
                    "cover_url": item.cover_url,
                    "browse_id": getattr(item, "browse_id", item.video_id or ""),
                    "type": category_title.rstrip("s"),
                    "artist": item.artist if hasattr(item, "artist") else "",
                }
            if "title" not in album_data or not album_data["title"]:
                album_data["title"] = item.title
            if "cover_url" not in album_data or not album_data["cover_url"]:
                album_data["cover_url"] = item.cover_url
            if "browse_id" not in album_data or not album_data["browse_id"]:
                album_data["browse_id"] = getattr(item, "browse_id", item.video_id or "")
            if "type" not in album_data or not album_data["type"]:
                album_data["type"] = item.type if item.type else category_title.rstrip("s")

            album_card = AlbumCard.from_dict(album_data, parent=self)
            album_card.album_selected.connect(self.album_selected.emit)
            row = idx // COLS
            col = idx % COLS
            grid.addWidget(album_card, row, col, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self._content_layout.insertWidget(self._content_layout.count() - 1, grid_widget)

    def _add_results_section(self, title: str, items: list[SearchResultItem]) -> None:
        """Add a section of list results to the content.

        SAFETY: every intermediate widget is created with parent=self so
        nothing ever becomes a top-level OS window.
        """
        if not items:
            return

        header = QLabel(title, parent=self)
        header.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 24px; font-weight: 700;")
        self._content_layout.insertWidget(self._content_layout.count() - 1, header)

        results_widget = QWidget(parent=self)
        results_layout = QVBoxLayout(results_widget)
        results_layout.setContentsMargins(0, 8, 0, 8)
        results_layout.setSpacing(0)

        for item in items:
            result_widget = SearchResultItemWidget(item, parent=self)
            result_widget.next_requested.connect(self.next_requested.emit)
            result_widget.queue_requested.connect(self.queue_requested.emit)
            result_widget.play_requested.connect(self.track_selected.emit)
            result_widget.add_to_playlist_requested.connect(self.add_to_playlist_requested.emit)
            result_widget.album_requested.connect(self.album_selected.emit)
            result_widget.artist_requested.connect(self.artist_selected.emit)
            results_layout.addWidget(result_widget)

        self._content_layout.insertWidget(self._content_layout.count() - 1, results_widget)

    def cleanup(self) -> None:
        """Clean up download threads safely."""
        _stop_download_threads(self, 1000)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self.cleanup()
        return super().event(event)

    def clear_results(self) -> None:
        """Clear all search results."""
        self._search_results = {}
        self._search_raw_results = {}
        self._top_artist = None
        self._update_content()
