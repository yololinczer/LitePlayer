"""Necessary legacy/popup Light coverage, scoped to one production window."""
import re
from functools import lru_cache
from weakref import WeakSet
from PyQt6.QtCore import QObject, QEvent, pyqtSlot
from PyQt6.QtGui import QPalette, QColor
from PyQt6.QtWidgets import QApplication, QWidget, QDialog, QMenu
from PyQt6.sip import isdeleted

DARK = {'#121212','#141414','#181818','#1a1a1a','#1e1e1e','#262626','#282828','#2a2a2a','#333333','#3a3a3a'}
SECONDARY = {'#555555','#6e6e6e','#888888','#8a8a8a','#8a8a8a','#a0a0a0','#b0b0b0','#b3b3b3'}
ACCENTS = {'#3ddc84','#55e89c','#2a5c3f','#7c4dff','#6a3de6','#8e66ff','#9b74ff','#a855f7'}


@lru_cache(maxsize=128)
def retint_stylesheet(template, theme):
    def rule(match):
        selector, body = match.groups()
        def declaration(part):
            name, value = part.groups()
            def color(token):
                old=token.group().lower()
                if name in ('color','selection-color'):
                    return theme.error_text if old=='#ff6b6b' else theme.disabled_text if ':disabled' in selector else theme.text_secondary if old in SECONDARY else theme.pigment_primary if old in ACCENTS else theme.text_primary
                if name.startswith('border'):
                    if 'QCheckBox' in selector and ':checked' in selector and old in ACCENTS:
                        return theme.selected_edge
                    return theme.focus_ink if ':focus' in selector else theme.ink_faint
                if 'background' in name:
                    if name=='selection-background-color' or ':selected' in selector:return theme.selected_fill
                    if old in ACCENTS:
                        if 'QCheckBox' in selector and ':checked' in selector:
                            return theme.pigment_primary
                        return theme.progress_accent if 'QSlider' in selector or 'QProgressBar' in selector else theme.selected_fill
                    return theme.bg_canvas if old in ('#121212','#141414') else theme.bg_surface if old in ('#181818','#1e1e1e') else theme.bg_elevated if old in DARK else theme.bg_surface
                return token.group()
            value=re.sub(r'#[0-9a-fA-F]{6}\b',color,value)
            # Legacy translucent white/purple hover washes become neutral fills.
            if 'background' in name:value=re.sub(r'rgba?\([^)]*\)',theme.hover_fill,value)
            return name+':'+value+';'
        return selector+'{'+re.sub(r'([\w-]+)\s*:([^;{}]+);?',declaration,body)+'}'
    return re.sub(r'([^{}]+)\{([^{}]*)\}',rule,template)


def theme_palette(theme):
    palette=QPalette()
    for role,color in ((QPalette.ColorRole.Window,theme.bg_canvas),(QPalette.ColorRole.Base,theme.bg_surface),
                       (QPalette.ColorRole.AlternateBase,theme.bg_elevated),(QPalette.ColorRole.Button,theme.button_surface),
                       (QPalette.ColorRole.WindowText,theme.text_primary),(QPalette.ColorRole.Text,theme.text_primary),
                       (QPalette.ColorRole.ButtonText,theme.text_primary),(QPalette.ColorRole.Highlight,theme.selected_fill),
                       (QPalette.ColorRole.HighlightedText,theme.text_primary),(QPalette.ColorRole.ToolTipBase,theme.bg_elevated),
                       (QPalette.ColorRole.ToolTipText,theme.text_primary),(QPalette.ColorRole.Link,theme.pigment_primary)):
        palette.setColor(role,QColor(color))
    for role in (QPalette.ColorRole.WindowText,QPalette.ColorRole.Text,QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled,role,QColor(theme.disabled_text))
    return palette


@lru_cache(maxsize=2)
def window_stylesheet(mode):
    from ui.styles import get_default_stylesheet
    from .state import AppearanceState
    from .tokens import resolve_theme
    # Legacy fallback has neutral ink; pigment consumers own the accents.
    # Avoid repolishing the whole application for a pigment-only update.
    return retint_stylesheet(get_default_stylesheet(),resolve_theme(AppearanceState(mode)))


