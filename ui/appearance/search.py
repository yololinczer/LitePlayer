"""Scoped presentation of existing search widgets; no providers or result state."""
import re
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QPainter, QPalette, QColor
from PyQt6.QtWidgets import QWidget
from .sketch import draw_path
from .states import StateBlock


def _declarations(text, theme):
    colors = {'#121212': theme.bg_canvas, '#181818': theme.bg_surface,
              '#282828': theme.hover_fill, '#FFFFFF': theme.text_primary,
              '#B3B3B3': theme.text_secondary, '#1DB954': theme.button_active,
              '#1ED760': theme.hover_fill}
    def declaration(match):
        name, value = match.group(1), match.group(2)
        for old, new in colors.items():
            replacement = theme.ink_faint if name.startswith('border') else new
            value = re.sub(re.escape(old), replacement, value, flags=re.I)
        return name + ':' + value + ';'
    return re.sub(r'([\w-]+)\s*:([^;]+);?', declaration, text)


def scoped_legacy_style(widget, theme):
    """Keep existing geometry/font declarations, replace only local colors.

    Store the immutable original template on the widget, not in a page cache
    that could retain deleted result widgets across category switches.
    """
    template = widget.property('_appearanceSearchTemplate')
    if template is None:
        template = widget.styleSheet()
        widget.setProperty('_appearanceSearchTemplate', template)
    if not template:
        return ''
    style_id = widget.property('appearanceSearchStyleId')
    if style_id is None:
        style_id = str(id(widget))
        widget.setProperty('appearanceSearchStyleId', style_id)
    if '{' not in template:
        template = f'{widget.metaObject().className()} {{{template}}}'
    def rule(match):
        selectors=[]
        for selector in match.group(1).split(','):
            selector=re.sub(r'\b(Q\w+|ElidedLabel)\b',
                            lambda token: token.group(0)+f'[appearanceSearchStyleId="{style_id}"]',selector.strip())
            selectors.append(selector)
        declarations = match.group(2)
        # Fixed grid cards already own 16px Qt layout margins. Do not also
        # apply inherited browser-like QFrame padding to their QLabel children.
        if widget.property('compactArtistCard') or widget.metaObject().className() == 'AlbumCard':
            declarations = re.sub(r'padding\s*:\s*16px\s*;', '', declarations)
        return ', '.join(selectors)+' {'+_declarations(declarations,theme)+'}'
    return re.sub(r'([^{}]+)\{([^{}]*)\}',rule,template)


def apply_search_theme(root, theme):
    root.setProperty('appearanceSearchRoot', True)
    root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    for widget in [root, *root.findChildren(QWidget)]:
        if widget.property('compactArtistCard'):
            # The existing compact layout moves these labels out of a hidden
            # staging owner. Reparenting does not clear their explicit hide.
            for name in ('_avatar_label', '_name_label', '_followers_label'):
                getattr(widget, name).show()
        widget.setProperty('appearanceSearch', True)
        widget._appearance_theme = theme
        if isinstance(widget, StateBlock):
            widget.apply_theme(theme)
            continue
        if hasattr(widget, '_active') and hasattr(widget, '_update_style'):
            widget._update_style()
            continue
        style=scoped_legacy_style(widget,theme)
        if widget is root:
            style += f'''
QWidget[appearanceSearchRoot="true"] {{ background: {theme.bg_canvas}; color: {theme.text_primary}; }}
QLabel[appearanceSearch="true"] {{ color: {theme.text_primary}; }}
QPushButton[appearanceSearch="true"] {{ background: {theme.button_surface}; color: {theme.text_primary}; border-color: {theme.ink_faint}; }}
QPushButton[appearanceSearch="true"]:hover {{ background: {theme.hover_fill}; }}
QPushButton[appearanceSearch="true"]:focus {{ border-color: {theme.focus_ink}; }}
'''
        if style and widget.styleSheet()!=style:
            widget.setStyleSheet(style)
        widget.update()


def tab_style(theme, active):
    return f'''
QPushButton[appearanceSearch="true"] {{
    background: {theme.selected_fill if active else 'transparent'};
    color: {theme.text_primary}; border: none; border-radius: 16px;
    padding: 8px 16px; font-size: 13px; font-weight: {600 if active else 500};
}}
QPushButton[appearanceSearch="true"]:hover {{ background: {theme.hover_fill}; }}
'''


def paint_focus(widget, *, active=False):
    theme = getattr(widget, '_appearance_theme', None)
    if theme is None:
        return
    painter=QPainter(widget)
    try:
        if active:
            draw_path(painter,'underline',QRectF(12,widget.height()-4,min(24,widget.width()-24),3),
                      color=theme.selected_edge,dpr=widget.devicePixelRatioF())
        if widget.hasFocus():
            draw_path(painter,'brackets',QRectF(widget.rect()).adjusted(2,2,-2,-2),
                      color=theme.focus_ink,dpr=widget.devicePixelRatioF())
    finally:
        painter.end()


def apply_search_input_theme(widget, theme):
    widget.setObjectName('appearanceSearchInput')
    style=f'''
QLineEdit#appearanceSearchInput {{ background: {theme.bg_surface}; color: {theme.text_primary}; border-color: {theme.ink_faint}; }}
QLineEdit#appearanceSearchInput:focus {{ border-color: {theme.focus_ink}; }}
'''
    if widget.styleSheet()!=style:
        widget.setStyleSheet(style)
    palette=widget.palette();palette.setColor(QPalette.ColorRole.PlaceholderText,QColor(theme.text_muted));widget.setPalette(palette)
