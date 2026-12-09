"""Trusted local SVGs only; raster LRU includes scale, tint and state."""
from collections import OrderedDict
from math import ceil
from pathlib import Path
from PyQt6.QtCore import QByteArray, Qt
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from .tokens import COLORS

ASSETS = Path(__file__).parent / 'assets'
_CACHE = OrderedDict()
LIMIT = 128

def icon(name, size=20, dpr=1.0, tint=None, state='normal'):
    tint = tint or COLORS['ink']
    key = (name, int(size), round(float(dpr), 3), tint, state)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    data = (ASSETS / f'{name}.svg').read_bytes().replace(b'#FFF8EA', tint.encode('ascii'))
    renderer = QSvgRenderer(QByteArray(data))
    pixmap = QPixmap(ceil(size*dpr), ceil(size*dpr))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    _CACHE[key] = pixmap
    while len(_CACHE) > LIMIT:
        _CACHE.popitem(last=False)
    return pixmap

def cache_info():
    return {'size': len(_CACHE), 'limit': LIMIT,
            'raster_bytes': sum(p.width()*p.height()*4 for p in _CACHE.values())}
