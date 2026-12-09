"""Fixed logical-coordinate curves. No random, widget state or theme dependency.

Zero-area geometry returns an empty path; invalid/oversized geometry fails early.
DPR is validated and keyed, but never multiplied into logical coordinates.
The cache holds at most 256 paths; callers receive independent path copies.
"""
from functools import lru_cache

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPainterPath

from .paint import _dpr, _finite, _require_gui_thread, ink_pen, token_color

PRIMITIVES = frozenset(("underline", "brackets", "playing", "wash", "circle", "separator"))


@lru_cache(maxsize=256)
def _path(kind, w, h, dpr):
    p = QPainterPath()
    if not w or not h:
        return p
    if kind in ("underline", "separator"):
        p.moveTo(0, h * .5)
        p.cubicTo(w * .28, h * .15, w * .68, h * .85, w, h * .45)
    elif kind == "wash":
        p.moveTo(w * .01, h * .08)
        p.cubicTo(w * .22, h * .02, w * .67, h * .11, w * .98, h * .04)
        p.lineTo(w * .99, h * .92)
        p.cubicTo(w * .72, h * .96, w * .28, h * .88, w * .02, h * .96)
        p.closeSubpath()
    elif kind == "circle":
        p.moveTo(w * .51, h * .03)
        p.cubicTo(w * .83, 0, w, h * .26, w * .96, h * .51)
        p.cubicTo(w, h * .8, w * .76, h, w * .49, h * .97)
        p.cubicTo(w * .2, h, 0, h * .75, w * .03, h * .49)
        p.cubicTo(0, h * .21, w * .24, 0, w * .51, h * .03)
        p.closeSubpath()
    elif kind == "brackets":
        inset = min(1, w * .05, h * .05)
        arm = min(7, w * .25, h * .25)
        for x, y, sx, sy in ((inset, inset, 1, 1), (w-inset, inset, -1, 1),
                             (inset, h-inset, 1, -1), (w-inset, h-inset, -1, -1)):
            p.moveTo(x, y + sy * arm)
            p.lineTo(x, y)
            p.lineTo(x + sx * arm, y)
    elif kind == "playing":
        for x, top, bottom in ((.125, .35, .7), (.375, .15, .9),
                               (.625, .25, .8), (.875, .4, .65)):
            p.moveTo(w * x, h * top)
            p.lineTo(w * (x + .02), h * bottom)
    return p


def build_path(kind: str, width: float, height: float, *, dpr: float = 1) -> QPainterPath:
    if not isinstance(kind, str) or kind not in PRIMITIVES:
        raise ValueError("Unknown sketch primitive")
    return QPainterPath(_path(kind, _finite(width, "width"), _finite(height, "height"), _dpr(dpr)))


def draw_path(painter, kind, rect, *, color: str, dpr: float, thickness: float = 1.6):
    """Paint explicit geometry/color, preserving the consumer's painter state."""
    _require_gui_thread()
    _finite(rect.x(), "x", minimum=-100_000)
    _finite(rect.y(), "y", minimum=-100_000)
    path = build_path(kind, rect.width(), rect.height(), dpr=dpr)
    pen = ink_pen(color, thickness)
    painter.save()
    try:
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.translate(rect.topLeft())
        painter.setPen(Qt.PenStyle.NoPen if kind == "wash" else pen)
        painter.setBrush(token_color(color) if kind == "wash" else Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
    finally:
        painter.restore()


def _cache_info():
    return _path.cache_info()._asdict()
