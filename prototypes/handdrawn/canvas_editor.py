"""Small prototype canvas: logical image, deterministic brushes, bounded history."""
from functools import lru_cache
from math import ceil,hypot
from pathlib import Path
import tempfile
from PyQt6.QtCore import QPointF,QRectF,Qt,QSaveFile,pyqtSignal
from PyQt6.QtGui import QColor,QImage,QPainter,QPen,QShortcut,QKeySequence,QPixmap,QIcon
from PyQt6.QtWidgets import (QWidget,QDialog,QVBoxLayout,QHBoxLayout,QComboBox,QPushButton,QSlider,QLabel)

from .widgets import InkSlider

SWATCHES={'Ivory':'#FFF8EA','Graphite':'#171411','Moss':'#8D9A67','Terracotta':'#B77761','Dusty Blue':'#7790A8','Ochre':'#B78C56'}

@lru_cache(maxsize=32)
def brush_mask(tool,size):
    image=QImage(size,size,QImage.Format.Format_ARGB32_Premultiplied);image.fill(Qt.GlobalColor.transparent)
    for y in range(size):
        for x in range(size):
            distance=hypot(x+.5-size/2,y+.5-size/2)/(size/2)
            seed=(x*374761393+y*668265263)&0xFFFFFFFF
            seed=((seed^(seed>>13))*1274126177)&0xFFFFFFFF
            value=(seed^(seed>>16))%101
            coverage=78 if tool=='Chalk' else 40
            if distance<1 and value<coverage:
                alpha=round((1-distance**3)*(150 if tool=='Chalk' else 210))
                image.setPixelColor(x,y,QColor(255,255,255,alpha))
    return image

class CanvasEditor(QWidget):
    WIDTH=960;HEIGHT=540;HISTORY_LIMIT=30;HISTORY_BYTES=32*1024*1024
    history_changed=pyqtSignal()
    def __init__(self,parent=None):
        super().__init__(parent)
        self.image=QImage(self.WIDTH,self.HEIGHT,QImage.Format.Format_ARGB32_Premultiplied)
        self.image.fill(Qt.GlobalColor.transparent)
        self.tool='Ink';self.color='#FFF8EA';self.brush_size=18;self.opacity=85
        self.history=[self.image.copy()];self.redo_stack=[];self._drawing=False;self._last=None
        self.setMinimumSize(480,270);self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName('Холст для рисования фона')

    def target_rect(self):
        ratio=min(self.width()/self.WIDTH,self.height()/self.HEIGHT)
        return QRectF((self.width()-self.WIDTH*ratio)/2,(self.height()-self.HEIGHT*ratio)/2,self.WIDTH*ratio,self.HEIGHT*ratio)

    def point(self,position):
        rect=self.target_rect()
        return QPointF(max(0,min(self.WIDTH-1,(position.x()-rect.x())*self.WIDTH/rect.width())),
                       max(0,min(self.HEIGHT-1,(position.y()-rect.y())*self.HEIGHT/rect.height())))

    def begin_stroke(self,point):
        if self._drawing:self.end_stroke()
        self._drawing=True;self._last=QPointF(point);self.stroke_to(point)

    def stroke_to(self,point):
        if not self._drawing:return
        point=QPointF(point);painter=QPainter(self.image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color=QColor(self.color);color.setAlpha(round(255*self.opacity/100))
        if self.tool=='Eraser':
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
            color=QColor(0,0,0,round(255*self.opacity/100))
        if self.tool in ('Ink','Eraser'):
            painter.setPen(QPen(color,self.brush_size,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin))
            if point==self._last:painter.drawPoint(point)
            else:
                offset=QPointF(((int(point.x())*7)%3-1)*.2,((int(point.y())*11)%3-1)*.2) if self.tool=='Ink' else QPointF()
                painter.drawLine(self._last+offset,point+offset)
        else:
            mask=brush_mask(self.tool,self.brush_size)
            stamp=QImage(mask);stamp_painter=QPainter(stamp)
            stamp_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            stamp_painter.fillRect(stamp.rect(),color);stamp_painter.end()
            distance=hypot(point.x()-self._last.x(),point.y()-self._last.y())
            count=max(1,ceil(distance/max(1,self.brush_size/5)))
            for i in range(count+1):
                t=i/count;where=self._last+(point-self._last)*t
                painter.drawImage(QPointF(where.x()-self.brush_size/2,where.y()-self.brush_size/2),stamp)
        painter.end();self._last=point;self.update()

    def end_stroke(self):
        if not self._drawing:return
        self._drawing=False;self.commit()

    def commit(self):
        self.redo_stack.clear();self.history.append(self.image.copy())
        while len(self.history)>self.HISTORY_LIMIT or self.history_bytes()>self.HISTORY_BYTES:
            self.history.pop(0)
        self.history_changed.emit()

    def history_bytes(self):return sum(image.sizeInBytes() for image in self.history+self.redo_stack)
    def undo(self):
        self.end_stroke()
        if len(self.history)>1:
            self.redo_stack.append(self.history.pop());self.image=QImage(self.history[-1]);self.update();self.history_changed.emit()
    def redo(self):
        self.end_stroke()
        if self.redo_stack:
            self.history.append(self.redo_stack.pop());self.image=QImage(self.history[-1]);self.update();self.history_changed.emit()
    def clear(self):
        self.end_stroke();self.image=QImage(self.WIDTH,self.HEIGHT,QImage.Format.Format_ARGB32_Premultiplied)
        self.image.fill(Qt.GlobalColor.transparent);self.commit();self.update()
    def save(self,path):
        self.end_stroke();output=QSaveFile(str(path))
        if not output.open(QSaveFile.OpenModeFlag.WriteOnly):raise OSError(output.errorString())
        if not self.image.save(output,'PNG'):
            output.cancelWriting();raise OSError('Не удалось сохранить PNG')
        if not output.commit():raise OSError(output.errorString())

    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton and self.target_rect().contains(event.position()):
            self.begin_stroke(self.point(event.position()));event.accept()
        else:super().mousePressEvent(event)
    def mouseMoveEvent(self,event):
        if self._drawing:self.stroke_to(self.point(event.position()));event.accept()
        else:super().mouseMoveEvent(event)
    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton and self._drawing:
            self.stroke_to(self.point(event.position()));self.end_stroke();event.accept()
        else:super().mouseReleaseEvent(event)
    def focusOutEvent(self,event):
        self.end_stroke();super().focusOutEvent(event)
    def paintEvent(self,event):
        painter=QPainter(self);painter.fillRect(self.rect(),QColor('#393530'))
        rect=self.target_rect();painter.fillRect(rect,QColor('#746B62'))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform);painter.drawImage(rect,self.image)
        if self.hasFocus():painter.setPen(QPen(QColor('#FFF8EA'),2));painter.drawRect(rect.adjusted(1,1,-1,-1))
        painter.end()

