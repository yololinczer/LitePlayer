"""Receiver-bound editor UI; PNG publication belongs to BackgroundController."""
from PyQt6.QtCore import Qt, pyqtSlot
from PyQt6.QtGui import QKeySequence, QShortcut, QColor, QPainter
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSlider, QButtonGroup
from .canvas import CanvasEditor, Tool, COLORS
from .controls import AppearanceChoice
from .player import PlayerSlider


class CanvasSwatch(AppearanceChoice):
    def __init__(self, name, color, parent):
        super().__init__(name, parent)
        self.brush_color = color

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(12, self.height()-10, self.width()-30, 3, QColor(self.brush_color))
        painter.end()


class CanvasEditorDialog(QDialog):
    def __init__(self, controller, image=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.manager = controller.manager
        self._save_generation = None
        self._save_revision = None
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName('canvasEditorDialog')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowTitle('Холст LitePlayer')
        self.resize(1040, 760)
        layout = QVBoxLayout(self); layout.setContentsMargins(20,16,20,16); layout.setSpacing(10)
        self.heading = QLabel('Свой холст', self); layout.addWidget(self.heading)
        self.buttons = []
        self.tool_buttons, self.swatches = {}, {}
        row = QHBoxLayout(); group = QButtonGroup(self)
        for tool in Tool:
            button = self._button(tool.value)
            button.setCheckable(True); group.addButton(button); row.addWidget(button)
            button.clicked.connect(lambda checked=False,t=tool: self.choose_tool(t))
            self.tool_buttons[tool] = button
        for button in self.tool_buttons.values(): button.peers = tuple(self.tool_buttons.values())
        self.tool_buttons[Tool.INK].setChecked(True)
        layout.addLayout(row)
        row = QHBoxLayout(); group = QButtonGroup(self)
        for name, color in COLORS.items():
            button = CanvasSwatch(name,color,self); self.buttons.append(button); button.setCheckable(True)
            button.setToolTip(name+' — '+color); group.addButton(button); row.addWidget(button)
            button.clicked.connect(lambda checked=False,c=color: self.choose_color(c))
            self.swatches[name] = button
        for button in self.swatches.values(): button.peers = tuple(self.swatches.values())
        self.swatches['Ivory'].setChecked(True)
        layout.addLayout(row)
        self.editor = CanvasEditor(self.manager, image, self)
        controls = QHBoxLayout()
        self.size_label, self.opacity_label = QLabel(self), QLabel(self)
        self.size_slider = PlayerSlider(Qt.Orientation.Horizontal, self); self.size_slider.setRange(2,80); self.size_slider.setValue(16)
        self.opacity_slider = PlayerSlider(Qt.Orientation.Horizontal, self); self.opacity_slider.setRange(0,100); self.opacity_slider.setValue(100)
        for label, slider, name in ((self.size_label,self.size_slider,'Размер кисти'), (self.opacity_label,self.opacity_slider,'Непрозрачность кисти')):
            slider.setAccessibleName(name); slider.setToolTip(name); controls.addWidget(label); controls.addWidget(slider)
        self.size_slider.valueChanged.connect(self.brush_controls)
        self.opacity_slider.valueChanged.connect(self.brush_controls)
        layout.addLayout(controls); self.brush_controls()
        layout.addWidget(self.editor, 1)
        self.note = QLabel('Прозрачный рисунок; тема меняет только материал под ним. Черновик не включает фон.',self)
        self.note.setWordWrap(True); layout.addWidget(self.note)
        row = QHBoxLayout()
        self.undo_button = self._button('Отменить'); self.undo_button.clicked.connect(self.editor.undo)
        self.redo_button = self._button('Повторить'); self.redo_button.clicked.connect(self.editor.redo)
        self.clear_button = self._button('Очистить'); self.clear_button.clicked.connect(self.editor.clear)
        self.draft_button = self._button('Черновик'); self.draft_button.clicked.connect(lambda: self.save(True))
        self.apply_button = self._button('Применить'); self.apply_button.clicked.connect(lambda: self.save(False))
        self.cancel_button = self._button('Отмена'); self.cancel_button.setToolTip('Закрыть и отбросить несохранённые изменения'); self.cancel_button.clicked.connect(self.reject)
        for button in (self.undo_button,self.redo_button,self.clear_button,self.draft_button,self.apply_button,self.cancel_button): row.addWidget(button)
        layout.addLayout(row)
        self.shortcuts = []
        for key, callback in (('Ctrl+Z',self.editor.undo),('Ctrl+Shift+Z',self.editor.redo),('Ctrl+Y',self.editor.redo)):
            shortcut = QShortcut(QKeySequence(key),self); shortcut.activated.connect(callback)
            self.shortcuts.append(shortcut)
        self.editor.changed.connect(self.history_changed)
        self.manager.themeChanged.connect(self.apply_theme)
        controller.customSaved.connect(self.saved)
        controller.customFailed.connect(self.save_failed)
        self.apply_theme(self.manager.theme); self.history_changed()

    def _button(self, text):
        button = AppearanceChoice(text,self); button.setCheckable(False); self.buttons.append(button)
        return button

    def choose_tool(self, tool):
        self.editor.end_stroke(); self.editor.tool = tool

    def choose_color(self, color):
        self.editor.end_stroke(); self.editor.color = color

    @pyqtSlot()
    def brush_controls(self):
        self.editor.end_stroke()
        self.editor.brush_size = self.size_slider.value(); self.editor.opacity = self.opacity_slider.value()
        self.size_label.setText(f'Размер: {self.editor.brush_size}'); self.opacity_label.setText(f'Кисть: {self.editor.opacity}%')

    @pyqtSlot()
    def history_changed(self):
        busy = self._save_generation is not None
        self.undo_button.setEnabled(not busy and bool(self.editor.undo_stack))
        self.redo_button.setEnabled(not busy and bool(self.editor.redo_stack))
        self.setWindowTitle('Холст LitePlayer' + (' •' if self.editor.dirty else ''))

    def save(self, draft):
        if self._save_generation is not None:
            return
        self.editor.end_stroke(); self._save_revision = self.editor.revision
        self._save_generation = self.controller.save_custom(self.editor.image, draft=draft)
        self.controller.editor_save_generation = self._save_generation
        self._busy(True); self.note.setText('Сохранение черновика…' if draft else 'Сохранение фона…')

    def _busy(self, busy):
        for widget in (*self.buttons,self.size_slider,self.opacity_slider,self.editor): widget.setEnabled(not busy)
        self.cancel_button.setEnabled(True)
        for shortcut in self.shortcuts: shortcut.setEnabled(not busy)
        self.history_changed()

    @pyqtSlot(int, bool, str)
    def saved(self, generation, draft, path):
        if generation != self._save_generation:
            return
        self._save_generation = None; self._busy(False)
        self.editor.saved_revision = self._save_revision; self.history_changed()
        if draft:
            self.note.setText('Черновик сохранён. Активный фон не изменён; «Применить» включает рисунок.')
        else:
            self.accept()

    @pyqtSlot(int, str)
    def save_failed(self, generation, message):
        if self._save_generation == generation:
            self._save_generation = None; self._busy(False); self.note.setText(message)

    @pyqtSlot(object)
    def apply_theme(self, theme):
        self.setStyleSheet(f'QDialog#canvasEditorDialog {{ background: {theme.button_surface}; }} QDialog#canvasEditorDialog QLabel {{ color: {theme.text_secondary}; background: transparent; }} QDialog#canvasEditorDialog QSlider::groove:horizontal {{ height: 3px; background: {theme.ink_faint}; border: none; }} QDialog#canvasEditorDialog QSlider::sub-page:horizontal {{ background: {theme.pigment_primary}; border: none; }} QDialog#canvasEditorDialog QSlider::handle:horizontal {{ background: {theme.pigment_primary}; border: 1px solid {theme.ink_primary}; width: 12px; margin: -5px 0; border-radius: 6px; }}')
        self.heading.setStyleSheet(f'color: {theme.text_primary}; font-size: 24px; font-weight: 700;')
        for slider in (self.size_slider, self.opacity_slider): slider.apply_theme(theme)
        for button in self.buttons:
            button.theme = theme; button.mode = self.manager.state.mode; button.update()

    def done(self, result):
        if self._save_generation is not None:
            self.controller.cancel_custom(self._save_generation)
            self._save_generation = None
        super().done(result)
