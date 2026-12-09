"""Background-only canvas grain. A cached tile, never generated during repaint."""
from functools import lru_cache
from math import ceil
from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QFrame, QListView
from .tokens import COLORS

@lru_cache(maxsize=32)
def _tile(base, dpr, intensity=1, kind="fiber"):
    size = ceil(64*dpr)
    color = QColor(base)
    # Build the fixed 64 logical texels once, then expand rows at the target DPR.
    # QImage pixelColor/setPixelColor calls are unnecessary for opaque material.
    logical=[]
    for ly in range(64):
        row=bytearray()
        for lx in range(64):
            grain = ((lx*37 + ly*61 + (lx*ly)%17) % 3) - 1
            if kind in ('fiber', 'painted'):
                light = (ly + (lx//12)*3)%17==0 and lx%12<8
                dark = (ly + (lx//15)*2)%23==4 and lx%15<6
                delta = (1 if light else -1 if dark else grain if (lx+ly)%5==0 else 0)*intensity
                if kind == 'painted' and (lx+(ly//9)*2)%19==0 and ly%9<5:
                    delta = -intensity
            else:delta = grain*intensity
            paper_blue = 1 if kind=='paper' and intensity and (lx*7+ly*11)%29==0 else 0
            row.extend((max(0,min(255,color.red()+delta)),
                        max(0,min(255,color.green()+delta)),
                        max(0,min(255,color.blue()+delta-paper_blue))))
        logical.append(bytes(row))
    coordinates=[min(63,int(i/dpr)) for i in range(size)]
    stride=(size*3+3)&~3
    padding=bytes(stride-size*3)
    expanded=[b''.join(row[x*3:x*3+3] for x in coordinates)+padding for row in logical]
    pixels=b''.join(expanded[y] for y in coordinates)
    image=QImage(pixels,size,size,stride,QImage.Format.Format_RGB888)
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(dpr)
    return pixmap

class CanvasSurface(QFrame):
    def __init__(self, parent=None, tone='canvas'):
        super().__init__(parent)
        self.tone = tone
        self.sketch_enabled = True
        self.texture_level = 2
        self.texture_kind = "painted"
        self._texture = None
        self._texture_key = None
        self.background_provider = None
        self._background = None

    def _prepare_texture(self):
        # Called at construction/show/DPR change rather than inside paintEvent.
        self._background = self.background_provider.render(self.size(),self.devicePixelRatioF(),self.tone) if self.background_provider else None
        key = (COLORS[self.tone], round(self.devicePixelRatioF(), 3), self.texture_level, self.texture_kind)
        if key != self._texture_key:
            self._texture = _tile(*key); self._texture_key = key

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._prepare_texture()

    def showEvent(self, event):
        self._prepare_texture()
        super().showEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._prepare_texture(); self.update()
        return super().event(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        if self._background is not None:
            painter.drawPixmap(self.rect(), self._background)
        elif self.sketch_enabled and self._texture is not None:
            painter.drawTiledPixmap(self.rect(), self._texture)
        else:
            painter.fillRect(self.rect(), QColor(COLORS[self.tone]))
        painter.end()

class CanvasListView(QListView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sketch_enabled = True
        self.texture_level = 2
        self.texture_kind = "painted"
        self._texture = None
        self._texture_key = None
        self.background_provider = None
        self._background = None
        self.viewport().setAutoFillBackground(False)

    def _prepare_texture(self):
        self._background = self.background_provider.render(self.viewport().size(),self.devicePixelRatioF(),'canvas') if self.background_provider else None
        key=(COLORS['canvas'],round(self.devicePixelRatioF(),3),self.texture_level, self.texture_kind)
        if key != self._texture_key:
            self._texture=_tile(*key); self._texture_key=key

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._prepare_texture()

    def showEvent(self, event):
        self._prepare_texture(); super().showEvent(event)

    def event(self, event):
        if event.type()==QEvent.Type.DevicePixelRatioChange:
            self._prepare_texture(); self.viewport().update()
        return super().event(event)

    def paintEvent(self, event):
        painter=QPainter(self.viewport())
        if self._background is not None:
            painter.drawPixmap(self.viewport().rect(), self._background)
        elif self.sketch_enabled and self._texture is not None:
            painter.drawTiledPixmap(event.rect(), self._texture, event.rect().topLeft())
        else:
            painter.fillRect(event.rect(), QColor(COLORS['canvas']))
        painter.end()
        super().paintEvent(event)

def cache_info():
    return _tile.cache_info()._asdict()