def apply_legacy_surface(root,theme):
    root.setProperty('appearanceLegacySurface',True)
    for widget in (root,*root.findChildren(QWidget)):
        widget.setProperty('appearanceLegacyControl',True)
        template=widget.property('_appearanceLegacyTemplate')
        if template is None:
            template=widget.styleSheet();widget.setProperty('_appearanceLegacyTemplate',template)
        if template:
            if '{' not in template:template=f'QWidget {{{template}}}'
            identity=widget.property('appearanceLegacyStyleId') or str(id(widget))
            widget.setProperty('appearanceLegacyStyleId',identity)
            def scope(match):
                selectors=[]
                for selector in match.group(1).split(','):
                    selector=selector.strip()
                    first=re.match(r'(Q\w+)',selector)
                    if first and widget.inherits(first.group()):
                        selector=selector.replace(first.group(),first.group()+f'[appearanceLegacyStyleId="{identity}"]',1)
                    else:
                        selector=f'QWidget[appearanceLegacyStyleId="{identity}"] '+selector
                    selectors.append(selector)
                return ', '.join(selectors)+'{'+match.group(2)+'}'
            style=retint_stylesheet(re.sub(r'([^{}]+)\{([^{}]*)\}',scope,template),theme)
        else:style=''
        if widget is root:
            style+=f'''
QWidget[appearanceLegacySurface="true"] {{ background: {theme.bg_canvas}; color: {theme.text_primary}; }}
QLabel[appearanceLegacyControl="true"] {{ color: {theme.text_primary}; }}
QPushButton[appearanceLegacyControl="true"] {{ background: {theme.button_surface}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; border-radius: 5px; padding: 5px 10px; }}
QPushButton[appearanceLegacyControl="true"]:hover {{ background: {theme.hover_fill}; }}
QPushButton[appearanceLegacyControl="true"]:focus {{ border-color: {theme.focus_ink}; }}
QPushButton[appearanceLegacyControl="true"]:disabled {{ color: {theme.disabled_text}; }}
QMenu[appearanceLegacySurface="true"] {{ background: {theme.bg_elevated}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; padding: 6px; }}
QMenu[appearanceLegacySurface="true"]::item {{ padding: 6px 16px; }}
QMenu[appearanceLegacySurface="true"]::item:selected {{ background: {theme.selected_fill}; color: {theme.text_primary}; }}
QMenu[appearanceLegacySurface="true"]::item:disabled {{ color: {theme.disabled_text}; }}
QLineEdit[appearanceLegacyControl="true"], QPlainTextEdit[appearanceLegacyControl="true"], QComboBox[appearanceLegacyControl="true"] {{ background: {theme.bg_surface}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; }}
QLineEdit[appearanceLegacyControl="true"]:focus {{ border-color: {theme.focus_ink}; }}
QComboBox[appearanceLegacyControl="true"] QAbstractItemView {{ background: {theme.bg_surface}; color: {theme.text_primary}; selection-background-color: {theme.selected_fill}; selection-color: {theme.text_primary}; }}
'''
        if style and style!=widget.styleSheet():widget.setStyleSheet(style)
        widget.update()
    root.setPalette(theme_palette(theme))


class LegacyAppearanceAdapter(QObject):
    """One observer/filter; weak popup references, no action or DSP ownership."""
    LEGACY_PAGES={'PlaylistPage','PlaylistListWidget','PlaylistItemWidget'}

    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner;self.surfaces=WeakSet()
        QApplication.instance().installEventFilter(self)
        owner._appearance.themeChanged.connect(self.apply_theme)
        owner._apply_styles()

    def owned(self,widget):
        current=widget
        while current is not None:
            if current is self.owner:return True
            current=current.parentWidget()
        return False

    def eligible(self,widget):
        return isinstance(widget,(QDialog,QMenu)) or widget.metaObject().className() in self.LEGACY_PAGES

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Show and isinstance(obj,QWidget) and self.eligible(obj) and self.owned(obj):
            self.surfaces.add(obj);apply_legacy_surface(obj,self.owner._appearance.theme)
        return False

    @pyqtSlot(object)
    def apply_theme(self,theme):
        self.owner._apply_styles()
        for widget in tuple(self.surfaces):
            if not isdeleted(widget):apply_legacy_surface(widget,theme)
