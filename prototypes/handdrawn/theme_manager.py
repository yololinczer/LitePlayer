"""Compositional appearance state for the single-window prototype only."""
from enum import Enum
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QColor, QImage

class ThemeMode(str,Enum):
    DARK='Dark'; LIGHT='Light'

class BackgroundMode(str,Enum):
    DEFAULT='Default'; IMPORTED='Imported image'; CUSTOM='Custom canvas'

BASES={
 'Dark':dict(deep='#0D0C0B',base='#12110F',canvas='#181614',surface='#211F1C',elevated='#2A2723',
             text='#F4EFE5',secondary='#C9C0B3',muted='#ADA397',ink='#FFF8EA',ink_secondary='#D8CDBD',
             ink_faint='#70685F',selected='#393530',focus='#FFF8EA',border='#82786B'),
 'Light':dict(deep='#DED6CA',base='#E9E2D7',canvas='#F3EEE6',surface='#E5DDD1',elevated='#D8CFC2',
              text='#191613',secondary='#4F4841',muted='#534B43',ink='#171411',ink_secondary='#4A433D',
              ink_faint='#938679',selected='#C9BEAE',focus='#171411',border='#837667'),
}
PIGMENTS={
 'Neutral':None, 'Moss':('#8D9A67','#68734F','#3F4730'),
 'Terracotta':('#B77761','#8F5848','#55352C'),
 'Dusty Blue':('#7790A8','#5D7184','#374552'),
 'Ochre':('#B78C56','#8C693E','#574128'),
}

def luminance(color):
    c=QColor(color);v=(c.redF(),c.greenF(),c.blueF())
    return sum((x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4)*w for x,w in zip(v,(.2126,.7152,.0722)))

def contrast(a,b):
    low,high=sorted((luminance(a),luminance(b)))
    return (high+.05)/(low+.05)

def adapted(color,background,dark):
    c=QColor(color)
    # Keep pigment hue, change luminance enough for non-text state markers.
    for _ in range(80):
        if contrast(c,background)>=3.2:return c.name()
        target=255 if dark else 0
        c=QColor(*(round(v+(target-v)*.06) for v in (c.red(),c.green(),c.blue())))
    return c.name()

def resolve_theme(mode,pigment):
    mode=ThemeMode(mode);tokens=dict(BASES[mode.value]);values=PIGMENTS[pigment]
    if values is None:primary=soft=deep=tokens['ink_secondary']
    else:
        primary=adapted(values[0],tokens['selected'],mode==ThemeMode.DARK)
        soft,deep=values[1:]
    tokens.update(accent=primary,accent_soft=soft,accent_deep=deep,playing=tokens['ink'],
                  playing_mark=primary,selected_border=primary,button_surface=tokens['surface'],
                  button_active=tokens['selected'])
    return tokens

class ThemeManager(QObject):
    changed=pyqtSignal(str)
    def __init__(self,parent=None):
        super().__init__(parent)
        self.mode=ThemeMode.DARK;self.pigment='Neutral'
        self.background=BackgroundMode.DEFAULT;self.background_intensity=50
        self.contrast_protection=True;self.animations_enabled=True;self.scaling='Fill'
        self._images={};self.image_generation=0

    @property
    def image(self):return self._images.get(self.background,QImage())

    @property
    def tokens(self):return resolve_theme(self.mode,self.pigment)

    def set_mode(self,mode):
        value=ThemeMode(mode)
        if value!=self.mode:self.mode=value;self.changed.emit('mode')

    def set_pigment(self,name):
        if name not in PIGMENTS:raise ValueError('Unknown pigment')
        if name!=self.pigment:self.pigment=name;self.changed.emit('pigment')

    def set_background(self,mode,image=None):
        mode=BackgroundMode(mode)
        if image is not None:
            if image.isNull():raise ValueError('Empty background image')
            from PyQt6.QtCore import Qt,QSize
            self._images[mode]=image.scaled(QSize(1920,1080),Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation) if image.width()>1920 or image.height()>1080 else image.copy()
        self.image_generation+=1
        self.background=mode;self.changed.emit('background')

    def set_intensity(self,value):
        value=max(0,min(100,int(value)))
        if value!=self.background_intensity:self.background_intensity=value;self.changed.emit('background')

    def set_protection(self,value):
        self.contrast_protection=bool(value);self.changed.emit('background')

    def set_scaling(self,value):
        if value not in ('Fill','Fit'):raise ValueError('Unknown scaling mode')
        self.scaling=value;self.changed.emit('background')

    def set_animations(self,value):
        self.animations_enabled=bool(value);self.changed.emit('motion')
