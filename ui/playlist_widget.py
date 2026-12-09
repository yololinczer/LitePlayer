"""Playlist widget for LitePlayer - displays playlist contents and management UI."""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal, QThread, QEvent
from PyQt6.QtGui import QCursor, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from integrations.playlist_manager import Playlist, PlaylistTrack
from ui.widgets import TrackItemWidget, beautify_cached_display_name, clean_track_metadata, _stop_download_threads
from utils.track_identity import track_id as stable_track_id

logger = logging.getLogger(__name__)


class PlaylistItemWidget(QWidget):
    """Widget for displaying a single playlist in the playlist list."""

    clicked = pyqtSignal(int)  # playlist_id
    delete_requested = pyqtSignal(int)  # playlist_id
    rename_requested = pyqtSignal(int, str)  # playlist_id, current_name

    def __init__(self, playlist: Playlist, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._playlist = playlist
        self._download_threads: list[QThread] = []
        self._setup_ui()

    def _setup_ui(self) -> None:
        """Setup the playlist item UI."""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        # Playlist icon/cover
        self._cover_label = QLabel(parent=self)
        self._cover_label.setFixedSize(48, 48)
        self._cover_label.setStyleSheet("""
            QLabel {
                background-color: #2a2a2a;
                border-radius: 8px;
            }
        """)
        self._cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover_label.setText("🎵")
        self._cover_label.setStyleSheet("font-size: 20px;")

        # Playlist info
        info_layout = QVBoxLayout()
        info_layout.setSpacing(2)

        self._name_label = QLabel(self._playlist.name, parent=self)
        self._name_label.setStyleSheet("color: #e8e8e8; font-size: 14px; font-weight: 500;")
        self._name_label.setWordWrap(True)

        self._track_count_label = QLabel("0 tracks", parent=self)
        self._track_count_label.setStyleSheet("color: #8a8a8a; font-size: 12px;")

        info_layout.addWidget(self._name_label)
        info_layout.addWidget(self._track_count_label)

        self._rename_btn = QPushButton("✎", parent=self)
        self._rename_btn.setFixedSize(24, 24)
        self._rename_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._rename_btn.setStyleSheet("QPushButton { background: transparent; color: #8a8a8a; border: none; font-size: 18px; } QPushButton:hover { color: #3ddc84; }")
        self._rename_btn.setAccessibleName(f"Переименовать плейлист {self._playlist.name}")
        self._rename_btn.setToolTip("Переименовать плейлист")
        self._rename_btn.clicked.connect(
            lambda: self.rename_requested.emit(self._playlist.id, self._playlist.name))

        # Delete button
        self._delete_btn = QPushButton("×", parent=self)
        self._delete_btn.setFixedSize(24, 24)
        self._delete_btn.setStyleSheet("""
            QPushButton {
                background-color: transparent;
                color: #8a8a8a;
                border: none;
                font-size: 18px;
                font-weight: bold;
            }
            QPushButton:hover {
                color: #ff6b6b;
            }
        """)
        self._delete_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._delete_btn.setAccessibleName(f"Удалить плейлист {self._playlist.name}")
        self._delete_btn.setToolTip("Удалить плейлист после подтверждения")
        self._delete_btn.clicked.connect(lambda: self.delete_requested.emit(self._playlist.id))

        layout.addWidget(self._cover_label)
        layout.addLayout(info_layout, 1)
        layout.addWidget(self._rename_btn)
        layout.addWidget(self._delete_btn)

        # Make the whole widget clickable
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.mousePressEvent = self._on_click

    def _on_click(self, event) -> None:
        """Handle click on the playlist item."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._playlist.id)

    def update_track_count(self, count: int) -> None:
        """Update the track count label."""
        self._track_count = count
        self._track_count_label.setText(f"{count} track{'s' if count != 1 else ''}")

    def update_name(self, new_name: str) -> None:
        """Update the playlist name."""
        self._name_label.setText(new_name)

    def cleanup(self) -> None:
        """Clean up download threads to prevent memory leaks."""
        _stop_download_threads(self, 1000)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self.cleanup()
        return super().event(event)

    def deleteLater(self) -> None:
        """Override deleteLater to ensure cleanup."""
        self.cleanup()
        super().deleteLater()


class PlaylistPage(QWidget):
    """Full page for displaying and managing a specific playlist."""

    play_all_requested = pyqtSignal(list)  # list of track_data
    shuffle_requested = pyqtSignal(list)  # list of track_data
    add_all_to_queue_requested = pyqtSignal(list)
    play_next_requested = pyqtSignal(list)
    track_selected = pyqtSignal(dict)  # track_data
    track_queue_requested = pyqtSignal(dict)
    track_next_requested = pyqtSignal(dict)
    favorite_requested = pyqtSignal(dict, object)  # track_data, row widget
    add_to_playlist_requested = pyqtSignal(dict)
    back_requested = pyqtSignal()

    def __init__(self, playlist: Playlist, user_playlist_manager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._playlist = playlist
        self._user_playlist_manager = user_playlist_manager
        self._tracks: list[PlaylistTrack] = []
        self._setup_ui()
        self._load_tracks()

    def _setup_ui(self) -> None:
        """Setup the playlist page UI."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(16)

        # Header section
        header_layout = QHBoxLayout()
        header_layout.setSpacing(20)

        # Back button
        self._back_btn = QPushButton("← Back")
        self._back_btn.setStyleSheet("""
            QPushButton {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-size: 13px;
            }
            QPushButton:hover {
                background-color: #3a3a3a;
            }
        """)
        self._back_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._back_btn.clicked.connect(self.back_requested.emit)

        # Playlist cover (collage or default)
        self._cover_label = QLabel(parent=self)
        self._cover_label.setFixedSize(200, 200)
        self._cover_label.setStyleSheet("""
            QLabel {
                background-color: #2a2a2a;
                border-radius: 12px;
            }
        """)
        self._cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cover_label.setText("🎵")
        self._cover_label.setStyleSheet("font-size: 60px;")

        # Playlist info
        info_layout = QVBoxLayout()
        info_layout.setSpacing(8)

        self._title_label = QLabel(self._playlist.name, parent=self)
        self._title_label.setStyleSheet("color: #e8e8e8; font-size: 28px; font-weight: 600;")
        self._title_label.setWordWrap(True)

        self._track_count_label = QLabel("0 tracks", parent=self)
        self._track_count_label.setStyleSheet("color: #8a8a8a; font-size: 14px;")

        # Action buttons
        actions_layout = QHBoxLayout()
        actions_layout.setSpacing(10)

        self._play_all_btn = QPushButton("▶ Play All")
        self._play_all_btn.setStyleSheet("""
            QPushButton {
                background-color: #3ddc84;
                color: #141414;
                border: none;
                border-radius: 6px;
                padding: 10px 20px;
                font-size: 14px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #55e89c;
            }
        """)
        self._play_all_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._play_all_btn.clicked.connect(self._on_play_all)

        self._shuffle_btn = QPushButton("🔀 Shuffle")
        self._shuffle_btn.setStyleSheet("""
            QPushButton {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: none;
                border-radius: 6px;
                padding: 10px 20px;
                font-size: 14px;
            }
            QPushButton:hover {
                background-color: #3a3a3a;
            }
        """)
        self._shuffle_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._shuffle_btn.clicked.connect(self._on_shuffle)

        self._add_all_btn = QPushButton("+ В очередь")
        self._add_all_btn.setStyleSheet(self._shuffle_btn.styleSheet())
        self._add_all_btn.setAccessibleName("Добавить весь плейлист в очередь")
        self._add_all_btn.setToolTip("Добавить треки плейлиста в конец очереди")
        self._add_all_btn.clicked.connect(lambda: self.add_all_to_queue_requested.emit(self._all_track_data()))
        self._next_all_btn = QPushButton("Следующими")
        self._next_all_btn.setStyleSheet(self._shuffle_btn.styleSheet())
        self._next_all_btn.setAccessibleName("Поставить плейлист следующим")
        self._next_all_btn.setToolTip("Поставить все треки плейлиста следующими в текущем порядке")
        self._next_all_btn.clicked.connect(lambda: self.play_next_requested.emit(self._all_track_data()))

        actions_layout.addWidget(self._play_all_btn)
        actions_layout.addWidget(self._shuffle_btn)
        batch_layout = QHBoxLayout()
        batch_layout.setSpacing(10)
        batch_layout.addWidget(self._add_all_btn)
        batch_layout.addWidget(self._next_all_btn)

        info_layout.addWidget(self._title_label)
        info_layout.addWidget(self._track_count_label)
        info_layout.addLayout(actions_layout)
        info_layout.addLayout(batch_layout)
        info_layout.addStretch()

        header_layout.addWidget(self._back_btn)
        header_layout.addWidget(self._cover_label)
        header_layout.addLayout(info_layout, 1)

        layout.addLayout(header_layout)

        # Tracks list
        self._tracks_list = QListWidget(parent=self)
        self._tracks_list.setStyleSheet("""
            QListWidget {
                background-color: #1e1e1e;
                border: none;
                border-radius: 8px;
            }
            QListWidget::item {
                padding: 8px;
            }
        """)
        self._tracks_list.itemDoubleClicked.connect(self._on_track_double_clicked)
        self._tracks_list.installEventFilter(self)

        layout.addWidget(self._tracks_list)

    def _load_tracks(self) -> None:
        """Load tracks for this playlist."""
        self._tracks = self._user_playlist_manager.get_playlist_tracks(self._playlist.id)
        self._update_track_count()
        self._populate_tracks_list()

    def _update_track_count(self) -> None:
        """Update the track count display."""
        count = len(self._tracks)
        self._track_count_label.setText(f"{count} track{'s' if count != 1 else ''}")
        for button in (self._play_all_btn, self._shuffle_btn, self._add_all_btn, self._next_all_btn):
            button.setEnabled(bool(count))

    def _populate_tracks_list(self) -> None:
        """Populate the tracks list with playlist tracks."""
        self._tracks_list.clear()
        favorite_ids = self._user_playlist_manager.favorite_ids()

        for track in self._tracks:
            # Convert PlaylistTrack to track data format
            track_data = self._track_data(track)

            # Format duration from milliseconds to MM:SS
            duration_str = ""
            if track.duration:
                seconds = track.duration // 1000
                duration_str = f"{seconds // 60:02d}:{seconds % 60:02d}"

            track_widget = TrackItemWidget(
                title=track.title,
                artist=track.artist,
                album="",
                duration=duration_str,
                thumbnail=track.thumbnail,
                is_favorite=stable_track_id(track_data) in favorite_ids,
            )
            track_widget.play_clicked.connect(lambda t=track_data: self.track_selected.emit(t))
            track_widget.fav_clicked.connect(
                lambda t=track_data, w=track_widget: self.favorite_requested.emit(t, w))
            track_widget.add_to_playlist_requested.connect(
                lambda t=track_data: self.add_to_playlist_requested.emit(t))
            track_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            track_widget.customContextMenuRequested.connect(
                lambda point, row_id=track.id, widget=track_widget:
                self._show_track_menu(row_id, widget.mapToGlobal(point)))

            item = QListWidgetItem()
            item.setSizeHint(track_widget.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, track_data)
            item.setData(Qt.ItemDataRole.UserRole + 1, track.id)
            self._tracks_list.addItem(item)
            self._tracks_list.setItemWidget(item, track_widget)

    def refresh_favorite_states(self) -> None:
        favorite_ids = self._user_playlist_manager.favorite_ids()
        for index in range(self._tracks_list.count()):
            item = self._tracks_list.item(index)
            track = item.data(Qt.ItemDataRole.UserRole)
            row = self._tracks_list.itemWidget(item)
            if track and row:
                row.set_favorite(stable_track_id(track) in favorite_ids)

    def _on_play_all(self) -> None:
        """Handle play all button click."""
        self.play_all_requested.emit(self._all_track_data())

    def _on_shuffle(self) -> None:
        """Handle shuffle button click."""
        import random
        tracks_data = self._all_track_data()
        random.shuffle(tracks_data)
        self.shuffle_requested.emit(tracks_data)

    @staticmethod
    def _track_data(track: PlaylistTrack) -> dict:
        return {"video_id": track.video_id, "track_id": track.track_id,
                "title": track.title, "artist": track.artist,
                "thumbnail": track.thumbnail, "duration": track.duration,
                "stream_url": track.stream_url}

    def _all_track_data(self) -> list[dict]:
        return [self._track_data(track) for track in self._tracks]

    def _row_for_id(self, row_id: int) -> int:
        return next((i for i, track in enumerate(self._tracks) if track.id == row_id), -1)

    def _select_row_id(self, row_id: int) -> None:
        row = self._row_for_id(row_id)
        if row >= 0:
            self._tracks_list.setCurrentRow(row)

    def _remove_track(self, row_id: int) -> bool:
        row = self._row_for_id(row_id)
        if row < 0:
            return False
        if not self._user_playlist_manager.remove_track_from_playlist(self._playlist.id, row_id):
            return False
        logger.info("Playlist row removed playlist_id=%s row_id=%s index=%s", self._playlist.id, row_id, row)
        self._load_tracks()
        if self._tracks:
            self._tracks_list.setCurrentRow(min(row, len(self._tracks) - 1))
        return True

    def _move_track(self, row_id: int, direction: int) -> bool:
        row = self._row_for_id(row_id)
        target = row + direction
        if row < 0 or not 0 <= target < len(self._tracks):
            return False
        new_order = [track.id for track in self._tracks]
        new_order[row], new_order[target] = new_order[target], new_order[row]
        if not self._user_playlist_manager.reorder_playlist_tracks(self._playlist.id, new_order):
            return False
        logger.info("Playlist row moved playlist_id=%s row_id=%s from=%s to=%s",
                    self._playlist.id, row_id, row, target)
        self._load_tracks()
        self._select_row_id(row_id)
        return True

    def _track_menu(self, row_id: int) -> QMenu:
        menu = QMenu(self)
        row = self._row_for_id(row_id)
        if row < 0:
            return menu
        def current_data():
            index = self._row_for_id(row_id)
            return self._track_data(self._tracks[index]) if index >= 0 else None
        def emit_current(signal):
            data = current_data()
            if data is not None:
                signal.emit(data)
        for title, signal in (("Воспроизвести", self.track_selected),
                              ("Следующим", self.track_next_requested),
                              ("В очередь", self.track_queue_requested),
                              ("В плейлист", self.add_to_playlist_requested)):
            action = menu.addAction(title)
            action.triggered.connect(lambda _checked=False, output=signal: emit_current(output))
        favorite = menu.addAction("Избранное")
        def toggle_favorite():
            index = self._row_for_id(row_id)
            if index >= 0:
                item = self._tracks_list.item(index)
                widget = self._tracks_list.itemWidget(item)
                if widget is not None:
                    widget.fav_clicked.emit()
        favorite.triggered.connect(toggle_favorite)
        menu.addSeparator()
        up = menu.addAction("Выше")
        down = menu.addAction("Ниже")
        up.setEnabled(row > 0)
        down.setEnabled(row < len(self._tracks) - 1)
        up.triggered.connect(lambda: self._move_track(row_id, -1))
        down.triggered.connect(lambda: self._move_track(row_id, 1))
        remove = menu.addAction("Удалить из плейлиста")
        remove.triggered.connect(lambda: self._remove_track(row_id))
        return menu

    def _show_track_menu(self, row_id: int, global_pos) -> None:
        menu = self._track_menu(row_id)
        try:
            menu.exec(global_pos)
        finally:
            menu.deleteLater()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._tracks_list and event.type() == QEvent.Type.KeyPress:
            row = self._tracks_list.currentRow()
            if 0 <= row < len(self._tracks):
                track = self._tracks[row]
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.track_selected.emit(self._track_data(track))
                    return True
                if event.key() == Qt.Key.Key_Delete:
                    self._remove_track(track.id)
                    return True
                if event.key() == Qt.Key.Key_Menu or (event.key() == Qt.Key.Key_F10 and
                        event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                    item = self._tracks_list.item(row)
                    center = self._tracks_list.visualItemRect(item).center()
                    self._show_track_menu(track.id, self._tracks_list.viewport().mapToGlobal(center))
                    return True
                if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                    if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                        self._move_track(track.id, -1 if event.key() == Qt.Key.Key_Up else 1)
                        return True
        return super().eventFilter(watched, event)

    def _on_track_double_clicked(self, item: QListWidgetItem) -> None:
        """Handle double click on a track."""
        track_data = item.data(Qt.ItemDataRole.UserRole)
        self.track_selected.emit(track_data)

    def refresh(self) -> None:
        """Refresh the playlist contents."""
        self._load_tracks()


class PlaylistListWidget(QWidget):
    """Widget for displaying the list of all playlists."""

    playlist_selected = pyqtSignal(int)  # playlist_id
    create_playlist_requested = pyqtSignal()

    def __init__(self, user_playlist_manager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._user_playlist_manager = user_playlist_manager
        self._playlist_widgets: dict[int, PlaylistItemWidget] = {}
        self._setup_ui()
        self._load_playlists()

        # Connect signals
        self._user_playlist_manager.playlists_changed.connect(self._load_playlists)
        self._user_playlist_manager.track_added.connect(
            lambda playlist_id, _row_id: self._change_track_count(playlist_id, 1))
        self._user_playlist_manager.track_removed.connect(
            lambda playlist_id, _row_id: self._change_track_count(playlist_id, -1))

    def _change_track_count(self, playlist_id: int, delta: int) -> None:
        widget = self._playlist_widgets.get(playlist_id)
        if widget is not None:
            widget.update_track_count(max(0, widget._track_count + delta))

    def _setup_ui(self) -> None:
        """Setup the playlist list UI."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header
        header = QFrame(parent=self)
        header.setStyleSheet("background-color: #1e1e1e;")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 12, 16, 12)
        header_layout.setSpacing(10)

        title = QLabel("My Playlists", parent=header)
        title.setStyleSheet("color: #e8e8e8; font-size: 16px; font-weight: 600;")

        self._create_btn = QPushButton("+ New Playlist", parent=header)
        self._create_btn.setStyleSheet("""
            QPushButton {
                background-color: #3ddc84;
                color: #141414;
                border: none;
                border-radius: 6px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #55e89c;
            }
        """)
        self._create_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._create_btn.clicked.connect(self.create_playlist_requested.emit)

        header_layout.addWidget(title)
        header_layout.addStretch()
        header_layout.addWidget(self._create_btn)

        layout.addWidget(header)

        # Scroll area for playlist items
        scroll = QScrollArea(parent=self)
        self._scroll_area = scroll
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("""
            QScrollArea {
                background-color: #141414;
                border: none;
            }
        """)

        self._playlists_container = QWidget(parent=scroll)
        self._playlists_layout = QVBoxLayout(self._playlists_container)
        self._playlists_layout.setContentsMargins(8, 8, 8, 8)
        self._playlists_layout.setSpacing(4)
        self._empty_label = QLabel('Плейлистов пока нет. Нажмите «Новый плейлист», чтобы создать первый.', self._playlists_container)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet('color: #b3b3b3; padding: 16px;')
        self._playlists_layout.addWidget(self._empty_label)
        self._playlists_layout.addStretch()

        scroll.setWidget(self._playlists_container)
        layout.addWidget(scroll)

    def _load_playlists(self) -> None:
        """Load and display all playlists."""
        # Clear existing widgets
        for widget in self._playlist_widgets.values():
            widget.deleteLater()
        self._playlist_widgets.clear()

        playlists = self._user_playlist_manager.get_all_playlists()
        self._empty_label.setVisible(not playlists)

        for playlist in playlists:
            playlist_widget = PlaylistItemWidget(playlist)
            playlist_widget.clicked.connect(self.playlist_selected.emit)
            playlist_widget.delete_requested.connect(self._on_delete_playlist)
            playlist_widget.rename_requested.connect(self._on_rename_playlist)

            # Update track count
            tracks = self._user_playlist_manager.get_playlist_tracks(playlist.id)
            playlist_widget.update_track_count(len(tracks))

            # Insert before the stretch
            self._playlists_layout.insertWidget(
                self._playlists_layout.count() - 1,
                playlist_widget
            )
            self._playlist_widgets[playlist.id] = playlist_widget

    def _on_delete_playlist(self, playlist_id: int) -> None:
        """Handle playlist deletion request."""
        widget = self._playlist_widgets.get(playlist_id)
        if widget is None:
            return
        name = widget._playlist.name
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Удалить плейлист")
        dialog.setText(f"Удалить плейлист «{name}»?")
        dialog.setInformativeText("Треки останутся в библиотеке и на диске.")
        delete_button = dialog.addButton("Удалить", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel_button)
        dialog.exec()
        if dialog.clickedButton() is delete_button:
            logger.info("Playlist delete confirmed playlist_id=%s", playlist_id)
            self._user_playlist_manager.delete_playlist(playlist_id)

    def _on_rename_playlist(self, playlist_id: int, current_name: str) -> None:
        """Handle playlist rename request."""
        from PyQt6.QtWidgets import QInputDialog

        new_name, ok = QInputDialog.getText(
            self,
            "Rename Playlist",
            "Enter new playlist name:",
            text=current_name
        )
        if ok and new_name.strip():
            self._user_playlist_manager.rename_playlist(playlist_id, new_name.strip())

    def refresh(self) -> None:
        """Refresh the playlist list."""
        self._load_playlists()
