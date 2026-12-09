"""Player-only rendering: existing QPushButton and QSlider interactions retained."""
from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QFont, QPainter
from PyQt6.QtWidgets import QPushButton, QSlider, QStyle, QStyleOptionSlider

from .icons import get_icon
from .paint import ink_pen, token_color
from .sketch import build_path, draw_path


def build_player_stylesheet(t):
    return f'''
QWidget#appearancePlayerBar {{ background: {t.player_surface}; border-top: 1px solid {t.bg_elevated}; }}
QWidget#appearancePlayerBar QLabel[barTitle="true"] {{ color: {t.text_primary}; }}
QWidget#appearancePlayerBar QLabel[barArtist="true"] {{ color: {t.text_secondary}; }}
QWidget#appearancePlayerBar QLabel[time="true"] {{ color: {t.text_muted}; }}
QWidget#appearancePlayerBar QPushButton[appearanceRole="transport"] {{
    background: transparent; border: none;
}}
QWidget#appearancePlayerBar QSlider[timeSlider="true"]::groove:horizontal,
QWidget#appearancePlayerBar QSlider[volume="true"]::groove:horizontal {{
    height: 3px; border: none; border-radius: 2px; background: {t.ink_faint};
}}
QWidget#appearancePlayerBar QSlider[timeSlider="true"]:hover::groove:horizontal {{ height: 5px; }}
QWidget#appearancePlayerBar QSlider[timeSlider="true"]::sub-page:horizontal,
QWidget#appearancePlayerBar QSlider[timeSlider="true"]:hover::sub-page:horizontal,
QWidget#appearancePlayerBar QSlider[volume="true"]::sub-page:horizontal {{ background: {t.ink_primary}; }}
QWidget#appearancePlayerBar QSlider[timeSlider="true"]::handle:horizontal,
QWidget#appearancePlayerBar QSlider[volume="true"]::handle:horizontal {{ background: {t.pigment_primary}; }}
QWidget#appearancePlayerBar QSlider[timeSlider="true"]:hover::handle:horizontal,
QWidget#appearancePlayerBar QSlider[volume="true"]:hover::handle:horizontal {{ background: {t.ink_primary}; }}
QWidget#appearancePlayerBar QSlider[timeSlider="true"]::handle:horizontal {{
    width: 10px; height: 10px; margin: -4px 0; border: none; border-radius: 5px;
}}
QWidget#appearancePlayerBar QSlider[volume="true"]::handle:horizontal {{
    width: 12px; height: 12px; margin: -5px 0; border: none; border-radius: 6px;
}}
QWidget#appearancePlayerBar QSlider:disabled::sub-page:horizontal {{ background: {t.disabled_text}; }}
'''


class PlayerSlider(QSlider):
    """Native geometry/interaction, explicit rail paint and focus overlay."""
    _theme = None

    def apply_theme(self, theme):
        self._theme = theme
        self.update()

    def paintEvent(self, event):
        if self._theme is None:
            super().paintEvent(event)
            return
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        groove = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                            QStyle.SubControl.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                            QStyle.SubControl.SC_SliderHandle, self)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            y = groove.center().y()
            x = handle.center().x()
            painter.setPen(ink_pen(self._theme.ink_faint, 3))
            painter.drawLine(QPointF(groove.left(), y), QPointF(groove.right(), y))
            painter.setPen(ink_pen(self._theme.ink_primary if self.isEnabled() else self._theme.disabled_text, 3))
            start = groove.right() if option.upsideDown else groove.left()
            painter.drawLine(QPointF(start, y), QPointF(x, y))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(token_color(self._theme.pigment_primary if self.isEnabled() else self._theme.disabled_text))
            radius = min(6, handle.width()/2)
            painter.drawEllipse(QPointF(x, y), radius, radius)
            if self.hasFocus():
                draw_path(painter, 'brackets', QRectF(self.rect()).adjusted(2,2,-2,-2),
                          color=self._theme.focus_ink, dpr=self.devicePixelRatioF(), thickness=1)
        finally:
            painter.end()


class TransportButton(QPushButton):
    def __init__(self, text, parent=None, *, asset, disk=False):
        super().__init__(text, parent)
        self.asset, self.disk = asset, disk
        self.active = self.silent = False
        self.repeat_mode = 0
        self._theme = None
        self._icons = {}
        self.setProperty('appearanceRole', 'transport')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.toggled.connect(self.update)

    def apply_theme(self, theme):
        self._theme = theme
        self._prepare_icons()
        self.update()

    def set_asset(self, asset):
        if asset != self.asset:
            self.asset = asset
            self._prepare_icons()
            self.update()

    def _prepare_icons(self):
        if self._theme is None: return
        t = self._theme
        self._icons = {state: get_icon(self.asset, size=QSize(22,22), dpr=self.devicePixelRatioF(),
            color=color, state=state) for state,color in (
            ('normal', t.bg_canvas if self.disk else t.ink_secondary),
            ('active', t.bg_canvas if self.disk else t.favorite_active if self.asset=='favorite' else t.ink_primary),
            ('disabled', t.disabled_text))}

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.Show):
            self._prepare_icons()
        return result

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.isEnabled():
            self.click(); event.accept(); return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        t = self._theme
        if t is None:
            super().paintEvent(event); return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            active = self.active or self.isChecked()
            rect = QRectF(self.rect()).adjusted(4,4,-4,-4)
            if self.disk:
                side = min(rect.width(),rect.height())
                rect = QRectF((self.width()-side)/2,(self.height()-side)/2,side,side)
                p.save(); p.translate(rect.topLeft())
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(token_color(t.ink_primary if self.isEnabled() else t.bg_elevated))
                p.drawPath(build_path('circle',side,side,dpr=self.devicePixelRatioF()))
                p.restore()
            elif self.isEnabled() and (active or self.underMouse() or self.isDown()):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(token_color(t.bg_elevated if self.isDown() else t.selected_fill if active else t.hover_fill))
                p.drawRoundedRect(rect,8,8)
            state = 'disabled' if not self.isEnabled() else 'active' if active else 'normal'
            p.drawPixmap((self.width()-22)//2,(self.height()-22)//2,self._icons[state])
            if active and not self.disk:
                draw_path(p,'underline',QRectF(self.width()/2-8,self.height()-8,16,2),
                          color=t.pigment_primary,dpr=self.devicePixelRatioF(),thickness=1.8)
            if self.repeat_mode == 2:
                font=QFont(self.font()); font.setPixelSize(10); font.setBold(True)
                p.setFont(font); p.setPen(token_color(t.ink_primary))
                p.drawText(self.rect().adjusted(0,2,-5,0),Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignTop,'1')
            if self.silent:
                p.setPen(token_color(t.ink_primary if self.isEnabled() else t.disabled_text))
                p.drawLine(int(self.width()/2-9),int(self.height()/2+9),int(self.width()/2+9),int(self.height()/2-9))
            if self.hasFocus():
                draw_path(p,'brackets',QRectF(self.rect()).adjusted(2,2,-2,-2),
                          color=t.focus_ink,dpr=self.devicePixelRatioF(),thickness=1.5)
        finally:
            p.end()
