"""Transparent fixed-resolution artwork; bounded deterministic brushes/history."""
from enum import Enum
from functools import lru_cache
from math import ceil, hypot

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen
from PyQt6.QtWidgets import QWidget

WIDTH, HEIGHT = 960, 540
HISTORY_LIMIT = 30
HISTORY_BUDGET = 32 * 1024 * 1024
COLORS = {'Ivory': '#ECE3D1', 'Graphite': '#34312F', 'Moss': '#8D9A67',
          'Terracotta': '#C27858', 'Dusty Blue': '#829DA9', 'Ochre': '#C5A462'}


class Tool(str, Enum):
    INK = 'Ink'
    CHALK = 'Chalk'
    DRY_BRUSH = 'Dry Brush'
    ERASER = 'Eraser'


@lru_cache(maxsize=32)
def brush_mask(tool, size):
    """Private read-only mask; integer hash gives repeatable grain/bristle gaps."""
    tool = Tool(tool)
    if not 2 <= size <= 80:
        raise ValueError('Brush size outside 2–80')
    mask = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    mask.fill(Qt.GlobalColor.transparent)
    radius = size / 2
    for y in range(size):
        for x in range(size):
            distance = hypot(x + .5 - radius, y + .5 - radius) / radius
            noise = ((x * 73856093 ^ y * 19349663 ^ size * 83492791) & 255) / 255
            if tool is Tool.DRY_BRUSH:
                # Horizontal bristles separated by persistent gaps and broken tips.
                bristle = ((y * 71 + size * 17) % 101) < 45
                alpha = int(190 * (1-distance)) if bristle and noise > .25 and distance < .92 else 0
            else:
                alpha = int(235 * min(1, (1-distance)*4) * (.35+.65*noise)) if distance < 1 and noise > .24 else 0
            if alpha:
                mask.setPixelColor(x, y, QColor(255, 255, 255, alpha))
    return mask


