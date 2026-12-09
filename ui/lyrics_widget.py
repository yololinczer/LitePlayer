"""Spotify-style lyrics widget with synchronized scrolling and clickable lines."""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from ui.appearance.states import StateBlock
from ui.appearance.lyrics import stylesheet, paint_active_marker, update_nearby


class LyricsLineLabel(QLabel):
    """Clickable label for a single lyrics line."""

    line_clicked = pyqtSignal(int)  # Signal with time_ms

    def __init__(self, text: str, time_ms: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self._time_ms = time_ms
        self._is_active = False
        
        # Setup appearance
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("lyricsLine", True)
        self.setProperty("appearanceLyricsLine", True)
        
        # Setup font
        font = QFont()
        font.setFamily("Segoe UI, -apple-system, sans-serif")
        font.setPointSize(12)  # ~16px
        self.setFont(font)
        
        # Initial styling
        self._update_style()

    def set_active(self, active: bool) -> None:
        """Set whether this line is currently active."""
        if self._is_active != active:
            self._is_active = active
            self._update_style()

    def _update_style(self) -> None:
        """Update style based on active state."""
        if self._is_active:
            self.setProperty("currentLyricsLine", True)
            font = self.font()
            font.setPointSize(14)  # Larger for active line
            font.setBold(True)
            self.setFont(font)
        else:
            self.setProperty("currentLyricsLine", False)
            font = self.font()
            font.setPointSize(12)  # Normal size
            font.setBold(False)
            self.setFont(font)
        
        # Trigger style update
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        """Handle click to seek to this line's timestamp."""
        if self._time_ms >= 0:
            self.line_clicked.emit(self._time_ms)
        super().mousePressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, LyricsWidget):
            parent = parent.parentWidget()
        paint_active_marker(self, parent._theme if parent is not None else None)


