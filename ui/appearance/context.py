"""Presentation adapters for existing Artist/Album pages; no provider ownership."""
import re
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QWidget, QStyledItemDelegate, QStyle, QPushButton
from ui.elided_label import ElidedLabel
from .search import scoped_legacy_style, apply_search_theme
from .sketch import draw_path
from .track import TrackPresentation, TrackPainter


class AccentTitle(ElidedLabel):
    def paintEvent(self, event):
        super().paintEvent(event)
        theme = getattr(self, '_appearance_theme', None)
        if theme is not None:
            painter = QPainter(self)
            draw_path(painter, 'underline', QRectF(0, self.height()-3, 28, 3),
                      color=theme.pigment_primary, dpr=self.devicePixelRatioF())
            painter.end()


def apply_context_theme(root, theme, name, *, widgets=None):
    from ui.spotify_search_widget import AlbumCard
    root.setObjectName(name)
    extra = {'#22c55e': theme.button_surface, '#2fdb6e': theme.hover_fill,
             '#1ba852': theme.selected_fill, '#0a0a0a': theme.text_primary,
             '#a0a0a0': theme.text_secondary, '#909090': theme.text_secondary,
             '#e0e0e0': theme.text_primary, '#2a2a2a': theme.selected_fill}
    targets = [root, *root.findChildren(QWidget)] if widgets is None else widgets
    cards = [widget for widget in targets if isinstance(widget, AlbumCard)]
    for widget in targets:
        if any(widget is card or card.isAncestorOf(widget) for card in cards):
            continue
        if not widget.property('appearanceContext'):
            widget.setProperty('appearanceContext', True)
        widget._appearance_theme = theme
        style = scoped_legacy_style(widget, theme)
        for old, color in extra.items():
            style = re.sub(re.escape(old), color, style, flags=re.I)
        # Header layout already owns margins; QFrame padding also reaches
        # child labels under legacy unqualified inline declaration rules.
        if widget.property('contextHeader'):
            style = re.sub(r'padding\s*:\s*24px\s*;', '', style)
        if widget is root:
            style += f'''
QWidget#{name} {{ background: {theme.bg_canvas}; color: {theme.text_primary}; }}
QLabel[appearanceContext="true"] {{ color: {theme.text_primary}; }}
QPushButton[appearanceContext="true"] {{ background: {theme.button_surface}; color: {theme.text_primary}; border-color: {theme.ink_faint}; }}
QPushButton[appearanceContext="true"]:hover {{ background: {theme.hover_fill}; }}
QPushButton[appearanceContext="true"]:focus {{ border: 1px solid {theme.focus_ink}; }}
QPushButton[appearanceContext="true"]:disabled {{ color: {theme.disabled_text}; }}
QHeaderView[appearanceContext="true"]::section {{ background: {theme.bg_surface}; color: {theme.text_secondary}; }}
QLabel[appearanceContext="true"][contextPlaying="true"] {{ font-weight: 700; }}
'''
        if style != widget.styleSheet():
            widget.setStyleSheet(style)
        widget.update()
    for card in cards:
        apply_search_theme(card, theme)


def prepare_track_keys(view, owner):
    """Identity normalization happens when data is attached, never in paint."""
    data = (view._top_tracks if hasattr(view, '_top_tracks') else
            [row._track_data for row in view._track_items])
    keys = []
    for track in data:
        if not isinstance(track, dict):
            track = view._to_track_dict(track)
        try:
            keys.append(owner._playlist._track_key(owner._metadata_from_data(track)))
        except (ValueError, TypeError, OSError, RuntimeError):
            keys.append(None)
    view._presentation_keys = keys
    if hasattr(view, '_track_items'):
        for row, key in zip(view._track_items, keys):
            row._presentation_key = key
            row._appearance_owner = owner


def is_playing(owner, key):
    model = getattr(owner, '_queue_model', None)
    return bool(key and model is not None and model.accepted and model.playing and
                key == owner._playing_queue_key)


def paint_album_row(row):
    theme = row._appearance_theme
    playing = is_playing(getattr(row, '_appearance_owner', None), getattr(row, '_presentation_key', None))
    focused = row.hasFocus() or any(child.hasFocus() for child in row.findChildren(QPushButton))
    available = row._track_data.get('availability', 'AVAILABLE') == 'AVAILABLE'
    item = TrackPresentation(getattr(row, '_presentation_key', '') or '', None, '', '', '', 0,
                             None, '', available, False, playing, focused, row.underMouse())
    painter = QPainter(row)
    TrackPainter.paint_cell(painter, row.rect(), item, theme, row.devicePixelRatioF(), row.font(), '')
    if playing:
        draw_path(painter, 'playing', QRectF(3, row.height()/2-9, 10, 18),
                  color=theme.playing_marker, dpr=row.devicePixelRatioF())
    painter.end()


class ArtistTrackDelegate(QStyledItemDelegate):
    def __init__(self, view, owner):
        super().__init__(view.track_table)
        self.view = view
        self.owner = owner

    def paint(self, painter, option, index):
        flags = option.state
        key = self.view._presentation_keys[index.row()]
        data = self.view._top_tracks[index.row()]
        available = not isinstance(data, dict) or data.get('availability', 'AVAILABLE') == 'AVAILABLE'
        item = TrackPresentation(key or '', None, '', '', '', 0, None, '', available,
                                 bool(flags & QStyle.StateFlag.State_Selected),
                                 is_playing(self.owner, key),
                                 bool(flags & QStyle.StateFlag.State_HasFocus),
                                 bool(flags & QStyle.StateFlag.State_MouseOver))
        TrackPainter.paint_cell(painter, option.rect, item, self.view._theme,
                                painter.device().devicePixelRatioF(), option.font,
                                index.data() or '', title_column=index.column()==0,
                                metrics=option.fontMetrics)
