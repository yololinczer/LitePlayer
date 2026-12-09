"""Offline material/Play/artwork alternatives; fixed data and native Qt painting."""
import argparse
from pathlib import Path
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPainter
from PyQt6.QtWidgets import QApplication
from .demo import DemoWindow
from .tokens import PALETTES, COLORS
from .texture import _tile
from .delegates import artwork
from .painted_verify import SLUGS
from .verify import settle

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    app=QApplication([]);w=DemoWindow();w.show();settle(app)
    sheet=QImage(1440,5*450,QImage.Format.Format_RGB32)
    painter=QPainter(sheet);painter.setFont(QFont(app.font().family(),11))
    for i,name in enumerate(PALETTES):
        w.palette_selector.setCurrentText(name);settle(app);y=i*450
        painter.fillRect(0,y,1440,450,QColor(COLORS['base']));painter.setPen(QColor(COLORS['text']))
        painter.drawText(20,y+25,name+' — material / Play / artwork')
        for j,kind in enumerate(('neutral','fiber','painted')):
            painter.drawText(20+j*160,y+55,kind)
            painter.drawTiledPixmap(QRect(20+j*160,y+70,145,110),_tile(COLORS['canvas'],1,2,kind))
        for j,variant in enumerate(('paper','pigment','outline')):
            button=w.player.play;button.play_variant=variant;button.inverted_play=variant!='outline'
            button.update();settle(app)
            painter.drawText(540+j*120,y+55,variant)
            painter.drawImage(QRect(540+j*120,y+70,86,86),button.grab().toImage())
        for j,mode in enumerate(('neutral','pigment','contrast')):
            painter.drawText(960+j*155,y+55,('neutral','pigment tint','paper highlights')[j])
            painter.drawImage(QRect(960+j*155,y+70,140,140),artwork(0,140,1,mode).toImage())
        # State specimen with selected, playing and focus visible together.
        w.states.setCurrentText('Selected');w.view.setFocus();settle(app)
        painter.drawImage(20,y+235,w.view.viewport().grab(QRect(0,0,min(1380,w.view.width()),174)).toImage())
    painter.end();sheet.save(str(args.output/'painted-experiments.png'))
    comparison=QImage(3*720,2*490,QImage.Format.Format_RGB32);comparison.fill(QColor('#12110F'))
    painter=QPainter(comparison);painter.setFont(QFont(app.font().family(),12));painter.setPen(QColor('#F4EEE3'))
    sources=[('Iteration 4 — Warm',args.output.parent/'warm'/'warm-wide.png')]
    sources.extend((name,args.output/slug/'painted-wide.png') for name,slug in zip(PALETTES,SLUGS))
    for i,(name,path) in enumerate(sources):
        x=(i%3)*720;y=(i//3)*490
        image=QImage(str(path))
        if image.isNull():raise RuntimeError(f'Missing comparison input: {path}')
        painter.drawText(x+14,y+25,name);painter.drawImage(QRect(x,y+40,720,450),image)
    painter.end();comparison.save(str(args.output/'painted-comparison.png'))
    w.close()

if __name__=='__main__':main()
