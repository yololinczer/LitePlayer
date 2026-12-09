"""Read-only recommendation presentation adapters; no service or stats access."""
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QPushButton
from .context import is_playing
from .search import scoped_legacy_style
from .sketch import draw_path
from .track import TrackPresentation, TrackPainter


def apply_recommendations_theme(page, theme):
    page.setObjectName('appearanceRecommendations')
    page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    page.refresh_button.setProperty('appearanceRecommendationAction', True)
    style = f'''
QWidget#appearanceRecommendations {{ background: {theme.bg_canvas}; color: {theme.text_primary}; }}
QWidget[appearanceRole="recommendationSection"], QWidget[appearanceRole="recommendationContent"] {{ background: transparent; }}
QScrollArea[appearanceRole="recommendationScroll"] {{ background: transparent; border: none; }}
QLabel[appearanceRecommendationArtwork="true"] {{ color: {theme.text_primary}; }}
QPushButton[appearanceRecommendationAction="true"] {{ background: {theme.button_surface}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; border-radius: 6px; padding: 7px 12px; }}
QPushButton[appearanceRecommendationAction="true"]:hover {{ background: {theme.hover_fill}; }}
QPushButton[appearanceRecommendationAction="true"]:pressed {{ background: {theme.selected_fill}; }}
QPushButton[appearanceRecommendationAction="true"]:focus {{ border-color: {theme.focus_ink}; }}
QPushButton[appearanceRecommendationAction="true"]:disabled {{ color: {theme.disabled_text}; }}
QPushButton[appearanceRecommendationRowAction="true"] {{ background: {theme.button_surface}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; border-radius: 5px; }}
QPushButton[appearanceRecommendationRowAction="true"]:hover {{ background: {theme.hover_fill}; }}
QPushButton[appearanceRecommendationRowAction="true"]:pressed {{ background: {theme.selected_fill}; }}
QPushButton[appearanceRecommendationRowAction="true"]:focus {{ border-color: {theme.focus_ink}; }}
QPushButton[appearanceRecommendationRowAction="true"]:disabled {{ color: {theme.disabled_text}; }}
'''
    if page.styleSheet() != style:
        page.setStyleSheet(style)
    for label in (page._heading_title, page.context_label, *page._section_titles):
        label._appearance_theme = theme
        style = scoped_legacy_style(label, theme)
        # AccentTitle is a QLabel subclass with a custom Qt class name.
        # The reused helper recognizes legacy Qt/ElidedLabel selector names.
        style = style.replace('AccentTitle {',
                              f'QLabel[appearanceSearchStyleId="{label.property("appearanceSearchStyleId")}"] {{')
        if style != label.styleSheet():
            label.setStyleSheet(style)
        label.update()
    for status, layout in page.sections.values():
        status.apply_theme(theme)
        for i in range(layout.count()):
            row = layout.itemAt(i).widget()
            apply_recommendation_row_theme(row, theme)


def apply_recommendation_row_theme(row, theme):
    row._appearance_theme = theme
    row._cover_label.setProperty("appearanceRecommendationArtwork", True)
    for button in (row._next_btn, row._queue_btn, row._play_btn):
        button.setProperty('appearanceRecommendationRowAction', True)
    # Only the three visible legacy labels own color/font declarations.
    # Hidden playlist/type controls and layout widgets need no theme work.
    for widget in (row, row._cover_label, row._title_label, row._subtitle_label):
        style = scoped_legacy_style(widget, theme)
        if style != widget.styleSheet():
            widget.setStyleSheet(style)


def paint_recommendation_row(row):
    theme = row._appearance_theme
    playing = is_playing(getattr(row, '_appearance_owner', None), row._presentation_key)
    focused = row.hasFocus() or any(button.hasFocus() for button in row.findChildren(QPushButton))
    item = TrackPresentation(row._presentation_key, None, '', '', '', 0, None, '',
                             row._raw_data.get('availability', 'AVAILABLE') == 'AVAILABLE',
                             False, playing, focused, row.underMouse())
    painter = QPainter(row)
    try:
        TrackPainter.paint_cell(painter, row.rect(), item, theme, row.devicePixelRatioF(), row.font(), '')
        if playing:
            draw_path(painter, 'playing', QRectF(3, row.height()/2-9, 10, 18),
                      color=theme.playing_marker, dpr=row.devicePixelRatioF())
    finally:
        painter.end()
