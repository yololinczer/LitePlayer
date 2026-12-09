"""One input-transparent, reusable snapshot overlay, never an animation per row."""
from PyQt6.QtCore import Qt,QVariantAnimation
from PyQt6.QtGui import QPainter,QPixmap,QColor,QLinearGradient
from PyQt6.QtWidgets import QWidget

class SnapshotTransition(QWidget):
    def __init__(self,parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.snapshot=QPixmap();self.target=QPixmap();self.buffer=QPixmap();self.progress=1.0;self.reveal=False
        self._frozen=[]
        self.animation=QVariantAnimation(self);self.animation.setStartValue(0.0);self.animation.setEndValue(1.0)
        self.animation.valueChanged.connect(self.set_progress);self.animation.finished.connect(self.finish)
        self.hide()
    def start(self,snapshot,duration=220,reveal=False,target=None):
        self.finish();self.snapshot=snapshot.scaled(2048,1536,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation) if snapshot.width()>2048 or snapshot.height()>1536 else snapshot
        target=target if target is not None else self.parentWidget().grab()
        self.target=target.scaled(self.snapshot.size(),Qt.AspectRatioMode.IgnoreAspectRatio,Qt.TransformationMode.SmoothTransformation)
        self.target.setDevicePixelRatio(1)
        self.snapshot.setDevicePixelRatio(1);self.reveal=reveal
        self.buffer=QPixmap(self.snapshot.size()) if reveal else QPixmap();self.progress=0
        # Qt can repaint nested viewports under an opaque sibling overlay.
        # Suspend only sibling subtrees while their prepared snapshots are visible.
        # Any input cancels the transition before changing a live control.
        self._frozen=[child for child in self.parentWidget().findChildren(QWidget,options=Qt.FindChildOption.FindDirectChildrenOnly)
                      if child is not self and not child.isWindow() and child.updatesEnabled()]
        for child in self._frozen:child.setUpdatesEnabled(False)
        self.setGeometry(self.parentWidget().rect());self.show();self.raise_()
        self.animation.setDuration(duration);self.animation.start()
    def set_progress(self,value):self.progress=float(value);self.update()
    def finish(self):
        self.animation.stop();self.hide();self.snapshot=QPixmap();self.target=QPixmap();self.buffer=QPixmap();self.progress=1
        for child in self._frozen:child.setUpdatesEnabled(True)
        self._frozen=[]
    def paintEvent(self,event):
        if self.snapshot.isNull():return
        painter=QPainter(self);painter.drawPixmap(self.rect(),self.target)
        if self.reveal:
            # Full-theme pixels stay readable on each side. Only a narrow feather
            # blends inversely colored text/background, unlike a full-window fade.
            self.buffer.fill(Qt.GlobalColor.transparent)
            frame=QPainter(self.buffer);frame.drawPixmap(self.buffer.rect(),self.snapshot)
            feather=max(8,round(18*self.buffer.width()/max(1,self.width())))
            edge=(self.buffer.width()+2*feather)*self.progress-feather
            mask=QLinearGradient(edge-feather,0,edge+feather,0)
            mask.setColorAt(0,QColor(0,0,0,0));mask.setColorAt(1,QColor(0,0,0,255))
            frame.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            frame.fillRect(self.buffer.rect(),mask);frame.end()
            painter.drawPixmap(self.rect(),self.buffer)
        else:
            painter.setOpacity(1-self.progress);painter.drawPixmap(self.rect(),self.snapshot)
        painter.end()