class CanvasEditorDialog(QDialog):
    applied=pyqtSignal(QImage)
    def __init__(self,parent=None):
        super().__init__(parent);self.setWindowTitle('Canvas painter · только прототип');self.resize(1000,720)
        layout=QVBoxLayout(self);tools=QHBoxLayout();self.editor=CanvasEditor()
        self.tools=QComboBox();self.tools.addItems(['Ink','Chalk','Dry Brush','Eraser']);self.tools.setAccessibleName('Кисть')
        self.tools.currentTextChanged.connect(lambda value:setattr(self.editor,'tool',value));tools.addWidget(self.tools)
        self.colors=QComboBox()
        for name,color in SWATCHES.items():
            dpr=self.devicePixelRatioF();swatch=QPixmap(round(18*dpr),round(18*dpr));swatch.setDevicePixelRatio(dpr);swatch.fill(Qt.GlobalColor.transparent)
            painter=QPainter(swatch);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(color));painter.setPen(QPen(QColor('#82786B'),1));painter.drawEllipse(QRectF(2,2,14,14));painter.end()
            self.colors.addItem(QIcon(swatch),name)
        self.colors.setAccessibleName('Цвет кисти')
        self.colors.currentTextChanged.connect(lambda name:setattr(self.editor,'color',SWATCHES[name]));tools.addWidget(self.colors)
        self.size=InkSlider();self.size.setRange(2,64);self.size.setValue(18);self.size.setAccessibleName('Размер кисти')
        self.size.valueChanged.connect(lambda value:setattr(self.editor,'brush_size',value));tools.addWidget(QLabel('Размер'));tools.addWidget(self.size)
        self.opacity=InkSlider();self.opacity.setRange(1,100);self.opacity.setValue(85);self.opacity.setAccessibleName('Непрозрачность кисти')
        self.opacity.valueChanged.connect(lambda value:setattr(self.editor,'opacity',value));tools.addWidget(QLabel('Opacity'));tools.addWidget(self.opacity)
        layout.addLayout(tools);layout.addWidget(self.editor,1);actions=QHBoxLayout()
        self.undo_button=QPushButton('Undo');self.redo_button=QPushButton('Redo')
        for label,action in [('Undo',self.editor.undo),('Redo',self.editor.redo),('Очистить',self.editor.clear),('Save',self.save),('Apply',self.apply),('Cancel',self.reject)]:
            button=self.undo_button if label=='Undo' else self.redo_button if label=='Redo' else QPushButton(label)
            button.setAccessibleName(label);button.clicked.connect(action);actions.addWidget(button)
        layout.addLayout(actions);self.note=QLabel('960×540 · история ≤32 МБ · сохранение во временный каталог');layout.addWidget(self.note)
        undo=QShortcut(QKeySequence.StandardKey.Undo,self);undo.activated.connect(self.editor.undo)
        redo=QShortcut(QKeySequence.StandardKey.Redo,self);redo.activated.connect(self.editor.redo)
        self.editor.history_changed.connect(self.update_history);self.update_history();self.saved_path=None

    def update_history(self):
        self.undo_button.setEnabled(len(self.editor.history)>1);self.redo_button.setEnabled(bool(self.editor.redo_stack))
    def save(self):
        try:
            if self.saved_path is None:self.saved_path=Path(tempfile.mkdtemp(prefix='liteplayer-prototype-canvas-'))/'custom_canvas.png'
            self.editor.save(self.saved_path);self.note.setText('Сохранено: '+str(self.saved_path))
        except OSError as error:self.note.setText('Ошибка сохранения: '+str(error))
    def apply(self):
        self.editor.end_stroke();self.applied.emit(self.editor.image.copy());self.accept()
