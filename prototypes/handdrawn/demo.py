"""Standalone layout shell. All actions are local presentation state."""
import sys
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QFont, QColor, QPalette
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel,
    QListView, QVBoxLayout, QWidget,
)
from . import icons
from .texture import CanvasSurface, CanvasListView
from .tokens import COLORS, PALETTES, DEFAULT_PALETTE, set_palette, structural_stylesheet, control_stylesheet
from .delegates import TrackDelegate, TrackModel, TRACKS, prime_artwork, artwork
from .widgets import AlbumCard, InkButton, InkSlider, MiniState, PageHeader, PlayerBar, QueueDrawer

class DemoWindow(QWidget):
    def __init__(self):
        super().__init__()
        set_palette(DEFAULT_PALETTE)
        prime_artwork(self.devicePixelRatioF())
        self.setObjectName('demo')
        palette = self.palette()
        for role, color in ((QPalette.ColorRole.Highlight, 'selected'),
                            (QPalette.ColorRole.HighlightedText, 'text'),
                            (QPalette.ColorRole.Link, 'ink')):
            palette.setColor(role, QColor(COLORS[color]))
        self.setPalette(palette)
        self.setWindowTitle('LitePlayer · Painted Canvas / Palette System · fake data')
        self.setMinimumSize(1100, 680); self.resize(1440, 900)
        self.setStyleSheet(structural_stylesheet())
        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(0)
        self.body = QWidget(); body_layout = QHBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0); body_layout.setSpacing(0)
        self.sidebar = CanvasSurface(tone='deep'); self.sidebar.setObjectName('sidebar'); self.sidebar.setFixedWidth(190)
        side = QVBoxLayout(self.sidebar); side.setContentsMargins(12, 24, 12, 20); side.setSpacing(6)
        logo = QLabel('LitePlayer'); logo.setObjectName('wordmark'); font = logo.font(); font.setPixelSize(22); font.setBold(True); logo.setFont(font)
        side.addWidget(logo); subtitle = QLabel('Музыка рядом'); subtitle.setObjectName('muted'); side.addWidget(subtitle)
        side.addSpacing(26)
        self.nav = []
        for i, (name, asset) in enumerate((('Главная','home'), ('Поиск','search'), ('Библиотека','library'),
                    ('Рекомендации','recommendations'), ('Избранное','favorite'), ('Плейлисты','playlist'), ('Настройки','settings'))):
            if i == 4: side.addSpacing(20)
            if i == 6: side.addStretch()
            button = InkButton(name, asset); button.setMinimumHeight(42)
            button.active_nav = i == 2
            button.clicked.connect(lambda checked=False, n=name: self.select_page(n))
            self.nav.append(button); side.addWidget(button)
        body_layout.addWidget(self.sidebar)
        self.page = CanvasSurface(tone='canvas'); page_layout = QVBoxLayout(self.page)
        page_layout.setContentsMargins(24, 20, 24, 12); page_layout.setSpacing(12)
        self.header = PageHeader(); page_layout.addWidget(self.header)
        albums = QHBoxLayout(); albums.setSpacing(24)
        self.albums = []
        for i, (title, artist) in enumerate((('После полуночи','Маяк'), ('Still Life','North Room'),
                                            ('Контуры','Новые берега'), ('Blue Notes','Small Hours'))):
            card = AlbumCard(i, title, artist); self.albums.append(card); albums.addWidget(card)
        albums.addStretch(); page_layout.addLayout(albums)
        controls = QHBoxLayout()
        marker = QLabel('DEMO'); marker.setObjectName('muted'); controls.addWidget(marker)
        self.states = QComboBox(); self.states.addItems(['Default','Selected','Playing','Loading','Unavailable'])
        self.states.setAccessibleName('Состояние демонстрации'); controls.addWidget(self.states)
        self.rows = QComboBox(); self.rows.addItems(['50 rows','1000 rows','50000 rows'])
        self.rows.setAccessibleName('Количество синтетических строк'); controls.addWidget(self.rows)
        self.palette_selector = QComboBox(); self.palette_selector.addItems(PALETTES)
        self.palette_selector.setAccessibleName('Художественная палитра')
        self.palette_selector.setToolTip('Палитра холста — только прототип')
        self.palette_selector.setFixedWidth(170); controls.addWidget(self.palette_selector)
        self.sketch_box = QCheckBox('Sketch'); self.sketch_box.setChecked(True); controls.addWidget(self.sketch_box)
        controls.addStretch()
        dpi = QLabel(f'DPI {self.devicePixelRatioF():g}×'); dpi.setObjectName('muted')
        dpi.setToolTip('Масштаб задаётся перед запуском: QT_SCALE_FACTOR=1 / 1.25 / 1.5 / 2')
        controls.addWidget(dpi); page_layout.addLayout(controls)
        self.status = QLabel('Треки · двойной щелчок или Enter меняет только макет')
        self.status.setObjectName('muted'); page_layout.addWidget(self.status)
        self.model = TrackModel(parent=self)
        self.view = CanvasListView(); self.view.setModel(self.model); self.delegate = TrackDelegate(self.view)
        self.view.setItemDelegate(self.delegate); self.view.setUniformItemSizes(True)
        self.view.setMouseTracking(True); self.view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setAccessibleName('Библиотека вымышленных треков')
        self.view.activated.connect(lambda index: self.accept_track(index.row()))
        page_layout.addWidget(self.view, 1)
        mini = QHBoxLayout(); self.empty = MiniState(); self.error = MiniState(error=True)
        mini.addWidget(self.empty, 1); mini.addWidget(self.error, 1); page_layout.addLayout(mini)
        body_layout.addWidget(self.page, 1)
        self.drawer = QueueDrawer(self.body)
        self.drawer_open = False; self.drawer_mode = 'overlay'
        root.addWidget(self.body, 1)
        self.player = PlayerBar(); root.addWidget(self.player)
        self.player.queue_toggled.connect(self.toggle_drawer)
        self.drawer.closed.connect(lambda: self.player.queue.setChecked(False))
        self.player.next.clicked.connect(lambda: self.accept_track((self.model.playing+1)%self.model.count))
        self.player.previous.clicked.connect(lambda: self.accept_track((self.model.playing-1)%self.model.count))
        self.player.lyrics.toggled.connect(lambda active: self.status.setText(
            'Текст песни: отдельный экран в этом макете не реализован' if active else 'Треки · вымышленные данные'))
        self.states.currentTextChanged.connect(self.set_state)
        self.rows.currentIndexChanged.connect(lambda i: self.model.set_count((50,1000,50000)[i]))
        self.sketch_box.toggled.connect(self.set_sketch)
        self.view.setCurrentIndex(self.model.index(2))
        self.view.clearSelection()
        self.palette_selector.currentTextChanged.connect(self.apply_palette)
        self.apply_palette(DEFAULT_PALETTE)
        self.nav[2].setFocus()

    def apply_palette(self, name):
        # GUI-thread presentation change: no model reset, signals or persistence.
        set_palette(name)
        self.refresh_theme()

    def refresh_theme(self):
        prime_artwork(self.devicePixelRatioF())
        palette=self.palette()
        for role,token in ((QPalette.ColorRole.Highlight,'selected'),
                           (QPalette.ColorRole.HighlightedText,'text'),
                           (QPalette.ColorRole.Link,'ink'),
                           (QPalette.ColorRole.WindowText,'text'),
                           (QPalette.ColorRole.Text,'text'),
                           (QPalette.ColorRole.ButtonText,'ink')):
            palette.setColor(role,QColor(COLORS[token]))
        self.setPalette(palette)
        # Only native controls need dynamic QSS. The list retains its fixed style.
        for control in (self.states,self.rows,self.palette_selector):
            control.setStyleSheet(control_stylesheet('QComboBox'))
        self.sketch_box.setStyleSheet(control_stylesheet('QCheckBox'))
        self.error.retry.setStyleSheet(control_stylesheet('QPushButton'))
        self.view.verticalScrollBar().setStyleSheet(control_stylesheet('QScrollBar'))
        for label in self.findChildren(QLabel):
            token={'muted':'muted','secondary':'secondary','queueCurrent':'playing'}.get(label.objectName(),'text')
            label_palette=label.palette(); label_palette.setColor(QPalette.ColorRole.WindowText,QColor(COLORS[token]))
            label.setPalette(label_palette)
        for surface in (self.sidebar,self.page,self.player,self.drawer,self.view):
            surface._prepare_texture(); surface.update()
        self.delegate.prepare_material(self.devicePixelRatioF())
        self.player.refresh_artwork()
        for i,cover in enumerate(self.drawer.covers,1):
            cover.setPixmap(artwork(i%4,40,self.devicePixelRatioF(),'contrast'))
        for block in (self.empty,self.error):
            block.art.setPixmap(icons.icon('empty',36,self.devicePixelRatioF(),COLORS['ink']))
        for widget in self.findChildren(QWidget): widget.update()
        self.view.viewport().update()

    def select_page(self, name):
        self.header.title = name; self.header.update()
        for button in self.nav:
            button.active_nav = button.text() == name; button.update()
        self.status.setText('Визуальный макет страницы · данные остаются вымышленными')

    def accept_track(self, row):
        if row == self.model.unavailable:
            self.status.setText('Трек недоступен — демонстрация безопасного отказа'); return
        self.model.playing = row; self.view.viewport().update(); self.player.set_track(row)
        self.drawer.current.setText(TRACKS[row%8][0]+'\n'+TRACKS[row%8][1])

    def set_state(self, state):
        self.model.set_state(state)
        self.view.clearSelection()
        self.status.setText('Загрузка… · демонстрация без сети' if state == 'Loading' else 'Треки · вымышленные данные')
        if state == 'Selected': self.view.setCurrentIndex(self.model.index(2))
        if state == 'Playing': self.accept_track(1)
        if state == 'Unavailable': self.view.setCurrentIndex(self.model.index(2))
        self.view.viewport().update()

    def set_sketch(self, enabled):
        self.delegate.sketch_enabled = enabled
        for w in [self.header, self.drawer, self.sidebar, self.page, self.player, self.view, *self.albums,
                  *self.findChildren(InkButton), *self.findChildren(InkSlider)]:
            w.sketch_enabled = enabled; w.update()
        self.view.viewport().update()

    def toggle_drawer(self, opened):
        self.drawer_open = opened; self.arrange_drawer()
        if opened: self.drawer.close.setFocus()
        else: self.player.queue.setFocus()

    def arrange_drawer(self):
        separate = self.width() >= 1400
        self.drawer_mode = 'column' if separate else 'overlay'
        self.body.layout().removeWidget(self.drawer)
        if self.drawer_open and separate:
            self.body.layout().addWidget(self.drawer)
        elif self.drawer_open:
            self.drawer.setGeometry(self.body.width()-320, 0, 320, self.body.height())
        self.drawer.setVisible(self.drawer_open)
        if self.drawer_open: self.drawer.raise_()

    def event(self, event):
        if event.type()==QEvent.Type.DevicePixelRatioChange and hasattr(self,'model'):
            self.refresh_theme()
        return super().event(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'drawer'): self.arrange_drawer()

def main():
    app = QApplication(sys.argv)
    app.setFont(QFont(app.font().family(), 10))
    from .theme_demo import ThemeWindow
    window = ThemeWindow(); window.show()
    return app.exec()

if __name__ == '__main__':
    raise SystemExit(main())
