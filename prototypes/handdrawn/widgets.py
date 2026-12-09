"""Presentation-only controls; interactions never contact a playback service."""
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QStyle,
    QStyleOptionSlider, QVBoxLayout, QWidget,
)
from . import icons, sketch
from .delegates import artwork, TRACKS
from .tokens import COLORS
from .texture import CanvasSurface

class InkButton(QPushButton):
    def __init__(self, label='', asset=None, parent=None, play=False):
        super().__init__(label, parent)
        self.asset = asset
        self.play_control = play
        self.inverted_play = True
        self.double_outline = True
        self.play_variant = "paper"
        self.active_nav = False
        self.sketch_enabled = True
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(label or asset or 'Кнопка')
        self.setToolTip(label or asset or '')
        self.setMinimumHeight(36)
        if asset and not label:
            self.setFixedSize(36, 36)
        if play:
            self.setFixedSize(48, 48)

    def paintEvent(self, event):
        if not self.asset:
            super().paintEvent(event)
            painter = QPainter(self)
        else:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.active_nav:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(COLORS['canvas']))
                painter.drawRoundedRect(QRectF(8,8,30,self.height()-16),5,5)
            if self.underMouse() or self.isDown() or (self.isChecked() and not self.play_control):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(COLORS['button_active' if self.isDown() or self.isChecked() else 'elevated']))
                painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
            color = COLORS['accent' if getattr(self,'pigment_active',False) and self.isChecked() else 'playing' if self.isChecked() or self.active_nav else 'ink']
            if self.play_control:
                if self.inverted_play:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(COLORS['accent_soft' if self.play_variant=='pigment' else 'ink']))
                    painter.save(); painter.translate(4,4)
                    painter.drawPath(sketch.geometry('circle',40,40)); painter.restore()
                if self.sketch_enabled:
                    sketch.draw_rough_circle(painter, QRectF(3, 3, 42, 42))
                    if not self.inverted_play and self.double_outline:
                        painter.save(); painter.setOpacity(.35)
                        sketch.draw_rough_circle(painter,QRectF(4,3.5,40,41)); painter.restore()
                else:
                    painter.setPen(QPen(QColor(COLORS['playing']), 1.9))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(QRectF(4, 4, 40, 40))
                color = COLORS['base' if self.inverted_play else 'ink']
                if self.play_variant=='pigment': color=COLORS['ink']
            if self.play_control and self.play_variant=='outline':
                painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor(COLORS['accent_deep']))
                painter.drawEllipse(QRectF(12,12,24,24))
            size = 24 if self.play_control else 20
            painter.drawPixmap(12 if self.text() else (self.width()-size)//2,
                               (self.height()-size)//2,
                               icons.icon(self.asset, size, self.devicePixelRatioF(), color,
                                          'active' if self.isChecked() else 'normal'))
            if self.text():
                painter.setPen(QColor(COLORS['ink' if self.active_nav else 'secondary']))
                font=self.font(); font.setBold(self.active_nav); painter.setFont(font)
                painter.drawText(QRectF(44, 0, self.width()-50, self.height()),
                                 Qt.AlignmentFlag.AlignVCenter, self.text())
        if self.active_nav and self.sketch_enabled:
            painter.save(); painter.translate(4, self.height()-7); painter.rotate(-90)
            sketch.draw_ink_line(painter, QRectF(0, 0, self.height()-14, 2), 'accent', 3.5)
            painter.restore()
        if self.hasFocus():
            sketch.draw_focus_brackets(painter, QRectF(self.rect()).adjusted(1, 1, -2, -2))
        painter.end()

class InkSlider(QSlider):
    """Paint only: inherited QSlider owns hit testing, dragging and keyboard math."""
    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.sketch_enabled = True
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(26)
        self.setAccessibleName('Позиция воспроизведения — демонстрация')

    def handle_rect(self, value=None):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        if value is not None:
            option.sliderPosition = value
            option.sliderValue = value
        return self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                           QStyle.SubControl.SC_SliderHandle, self)

    def paintEvent(self, event):
        option = QStyleOptionSlider(); self.initStyleOption(option)
        # Native style geometry is the authoritative source for all three centers.
        self.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                    QStyle.SubControl.SC_SliderGroove, self)
        low = self.handle_rect(self.minimum()).center()
        high = self.handle_rect(self.maximum()).center()
        current = self.handle_rect().center()
        left, right = sorted((low.x(), high.x()))
        y = current.y()
        painter = QPainter(self); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rail = QRectF(left, y-1, max(1, right-left), 2)
        if self.sketch_enabled:
            sketch.draw_ink_line(painter, rail, 'border')
            painter.save()
            painter.setClipRect(QRectF(min(low.x(), current.x()), y-4,
                                      abs(current.x()-low.x()), 8))
            sketch.draw_ink_line(painter, rail, 'accent', 2.8); painter.restore()
        else:
            painter.setPen(QPen(QColor(COLORS['border']), 2)); painter.drawLine(low, high)
            painter.setPen(QPen(QColor(COLORS['playing']), 2)); painter.drawLine(low, current)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS['playing' if self.isEnabled() else 'muted']))
        painter.save(); painter.translate(current.x()-5.5,current.y()-5.5)
        painter.drawPath(sketch.geometry('circle',11,11)); painter.restore()
        if self.hasFocus():
            sketch.draw_focus_brackets(painter, QRectF(self.rect()).adjusted(1, 1, -2, -2))
        painter.end()

