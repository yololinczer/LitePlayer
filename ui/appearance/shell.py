"""Scoped shell presentation. Explicit themes; legacy pages are not consumers."""
from PyQt6.QtCore import QEvent, QRectF, QSize, Qt
from PyQt6.QtGui import QFont, QPainter, QRegion
from PyQt6.QtWidgets import QFrame, QPushButton, QWidget

from .icons import get_icon
from .paint import draw_cached_texture, token_color
from .sketch import draw_path
from .texture import CanvasMaterial, get_texture
from .tokens import ResolvedTheme


def build_shell_stylesheet(theme: ResolvedTheme) -> str:
    """Only migrated object names/properties, never blanket child selectors."""
    return f'''
QFrame#appearanceShell, QFrame#appearanceSidebar, QWidget#appearanceContentHost {{
    background: transparent; border: none;
}}
QPushButton[appearanceRole="nav"] {{
    background: transparent; border: none; border-radius: 10px;
    padding: 0px; color: {theme.ink_secondary};
}}
'''


class CanvasSurface(QFrame):
    """One prepared shared tile per surface/DPR, not one generation per paint."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = None
        self._material = CanvasMaterial.DARK
        self._tile = None
        self._tile_key = None
        self.protected_widgets = ()

    def apply_theme(self, theme, material):
        self._theme, self._material = theme, material
        self._prepare_tile()
        self.update()

    def _prepare_tile(self):
        if self._theme is None:
            return
        key = (self._material, self._theme.bg_canvas, self.devicePixelRatioF())
        if key != self._tile_key:
            self._tile = get_texture(self._material, base_color=self._theme.bg_canvas,
                                     dpr=self.devicePixelRatioF(), intensity=1)
            self._tile_key = key

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.Show):
            self._prepare_tile()
        return result

    def paintEvent(self, event):
        if self._tile is None:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        try:
            # Legacy transparent controls must not acquire a new background.
            region = QRegion(self.rect())
            for widget in self.protected_widgets:
                region -= QRegion(widget.rect().translated(widget.mapTo(self, widget.rect().topLeft())))
            painter.setClipRegion(region)
            draw_cached_texture(painter, self.rect(), self._tile)
        finally:
            painter.end()


class NavigationButton(QPushButton):
    """Preserves QPushButton signals/checkability; paints neutral, explicit states."""
    def __init__(self, text, parent=None, *, asset=None):
        super().__init__(text, parent)
        self.asset = asset
        self._theme = None
        self._icons = {}
        self._icon_dpr = None
        self.setProperty('appearanceRole', 'nav')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMinimumHeight(44)
        self.setMaximumHeight(44)
        self.toggled.connect(self.update)

    def apply_theme(self, theme):
        self._theme = theme
        self._prepare_icons()
        self.update()

    def _prepare_icons(self):
        if self._theme is None or self.asset is None:
            return
        dpr = self.devicePixelRatioF()
        self._icons = {state: get_icon(self.asset, size=QSize(24, 24), dpr=dpr,
                       color=color, state=state) for state, color in (
            ('normal', self._theme.ink_secondary), ('active', self._theme.ink_primary),
            ('disabled', self._theme.disabled_text))}
        self._icon_dpr = dpr

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.Show):
            self._prepare_icons()
        return result

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.isEnabled():
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        theme = self._theme
        if theme is None:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            checked = self.isChecked()
            hover = self.underMouse() and self.isEnabled()
            rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
            if self.isEnabled() and (checked or hover or self.isDown()):
                color = theme.bg_elevated if self.isDown() else theme.selected_fill if checked else theme.hover_fill
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(token_color(color))
                painter.drawRoundedRect(rect, 10, 10)
            state = 'disabled' if not self.isEnabled() else 'active' if checked or hover else 'normal'
            if self.asset is not None:
                painter.drawPixmap((self.width()-24)//2, (self.height()-24)//2, self._icons[state])
            else:
                painter.setPen(token_color(theme.disabled_text if not self.isEnabled() else
                                           theme.ink_primary if checked or hover else theme.ink_secondary))
                font = QFont(self.font())
                font.setPixelSize(22)
                painter.setFont(font)
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
            if checked:
                painter.save()
                painter.translate(5, self.height()/2 + 10)
                painter.rotate(-90)
                draw_path(painter, 'underline', QRectF(0, 0, 20, 2),
                          color=theme.pigment_primary, dpr=self.devicePixelRatioF(), thickness=2.5)
                painter.restore()
            if self.hasFocus():
                draw_path(painter, 'brackets', QRectF(self.rect()).adjusted(3, 3, -3, -3),
                          color=theme.focus_ink, dpr=self.devicePixelRatioF(), thickness=1.6)
        finally:
            painter.end()


class Wordmark(QWidget):
    """Readable compact wordmark fits the existing 84-pixel rail."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = None
        self.setFixedHeight(38)
        self.setAccessibleName('LitePlayer')
        self.setToolTip('LitePlayer')

    def apply_theme(self, theme):
        self._theme = theme
        self.update()

    def paintEvent(self, event):
        if self._theme is None:
            return
        painter = QPainter(self)
        try:
            font = QFont(self.font())
            font.setPixelSize(10)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(token_color(self._theme.ink_primary))
            painter.drawText(self.rect().adjusted(0, 0, 0, -10), Qt.AlignmentFlag.AlignCenter, 'LitePlayer')
            width = min(painter.fontMetrics().horizontalAdvance('LitePlayer'), self.width()-8)
            draw_path(painter, 'underline', QRectF((self.width()-width)/2, 28, width, 2),
                      color=self._theme.ink_faint, dpr=self.devicePixelRatioF(), thickness=1)
        finally:
            painter.end()
