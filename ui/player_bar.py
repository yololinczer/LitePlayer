"""Player control bar for LitePlayer."""

from __future__ import annotations

from functools import partial

from PyQt6.sip import isdeleted
from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QAbstractSlider,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ui.widgets import AlbumArtLabel, parse_track_display_info
from ui.elided_label import ElidedLabel
from ui.cover_utils import extract_cover_url
from utils.cover_loader import CoverLoader
from ui.appearance.player import PlayerSlider, TransportButton, build_player_stylesheet


class PlayerBar(QWidget):
    """Bottom player control bar with playback controls."""

    play_clicked = pyqtSignal()
    pause_clicked = pyqtSignal()
    cancel_clicked = pyqtSignal()
    retry_clicked = pyqtSignal()
    skip_clicked = pyqtSignal()
    next_clicked = pyqtSignal()
    prev_clicked = pyqtSignal()
    seek_changed = pyqtSignal(int)
    volume_changed = pyqtSignal(int)
    mute_toggled = pyqtSignal()
    favorite_toggled = pyqtSignal()
    shuffle_toggled = pyqtSignal(bool)
    repeat_clicked = pyqtSignal()
    show_queue_requested = pyqtSignal()
    open_artist_requested = pyqtSignal()
    open_album_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("bottomBar", True)
        self.setObjectName("appearancePlayerBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._is_playing = False
        self.playback_state = "IDLE"
        self.setFixedHeight(92)

        self._muted = False
        self._current_navigation_available = False
        self._current_cover_url = ""  # Track current cover URL to prevent race conditions

        self._setup_ui()
        for control, name in (
            (self._play_btn, "Воспроизвести или приостановить"),
            (self._prev_btn, "Предыдущий трек"), (self._next_btn, "Следующий трек"),
            (self._shuffle_btn, "Перемешивание"), (self._repeat_btn, "Повтор"),
            (self._fav_btn, "Избранное"), (self._mute_btn, "Отключение звука"),
            (self._volume, "Громкость"), (self._progress, "Позиция воспроизведения"),
        ):
            control.setAccessibleName(name)
        self.set_playing(False)
        appearance = getattr(parent, "_appearance", None)
        if appearance is not None:
            appearance.themeChanged.connect(self.apply_theme)
            self.apply_theme(appearance.theme)

    def apply_theme(self, theme) -> None:
        """Presentation only: no state setters, cover requests or control signals."""
        stylesheet = build_player_stylesheet(theme)
        if self.styleSheet() != stylesheet:
            self.setStyleSheet(stylesheet)
        for button in (self._play_btn, self._prev_btn, self._next_btn, self._shuffle_btn,
                       self._repeat_btn, self._fav_btn, self._mute_btn,
                       self.retry_button, self.skip_button):
            button.apply_theme(theme)
        self._progress.apply_theme(theme)
        self._volume.apply_theme(theme)

    def _setup_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(8)

        # Left side: cover, track info, favorite button
        left_box = QWidget(parent=self)
        left_box.setMinimumWidth(240)
        left_layout = QHBoxLayout(left_box)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(12)

        self._cover = AlbumArtLabel(radius=8, placeholder="🎵", parent=left_box)
        self._cover.setFixedSize(56, 56)
        self._cover.setProperty("miniCover", True)

        track_info = QVBoxLayout()
        track_info.setSpacing(2)
        track_info.setContentsMargins(0, 4, 0, 4)
        self._title = ElidedLabel("No track", parent=left_box)
        self._title.setProperty("barTitle", True)
        self._artist = ElidedLabel("-", parent=left_box)
        self._artist.setProperty("barArtist", True)
        self._source_label = ElidedLabel("", parent=left_box)
        self._source_label.setProperty("barArtist", True)
        self._source_label.hide()
        track_info.addWidget(self._title)
        track_info.addWidget(self._artist)
        self.source_selector = QPushButton('Источник', left_box)
        self.source_selector.setAccessibleName('Изменить источник текущей записи')
        self.source_selector.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.source_selector.setFlat(True)
        self.source_selector.setMaximumHeight(22)
        self.source_selector.setStyleSheet('QPushButton { padding: 0px 3px; text-align: left; }')
        source_row = QHBoxLayout()
        source_row.setContentsMargins(0, 0, 0, 0)
        source_row.setSpacing(4)
        source_row.addWidget(self._source_label, 1)
        source_row.addWidget(self.source_selector)
        track_info.addLayout(source_row)
        for label in (self._cover, self._title, self._artist):
            label.installEventFilter(self)

        self._fav_btn = TransportButton("🤍", parent=left_box, asset="favorite")
        self._fav_btn.setProperty("control", True)
        self._fav_btn.setFixedSize(32, 32)
        self._fav_btn.setToolTip("Add to favorites")
        self._fav_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._fav_btn.clicked.connect(self.favorite_toggled.emit)

        self._context_btn = QPushButton("⋯", parent=left_box)
        self._context_btn.setProperty("appearanceRole", "transport")
        self._context_btn.setFixedSize(28, 32)
        self._context_btn.setAccessibleName("Действия с текущим треком")
        self._context_btn.setToolTip("Действия с текущим треком")
        self._context_menu = QMenu(self._context_btn)
        self._show_queue_action = self._context_menu.addAction("Показать в очереди")
        self._open_artist_action = self._context_menu.addAction("Открыть исполнителя")
        self._open_album_action = self._context_menu.addAction("Открыть альбом")
        self._show_queue_action.triggered.connect(self.show_queue_requested.emit)
        self._open_artist_action.triggered.connect(self.open_artist_requested.emit)
        self._open_album_action.triggered.connect(self.open_album_requested.emit)
        self._context_btn.setMenu(self._context_menu)
        self.set_current_navigation(False, artist=False, album=False, source="")

        left_layout.addWidget(self._cover)
        left_layout.addLayout(track_info, 1)
        left_layout.addWidget(self._context_btn)
        left_layout.addWidget(self._fav_btn)

        # Center side: playback controls and progress
        center_box = QWidget(parent=self)
        center_layout = QVBoxLayout(center_box)
        center_layout.setContentsMargins(8, 0, 8, 0)
        center_layout.setSpacing(4)

        controls_row = QHBoxLayout()
        controls_row.setSpacing(6)
        controls_row.addStretch()

        self._shuffle_btn = TransportButton("🔀", parent=center_box, asset="shuffle")
        self._shuffle_btn.setProperty("control", True)
        self._shuffle_btn.setCheckable(True)
        self._shuffle_btn.setToolTip("Shuffle")
        self._shuffle_btn.toggled.connect(self.shuffle_toggled.emit)

        self._prev_btn = TransportButton("⏮", parent=center_box, asset="previous")
        self._prev_btn.setProperty("control", True)
        self._prev_btn.setToolTip("Previous")
        self._prev_btn.clicked.connect(self.prev_clicked.emit)

        self._play_btn = TransportButton("▶", parent=center_box, asset="play", disk=True)
        self._play_btn.setProperty("playButton", True)
        self._play_btn.setFixedSize(48, 48)
        self._play_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._play_btn.setToolTip("Play / Pause")
        self._play_btn.clicked.connect(self._on_play_clicked)

        self._next_btn = TransportButton("⏭", parent=center_box, asset="next")
        self._next_btn.setProperty("control", True)
        self._next_btn.setToolTip("Next")
        self._next_btn.clicked.connect(self.next_clicked.emit)

        self._repeat_btn = TransportButton("🔁", parent=center_box, asset="repeat")
        self._repeat_btn.setProperty("control", True)
        self._repeat_btn.setCheckable(True)
        self._repeat_btn.setToolTip("Repeat off")
        self._repeat_btn.clicked.connect(lambda _checked=False: self.repeat_clicked.emit())

        controls_row.addWidget(self._shuffle_btn)
        controls_row.addWidget(self._prev_btn)
        controls_row.addWidget(self._play_btn)
        controls_row.addWidget(self._next_btn)
        controls_row.addWidget(self._repeat_btn)
        controls_row.addStretch()

        progress_row = QHBoxLayout()
        progress_row.setSpacing(8)
        self._time_elapsed = QLabel("00:00", parent=center_box)
        self._time_elapsed.setProperty("time", True)
        self._time_elapsed.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self._progress = PlayerSlider(Qt.Orientation.Horizontal, parent=center_box)
        self._progress.setProperty("timeSlider", True)
        self._progress.setRange(0, 0)
        self._progress.setSingleStep(5000)
        self._progress.actionTriggered.connect(self._on_progress_action)
        self._progress.sliderPressed.connect(self._on_seek_start)
        self._progress.sliderReleased.connect(self._on_seek_end)

        self._time_total = QLabel("00:00", parent=center_box)
        self._time_total.setProperty("time", True)
        self._time_total.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        progress_row.addWidget(self._time_elapsed)
        progress_row.addWidget(self._progress, 1)
        progress_row.addWidget(self._time_total)

        center_layout.addLayout(controls_row)
        center_layout.addLayout(progress_row)

        # Right side: volume controls
        right_box = QWidget(parent=self)
        right_box.setMinimumWidth(240)
        right_layout = QVBoxLayout(right_box)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(3)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(4)
        self._error_indicator = QLabel("⚠", parent=right_box)
        self._error_indicator.hide()
        status_row.addWidget(self._error_indicator)
        self.playback_status = QLabel("", parent=right_box)
        self.playback_status.setProperty("barArtist", True)
        self.playback_status.setMinimumWidth(0)
        self.playback_status.setFixedHeight(34)
        self.playback_status.setWordWrap(True)
        self.playback_status.setAccessibleName("Состояние воспроизведения")
        status_row.addWidget(self.playback_status, 1)
        self.retry_button = TransportButton("↻", parent=right_box, asset="repeat")
        self.retry_button.setFixedSize(26, 24)
        self.retry_button.setAccessibleName("Повторить воспроизведение")
        self.retry_button.setToolTip("Повторить воспроизведение")
        self.retry_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.retry_button.clicked.connect(self.retry_clicked.emit)
        self.retry_button.hide()
        status_row.addWidget(self.retry_button)
        self.skip_button = TransportButton("⏭", parent=right_box, asset="next")
        self.skip_button.setFixedSize(26, 24)
        self.skip_button.setAccessibleName("Пропустить трек")
        self.skip_button.setToolTip("Пропустить трек")
        self.skip_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.skip_button.clicked.connect(self.skip_clicked.emit)
        self.skip_button.hide()
        status_row.addWidget(self.skip_button)
        right_layout.addLayout(status_row)

        volume_row = QHBoxLayout()
        volume_row.setContentsMargins(0, 0, 0, 0)
        volume_row.setSpacing(8)
        volume_row.addStretch()

        self._mute_btn = TransportButton("🔊", parent=right_box, asset="volume")
        self._mute_btn.setProperty("muteButton", True)
        self._mute_btn.setFixedSize(28, 28)
        self._mute_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._mute_btn.clicked.connect(self.mute_toggled.emit)
        volume_row.addWidget(self._mute_btn)

        self._volume = PlayerSlider(Qt.Orientation.Horizontal, parent=right_box)
        self._volume.setProperty("volume", True)
        self._volume.setRange(0, 100)
        self._volume.setValue(80)
        self._volume.setFixedWidth(110)
        self._volume.valueChanged.connect(self._on_volume_changed)
        volume_row.addWidget(self._volume)
        right_layout.addLayout(volume_row)

        layout.addWidget(left_box, 1)
        layout.addWidget(center_box, 2)
        layout.addWidget(right_box, 1)

    def set_current_navigation(self, available: bool, *, artist: bool,
                               album: bool, source: str) -> None:
        """Enable context actions for the accepted source, never a pending row."""
        self._current_navigation_available = bool(available)
        self._context_btn.setEnabled(bool(available))
        self._show_queue_action.setEnabled(bool(available))
        self._open_artist_action.setEnabled(bool(available and artist))
        self._open_album_action.setEnabled(bool(available and album))
        self._source_label.setText(source if available else "")
        self._source_label.setToolTip(source if available else "")
        self._source_label.setVisible(bool(available and source))
        for label, enabled in ((self._cover, available), (self._title, available),
                               (self._artist, available and artist)):
            label.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton):
            if watched in (self._cover, self._title) and self._current_navigation_available:
                self.show_queue_requested.emit()
                return True
            if watched is self._artist and self._open_artist_action.isEnabled():
                self.open_artist_requested.emit()
                return True
        return super().eventFilter(watched, event)

    def _on_play_clicked(self) -> None:
        if self.playback_state in ("RESOLVING", "STARTING", "RECOVERING"):
            self.cancel_clicked.emit()
        elif self.playback_state == "ERROR":
            self.retry_clicked.emit()
        elif self.playback_state in ("PLAYING", "BUFFERING"):
            self.pause_clicked.emit()
        else:
            self.play_clicked.emit()

    def _on_progress_action(self, action: int) -> None:
        if action not in (QAbstractSlider.SliderAction.SliderNoAction.value,
                          QAbstractSlider.SliderAction.SliderMove.value):
            self.seek_changed.emit(self._progress.sliderPosition())

    def _on_seek_start(self) -> None:
        pass  # Signal handled by parent

    def _on_seek_end(self) -> None:
        self.seek_changed.emit(self._progress.value())

    def _on_volume_changed(self, value: int) -> None:
        self.volume_changed.emit(value)
        self.set_muted(self._muted)

    def show_error(self, message: str) -> None:
        self._error_indicator.setToolTip(message)
        self._error_indicator.show()

    def clear_error(self) -> None:
        self._error_indicator.hide()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        silent = self._muted or self.volume_slider.value() == 0
        self._mute_btn.setText("🔇" if silent else "🔊")
        self._mute_btn.silent = silent
        self._mute_btn.update()
        self._mute_btn.setToolTip("Включить звук" if self._muted else "Выключить звук")

    def set_shuffle(self, enabled: bool) -> None:
        self._shuffle_btn.blockSignals(True)
        self._shuffle_btn.setChecked(enabled)
        self._shuffle_btn.blockSignals(False)
        self._shuffle_btn.setToolTip("Перемешивание включено" if enabled else "Перемешивание выключено")

    def set_repeat(self, mode: int) -> None:
        self._repeat_btn.repeat_mode = mode
        self._repeat_btn.setChecked(mode != 0)
        self._repeat_btn.update()
        self._repeat_btn.setText("🔂" if mode == 2 else "🔁")
        self._repeat_btn.setToolTip(("Повтор выключен", "Повтор очереди", "Повтор одного трека")[mode])

    def set_playing(self, is_playing: bool) -> None:
        self.set_presentation("PLAYING" if is_playing else "PAUSED")

    def set_presentation(self, state: str, *, message: str = "", can_skip: bool = False,
                         primary_enabled: bool = True) -> None:
        """Render a caller-owned playback state; this method never changes playback."""
        self.playback_state = state
        self._is_playing = state in ("PLAYING", "BUFFERING")
        defaults = {
            "IDLE": ("Нет трека", "Воспроизвести", "play", "▶"),
            "RESOLVING": ("Загрузка…", "Отменить загрузку", "stop", "■"),
            "STARTING": ("Запуск…", "Отменить запуск", "stop", "■"),
            "BUFFERING": ("Буферизация…", "Приостановить", "pause", "⏸"),
            "PLAYING": ("Воспроизведение", "Приостановить", "pause", "⏸"),
            "PAUSED": ("Пауза", "Продолжить", "play", "▶"),
            "RECOVERING": ("Восстановление соединения…", "Остановить", "stop", "■"),
            "ENDED": ("Воспроизведение завершено", "Воспроизвести снова", "play", "▶"),
            "ERROR": ("Не удалось воспроизвести трек", "Повторить", "play", "▶"),
        }
        status, name, asset, glyph = defaults[state]
        self.playback_status.setText(message or status)
        self.playback_status.setToolTip(message or status)
        self.playback_status.setAccessibleDescription(message or status)
        self._play_btn.setText(glyph)
        self._play_btn.set_asset(asset)
        self._play_btn.setAccessibleName(name)
        self._play_btn.setToolTip(name)
        self._play_btn.setEnabled(primary_enabled)
        error = state == "ERROR"
        self._error_indicator.setVisible(error)
        self._error_indicator.setToolTip(message or status)
        self.retry_button.setVisible(error)
        self.skip_button.setVisible(error and can_skip)

    def set_track_info(self, title: str, artist: str, track_data: dict = None) -> None:
        """Set track info with robust universal parsing.

        ``title`` / ``artist`` are caller-provided hints.  When they are empty
        (e.g. "Loading..." cleared, or dict-based input) we probe ``track_data``
        via the universal ``parse_track_display_info`` helper, which handles
        ytmusicapi / yt-dlp / dict / SearchResultItem / YTMusicTrack inputs
        and correctly joins list-of-dict artist fields.
        """
        # Run universal parser (it also accepts empty dict / None)
        parsed_title, parsed_artist, parsed_thumb = parse_track_display_info(
            track_data, title_hint=title, artist_hint=artist,
        )

        # Prefer parser output but keep non-empty hints (e.g. caller already
        # has a clean title from TrackMetadata — don't overwrite that).
        display_title = title if (title and title.strip() and title != "Loading...") else parsed_title
        display_artist = artist if (artist and artist.strip()) else parsed_artist

        self._title.setText(display_title)
        self._artist.setText(display_artist)
        # Hard guard: labels must be visible (some earlier builds would hide
        # them when the queue is empty — keep them always-on with real text).
        self._title.setVisible(True)
        self._artist.setVisible(True)

        self._cover_generation = getattr(self, "_cover_generation", 0) + 1
        # Extract and store cover URL from track data
        new_cover_url = ""
        if track_data:
            new_cover_url = extract_cover_url(track_data)
        if not new_cover_url and parsed_thumb:
            new_cover_url = parsed_thumb

        if new_cover_url:
            self._current_cover_url = new_cover_url
            # Load the cover with race condition protection
            self._load_cover(new_cover_url)
        elif track_data is not None:
            # Caller explicitly provided track_data but no cover — clear the
            # previous track's artwork so we don't show stale art.
            self._current_cover_url = ""
            self._cover.clear_art()

    def _load_cover(self, url: str) -> None:
        """Load cover using CoverLoader with race condition protection."""
        CoverLoader.instance().load_cover(
            url,
            partial(self._update_cover, source_url=url, generation=self._cover_generation)
        )

    def _update_cover(self, pixmap, source_url: str, generation: int) -> None:
        """Update cover with race condition check."""
        # Check if this cover is still current (race condition prevention)
        if generation != self._cover_generation or source_url != self._current_cover_url:
            return  # Ignore stale cover from previous track

        self._publish_cover(pixmap)

    def set_cover(self, pixmap, source_url: str = "") -> None:
        """Set cover with URL checking to prevent race conditions."""
        if source_url and source_url != self._current_cover_url:
            return  # Ignore stale cover from previous track
        self._publish_cover(pixmap)
        if source_url:
            self._current_cover_url = source_url

    def _publish_cover(self, pixmap) -> None:
        """Publish to the painter's source only while the Qt target is alive."""
        try:
            if isdeleted(self):
                return
            cover = getattr(self, "_cover", None)
            if cover is None or isdeleted(cover):
                return
            if pixmap is None or pixmap.isNull():
                cover.clear_art()
            else:
                cover.set_source(pixmap)
        except (RuntimeError, ReferenceError):
            return

    def set_progress(self, position: int, duration: int) -> None:
        self._progress.setRange(0, duration)
        self._progress.setValue(position)
        self._time_elapsed.setText(self._format_time(position))
        self._time_total.setText(self._format_time(duration))

    def set_volume(self, volume: int) -> None:
        self._volume.setValue(volume)

    def set_favorite(self, is_favorite: bool) -> None:
        self._fav_btn.active = bool(is_favorite)
        self._fav_btn.setText("❤️" if is_favorite else "🤍")
        self._fav_btn.update()

    def _format_time(self, ms: int) -> str:
        s = max(0, ms) // 1000
        return f"{s // 60:02d}:{s % 60:02d}"

    @property
    def shuffle_button(self) -> QPushButton:
        return self._shuffle_btn

    @property
    def repeat_button(self) -> QPushButton:
        return self._repeat_btn

    @property
    def play_button(self) -> QPushButton:
        return self._play_btn

    @property
    def volume_slider(self) -> QSlider:
        return self._volume

    @property
    def progress_slider(self) -> QSlider:
        return self._progress

    def force_volume_sync(self) -> None:
        """Force emit current volume value to ensure AudioEngine is in sync."""
        self.volume_changed.emit(self._volume.value())