class PageHeader(QWidget):
    def __init__(self, title='Библиотека', parent=None):
        super().__init__(parent)
        self.title = title
        self.sketch_enabled = True
        self.setFixedHeight(72)

    def paintEvent(self, event):
        painter = QPainter(self)
        font = self.font(); font.setPixelSize(30); font.setBold(True); painter.setFont(font)
        painter.setPen(QColor(COLORS['text']))
        painter.drawText(QRectF(0, 0, self.width(), 45), self.title)
        title_width=painter.fontMetrics().horizontalAdvance(self.title)
        if getattr(self,'short_underline',False): title_width=min(title_width,110)
        painter.setPen(QColor(COLORS['muted']))
        font.setPixelSize(12); font.setBold(False); painter.setFont(font)
        painter.drawText(QRectF(0, 44, self.width(), 22), 'Ваша музыка, в своём ритме')
        if self.sketch_enabled:
            sketch.draw_ink_line(painter, QRectF(0, 39, min(self.width()-2,title_width), 3), 'accent', 3.5)
            painter.save(); painter.setOpacity(.3)
            sketch.draw_ink_line(painter,QRectF(1,40,min(self.width()-3,title_width-2),3),'ink_secondary',.8)
            painter.restore()
        painter.end()

class AlbumCard(QWidget):
    def __init__(self, variant, title, artist, parent=None):
        super().__init__(parent)
        self.variant, self.title, self.artist = variant, title, artist
        self.sketch_enabled = True
        self.setMinimumWidth(124)
        self.setFixedHeight(184)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, event):
        painter = QPainter(self)
        if self.underMouse():
            painter.fillRect(self.rect(), QColor(COLORS['surface']))
        painter.drawPixmap(0, 2, artwork(self.variant, 120, self.devicePixelRatioF(),'contrast'))
        if self.sketch_enabled:
            sketch.draw_ink_corner(painter, QRectF(124,109,12,16),'accent' if getattr(self,'pigment_corner',False) else 'ink_secondary')
        painter.setPen(QColor(COLORS['text']))
        font = self.font(); font.setPixelSize(13); font.setBold(True); painter.setFont(font)
        painter.drawText(QRectF(0, 132, self.width()-8, 20), self.title)
        painter.setPen(QColor(COLORS['muted']))
        font.setPixelSize(12); font.setBold(False); painter.setFont(font)
        painter.drawText(QRectF(0, 154, self.width()-8, 20), self.artist)
        painter.end()

class MiniState(QFrame):
    def __init__(self, error=False, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self); layout.setContentsMargins(12, 8, 12, 8)
        art = self.art = QLabel(); art.setFixedSize(36, 36); art.setPixmap(icons.icon('empty', 36, self.devicePixelRatioF(), COLORS['ink']))
        layout.addWidget(art)
        texts = QVBoxLayout()
        texts.addWidget(QLabel('Не удалось загрузить' if error else 'Нет музыки'))
        sub = QLabel('Это пример ошибки' if error else 'Добавьте музыкальную папку')
        sub.setObjectName('secondary'); texts.addWidget(sub); layout.addLayout(texts)
        if error:
            self.retry = InkButton('Повторить'); self.retry.setObjectName('retry')
            self.retry.clicked.connect(lambda: sub.setText('Демонстрация: повтор завершён'))
            layout.addWidget(self.retry)
        self.setFixedHeight(66)

