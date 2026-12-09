"""Rendering boundary: explicit token colors, logical pixels, no theme lookup.

QPixmap creation/access must run on the existing QGuiApplication's thread.
Pens use logical widths: Qt scales them once through the paint device's DPR.
"""
from math import ceil, isfinite
import re

from PyQt6.QtCore import QThread, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QPen


def token_color(value: str) -> QColor:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError("color must be a #RRGGBB token")
    return QColor(value)


def _finite(value, name, *, minimum=0, maximum=100_000):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    value = float(value)
    if not isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be finite in [{minimum}, {maximum}]")
    return value


def _dpr(value):
    return _finite(value, "DPR", minimum=.25, maximum=8)


def _require_gui_thread():
    app = QGuiApplication.instance()
    if not isinstance(app, QGuiApplication) or QThread.currentThread() != app.thread():
        raise RuntimeError("Raster helpers require the existing GUI application thread")


def _raster_size(size, dpr):
    dpr = _dpr(dpr)
    width = ceil(_finite(size.width(), "width", minimum=1) * dpr)
    height = ceil(_finite(size.height(), "height", minimum=1) * dpr)
    if width * height * 4 > 4 * 1024 * 1024:
        raise ValueError("A single raster must fit the 4 MiB cache budget")
    return width, height, dpr


def ink_pen(color: str, width: float = 1.6) -> QPen:
    return QPen(token_color(color), _finite(width, "pen width", minimum=.01, maximum=64),
                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def draw_cached_texture(painter, rect, tile):
    """Draw an already prepared tile; never generate or resolve a theme here."""
    _require_gui_thread()
    painter.drawTiledPixmap(rect, tile)