class CanvasEditor(QWidget):
    changed = pyqtSignal()

    def __init__(self, manager, image=None, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.image = QImage(WIDTH, HEIGHT, QImage.Format.Format_ARGB32_Premultiplied)
        self.image.fill(Qt.GlobalColor.transparent)
        if image is not None and not image.isNull():
            painter = QPainter(self.image)
            painter.drawImage(QRectF(0, 0, WIDTH, HEIGHT), image)
            painter.end()
        self.tool, self.color, self.brush_size, self.opacity = Tool.INK, COLORS['Ivory'], 16, 100
        self.undo_stack, self.redo_stack = [], []
        self._before, self._point = None, None
        self._stamp_key, self._stamp = None, None
        self.revision = self.saved_revision = self._serial = 0
        self.setMinimumSize(480, 270)
        self.setAccessibleName('Холст для рисования фона')
        self.setToolTip('Рисунок прозрачный; цвет материала зависит от темы')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        manager.themeChanged.connect(self._theme_changed)

    def _theme_changed(self, theme):
        self.update()

    @property
    def dirty(self):
        return self.revision != self.saved_revision

    @property
    def history_bytes(self):
        images = [self.image, *(v[0] for v in self.undo_stack), *(v[0] for v in self.redo_stack)]
        if self._before is not None:
            images.append(self._before[0])
        return sum(v.sizeInBytes() for v in images)

    def _trim(self, reserve=0):
        while self.undo_stack and (len(self.undo_stack)+len(self.redo_stack) > HISTORY_LIMIT or
                                  self.history_bytes + reserve > HISTORY_BUDGET):
            self.undo_stack.pop(0)

    def begin_stroke(self, point):
        self.end_stroke()
        if self.opacity == 0:
            return
        if not 2 <= self.brush_size <= 80 or not 0 <= self.opacity <= 100:
            raise ValueError('Invalid brush settings')
        self.redo_stack.clear()
        self._trim(self.image.sizeInBytes())
        self._before = (self.image.copy(), self.revision)
        self._point = QPointF(point)
        self.draw_segment(point, point)

    def _tinted_stamp(self):
        key = (self.tool, self.brush_size, self.color, self.opacity)
        if key != self._stamp_key:
            self._stamp = brush_mask(self.tool, self.brush_size).copy()
            painter = QPainter(self._stamp)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            color = QColor(self.color); color.setAlpha(round(255*self.opacity/100))
            painter.fillRect(self._stamp.rect(), color); painter.end()
            self._stamp_key = key
        return self._stamp

    def draw_segment(self, start, end):
        if self._before is None:
            return
        # QPainter clips artwork to backing bounds; constrain extreme coordinates
        # too, so an outside-window event cannot create an unbounded stamp loop.
        def bounded(p):
            return QPointF(max(-80, min(WIDTH+80, p.x())), max(-80, min(HEIGHT+80, p.y())))
        start, end = bounded(start), bounded(end)
        painter = QPainter(self.image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor(self.color); color.setAlpha(round(255*self.opacity/100))
            if self.tool in (Tool.INK, Tool.ERASER):
                if self.tool is Tool.ERASER:
                    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
                painter.setPen(QPen(color, self.brush_size, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawLine(start, end)
                if start == end:
                    painter.drawPoint(start)
            else:
                stamp = self._tinted_stamp()
                steps = max(1, ceil(hypot(end.x()-start.x(), end.y()-start.y()) / max(1,self.brush_size/5)))
                for i in range(steps+1):
                    p = start + (end-start)*(i/steps)
                    painter.drawImage(p-QPointF(self.brush_size/2,self.brush_size/2), stamp)
        finally:
            painter.end()
        self.update()

    def move_stroke(self, point):
        if self._point is not None:
            self.draw_segment(self._point, point)
            self._point = QPointF(point)

    def end_stroke(self):
        if self._before is not None:
            if self.image != self._before[0]:
                self.undo_stack.append(self._before)
                self._serial += 1; self.revision = self._serial
            self._before = None; self._point = None
            self._trim(); self.changed.emit()

    def undo(self):
        self.end_stroke()
        if self.undo_stack:
            self.redo_stack.append((self.image, self.revision))
            self.image, self.revision = self.undo_stack.pop()
            self.update(); self.changed.emit()

    def redo(self):
        self.end_stroke()
        if self.redo_stack:
            self.undo_stack.append((self.image, self.revision))
            self.image, self.revision = self.redo_stack.pop()
            self.update(); self.changed.emit()

    def clear(self):
        self.end_stroke()
        self.redo_stack.clear(); self._trim(self.image.sizeInBytes())
        before = (self.image, self.revision)
        self.image = QImage(WIDTH, HEIGHT, QImage.Format.Format_ARGB32_Premultiplied)
        self.image.fill(Qt.GlobalColor.transparent)
        if self.image != before[0]:
            self.undo_stack.append(before); self._serial += 1; self.revision = self._serial
        self._trim(); self.update(); self.changed.emit()

    def target_rect(self):
        size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width()-size.width())/2, (self.height()-size.height())/2, size.width(), size.height())

    def _logical(self, point):
        rect = self.target_rect()
        return QPointF((point.x()-rect.x())*WIDTH/rect.width(), (point.y()-rect.y())*HEIGHT/rect.height())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.target_rect().contains(event.position()):
            self.begin_stroke(self._logical(event.position())); event.accept()

    def mouseMoveEvent(self, event):
        if self._point is not None:
            self.move_stroke(self._logical(event.position())); event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.end_stroke(); event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            theme = self.manager.theme
            painter.fillRect(self.rect(), QColor(theme.button_surface))
            target = self.target_rect()
            from .state import ThemeMode
            painter.fillRect(target, QColor('#181614' if self.manager.state.mode is ThemeMode.DARK else '#F3EEE6'))
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, self.image)
            painter.setPen(QColor(theme.ink_faint)); painter.drawRect(target.adjusted(0,0,-1,-1))
        finally:
            painter.end()
