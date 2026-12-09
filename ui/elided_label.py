"""Elided label widget for automatic text truncation with ellipsis."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import QLabel, QSizePolicy


class ElidedLabel(QLabel):
    """Label that automatically elides text with ellipsis when it doesn't fit."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self._update_elided_text()

    def setText(self, text: str) -> None:
        """Set the full text and update elided display."""
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._update_elided_text()

    def resizeEvent(self, event) -> None:
        """Update elided text when widget is resized."""
        super().resizeEvent(event)
        self._update_elided_text()

    def _update_elided_text(self) -> None:
        """Update the displayed text with elision if needed."""
        if not self._full_text:
            super().setText("")
            return

        available_width = max(0, self.width() - 2)
        if available_width <= 0:
            super().setText(self._full_text)
            return

        font_metrics = QFontMetrics(self.font())
        elided_text = font_metrics.elidedText(
            self._full_text,
            Qt.TextElideMode.ElideRight,
            available_width,
        )
        super().setText(elided_text)

    def full_text(self) -> str:
        """Get the full unelided text."""
        return self._full_text
