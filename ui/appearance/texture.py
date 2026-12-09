"""Deterministic neutral tiles prepared on demand, reused without regeneration.

No I/O or widget/theme lookup. Fixed integer fibers/grain use logical texels,
expanded to physical pixels at the requested DPR. Intensity 0 is solid color.
"""
from enum import Enum

from PyQt6.QtCore import QSize
from PyQt6.QtGui import QImage, QPixmap

from ._cache import RasterCache
from .paint import _finite, _raster_size, _require_gui_thread, token_color


class CanvasMaterial(str, Enum):
    DARK = "dark_canvas"
    LIGHT = "light_paper"


_CACHE = RasterCache(32)


def get_texture(material: CanvasMaterial, *, base_color: str, dpr: float,
                intensity: float = 1, tile_size: int = 64) -> QPixmap:
    if not isinstance(material, CanvasMaterial):
        raise TypeError("material must be CanvasMaterial")
    if isinstance(tile_size, bool) or not isinstance(tile_size, int):
        raise ValueError("tile_size must be a positive integer")
    _finite(tile_size, "tile_size", minimum=1, maximum=256)
    color = token_color(base_color)
    intensity = _finite(intensity, "intensity", maximum=4)
    width, height, dpr = _raster_size(QSize(tile_size, tile_size), dpr)
    _require_gui_thread()
    key = (material, color.name(), dpr, intensity, tile_size)
    cached = _CACHE.get(key)
    if cached is not None:
        return QPixmap(cached)
    logical = []
    for y in range(tile_size):
        row = bytearray()
        for x in range(tile_size):
            grain = ((x * 37 + y * 61 + (x * y) % 17) % 3) - 1
            light = (y + (x // 12) * 3) % 17 == 0 and x % 12 < 8
            dark = (y + (x // 15) * 2) % 23 == 4 and x % 15 < 6
            delta = round((1 if light else -1 if dark else grain if (x+y) % 5 == 0 else 0)
                          * intensity)
            blue = round(intensity) if material == CanvasMaterial.LIGHT and (x*7+y*11) % 29 == 0 else 0
            row.extend(max(0, min(255, channel + delta - shift)) for channel, shift in
                       ((color.red(), 0), (color.green(), 0), (color.blue(), blue)))
        logical.append(row)
    coords = [min(tile_size-1, int(i/dpr)) for i in range(width)]
    stride = (width * 3 + 3) & ~3
    padding = bytes(stride - width * 3)
    expanded = [b"".join(row[x*3:x*3+3] for x in coords) + padding for row in logical]
    pixels = b"".join(expanded[y] for y in coords)
    image = QImage(pixels, width, height, stride, QImage.Format.Format_RGB888)
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(dpr)
    _CACHE.put(key, pixmap)
    return QPixmap(pixmap)


def _cache_info():
    return _CACHE.info()
