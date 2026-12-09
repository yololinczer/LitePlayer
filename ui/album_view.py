"""Album view widget for detailed album display - Spotify style."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from typing import Optional, Any

from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot, QTimer
from PyQt6.QtGui import QCursor, QPixmap, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from core.cache import YTMusicTrack
from ui.elided_label import ElidedLabel
from ui.appearance.context import AccentTitle, apply_context_theme, prepare_track_keys, is_playing, paint_album_row

logger = logging.getLogger(__name__)


def _round_pixmap(pixmap: QPixmap, radius: float) -> QPixmap:
    """Возвращает копию pixmap со скруглёнными углами (или кругом, если radius = side/2)."""
    if pixmap.isNull():
        return pixmap
    rounded = QPixmap(pixmap.size())
    rounded.fill(Qt.GlobalColor.transparent)
    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, pixmap.width(), pixmap.height(), radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, pixmap)
    painter.end()
    return rounded


def _format_duration(value: any) -> str:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return str(value) if value else "--:--"
    m, s = divmod(seconds, 60)
    return f"{m}:{s:02d}"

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
class AlbumInfo:
    """Data class for album information."""
    title: str
    artist: str
    cover_url: str
    year: str
    track_count: int
    tracks: list[dict]


class _ArtistLinkLabel(ElidedLabel):
    activated = pyqtSignal()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.property("artistNavigable"):
            self.activated.emit()
        super().mouseReleaseEvent(event)


class AlbumTrackItemWidget(QWidget):
    """Widget for a single track in the album view."""

    next_requested = pyqtSignal(dict)
    play_requested = pyqtSignal(dict)  # track_data
    add_to_playlist_requested = pyqtSignal(dict)  # track_data

    def __init__(self, track_number: int, track_data: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._track_number = track_number
        self._track_data = track_data
        self._setup_ui()

    def _setup_ui(self) -> None:
        """Setup the track item UI."""
        self.setFixedHeight(56)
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

        # Track number
        self._number_label = QLabel(str(self._track_number))
        self._number_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 14px;")
        self._number_label.setFixedWidth(24)
        self._number_label.setAlignment(Qt.AlignmentFlag.AlignRight)

        # Title
        self._title_label = ElidedLabel(self._track_data.get("title", "Unknown"))
        self._title_label.setToolTip(self._track_data.get("title", "Unknown"))
        self._title_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 16px; font-weight: 500;")
        self._title_label.setWordWrap(False)

        # Duration
        duration_ms = self._track_data.get("duration_ms", 0)
        duration_str = ""
        if duration_ms:
            seconds = duration_ms // 1000
            duration_str = f"{seconds // 60:02d}:{seconds % 60:02d}"

        self._duration_label = QLabel(duration_str)
        self._duration_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 14px;")
        self._duration_label.setFixedWidth(50)
        self._duration_label.setAlignment(Qt.AlignmentFlag.AlignRight)

        # Add button
        self._add_btn = QPushButton("+")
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
        self._add_btn.setToolTip("Добавить трек в очередь")
        self._add_btn.setAccessibleName("Добавить трек в очередь")
        self._add_btn.clicked.connect(self._on_add_clicked)

        layout.addWidget(self._number_label)
        layout.addWidget(self._title_label, 1)
        layout.addWidget(self._duration_label)
        layout.addWidget(self._add_btn)
        self._play_btn = QPushButton("▶", self)
        self._play_btn.setFixedSize(32, 32)
        self._play_btn.setAccessibleName("Воспроизвести трек альбома")
        self._play_btn.clicked.connect(lambda: self.play_requested.emit(self._track_data))
        layout.addWidget(self._play_btn)

        # Make the whole row clickable for play
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.mousePressEvent = self._on_clicked
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)

    def track_menu(self):
        menu = QMenu(self)
        for text, output in (("Воспроизвести", self.play_requested), ("Следующим", self.next_requested),
                             ("В очередь", self.add_to_playlist_requested)):
            menu.addAction(text).triggered.connect(lambda checked=False, signal=output: signal.emit(self._track_data))
        return menu

    def paintEvent(self, event):
        theme = getattr(self, '_appearance_theme', None)
        if theme is None:
            return super().paintEvent(event)
        paint_album_row(self)

    def _context_menu(self, point):
        menu = self.track_menu()
        try:
            menu.exec(self.mapToGlobal(point))
        finally:
            menu.deleteLater()

    def _on_clicked(self, event) -> None:
        """Handle click on the track."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_requested.emit(self._track_data)

    def _on_add_clicked(self) -> None:
        """Handle add button click."""
        self.add_to_playlist_requested.emit(self._track_data)


