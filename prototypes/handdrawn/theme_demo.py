"""Iteration 6 composition controller, reusing the stable virtual-list shell."""
from PyQt6.QtCore import QRectF,Qt,QEvent
from PyQt6.QtGui import QColor,QPainter,QPen,QImageReader
from PyQt6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QCheckBox,QSlider,
                            QFileDialog,QMessageBox,QPushButton)
from .demo import DemoWindow
from .tokens import COLORS,stylesheet,control_stylesheet
from .theme_manager import ThemeManager,ThemeMode,BackgroundMode,PIGMENTS,resolve_theme
from .background import BackgroundRenderer,load_image
from .canvas_editor import CanvasEditorDialog
from .transitions import SnapshotTransition
from .widgets import InkButton,InkSlider

class PigmentSwatch(QPushButton):
    def __init__(self,name,manager,parent=None):
        super().__init__(parent);self.name=name;self.manager=manager
        self.setFixedSize(28,28);self.setAccessibleName('Пигмент: '+name);self.setToolTip(name)
        self.setCheckable(True);self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(lambda:manager.set_pigment(name))
    def paintEvent(self,event):
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color=resolve_theme(self.manager.mode,self.name)['accent']
        painter.setBrush(QColor(color));painter.setPen(Qt.PenStyle.NoPen);painter.drawEllipse(QRectF(6,6,16,16))
        if self.manager.pigment==self.name:
            painter.setBrush(Qt.BrushStyle.NoBrush);painter.setPen(QPen(QColor(COLORS['ink']),1.7));painter.drawEllipse(QRectF(2,2,24,24))
        if self.hasFocus():
            from .sketch import draw_focus_brackets
            draw_focus_brackets(painter,QRectF(0,0,28,28))
        painter.end()

class AppearanceDialog(QDialog):
    def __init__(self,window):
        super().__init__(window);self.window=window;self.manager=window.theme_manager
        self.setWindowTitle('Холст и внешний вид · прототип');layout=QVBoxLayout(self)
        mode=self.mode=QComboBox();mode.addItems(['Dark','Light']);mode.setCurrentText(self.manager.mode.value)
        mode.setAccessibleName('Светлая или тёмная основа');mode.currentTextChanged.connect(self.manager.set_mode)
        layout.addWidget(QLabel('Appearance'));layout.addWidget(mode)
        swatches=QHBoxLayout()
        for name in PIGMENTS:swatches.addWidget(PigmentSwatch(name,self.manager))
        layout.addWidget(QLabel('Pigment'));layout.addLayout(swatches)
        self.background=QComboBox();self.background.addItems([m.value for m in BackgroundMode]);self.background.setCurrentText(self.manager.background.value)
        self.background.setAccessibleName('Источник фона');self.background.currentTextChanged.connect(self.manager.set_background)
        layout.addWidget(QLabel('Background'));layout.addWidget(self.background)
        actions=QHBoxLayout()
        for label,action in [('Choose image',window.choose_image),('Draw canvas',window.draw_canvas)]:
            button=QPushButton(label);button.clicked.connect(action);actions.addWidget(button)
        layout.addLayout(actions)
        self.intensity=InkSlider();self.intensity.setRange(0,100);self.intensity.setValue(self.manager.background_intensity)
        self.intensity.setAccessibleName('Интенсивность фона');self.intensity.valueChanged.connect(self.manager.set_intensity)
        layout.addWidget(QLabel('Background intensity — безопасный диапазон'));layout.addWidget(self.intensity)
        scaling=self.scaling=QComboBox();scaling.addItems(['Fill','Fit']);scaling.setCurrentText(self.manager.scaling);scaling.currentTextChanged.connect(self.manager.set_scaling)
        scaling.setAccessibleName('Масштабирование фона');layout.addWidget(scaling)
        protection=self.protection=QCheckBox('Contrast protection');protection.setChecked(self.manager.contrast_protection);protection.toggled.connect(self.manager.set_protection);layout.addWidget(protection)
        animations=self.animations=QCheckBox('Animations');animations.setChecked(self.manager.animations_enabled);animations.toggled.connect(self.manager.set_animations);layout.addWidget(animations)
        self.manager.changed.connect(self.sync);self.sync('initial')
    def sync(self,reason):
        self.setStyleSheet(stylesheet()+'QDialog { background: '+COLORS['base']+'; }')
        for control,value in ((self.mode,self.manager.mode.value),(self.scaling,self.manager.scaling)):
            control.blockSignals(True);control.setCurrentText(value);control.blockSignals(False)
        for control,value in ((self.protection,self.manager.contrast_protection),(self.animations,self.manager.animations_enabled)):
            control.blockSignals(True);control.setChecked(value);control.blockSignals(False)
        self.intensity.blockSignals(True);self.intensity.setValue(self.manager.background_intensity);self.intensity.blockSignals(False)
        self.background.blockSignals(True);self.background.setCurrentText(self.manager.background.value);self.background.blockSignals(False)
        for swatch in self.findChildren(PigmentSwatch):swatch.setChecked(swatch.name==self.manager.pigment);swatch.update()

