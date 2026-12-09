"""Trusted bundled SVGs, explicitly tinted, with one bounded raster LRU.

Unknown identifiers raise ValueError at the call boundary (no external paths).
A missing/unreadable/invalid bundled SVG logs a warning and caches a transparent
placeholder. Repairing assets requires clearing the cache/restarting the app.
Returned pixmaps are implicit-sharing copies; mutations cannot damage the cache.
State is a semantic cache discriminator, not an implicit tint/theme resolver.
"""
from importlib.resources import files
import logging

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from ._cache import RasterCache
from .paint import _raster_size, _require_gui_thread, token_color

ICON_NAMES = frozenset("play pause stop next previous shuffle repeat queue lyrics favorite volume "
                       "sun moon settings search library home playlist more".split())
_CACHE = RasterCache(128)
_LOG = logging.getLogger(__name__)


def _read_svg(name):
    return files("assets").joinpath("icons", "handdrawn", f"{name}.svg").read_bytes()


def get_icon(name: str, *, size: QSize, dpr: float, color: str,
             state: str | None = None) -> QPixmap:
    if not isinstance(name, str) or name not in ICON_NAMES:
        raise ValueError("Unknown trusted icon identifier")
    if state is not None and (not isinstance(state, str) or len(state) > 64):
        raise ValueError("state must be None or a short semantic string")
    if not isinstance(size, QSize):
        raise TypeError("size must be QSize")
    tint = token_color(color).name()
    width, height, dpr = _raster_size(size, dpr)
    _require_gui_thread()
    key = (name, size.width(), size.height(), dpr, tint, state)
    cached = _CACHE.get(key)
    if cached is not None:
        return QPixmap(cached)
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)
    try:
        data = _read_svg(name).replace(b"#FFF8EA", tint.encode("ascii"))
    except (OSError, ModuleNotFoundError) as exc:
        _LOG.warning("Bundled icon %s unavailable: %s", name, type(exc).__name__)
    else:
        renderer = QSvgRenderer(QByteArray(data))
        if renderer.isValid():
            painter = QPainter(pixmap)
            try:
                renderer.render(painter, QRectF(0, 0, size.width(), size.height()))
            finally:
                painter.end()
        else:
            _LOG.warning("Bundled icon %s contains invalid SVG", name)
    _CACHE.put(key, pixmap)
    return QPixmap(pixmap)


def _cache_info():
    return _CACHE.info()
