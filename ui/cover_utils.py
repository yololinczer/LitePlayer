"""Helper utilities for cover art processing and URL extraction."""

from __future__ import annotations

from typing import Any, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap, QPainter, QPainterPath


def make_rounded_pixmap(source: QPixmap, size: int, radius: int) -> QPixmap:
    """Create a rounded pixmap using QPainterPath and setClipPath.

    Args:
        source: Source pixmap to round
        size: Target size (width and height)
        radius: Border radius for corners

    Returns:
        Rounded pixmap with clipped corners
    """
    if source is None or source.isNull():
        # Return placeholder if source is invalid
        return QPixmap(size, size)

    # Scale the pixmap to target size
    scaled = source.scaled(
        size, size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )

    if scaled.isNull():
        return QPixmap(size, size)

    # Create output pixmap with transparency
    rounded = QPixmap(scaled.size())
    rounded.fill(Qt.GlobalColor.transparent)

    # Create painter and draw rounded rect
    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Create rounded path
    path = QPainterPath()
    path.addRoundedRect(0, 0, scaled.width(), scaled.height(), radius, radius)

    # Set clip path and draw
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, scaled)
    painter.end()

    return rounded


def extract_cover_url(track_data: Any) -> str:
    """Safely extract the best quality cover URL from various structure variants.

    Args:
        track_data: Track data (dict or object) containing cover information

    Returns:
        Best quality cover URL or empty string if not found
    """
    if track_data is None:
        return ""

    # Try different possible keys/attributes
    possible_keys = [
        'thumbnails',  # List of thumbnail objects
        'thumbnail',   # Single thumbnail URL
        'cover',       # Alternative cover key
        'cover_url',   # Explicit cover URL
        'image',       # Alternative image key
    ]

    for key in possible_keys:
        value = None

        # Try dict access
        if isinstance(track_data, dict):
            value = track_data.get(key)
        # Try attribute access
        elif hasattr(track_data, key):
            value = getattr(track_data, key)

        if value is None:
            continue

        # Handle different value types
        if isinstance(value, str):
            # Direct URL string
            if value and value.startswith(('http://', 'https://')):
                return value
        elif isinstance(value, list) and value:
            # List of thumbnail objects - try to get the last (usually highest quality)
            try:
                last_thumb = value[-1]
                if isinstance(last_thumb, dict):
                    thumb_url = last_thumb.get('url', '')
                    if thumb_url and thumb_url.startswith(('http://', 'https://')):
                        return thumb_url
                elif hasattr(last_thumb, 'url'):
                    url = getattr(last_thumb, 'url', '')
                    if url and url.startswith(('http://', 'https://')):
                        return url
            except (IndexError, AttributeError):
                continue

    return ""


def safe_set_cover(label, pixmap: QPixmap, size: int, radius: int = 8) -> bool:
    """Safely set a rounded cover pixmap to a QLabel.

    Args:
        label: QLabel to set the pixmap on
        pixmap: Source pixmap
        size: Target size
        radius: Border radius

    Returns:
        True if successful, False otherwise
    """
    if label is None or pixmap is None or pixmap.isNull():
        return False

    if label.width() <= 0 or label.height() <= 0:
        return False

    rounded = make_rounded_pixmap(pixmap, size, radius)
    if rounded.isNull():
        return False

    label.setPixmap(rounded)
    label.setText("")
    return True
