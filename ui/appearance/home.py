"""Style the actual Dashboard around its already migrated embedded Search."""
from PyQt6.QtCore import Qt


def apply_home_theme(page, library_button, now_card, theme):
    page.setObjectName('appearanceHome')
    page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    library_button.setProperty('appearanceHomeAction', True)
    now_card.setProperty('appearanceHomeNow', True)
    style = f'''
QWidget#appearanceHome {{ background: {theme.bg_canvas}; }}
QPushButton[appearanceHomeAction="true"] {{ background: {theme.button_surface}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; border-radius: 6px; padding: 7px 12px; }}
QPushButton[appearanceHomeAction="true"]:hover {{ background: {theme.hover_fill}; }}
QPushButton[appearanceHomeAction="true"]:pressed {{ background: {theme.selected_fill}; }}
QPushButton[appearanceHomeAction="true"]:focus {{ border-color: {theme.focus_ink}; }}
QPushButton[appearanceHomeAction="true"]:disabled {{ color: {theme.disabled_text}; }}
QFrame[appearanceHomeNow="true"] {{ background: {theme.bg_surface}; }}
QFrame[appearanceHomeNow="true"] QLabel[nowTitle="true"] {{ color: {theme.text_primary}; }}
QFrame[appearanceHomeNow="true"] QLabel[nowArtist="true"], QFrame[appearanceHomeNow="true"] QLabel[secondary="true"] {{ color: {theme.text_secondary}; }}
'''
    if page.styleSheet() != style:
        page.setStyleSheet(style)