class ThemeWindow(DemoWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('LitePlayer · Theme / Pigment / Canvas · prototype')
        self.theme_manager=ThemeManager(self);self.background_renderer=BackgroundRenderer(self.theme_manager)
        self.page.background_provider=self.background_renderer;self.view.background_provider=self.background_renderer
        self.palette_selector.hide();self.palette_selector.setEnabled(False)
        # Reuse the existing DEMO row, replacing the old whole-palette selector.
        row=self.page.layout().itemAt(2).layout()
        self.swatches=[]
        for i,name in enumerate(PIGMENTS):
            swatch=PigmentSwatch(name,self.theme_manager);self.swatches.append(swatch);row.insertWidget(3+i,swatch)
        self.appearance_button=InkButton('Холст');self.appearance_button.setToolTip('Фон, рисование и внешний вид')
        self.appearance_button.clicked.connect(self.show_appearance);row.insertWidget(8,self.appearance_button)
        self.theme_button=InkButton('Светлая','sun');self.theme_button.setAccessibleName('Переключить Dark / Light');self.theme_button.setToolTip('Dark ↔ Light — только прототип')
        self.theme_button.clicked.connect(self.toggle_mode);self.sidebar.layout().insertWidget(3,self.theme_button)
        self.header.short_underline=True
        for card in self.albums:card.pigment_corner=True
        for button in (self.player.favorite,self.player.queue):button.pigment_active=True
        self.transition=SnapshotTransition(self);self.appearance_dialog=None;self.editor_dialog=None
        self.theme_manager.changed.connect(self.apply_appearance)
        self.apply_appearance('initial')
        from PyQt6.QtWidgets import QWidget
        for widget in self.findChildren(QWidget):widget.installEventFilter(self)
    def eventFilter(self,watched,event):
        if event.type() in (QEvent.Type.MouseButtonPress,QEvent.Type.KeyPress,QEvent.Type.Wheel) and self.transition.isVisible():
            if watched is not self.theme_button and watched not in self.swatches:self.transition.finish()
        return super().eventFilter(watched,event)

    def toggle_mode(self):
        self.theme_manager.set_mode(ThemeMode.LIGHT if self.theme_manager.mode==ThemeMode.DARK else ThemeMode.DARK)
    def apply_appearance(self,reason):
        animated=reason in ('mode','pigment') and self.theme_manager.animations_enabled and self.isVisible()
        snapshot=self.grab() if animated else None
        self.transition.finish()
        COLORS.clear();COLORS.update(self.theme_manager.tokens)
        if reason not in ('background','motion'):self.refresh_theme()
        else:
            for surface in (self.page,self.view):surface._prepare_texture();surface.update()
            self.view.viewport().update()
        self.appearance_button.setStyleSheet(control_stylesheet('QPushButton'))
        self.theme_button.asset='sun' if self.theme_manager.mode==ThemeMode.DARK else 'moon'
        self.theme_button.setText('Светлая' if self.theme_manager.mode==ThemeMode.DARK else 'Тёмная');self.theme_button.update()
        for swatch in self.swatches:swatch.setChecked(swatch.name==self.theme_manager.pigment);swatch.update()
        if self.editor_dialog:self.editor_dialog.setStyleSheet(stylesheet()+'QDialog { background: '+COLORS['base']+'; }')
        if animated:self.transition.start(snapshot,220 if reason=='mode' else 160,reveal=reason=='mode',target=self.grab())
    def show_appearance(self):
        if self.appearance_dialog is None:self.appearance_dialog=AppearanceDialog(self)
        self.appearance_dialog.show();self.appearance_dialog.raise_()
    def choose_image(self):
        formats={bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()}
        suffixes=['*.png','*.jpg','*.jpeg']+(['*.webp'] if 'webp' in formats else [])
        path,_=QFileDialog.getOpenFileName(self,'Фон холста','','Images ('+' '.join(suffixes)+')')
        if not path:return
        try:self.theme_manager.set_background(BackgroundMode.IMPORTED,load_image(path))
        except (OSError,ValueError) as error:QMessageBox.warning(self,'Изображение не загружено',str(error))
    def draw_canvas(self):
        if self.editor_dialog is None:
            self.editor_dialog=CanvasEditorDialog(self)
            self.editor_dialog.setStyleSheet(stylesheet()+'QDialog { background: '+COLORS['base']+'; }')
            self.editor_dialog.applied.connect(lambda image:self.theme_manager.set_background(BackgroundMode.CUSTOM,image))
        self.editor_dialog.show();self.editor_dialog.raise_()
    def resizeEvent(self,event):
        if hasattr(self,'transition'):self.transition.finish()
        super().resizeEvent(event)
    def closeEvent(self,event):
        self.transition.finish()
        if self.editor_dialog:self.editor_dialog.close()
        if self.appearance_dialog:self.appearance_dialog.close()
        super().closeEvent(event)