class AlbumViewWidget(QWidget):
    """Spotify-style album view widget."""

    play_next_requested = pyqtSignal(list)
    track_next_requested = pyqtSignal(dict)
    play_all_requested = pyqtSignal(list)  # list of track_data
    add_all_requested = pyqtSignal(list)  # list of track_data
    track_selected = pyqtSignal(dict)  # track_data
    add_track_requested = pyqtSignal(dict)  # track_data
    back_requested = pyqtSignal()
    artist_requested = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._album_info: Optional[AlbumInfo] = None
        self._theme = None
        self._track_items = []
        self._row_cursor = 0
        self._row_timer = QTimer(self)
        self._row_timer.setInterval(5)
        self._row_timer.timeout.connect(self._insert_row_batch)
        self._setup_ui()

    def bind_appearance(self, owner):
        self._appearance_owner = owner
        prepare_track_keys(self, owner)
        owner._appearance.themeChanged.connect(self.apply_theme)
        owner._engine.playback_state_changed.connect(self._refresh_playing)
        owner._queue_model.dataChanged.connect(self._refresh_playing)
        owner._queue_model.modelReset.connect(self._refresh_playing)
        self.apply_theme(owner._appearance.theme)

    @pyqtSlot()
    def _refresh_playing(self):
        if self._album_info is None:
            return
        for row in self._track_items:
            active = is_playing(getattr(self, '_appearance_owner', None), getattr(row, '_presentation_key', None))
            if row._title_label.property('contextPlaying') != active:
                row._title_label.setProperty('contextPlaying', active)
                row._title_label.style().unpolish(row._title_label)
                row._title_label.style().polish(row._title_label)
            row.update()

    @pyqtSlot(object)
    def apply_theme(self, theme):
        self._theme = theme
        apply_context_theme(self, theme, 'appearanceAlbum')
        self._refresh_playing()

    def _setup_ui(self) -> None:
        """Setup the album view UI."""
        self.setStyleSheet(f"background-color: {SPOTIFY_BG};")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 24, 32, 24)
        layout.setSpacing(24)

        # Scroll area for content
        scroll = QScrollArea(parent=self)
        self.content_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(f"""
            QScrollArea {{
                background-color: {SPOTIFY_BG};
                border: none;
            }}
        """)

        self._content_widget = QWidget(parent=scroll)
        self._content_layout = QVBoxLayout(self._content_widget)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(24)
        self._content_layout.addStretch()

        scroll.setWidget(self._content_widget)
        layout.addWidget(scroll)

    def set_album(self, album_info: AlbumInfo) -> None:
        """Set the album information and update the UI."""
        tracks = []
        for source in album_info.tracks:
            data = dict(source)
            if not data.get("album"):
                data["album"] = album_info.title
            if not data.get("artist") and not data.get("artists"):
                data["artist"] = album_info.artist
            if not data.get("thumbnail") and not data.get("cover_url"):
                data["thumbnail"] = album_info.cover_url
            tracks.append(data)
        self._album_info = replace(album_info, tracks=tracks)
        self._update_content()

    def _update_content(self) -> None:
        """Update the content based on album info."""
        self._row_timer.stop()
        self._row_cursor = 0
        self._track_items = []
        self._presentation_keys = []
        # Clear existing content; a single owned timer never captures old albums.
        for i in reversed(range(self._content_layout.count() - 1)):
            item = self._content_layout.itemAt(i)
            if item and item.widget():
                widget = item.widget()
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        if not self._album_info:
            return

        # Album header
        header = self._create_album_header()
        self._content_layout.insertWidget(0, header)

        # Action buttons
        actions = self._create_action_buttons()
        self._content_layout.insertWidget(1, actions)

        # Track list
        track_list = self._create_track_list()
        self._content_layout.insertWidget(2, track_list)
        if self._theme is not None:
            if getattr(self, '_appearance_owner', None) is not None:
                prepare_track_keys(self, self._appearance_owner)
            self.apply_theme(self._theme)
        self._insert_row_batch()

    def _create_album_header(self) -> QFrame:
        """Create the album header with cover and info."""
        header = QFrame(parent=self)
        header.setProperty('contextHeader', True)
        header.setStyleSheet(f"background-color: {SPOTIFY_CARD_BG}; border-radius: 8px; padding: 24px;")
        header_layout = QHBoxLayout(header)
        header_layout.setSpacing(24)
        header_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        # Album cover
        self._cover_label = QLabel()
        self._cover_label.setFixedSize(200, 200)
        self._cover_label.setStyleSheet(f"""
            QLabel {{
                background-color: {SPOTIFY_HOVER};
                border-radius: 8px;
            }}
        """)
        self._cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover_label.setText("🎵")
        self._cover_label.setStyleSheet("font-size: 60px;")

        if self._album_info.cover_url:
            self._load_cover(self._album_info.cover_url)

        # Album info
        info_layout = QVBoxLayout()
        info_layout.setSpacing(8)
        info_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        type_label = QLabel("Album", parent=self)
        type_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 14px; font-weight: 600;")

        self._title_label = AccentTitle(self._album_info.title, parent=self)
        self._title_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 48px; font-weight: 700;")
        self._title_label.setWordWrap(False)
        self._title_label.setMinimumHeight(62)
        self._title_label.setToolTip(self._album_info.title)

        self._artist_label = _ArtistLinkLabel(self._album_info.artist, parent=self)
        self._artist_label.activated.connect(self.artist_requested.emit)
        self._artist_label.setToolTip(self._album_info.artist)
        self._artist_label.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 18px; font-weight: 500;")

        # Year and track count
        meta_text = f"{self._album_info.year} • {self._album_info.track_count} songs"
        self._meta_label = QLabel(meta_text, parent=self)
        self._meta_label.setStyleSheet(f"color: {SPOTIFY_SUBTEXT}; font-size: 14px;")

        info_layout.addWidget(type_label)
        info_layout.addWidget(self._title_label)
        info_layout.addWidget(self._artist_label)
        info_layout.addWidget(self._meta_label)
        info_layout.addStretch()

        header_layout.addWidget(self._cover_label)
        header_layout.addLayout(info_layout, 1)

        return header

    def set_artist_navigable(self, enabled: bool) -> None:
        self._artist_label.setProperty("artistNavigable", bool(enabled))
        self._artist_label.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self._artist_label.setToolTip("Открыть исполнителя" if enabled else self._album_info.artist)

    def _create_action_buttons(self) -> QWidget:
        """Create the action buttons panel."""
        actions = QWidget(parent=self)
        actions_layout = QHBoxLayout(actions)
        actions_layout.setSpacing(12)
        actions_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)

        # Play button
        self._play_btn = QPushButton("▶ Play", parent=actions)
        self._play_btn.setFixedSize(130, 48)
        self._play_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {SPOTIFY_GREEN};
                color: {SPOTIFY_TEXT};
                border: none;
                border-radius: 24px;
                font-size: 16px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {SPOTIFY_GREEN_HOVER};
            }}
        """)
        self._play_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._play_btn.clicked.connect(self._on_play_all)

        # Add to playlist button
        self._add_btn = QPushButton("+", parent=actions)
        self._add_btn.setFixedSize(48, 48)
        self._add_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {SPOTIFY_TEXT};
                border: 1px solid {SPOTIFY_BORDER};
                border-radius: 24px;
                font-size: 24px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                border-color: {SPOTIFY_TEXT};
            }}
        """)
        self._add_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._add_btn.setToolTip("Добавить альбом в очередь")
        self._add_btn.setAccessibleName("Добавить альбом в очередь")
        self._add_btn.clicked.connect(self._on_add_all)

        # Back button
        self._back_btn = QPushButton("← Back")
        self._back_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {SPOTIFY_TEXT};
                border: none;
                font-size: 14px;
            }}
            QPushButton:hover {{
                color: {SPOTIFY_SUBTEXT};
            }}
        """)
        self._back_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._back_btn.clicked.connect(self.back_requested.emit)

        actions_layout.addWidget(self._play_btn)
        actions_layout.addWidget(self._add_btn)
        self._next_btn = QPushButton("Следующим", actions)
        self._next_btn.setAccessibleName("Воспроизвести альбом следующим")
        self._next_btn.clicked.connect(lambda: self.play_next_requested.emit(self._album_info.tracks))
        actions_layout.addWidget(self._next_btn)
        for button in (self._play_btn, self._add_btn, self._next_btn):
            button.setEnabled(bool(self._album_info.tracks))
        actions_layout.addStretch()
        actions_layout.addWidget(self._back_btn)

        return actions

    def _create_track_list(self) -> QWidget:
        """Create the track list widget."""
        track_list = QWidget(parent=self)
        track_layout = QVBoxLayout(track_list)
        track_layout.setContentsMargins(0, 8, 0, 8)
        track_layout.setSpacing(0)

        # Header row
        header = QLabel(f"{self._album_info.track_count} songs")
        header.setStyleSheet(f"color: {SPOTIFY_TEXT}; font-size: 24px; font-weight: 700;")
        track_layout.addWidget(header)
        if not self._album_info.tracks:
            hint = QLabel("Для этого альбома пока нет доступных треков.", track_list)
            hint.setWordWrap(True)
            track_layout.addWidget(hint)

        # Track items
        self._rows_layout = track_layout
        return track_list

    @property
    def render_complete(self):
        return self._album_info is None or self._row_cursor == len(self._album_info.tracks)

    def _insert_row_batch(self):
        if self._album_info is None:
            self._row_timer.stop()
            return
        start = time.monotonic()
        inserted = 0
        while self._row_cursor < len(self._album_info.tracks) and inserted < 4:
            i = self._row_cursor
            track_widget = AlbumTrackItemWidget(i + 1, self._album_info.tracks[i])
            track_widget.next_requested.connect(self.track_next_requested.emit)
            track_widget.play_requested.connect(self.track_selected.emit)
            track_widget.add_to_playlist_requested.connect(self.add_track_requested.emit)
            self._rows_layout.addWidget(track_widget)
            self._track_items.append(track_widget)
            owner = getattr(self, '_appearance_owner', None)
            if owner is not None:
                try:
                    key = owner._playlist._track_key(owner._metadata_from_data(track_widget._track_data))
                except (ValueError, TypeError, OSError, RuntimeError):
                    key = None
                track_widget._presentation_key = key
                track_widget._appearance_owner = owner
                self._presentation_keys.append(key)
            if self._theme is not None:
                apply_context_theme(self, self._theme, 'appearanceAlbum',
                                    widgets=[track_widget, *track_widget.findChildren(QWidget)])
            self._row_cursor += 1
            inserted += 1
            if time.monotonic() - start >= .006:
                break
        if self.render_complete:
            self._row_timer.stop()
        elif not self._row_timer.isActive():
            self._row_timer.start()

    def _load_cover(self, url: str) -> None:
        """Load album cover image using CoverLoader singleton to avoid ghost windows."""
        try:
            from utils.cover_loader import CoverLoader
            from ui.widgets import apply_cover

            def on_cover_loaded(pixmap: QPixmap) -> None:
                apply_cover(self._cover_label, pixmap, 200, 8)

            CoverLoader.instance().load_cover(url, on_cover_loaded)
        except Exception as e:
            logger.warning(f"Failed to load album cover: {e}")

    def _on_play_all(self) -> None:
        """Handle play all button click."""
        if self._album_info:
            self.play_all_requested.emit(self._album_info.tracks)

    def _on_add_all(self) -> None:
        """Handle add all button click."""
        if self._album_info:
            self.add_all_requested.emit(self._album_info.tracks)

    def clear(self) -> None:
        """Clear the album view."""
        self._album_info = None
        self._update_content()