class PlayerBar(CanvasSurface):
    queue_toggled = pyqtSignal(bool)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.tone='surface'
        self.setObjectName('player'); self.setFixedHeight(100)
        layout = QHBoxLayout(self); layout.setContentsMargins(20, 8, 20, 8); layout.setSpacing(12)
        left = QHBoxLayout(); self.cover = QLabel(); self.track_row = 0
        self.cover.setPixmap(artwork(0, 52, self.devicePixelRatioF(),'contrast')); left.addWidget(self.cover)
        meta = QVBoxLayout(); self.title = QLabel(TRACKS[0][0]); self.artist = QLabel(TRACKS[0][1])
        self.artist.setObjectName('muted'); meta.addWidget(self.title); meta.addWidget(self.artist)
        left.addLayout(meta); left.addStretch()
        self.favorite = self.button('favorite', 'Избранное', True); left.addWidget(self.favorite)
        left_widget = QWidget(); left_widget.setLayout(left); left_widget.setFixedWidth(230)
        layout.addWidget(left_widget)
        center = QVBoxLayout(); controls = QHBoxLayout(); controls.addStretch()
        self.shuffle = self.button('shuffle', 'Перемешивание', True)
        self.previous = self.button('previous', 'Предыдущий')
        self.play = InkButton(asset='play', play=True); self.play.setAccessibleName('Воспроизведение / пауза')
        self.play.setToolTip('Воспроизведение / пауза — только макет'); self.play.setCheckable(True)
        self.play.toggled.connect(self.set_playing)
        self.next = self.button('next', 'Следующий'); self.repeat = self.button('repeat', 'Повтор', True)
        for button in (self.shuffle, self.previous, self.play, self.next, self.repeat):
            controls.addWidget(button)
        controls.addStretch(); center.addLayout(controls)
        progress = QHBoxLayout(); self.time = QLabel('1:04'); self.time.setObjectName('muted')
        self.slider = InkSlider(); self.slider.setRange(0, 222); self.slider.setValue(64)
        self.slider.valueChanged.connect(lambda value: self.time.setText(f'{value//60}:{value%60:02d}'))
        progress.addWidget(self.time); progress.addWidget(self.slider, 1)
        end = QLabel('3:42'); end.setObjectName('muted'); progress.addWidget(end); center.addLayout(progress)
        layout.addLayout(center, 1)
        right = QHBoxLayout(); self.volume_button = self.button('volume', 'Отключить звук', True)
        self.volume = InkSlider(); self.volume.setAccessibleName('Громкость — демонстрация')
        self.volume.setRange(0, 100); self.volume.setValue(70); self.volume.setFixedWidth(82)
        self.volume_button.toggled.connect(lambda muted: self.volume.setEnabled(not muted))
        self.lyrics = self.button('lyrics', 'Текст песни', True)
        self.queue = self.button('queue', 'Очередь', True)
        self.queue.toggled.connect(self.queue_toggled)
        for w in (self.volume_button, self.volume, self.lyrics, self.queue): right.addWidget(w)
        right_widget = QWidget(); right_widget.setLayout(right); right_widget.setFixedWidth(246)
        layout.addWidget(right_widget)

    @staticmethod
    def button(asset, name, checkable=False):
        button = InkButton(asset=asset); button.setAccessibleName(name); button.setToolTip(name+' — макет')
        button.setCheckable(checkable)
        return button

    def set_playing(self, active):
        self.play.asset = 'pause' if active else 'play'; self.play.update()

    def refresh_artwork(self):
        self.cover.setPixmap(artwork(self.track_row % 4,52,self.devicePixelRatioF(),'contrast'))

    def set_track(self, row):
        self.track_row = row
        title, artist, _, _ = TRACKS[row % len(TRACKS)]
        self.title.setText(title); self.artist.setText(artist)
        self.cover.setPixmap(artwork(row % 4, 52, self.devicePixelRatioF(),'contrast'))
        self.play.setChecked(True)

class QueueDrawer(CanvasSurface):
    closed = pyqtSignal()
    def __init__(self, parent=None):
        super().__init__(parent)
        self.tone = 'elevated'
        self.setObjectName('drawer'); self.setFixedWidth(320)
        self.sketch_enabled = True
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 20, 16, 20); layout.setSpacing(16)
        header = QHBoxLayout(); label = QLabel('Очередь'); font = label.font()
        font.setPixelSize(20); font.setBold(True); label.setFont(font); header.addWidget(label)
        header.addStretch(); self.close = InkButton(asset='close'); self.close.setAccessibleName('Закрыть очередь')
        self.close.setToolTip('Закрыть очередь'); self.close.clicked.connect(self.closed)
        header.addWidget(self.close); layout.addLayout(header)
        now = QLabel('Сейчас играет'); now.setObjectName('muted'); layout.addWidget(now)
        self.current = QLabel('Тёплый свет\nМаяк'); self.current.setObjectName('queueCurrent'); self.current.setMinimumHeight(48); layout.addWidget(self.current)
        following = QLabel('Далее'); following.setObjectName('muted'); layout.addWidget(following)
        self.covers = []
        for i in range(1, 5):
            row = QHBoxLayout(); cover = QLabel(); cover.setPixmap(artwork(i%4, 40, self.devicePixelRatioF(),'contrast'))
            self.covers.append(cover)
            row.addWidget(cover); text = QLabel(TRACKS[i][0]+'\n'+TRACKS[i][1]); text.setObjectName('secondary'); row.addWidget(text, 1)
            row.addWidget(PlayerBar.button('more', 'Ещё')); layout.addLayout(row)
        layout.addStretch()
        note = QLabel('Вымышленные треки\nБез подключения к плееру'); note.setObjectName('muted'); layout.addWidget(note)
        self.hide()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.sketch_enabled:
            painter = QPainter(self); painter.translate(2, self.height()-20); painter.rotate(-90)
            sketch.draw_ink_line(painter, QRectF(0, 0, self.height()-40, 2), 'ink_secondary')
            painter.resetTransform()
            sketch.draw_playing_marker(painter,QRectF(6,self.current.y()+12,16,22))
            painter.end()
