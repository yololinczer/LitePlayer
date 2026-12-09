"""
ui/artist_view.py

Страница детального просмотра артиста.

  - Шапка: Круглый аватар артиста (180x180px, скругление border-radius 90px), имя артиста (34px bold), подпись "Artist", кнопка "Play Radio / Popular" (#22c55e).
  - Секция "Популярные треки": Таблица или список 5 лучших треков. Двойной клик — эмитит сигнал play_song(track_dict).
  - Секция "Альбомы и синглы": Горизонтальная прокручиваемая область (QScrollArea) или сетка с карточками альбомов артиста. Клик по карточке альбома эмитит сигнал open_album(album_id, album_data).
"""

from typing import Any, List, Optional

from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QPixmap, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QWidget, QLabel, QVBoxLayout, QHBoxLayout, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QScrollArea, QFrame, QSizePolicy, QMenu,
)

from utils.cover_loader import CoverLoader
from ui.spotify_search_widget import get_item_attr, AlbumCard
from ui.album_view import _round_pixmap, _format_duration
from ui.appearance.context import AccentTitle, apply_context_theme, prepare_track_keys, ArtistTrackDelegate


class ArtistViewWidget(QWidget):
    """
    Детальная страница артиста.

    Сигналы для main_window.py:
      play_song(dict)        - проиграть конкретный трек (двойной клик по строке)
      open_album(str, dict)  - открыть страницу альбома (клик по карточке альбома)
    """

    next_song = pyqtSignal(dict)
    add_song = pyqtSignal(dict)
    play_song = pyqtSignal(dict)
    open_album = pyqtSignal(str, dict)

    def __init__(self, artist_data: Any, top_tracks: List[Any], albums: List[Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._artist_data = artist_data
        self._top_tracks = top_tracks[:10]
        self._albums = albums[:20]
        self._theme = None
        self._build_ui()
        self._load_avatar()
        self._populate_tracks()
        self._populate_albums()

    def bind_appearance(self, owner):
        self._appearance_owner = owner
        prepare_track_keys(self, owner)
        self.track_table.setItemDelegate(ArtistTrackDelegate(self, owner))
        self.track_table.setMouseTracking(True)
        owner._appearance.themeChanged.connect(self.apply_theme)
        owner._engine.playback_state_changed.connect(self._refresh_playing)
        owner._queue_model.dataChanged.connect(self._refresh_playing)
        owner._queue_model.modelReset.connect(self._refresh_playing)
        self.apply_theme(owner._appearance.theme)

    @pyqtSlot()
    def _refresh_playing(self):
        self.track_table.viewport().update()

    @pyqtSlot(object)
    def apply_theme(self, theme):
        self._theme = theme
        apply_context_theme(self, theme, 'appearanceArtist')

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.setStyleSheet("background-color: #121212;")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.content_scroll = QScrollArea(self)
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setStyleSheet("QScrollArea { border: none; }")
        content = QWidget(self.content_scroll)
        root = QVBoxLayout(content)
        self.content_scroll.setWidget(content)
        outer.addWidget(self.content_scroll)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(20)

        # --- Header ---
        header = QHBoxLayout()
        header.setSpacing(20)

        self.avatar_label = QLabel()
        self.avatar_label.setFixedSize(180, 180)
        self.avatar_label.setScaledContents(True)
        header.addWidget(self.avatar_label)

        meta_layout = QVBoxLayout()
        meta_layout.addStretch(1)

        kicker_label = QLabel("Artist", parent=self)
        kicker_label.setStyleSheet("color: #a0a0a0; font-size: 13px; font-weight: 700; letter-spacing: 1px;")
        meta_layout.addWidget(kicker_label)

        title = get_item_attr(self._artist_data, "name", get_item_attr(self._artist_data, "title", "Unknown Artist"))
        title_label = AccentTitle(str(title), parent=self)
        title_label.setStyleSheet("color: #ffffff; font-size: 34px; font-weight: 800;")
        title_label.setWordWrap(False)
        title_label.setMinimumHeight(46)
        title_label.setToolTip(str(title))
        meta_layout.addWidget(title_label)

        meta_layout.addStretch(2)
        header.addLayout(meta_layout, stretch=1)
        root.addLayout(header)

        # --- Button ---
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)

        self.play_radio_btn = QPushButton("▶  Популярный трек", parent=self)
        self.play_radio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_radio_btn.setFixedHeight(44)
        self.play_radio_btn.setStyleSheet("""
            QPushButton {
                background-color: #22c55e;
                color: #0a0a0a;
                font-size: 14px;
                font-weight: 700;
                border-radius: 22px;
                padding: 0 26px;
            }
            QPushButton:hover { background-color: #2fdb6e; }
            QPushButton:pressed { background-color: #1ba852; }
        """)
        self.play_radio_btn.clicked.connect(self._on_play_radio)
        self.play_radio_btn.setAccessibleName("Воспроизвести популярный трек")
        self.play_radio_btn.setEnabled(bool(self._top_tracks))
        btn_row.addWidget(self.play_radio_btn)
        self.add_track_btn = QPushButton("В очередь", self)
        self.add_track_btn.setAccessibleName("Добавить выбранный трек в очередь")
        self.add_track_btn.setEnabled(bool(self._top_tracks))
        self.add_track_btn.clicked.connect(self._add_selected_track)
        btn_row.addWidget(self.add_track_btn)
        self.next_track_btn = QPushButton("Следующим", self)
        self.next_track_btn.setAccessibleName("Воспроизвести выбранный трек следующим")
        self.next_track_btn.setEnabled(bool(self._top_tracks))
        self.next_track_btn.clicked.connect(self._next_selected_track)
        btn_row.addWidget(self.next_track_btn)

        btn_row.addStretch(1)
        root.addLayout(btn_row)

        # --- Popular Tracks Section ---
        tracks_header = QLabel("Popular Tracks", parent=self)
        tracks_header.setStyleSheet("color: #ffffff; font-size: 20px; font-weight: 700;")
        root.addWidget(tracks_header)

        self.track_table = QTableWidget(0, 2, parent=self)
        self.track_table.setMinimumHeight(220)
        self.track_table.setHorizontalHeaderLabels(["Title", "Duration"])
        self.track_table.verticalHeader().setVisible(False)
        self.track_table.setShowGrid(False)
        self.track_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.track_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.track_table.setStyleSheet("""
            QTableWidget {
                background-color: transparent;
                color: #e0e0e0;
                border: none;
                font-size: 14px;
            }
            QHeaderView::section {
                background-color: transparent;
                color: #909090;
                border: none;
                border-bottom: 1px solid #2a2a2a;
                padding: 6px;
                font-size: 12px;
            }
            QTableWidget::item { padding: 6px; }
            QTableWidget::item:selected { background-color: #2a2a2a; }
        """)

        header_view = self.track_table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

        self.track_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.track_table.customContextMenuRequested.connect(self._track_context_menu)
        self.track_table.setAccessibleName("Популярные треки артиста")
        self.track_table.activated.connect(lambda index: self._on_track_double_clicked(index.row(), index.column()))
        root.addWidget(self.track_table)
        if not self._top_tracks:
            hint = QLabel("У этого исполнителя пока нет доступных треков.", content)
            hint.setWordWrap(True)
            root.addWidget(hint)

        # --- Albums Section ---
        albums_header = QLabel("Albums and Singles", parent=self)
        albums_header.setStyleSheet("color: #ffffff; font-size: 20px; font-weight: 700;")
        root.addWidget(albums_header)

        # Scroll area for albums
        scroll_area = QScrollArea(parent=self)
        scroll_area.setMinimumHeight(284)
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        albums_container = QWidget(parent=scroll_area)
        self.albums_layout = QHBoxLayout(albums_container)
        self.albums_layout.setContentsMargins(0, 0, 0, 0)
        self.albums_layout.setSpacing(16)
        self.albums_layout.addStretch()

        scroll_area.setWidget(albums_container)
        root.addWidget(scroll_area, stretch=1)

    # ------------------------------------------------------------------
    def _load_avatar(self) -> None:
        thumbnails = get_item_attr(self._artist_data, "thumbnails", [])
        url = ""
        if isinstance(thumbnails, list) and thumbnails:
            url = get_item_attr(thumbnails[-1], "url", "")
        if not url:
            url = get_item_attr(self._artist_data, "thumbnail", "")

        CoverLoader.instance().load_cover(url, self._on_avatar_loaded)

    def _on_avatar_loaded(self, pixmap: QPixmap) -> None:
        scaled = pixmap.scaled(
            180, 180,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.avatar_label.setPixmap(_round_pixmap(scaled, 90))

    def _populate_tracks(self) -> None:
        # The API adapter and constructor bound this list to ten tracks.
        tracks_to_show = self._top_tracks
        self.track_table.setRowCount(len(tracks_to_show))
        for row, track in enumerate(tracks_to_show):
            title = get_item_attr(track, "title", get_item_attr(track, "name", "Unknown"))
            self.track_table.setItem(row, 0, QTableWidgetItem(str(title)))

            duration = get_item_attr(track, "duration_seconds", get_item_attr(track, "duration", ""))
            if not duration and get_item_attr(track, "duration_ms", 0):
                duration = get_item_attr(track, "duration_ms", 0) / 1000
            self.track_table.setItem(row, 1, QTableWidgetItem(_format_duration(duration)))

            self.track_table.setRowHeight(row, 40)
        if tracks_to_show:
            self.track_table.selectRow(0)

    def _populate_albums(self) -> None:
        # Clear existing album widgets (except stretch)
        while self.albums_layout.count() > 1:
            item = self.albums_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Add album cards
        for album in self._albums:
            album_card = self._create_album_card(album)
            self.albums_layout.insertWidget(self.albums_layout.count() - 1, album_card)

    def _create_album_card(self, album: Any) -> QWidget:
        data = dict(self._to_album_dict(album))
        card = AlbumCard.from_dict(data, parent=self)
        card.album_selected.connect(lambda _data, release=album: self._on_album_clicked(release))
        return card

    # ------------------------------------------------------------------
    def _on_play_radio(self) -> None:
        """Play top tracks as radio."""
        if self._top_tracks:
            # Convert tracks to dict format and emit play_album signal (or play first track)
            tracks_dict = [self._to_track_dict(t) for t in self._top_tracks]
            # For now, just play the first track
            if tracks_dict:
                self.play_song.emit(tracks_dict[0])

    def _next_selected_track(self):
        row = self.track_table.currentRow()
        if 0 <= row < len(self._top_tracks):
            self.next_song.emit(self._to_track_dict(self._top_tracks[row]))

    def track_menu(self, row):
        menu = QMenu(self)
        if not 0 <= row < len(self._top_tracks):
            return menu
        data = self._to_track_dict(self._top_tracks[row])
        for text, output in (("Воспроизвести", self.play_song), ("Следующим", self.next_song), ("В очередь", self.add_song)):
            menu.addAction(text).triggered.connect(lambda checked=False, signal=output: signal.emit(data))
        return menu

    def _track_context_menu(self, point):
        row = self.track_table.indexAt(point).row()
        menu = self.track_menu(row)
        try:
            menu.exec(self.track_table.viewport().mapToGlobal(point))
        finally:
            menu.deleteLater()

    def _add_selected_track(self):
        row = self.track_table.currentRow()
        if 0 <= row < len(self._top_tracks):
            self.add_song.emit(self._to_track_dict(self._top_tracks[row]))

    def _on_track_double_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._top_tracks):
            self.play_song.emit(self._to_track_dict(self._top_tracks[row]))

    def _on_album_clicked(self, album: Any) -> None:
        """Handle album card click."""
        # Get browse_id with multiple fallback options
        album_id = (
            str(get_item_attr(album, "browseId", "")) or 
            str(get_item_attr(album, "browse_id", "")) or 
            str(get_item_attr(album, "audioPlaylistId", "")) or 
            str(get_item_attr(album, "id", ""))
        )
        
        # Create proper album data dict with all possible ID fields
        album_dict = self._to_album_dict(album)
        album_dict["browse_id"] = album_id
        album_dict["browseId"] = album_id
        album_dict["audioPlaylistId"] = album_id
        
        self.open_album.emit(album_id, album_dict)

    def _to_album_dict(self, album: Any) -> dict:
        if isinstance(album, dict):
            return album
        keys = ("id", "browseId", "title", "name", "artist", "year",
                "thumbnails", "thumbnail", "type")
        return {k: get_item_attr(album, k, None) for k in keys}

    @staticmethod
    def _to_track_dict(track: Any) -> dict:
        if isinstance(track, dict):
            return track
        keys = ("id", "video_id", "videoId", "track_id", "browseId", "title", "name", "artists", "artist",
                "duration", "duration_seconds", "thumbnails", "thumbnail")
        return {k: get_item_attr(track, k, None) for k in keys}
