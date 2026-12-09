"""Scoped lyrics rendering; timeline, seek and auto-scroll stay in LyricsWidget."""
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QPainter
from .sketch import draw_path


def stylesheet(t):
    return f'''
QWidget#appearanceLyrics {{ background: {t.bg_canvas}; color: {t.text_primary}; }}
QScrollArea[appearanceLyricsScroll="true"] {{ background: {t.bg_canvas}; border: none; }}
QWidget[appearanceLyricsContainer="true"] {{ background: {t.bg_canvas}; }}
QLabel[lyricsContent="true"][appearanceLyricsLine="true"] {{ color: {t.text_primary}; background: transparent; }}
QLabel[lyricsLine="true"][appearanceLyricsLine="true"] {{ color: {t.text_muted}; background: transparent; }}
QLabel[lyricsLine="true"][appearanceLyricsLine="true"][nearLyricsLine="true"] {{ color: {t.text_secondary}; }}
QLabel[lyricsLine="true"][appearanceLyricsLine="true"]:hover {{ color: {t.text_primary}; background: {t.hover_fill}; }}
QLabel[lyricsLine="true"][appearanceLyricsLine="true"][currentLyricsLine="true"] {{ color: {t.text_primary}; font-weight: 700; background: transparent; }}
QLabel[lyricsLine="true"][appearanceLyricsLine="true"][currentLyricsLine="true"]:hover {{ color: {t.text_primary}; background: {t.hover_fill}; }}
'''


def paint_active_marker(label, theme):
    if theme is not None and label._is_active:
        painter = QPainter(label)
        draw_path(painter, 'underline', QRectF(16, label.height()-4, 28, 3),
                  color=theme.pigment_primary, dpr=label.devicePixelRatioF())
        painter.end()


def update_nearby(widget, previous, current):
    # Only previous/current neighbours need repolishing; no timeline scan.
    indices = {i for base in (previous, current) for i in (base-1, base+1) if 0 <= i < len(widget._line_labels)}
    for i in indices:
        label = widget._line_labels[i]
        value = current >= 0 and abs(i-current)==1
        if label.property('nearLyricsLine') != value:
            label.setProperty('nearLyricsLine', value)
            label.style().unpolish(label)
            label.style().polish(label)
            label.update()
