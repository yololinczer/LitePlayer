"""Bounded image decoding and protected, prepared canvas composition. No blur."""
from collections import OrderedDict
from math import sqrt
from pathlib import Path
from PyQt6.QtCore import QRectF,QSize,Qt
from PyQt6.QtGui import QColor,QImage,QImageReader,QPainter,QPixmap
from .theme_manager import BackgroundMode,ThemeMode
from .texture import _tile

def load_image(path):
    path=Path(path)
    if path.stat().st_size>25*1024*1024:raise ValueError('Изображение больше 25 МБ')
    reader=QImageReader(str(path));reader.setAutoTransform(True)
    if bytes(reader.format()).lower() not in (b'png',b'jpg',b'jpeg',b'webp'):
        raise ValueError('Поддерживаются PNG / JPEG / WebP')
    size=reader.size()
    if not size.isValid() or size.width()*size.height()>16_000_000:
        raise ValueError('Недопустимый размер изображения (максимум 16 мегапикселей)')
    if size.width()>1920 or size.height()>1080:
        size.scale(QSize(1920,1080),Qt.AspectRatioMode.KeepAspectRatio);reader.setScaledSize(size)
    image=reader.read()
    if image.isNull():raise ValueError(reader.errorString())
    return image

class BackgroundRenderer:
    LIMIT=8;BYTE_LIMIT=32*1024*1024;PIXEL_LIMIT=2_000_000
    def __init__(self,manager):
        self.manager=manager;self.cache=OrderedDict();self.hits=0;self.misses=0

    def render(self,size,dpr,tone='canvas'):
        manager=self.manager
        if manager.background==BackgroundMode.DEFAULT or manager.image.isNull():return None
        width,height=max(1,size.width()),max(1,size.height())
        factor=min(float(dpr),sqrt(self.PIXEL_LIMIT/(width*height)))
        physical=QSize(max(1,round(width*factor)),max(1,round(height*factor)))
        key=(manager.mode.value,manager.background.value,manager.image_generation,
             manager.background_intensity,manager.contrast_protection,manager.scaling,
             width,height,round(dpr,3),tone)
        if key in self.cache:
            self.hits+=1;self.cache.move_to_end(key);return self.cache[key]
        self.misses+=1
        image=QImage(physical,QImage.Format.Format_RGB32)
        base=QColor(manager.tokens[tone]);image.fill(base)
        painter=QPainter(image);painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        source=manager.image
        ratio=(max if manager.scaling=='Fill' else min)(physical.width()/source.width(),physical.height()/source.height())
        w,h=source.width()*ratio,source.height()*ratio
        painter.drawImage(QRectF((physical.width()-w)/2,(physical.height()-h)/2,w,h),source)
        # A mandatory veil remains even when additional protection is disabled.
        # At maximum user intensity effective source opacity is 4.5/6% ON,
        # 10/12% OFF. Arbitrary bright/dark images cannot dominate small text.
        cap=(.045 if manager.mode==ThemeMode.DARK else .06) if manager.contrast_protection else (.10 if manager.mode==ThemeMode.DARK else .12)
        alpha=cap*manager.background_intensity/100
        painter.setOpacity(1-alpha);painter.fillRect(image.rect(),base)
        painter.setOpacity(.12)
        tile=QPixmap(_tile(base.name(),max(.1,round(factor,3)),2,'painted'))
        tile.setDevicePixelRatio(1)
        painter.drawTiledPixmap(image.rect(),tile)
        painter.end();pixmap=QPixmap.fromImage(image)
        self.cache[key]=pixmap
        while len(self.cache)>self.LIMIT or self.bytes()>self.BYTE_LIMIT:self.cache.popitem(last=False)
        return pixmap

    def bytes(self):return sum(p.width()*p.height()*4 for p in self.cache.values())
    def cache_info(self):return dict(size=len(self.cache),limit=self.LIMIT,bytes=self.bytes(),byte_limit=self.BYTE_LIMIT,hits=self.hits,misses=self.misses)
