"""Keyboard-accessible appearance choices; no widget writes to QSettings."""
from PyQt6.QtCore import Qt, QRectF, QSize, QSignalBlocker, pyqtSlot
from PyQt6.QtGui import QPainter, QColor, QFont
from PyQt6.QtWidgets import QWidget, QAbstractButton, QButtonGroup, QVBoxLayout, QHBoxLayout, QLabel, QSlider, QFileDialog
from .state import ThemeMode, Pigment, AppearanceState, BackgroundMode, BackgroundScaling
from .tokens import resolve_theme
from .context import AccentTitle
from .states import StateBlock
from .sketch import draw_path


class AppearanceChoice(QAbstractButton):
    def __init__(self, text, parent=None, pigment=None):
        super().__init__(parent)
        self.setText(text)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(42)
        self.setMinimumWidth(94)
        self.pigment = pigment
        self.peers = ()
        self.theme = None
        self.mode = ThemeMode.DARK

    def sizeHint(self):
        return QSize(118, 42)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click(); event.accept(); return
        if self.peers and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = -1 if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up) else 1
            target = self.peers[(self.peers.index(self)+step) % len(self.peers)]
            target.setFocus(); target.click(); event.accept(); return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        if self.theme is None:
            return
        theme = self.theme
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
            painter.setBrush(QColor(theme.selected_fill if self.isChecked() else theme.button_surface))
            painter.setPen(QColor(theme.ink_primary if self.isChecked() else theme.ink_faint))
            painter.drawRoundedRect(rect, 6, 6)
            left = 12
            if self.pigment is not None:
                color = resolve_theme(AppearanceState(self.mode, self.pigment)).pigment_primary
                painter.setBrush(QColor(color)); painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QRectF(12, self.height()/2-6, 12, 12)); left = 30
            painter.setPen(QColor(theme.text_primary if self.isEnabled() else theme.disabled_text))
            font = QFont(self.font()); font.setBold(self.isChecked()); painter.setFont(font)
            painter.drawText(self.rect().adjusted(left,0,-19,0), Qt.AlignmentFlag.AlignVCenter,
                             self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0,self.width()-left-19)))
            if self.isChecked():
                painter.drawText(self.rect().adjusted(0,0,-6,0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,'✓')
                draw_path(painter,'underline',QRectF(left,self.height()-5,24,3),color=theme.selected_edge,dpr=self.devicePixelRatioF())
            if self.hasFocus():
                draw_path(painter,'brackets',rect.adjusted(1,1,-1,-1),color=theme.focus_ink,dpr=self.devicePixelRatioF())
        finally:
            painter.end()


class AppearanceSettingsPanel(QWidget):
    def __init__(self, manager, controller, parent=None):
        super().__init__(parent)
        self.setObjectName('appearanceSettingsPanel')
        self.manager, self.controller = manager, controller
        self.theme_buttons, self.pigment_buttons = {}, {}
        self._titles = []
        layout = QVBoxLayout(self);layout.setContentsMargins(0,8,0,16);layout.setSpacing(10)
        for title in ('Оформление',):
            label=AccentTitle(title,self);label.setAccessibleName(title);label.setToolTip(title)
            font=label.font();font.setBold(True);font.setPixelSize(20);label.setFont(font)
            layout.addWidget(label);self._titles.append(label)
        for text in ('Тема','Акцент'):
            label=QLabel(text,self);label.setProperty('appearanceSettingLabel',True);layout.addWidget(label)
            bar=QHBoxLayout();bar.setSpacing(6)
            group=QButtonGroup(self);group.setExclusive(True)
            values = list(ThemeMode) if text=='Тема' else list(Pigment)
            buttons = self.theme_buttons if text=='Тема' else self.pigment_buttons
            for value in values:
                names={ThemeMode.DARK:'Dark',ThemeMode.LIGHT:'Light',Pigment.NEUTRAL:'Neutral',Pigment.MOSS:'Moss',Pigment.TERRACOTTA:'Terracotta',Pigment.DUSTY_BLUE:'Dusty Blue',Pigment.OCHRE:'Ochre'}
                button=AppearanceChoice(names[value],self,pigment=value if isinstance(value,Pigment) else None)
                buttons[value]=button;group.addButton(button);bar.addWidget(button)
                field='mode' if isinstance(value,ThemeMode) else 'pigment'
                button.clicked.connect(lambda checked=False,f=field,v=value:controller.choose(f,v))
            for button in buttons.values():button.peers=tuple(buttons.values())
            layout.addLayout(bar)
        self.animations_button=AppearanceChoice('Появление обложки: включено',self)
        self.animations_button.setAccessibleName('Анимация появления обложки')
        self.animations_button.clicked.connect(lambda checked:controller.choose('animations_enabled',checked))
        layout.addWidget(self.animations_button)
        hint=QLabel('Тема и акцент переключаются мгновенно. Переключатель управляет только плавным появлением обложек.',self)
        hint.setWordWrap(True);hint.setProperty('appearanceSettingHint',True);layout.addWidget(hint)
        self.background_buttons, self.scaling_buttons = {}, {}
        label = QLabel('Фон', self)
        label.setProperty('appearanceSettingLabel', True)
        layout.addWidget(label)
        for values, buttons, names, field in (
            (BackgroundMode, self.background_buttons, ('Стандартный', 'Изображение', 'Свой холст'), 'background_mode'),
            (BackgroundScaling, self.scaling_buttons, ('Заполнить', 'Вписать'), 'background_scaling'),
        ):
            bar = QHBoxLayout()
            group = QButtonGroup(self)
            for value, name in zip(values, names):
                button = AppearanceChoice(name, self)
                group.addButton(button); bar.addWidget(button); buttons[value] = button
                button.clicked.connect(lambda checked=False, f=field, v=value: self.choose_background(f, v))
            for button in buttons.values():
                button.peers = tuple(buttons.values())
            layout.addLayout(bar)
        self.choose_image_button = AppearanceChoice('Выбрать изображение…', self)
        self.choose_image_button.setCheckable(False)
        self.choose_image_button.clicked.connect(self.choose_image)
        layout.addWidget(self.choose_image_button)
        self.draw_canvas_button = AppearanceChoice('Нарисовать холст…', self)
        self.draw_canvas_button.setCheckable(False)
        self.draw_canvas_button.clicked.connect(self.draw_canvas)
        layout.addWidget(self.draw_canvas_button)
        self.background_status = QLabel('Стандартный фон', self)
        self.background_status.setWordWrap(True)
        self.background_status.setProperty('appearanceSettingHint', True)
        layout.addWidget(self.background_status)
        self.intensity_label = QLabel('Интенсивность: 50', self)
        self.intensity_label.setProperty('appearanceSettingLabel', True)
        layout.addWidget(self.intensity_label)
        self.intensity_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.intensity_slider.setRange(0, 100)
        self.intensity_slider.setAccessibleName('Интенсивность фонового изображения')
        self.intensity_slider.setToolTip('Безопасная насыщенность фонового изображения: 0–100')
        self.intensity_slider.valueChanged.connect(lambda v: controller.choose('background_intensity', v))
        layout.addWidget(self.intensity_slider)
        self.protection_button = AppearanceChoice('Защита контраста: включена', self)
        self.protection_button.setAccessibleName('Защита контраста фонового изображения')
        self.protection_button.clicked.connect(lambda v: controller.choose('contrast_protection', v))
        layout.addWidget(self.protection_button)
        if controller.background is not None:
            controller.background.failed.connect(self.show_error)
            controller.background.imported.connect(self.background_imported)
            controller.background.busyChanged.connect(self.background_busy)
        manager.backgroundChanged.connect(self.sync_controls)
        self.error=StateBlock(parent=self);self.error.setWordWrap(True);layout.addWidget(self.error)
        controller.save_failed.connect(self.show_error);controller.saved.connect(self.clear_error)
        manager.themeChanged.connect(self.apply_theme)
        manager.animationSettingsChanged.connect(self.sync_controls)
        self.apply_theme(manager.theme)
        if controller.background is not None and controller.background.restore_notice:
            self.error.setText(controller.background.restore_notice)

    @pyqtSlot()
    def choose_image(self):
        from PyQt6.QtGui import QImageReader
        supported = {bytes(v).lower() for v in QImageReader.supportedImageFormats()}
        extensions = '*.png *.jpg *.jpeg' + (' *.webp' if b'webp' in supported else '')
        path, _ = QFileDialog.getOpenFileName(self, 'Выберите фоновое изображение', '',
                                            'Изображения (' + extensions + ')')
        if path and self.controller.background is not None:
            self.error.setText('')
            self.controller.background.request(path)

    @pyqtSlot()
    def draw_canvas(self):
        if self.controller.background is not None:
            self.controller.background.open_editor()

    def choose_background(self, field, value):
        if field == 'background_mode' and self.controller.background is not None:
            self.controller.background.choose_mode(value, self.controller)
        else:
            self.controller.choose(field, value)
        self.sync_controls()

    @pyqtSlot(str)
    def background_imported(self, filename):
        self.background_status.setText('Изображение сохранено: ' + filename)
        self.sync_controls()

    @pyqtSlot(bool)
    def background_busy(self, busy):
        self.background_status.setText('Подготовка изображения…' if busy else
                                      'Свой холст готов' if self.manager.state.background_mode is BackgroundMode.CUSTOM else
                                      'Изображение готово' if self.controller.background.path else 'Стандартный фон')

    @pyqtSlot(str)
    def show_error(self, text):
        self.error.setText(text)

    @pyqtSlot()
    def clear_error(self):
        self.error.setText('')

    @pyqtSlot()
    def sync_controls(self):
        state=self.manager.state
        for values, current in ((self.background_buttons, state.background_mode), (self.scaling_buttons, state.background_scaling)):
            for value, button in values.items():
                with QSignalBlocker(button): button.setChecked(value is current)
        enabled = state.background_mode is not BackgroundMode.DEFAULT
        for widget in (*self.scaling_buttons.values(), self.intensity_slider, self.protection_button):
            widget.setEnabled(enabled)
        with QSignalBlocker(self.intensity_slider): self.intensity_slider.setValue(state.background_intensity)
        with QSignalBlocker(self.protection_button): self.protection_button.setChecked(state.contrast_protection)
        self.intensity_label.setText(f'Интенсивность: {state.background_intensity}')
        self.protection_button.setText('Защита контраста: включена' if state.contrast_protection else 'Защита контраста: выключена')
        self.protection_button.update()
        for values,current in ((self.theme_buttons,state.mode),(self.pigment_buttons,state.pigment)):
            for value,button in values.items():
                with QSignalBlocker(button):button.setChecked(value is current)
        with QSignalBlocker(self.animations_button):self.animations_button.setChecked(state.animations_enabled)
        self.animations_button.setText('Появление обложки: включено' if state.animations_enabled else 'Появление обложки: выключено')
        self.animations_button.update()

    @pyqtSlot(object)
    def apply_theme(self,theme):
        style=f'''QWidget#appearanceSettingsPanel {{ background: transparent; }}
QLabel[appearanceSettingLabel="true"] {{ color: {theme.text_primary}; }}
QLabel[appearanceSettingHint="true"] {{ color: {theme.text_secondary}; }}'''
        if self.styleSheet()!=style:self.setStyleSheet(style)
        for label in self._titles:
            label._appearance_theme=theme
            label.setProperty('appearanceSearchStyleId','header')
            style=f'QLabel[appearanceSearchStyleId="header"] {{ color: {theme.text_primary}; font-size: 20px; font-weight: 700; }}'
            if label.styleSheet()!=style:label.setStyleSheet(style)
            label.update()
        for button in (*self.theme_buttons.values(),*self.pigment_buttons.values(),self.animations_button,*self.background_buttons.values(),*self.scaling_buttons.values(),self.protection_button,self.choose_image_button,self.draw_canvas_button):
            button.theme=theme;button.mode=self.manager.state.mode;button.update()
        self.error.apply_theme(theme);self.sync_controls()
