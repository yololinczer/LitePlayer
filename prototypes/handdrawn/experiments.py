"""Offline comparison sheet; changes presentation attributes, never demo data/layout."""
import argparse
from pathlib import Path
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPainter
from PyQt6.QtWidgets import QApplication
from .demo import DemoWindow
from .delegates import artwork
from .texture import CanvasSurface
from .verify import settle


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    app=QApplication([]);w=DemoWindow();w.show();settle(app)
    sheet=QImage(1100,840,QImage.Format.Format_RGB32);sheet.fill(QColor('#12110F'))
    painter=QPainter(sheet);painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform);painter.setPen(QColor('#F4EFE5'));painter.setFont(QFont(app.font().family(),11))
    for col,kind in enumerate(('neutral','paper','fiber')):
        for surface in [w.page,w.sidebar,w.player,w.drawer,w.view]:
            surface.texture_kind=kind;surface.texture_level=1;surface._prepare_texture();surface.update()
        settle(app)
        painter.drawText(20+col*360,25,f'Material: {("neutral grain","warm paper grain","soft fibers — chosen")[col]}')
        painter.drawImage(20+col*360,40,w.page.grab(QRect(0,0,340,170)).toImage())
    for surface in [w.page,w.sidebar,w.player,w.drawer,w.view]:
        surface.texture_kind="fiber";surface.texture_level=1;surface._prepare_texture();surface.update()
    for col,tone in enumerate(('base','surface')):
        w.player.tone=tone;w.player._prepare_texture();w.player.update();settle(app)
        painter.drawText(20+col*540,245,f'PlayerBar: {tone}'+(' — chosen' if tone=='surface' else ''))
        painter.drawImage(QRect(20+col*540,260,520,72),w.player.grab().toImage())
    w.player.tone='surface';w.player._prepare_texture()
    for col,inverted in enumerate((False,True)):
        w.player.play.inverted_play=inverted;w.player.play.update();settle(app)
        painter.drawText(20+col*280,375,'Play: '+('inverted — chosen' if inverted else 'outline'))
        painter.drawImage(QRect(20+col*280,390,100,100),w.player.play.grab().toImage())
    for col,mode in enumerate(('neutral','contrast','current')):
        # Explicitly prepare experimental assets before presenting them.
        pixmap=artwork(0,180,w.devicePixelRatioF(),mode)
        painter.drawText(20+col*360,535,('Iteration 3: neutral','A: warm print — chosen','B: current +26%')[col])
        painter.drawImage(QRect(20+col*360,555,220,220),pixmap.toImage())
    painter.end();sheet.save(str(args.output/'warm-experiments.png'))
    previous=QImage(str(args.output.parent/'contrast'/'contrast-wide.png'))
    current=QImage(str(args.output/'warm-wide.png'))
    if not previous.isNull() and not current.isNull():
        comparison=QImage(previous.width()+current.width(),max(previous.height(),current.height())+40,QImage.Format.Format_RGB32)
        comparison.fill(QColor('#12110F'))
        pen=QPainter(comparison);pen.setPen(QColor('#F4EFE5'));pen.setFont(QFont(app.font().family(),12))
        pen.drawText(20,26,'Iteration 3 — Neutral High Contrast')
        pen.drawText(previous.width()+20,26,'Iteration 4 — Warm Charcoal / Ivory')
        pen.drawImage(0,40,previous);pen.drawImage(previous.width(),40,current);pen.end()
        comparison.save(str(args.output/'warm-comparison.png'))
    w.close()

if __name__=='__main__':main()
