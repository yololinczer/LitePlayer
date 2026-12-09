"""Fixed curves: logical coordinates, quantized geometry and a bounded cache."""
from functools import lru_cache
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainterPath, QPen
from .tokens import COLORS

@lru_cache(maxsize=256)
def _path(kind, width, height, variant):
    path = QPainterPath()
    if kind == 'line':
        path.moveTo(0, height / 2)
        path.cubicTo(width * .28, height / 2 - 1.8, width * .68,
                     height / 2 + 1.4, width, height / 2 - .25)
    elif kind == 'wash':
        path.moveTo(1, 2)
        path.cubicTo(width*.22,.6,width*.67,2.8,width-2,1)
        path.lineTo(width-1,height-2)
        path.cubicTo(width*.72,height-1,width*.28,height-3,2,height-1)
        path.closeSubpath()
    elif kind == 'circle':
        path.moveTo(width * .51, 1)
        path.cubicTo(width * .83, -.45, width + .2, height * .26, width - 1.4, height * .51)
        path.cubicTo(width + .45, height * .8, width * .76, height + .25, width * .49, height - 1)
        path.cubicTo(width * .2, height + .05, .2, height * .75, 1, height * .49)
        path.cubicTo(.05, height * .21, width * .24, .1, width * .51, 1)
    elif kind == 'corner':
        path.moveTo(0, height)
        path.lineTo(.4, .5)
        path.lineTo(width, 0)
    elif kind == 'focus':
        for x, y, sx, sy in ((1, 1, 1, 1), (width-1, 1, -1, 1),
                             (1, height-1, 1, -1), (width-1, height-1, -1, -1)):
            path.moveTo(x, y + sy * 7)
            path.lineTo(x, y + sy)
            path.quadTo(x,y,x+sx,y)
            path.lineTo(x + sx * 7, y)
    elif kind == 'playing':
        for x, top, bottom in ((2, 7, 14), (6, 3, 18), (10, 5, 16), (14, 8, 13)):
            path.moveTo(x, top)
            path.lineTo(x + .35, bottom)
    return path

def geometry(kind, width, height, variant=0):
    # Copy prevents callers mutating a shared cached path.
    return QPainterPath(_path(kind, max(1, round(width / 2) * 2),
                              max(1, round(height / 2) * 2), variant))

def draw(painter, kind, rect, color='ink', thickness=1.6):
    painter.save()
    painter.setRenderHint(painter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(COLORS.get(color, color)), thickness,
                       Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.translate(rect.topLeft())
    painter.drawPath(geometry(kind, rect.width(), rect.height()))
    painter.restore()

def draw_ink_line(painter, rect, color='ink', thickness=1.6):
    draw(painter, 'line', rect, color, thickness)

def draw_ink_corner(painter, rect, color='ink_secondary'):
    draw(painter, 'corner', rect, color)

def draw_playing_marker(painter, rect):
    draw(painter, 'playing', rect, 'playing_mark' if 'playing_mark' in COLORS else 'playing', 2.5)

def draw_focus_brackets(painter, rect):
    draw(painter, 'focus', rect, 'focus', 2.4)

def draw_rough_circle(painter, rect):
    draw(painter, 'circle', rect, 'ink', 2.5)

def cache_info():
    return _path.cache_info()._asdict()