class LyricsWidget(QWidget):
    """Spotify-style lyrics widget with synchronized scrolling."""

    line_clicked = pyqtSignal(int)  # Signal with time_ms when user clicks a line

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._current_lyrics_data: dict = {}
        self._line_labels: list[LyricsLineLabel] = []
        self._current_line_index: int = -1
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
        self.setObjectName('appearanceLyrics')
        style = stylesheet(theme)
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        self._placeholder.apply_theme(theme)
        self.update()

    def _setup_ui(self) -> None:
        """Setup the UI layout."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Create scroll area
        self._scroll_area = QScrollArea(parent=self)
        self._scroll_area.setProperty("lyricsScroll", True)
        self._scroll_area.setProperty("appearanceLyricsScroll", True)
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # Create container widget for lyrics
        self._container = QWidget(parent=self._scroll_area)
        self._container.setProperty("appearanceLyricsContainer", True)
        self._container_layout = QVBoxLayout(self._container)
        self._container_layout.setContentsMargins(20, 40, 20, 40)  # More vertical padding
        self._container_layout.setSpacing(8)
        self._container_layout.addStretch()  # Push content to top initially

        self._scroll_area.setWidget(self._container)
        layout.addWidget(self._scroll_area)

        # Placeholder for empty state
        self._placeholder = StateBlock("Сначала запустите трек для загрузки текста", parent=self)
        self._placeholder.setProperty("secondary", True)
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("padding: 40px; color: #ffffff; font-size: 16px;")
        self._placeholder.setMargin(40)
        layout.addWidget(self._placeholder)

        # Initially hide scroll area, show placeholder
        self._scroll_area.hide()
        self._placeholder.show()

    def set_lyrics(self, lyrics_data: dict) -> None:
        """Set lyrics data and update display.

        Always resets the vertical scroll-bar to the top so new lyrics do not
        inherit the scroll position of the previous track.
        """
        self._current_lyrics_data = lyrics_data or {}
        self._clear_lines()

        if not lyrics_data:
            self.show_no_lyrics()
            self._scroll_to_top()
            return

        lyrics_type = lyrics_data.get("type", "unknown")

        if lyrics_type == "synced":
            lines = lyrics_data.get("lines", [])
            if lines:
                self._display_synced_lyrics(lyrics_data)
                self._scroll_to_top()
                return

        if lyrics_type == "plain":
            text = lyrics_data.get("text", "")
            if text:
                self._display_plain_lyrics(lyrics_data)
                self._scroll_to_top()
                return

        if lyrics_type == "not_found":
            self.show_no_lyrics()
            self._scroll_to_top()
            return

        if lyrics_type == "error":
            self._display_error(lyrics_data.get("message", "No lyrics available"))
            self._scroll_to_top()
            return

        self.show_no_lyrics()
        self._scroll_to_top()

    def _scroll_to_top(self) -> None:
        """Force the scroll area's vertical bar to its 0 / top position.

        Safe to call when the scroll-area is hidden (during loading / placeholder
        states) – wraps access in try/except so the UI never crashes because of
        lyrics scroll state.
        """
        try:
            bar = self._scroll_area.verticalScrollBar()
            if bar is not None:
                bar.setValue(0)
        except Exception:
            pass

    def show_loading(self) -> None:
        """Show loading state while fetching lyrics."""
        self._current_lyrics_data = {}
        self._clear_lines()
        self._scroll_area.hide()
        self._placeholder.show()
        self._placeholder.setText("Загрузка текста…")

    def show_no_lyrics(self) -> None:
        """Show no lyrics state."""
        self._current_lyrics_data = {"type": "not_found"}
        self._clear_lines()
        self._scroll_area.hide()
        self._placeholder.show()
        self._placeholder.setText("Текст не найден")
        self._placeholder.set_kind('EMPTY')

    def _clear_lines(self) -> None:
        """Clear all lyrics lines."""
        for label in self._line_labels:
            self._container_layout.removeWidget(label)
            label.hide()
            label.deleteLater()
        self._line_labels.clear()
        self._lyric_times = ()
        self._current_line_index = -1

    def _display_synced_lyrics(self, lyrics_data: dict) -> None:
        """Display synchronized lyrics with clickable lines."""
        lines = sorted(lyrics_data.get("lines", []), key=lambda line:line[0])
        self._current_lyrics_data = dict(lyrics_data, lines=lines)
        self._lyric_times = tuple(line[0] for line in lines)
        offset = int(lyrics_data.get('offset_ms',0))
        if not lines:
            self._display_error("No synced lyrics found")
            return
        
        # Hide placeholder, show scroll area
        self._placeholder.hide()
        self._scroll_area.show()
        
        # Create line labels
        for time_ms, text in lines:
            label = LyricsLineLabel(text, max(0,time_ms - offset), self._container)
            label.line_clicked.connect(self.line_clicked.emit)
            self._line_labels.append(label)
            # Insert before the stretch
            self._container_layout.insertWidget(self._container_layout.count() - 1, label)
        
        # Reset to first line
        self._current_line_index = -1
        self._update_active_line(-1)

    def _display_plain_lyrics(self, lyrics_data: dict) -> None:
        """Display plain text lyrics with fallback handling."""
        text = lyrics_data.get("text", "")
        if not text:
            self._display_error("No plain lyrics found")
            return

        # The provider/chain owns synced vs plain; do not reinterpret plain text.
        self._display_plain_text(text)

    def _parse_and_display_lrc(self, lrc_text: str) -> None:
        from integrations.lyrics_providers import parse_lrc
        result = parse_lrc(lrc_text)
        if result.is_synced:
            self._display_synced_lyrics(result.to_dict())
        else:
            self._current_lyrics_data = result.to_dict()
            self._display_plain_text(result.plain_text)

    def _display_plain_text(self, text: str) -> None:
        """Display lyrics as plain text without sync."""
        # Hide placeholder, show scroll area
        self._placeholder.hide()
        self._scroll_area.show()

        # Create a single label for plain text
        plain_label = QLabel(text, parent=self._container)
        plain_label.setTextFormat(Qt.TextFormat.PlainText)
        plain_label.setProperty("lyricsContent", True)
        plain_label.setProperty("appearanceLyricsLine", True)
        plain_label.setWordWrap(True)
        plain_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        # Insert before the stretch
        self._container_layout.insertWidget(self._container_layout.count() - 1, plain_label)
        self._line_labels.append(plain_label)  # Track for cleanup

    def _display_error(self, message: str) -> None:
        """Show a provider failure distinctly from a normal no-lyrics result."""
        self._scroll_area.hide()
        self._placeholder.show()
        self._placeholder.setText("Не удалось загрузить текст. Повторите попытку.")

    def update_current_line(self, position_ms: int) -> None:
        """Update the currently active line based on playback position."""
        if self._current_lyrics_data.get("type") != "synced":
            return
        
        lines = self._current_lyrics_data.get("lines", [])
        if not lines:
            return
        
        import bisect
        target = position_ms + int(self._current_lyrics_data.get('offset_ms', 0))
        current_index = bisect.bisect_right(self._lyric_times, target) - 1

        # Update if changed
        if current_index != self._current_line_index:
            self._update_active_line(current_index)

    def _update_active_line(self, new_index: int) -> None:
        """Update the active line styling and scroll position."""
        previous = self._current_line_index
        # Deactivate previous line
        if 0 <= self._current_line_index < len(self._line_labels):
            self._line_labels[self._current_line_index].set_active(False)
        
        # Activate new line
        self._current_line_index = new_index
        if 0 <= new_index < len(self._line_labels):
            self._line_labels[new_index].set_active(True)
            self._scroll_to_line(new_index)
        update_nearby(self, previous, new_index)

    def _scroll_to_line(self, line_index: int) -> None:
        """Scroll to make the specified line visible and centered."""
        if 0 <= line_index < len(self._line_labels):
            label = self._line_labels[line_index]
            
            # Calculate target position to center the line
            scroll_area = self._scroll_area
            viewport_height = scroll_area.viewport().height()
            label_height = label.height()
            
            # Get the line's position relative to the container
            label_y = label.pos().y()
            
            # Calculate scroll position to center the line
            target_scroll = label_y - (viewport_height // 2) + (label_height // 2)
            
            # Clamp to valid range
            max_scroll = scroll_area.verticalScrollBar().maximum()
            target_scroll = max(0, min(target_scroll, max_scroll))
            
            # Smooth scroll to target
            scroll_area.verticalScrollBar().setValue(target_scroll)

    def clear(self) -> None:
        """Clear all lyrics and reset to placeholder."""
        self._clear_lines()
        self._current_lyrics_data = {}
        self._scroll_area.hide()
        self._placeholder.show()
        self._placeholder.setText("No lyrics loaded")
        # Scroll to top
        self._scroll_area.verticalScrollBar().setValue(0)

    def has_lyrics(self) -> bool:
        """Check if lyrics are currently loaded."""
        return self._current_lyrics_data.get("type") in {"synced", "plain"}
