"""Palette/material regressions; no production imports, network or settings."""
import hashlib
import pytest
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QTest
from .demo import DemoWindow
from .tokens import PALETTES, COLORS, DEFAULT_PALETTE, set_palette, stylesheet
from .delegates import artwork
from . import icons, sketch, texture

@pytest.fixture
def window(qtbot):
    window=DemoWindow(); qtbot.addWidget(window); window.show(); qtbot.wait(1)
    yield window
    set_palette(DEFAULT_PALETTE)

def luminance(hexvalue):
    c=QColor(hexvalue); values=[v/255 for v in (c.red(),c.green(),c.blue())]
    return sum((v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4)*w
               for v,w in zip(values,(.2126,.7152,.0722)))

def ratio(foreground,background):
    a,b=sorted((luminance(foreground),luminance(background)))
    return (b+.05)/(a+.05)

@pytest.mark.parametrize('name',PALETTES)
def test_palette_complete_and_contrast(name):
    palette=PALETTES[name]
    assert set(palette)==set(PALETTES[DEFAULT_PALETTE])
    for bg in ('base','canvas','surface','selected','elevated','button_surface','button_active'):
        for fg in ('text','secondary','muted','ink','focus'):
            assert ratio(palette[fg],palette[bg])>=4.5,(name,fg,bg)
    for bg in ('surface','selected'):
        assert ratio(palette['accent'],palette[bg])>=3
    assert ratio(palette['border'],palette['surface'])>=3

@pytest.mark.parametrize('name',PALETTES)
@pytest.mark.parametrize('count',[50,1000,50000])
def test_switch_preserves_state(window,qapp,name,count):
    window.model.set_count(count);window.view.setCurrentIndex(window.model.index(25))
    window.view.verticalScrollBar().setValue(580)
    window.accept_track(4);window.player.slider.setValue(100)
    window.player.volume.setValue(41);window.player.queue.setChecked(True);qapp.processEvents()
    before=(window.model.count,window.model.playing,window.view.currentIndex().row(),
            window.view.verticalScrollBar().value(),window.player.slider.value(),window.player.volume.value(),
            window.drawer_open,window.drawer_mode,window.view.geometry())
    resets=[];window.model.modelReset.connect(lambda:resets.append(True))
    window.palette_selector.setCurrentText(name);qapp.processEvents()
    after=(window.model.count,window.model.playing,window.view.currentIndex().row(),
           window.view.verticalScrollBar().value(),window.player.slider.value(),window.player.volume.value(),
           window.drawer_open,window.drawer_mode,window.view.geometry())
    assert after==before and not resets
    assert COLORS==dict(PALETTES[name]) and '@' not in stylesheet()
    assert window.sketch_box.palette().color(QPalette.ColorRole.WindowText).name()==COLORS['text'].lower()
    assert window.player.cover.pixmap().toImage()==artwork(0,52,window.devicePixelRatioF(),'contrast').toImage()
    assert window.drawer.covers[0].pixmap().toImage()==artwork(1,40,window.devicePixelRatioF(),'contrast').toImage()
    assert window.empty.art.pixmap().toImage()==icons.icon('empty',36,window.devicePixelRatioF(),COLORS['ink']).toImage()

@pytest.mark.parametrize('name',PALETTES)
def test_palette_repaint_deterministic_and_prepared(window,qapp,name):
    window.palette_selector.setCurrentText(name);qapp.processEvents()
    controls=(window.sidebar,window.player.play,window.albums[0],window.view.viewport())
    expected=[w.grab().toImage() for w in controls]
    misses=(artwork.cache_info().misses,texture.cache_info()['misses'])
    for _ in range(100):
        for w,image in zip(controls,expected):
            w.repaint(); assert w.grab().toImage()==image
    assert misses==(artwork.cache_info().misses,texture.cache_info()['misses'])

def test_repeated_switch_cache_and_qobject_bounds(window,qapp):
    counts=[]
    for cycle in range(3):
        for name in list(PALETTES)*3:
            window.palette_selector.setCurrentText(name)
            window.player.queue.setChecked(True);qapp.processEvents()
            window.player.queue.setChecked(False);qapp.processEvents()
        counts.append(len(window.findChildren(QObject)))
    assert len(set(counts))==1
    assert icons.cache_info()['size']<=128
    assert sketch.cache_info()['currsize']<=256
    assert texture.cache_info()['currsize']<=32
    assert artwork.cache_info().currsize<=128

def test_palette_keyboard_selection(window,qapp):
    control=window.palette_selector;control.setFocus()
    assert control.hasFocus() and control.accessibleName() and control.toolTip()
    QTest.keyClick(control,Qt.Key.Key_Down);qapp.processEvents()
    assert control.currentText()=='Sepia Canvas'
    assert COLORS==dict(PALETTES['Sepia Canvas'])

def test_artwork_palette_key_and_return_to_previous(window,qapp):
    a=artwork(0,40,1).toImage()
    window.palette_selector.setCurrentText('Moss Canvas');qapp.processEvents()
    b=artwork(0,40,1).toImage();assert a!=b
    window.palette_selector.setCurrentText(DEFAULT_PALETTE);qapp.processEvents()
    assert a==artwork(0,40,1).toImage()

@pytest.mark.parametrize('kind',['neutral','fiber','painted'])
@pytest.mark.parametrize('dpr',[1,1.25,1.5,2])
def test_material_dpr_and_pixel_bounds(qapp,kind,dpr):
    a=texture._tile('#241E19',dpr,2,kind)
    assert a.devicePixelRatioF()==dpr
    assert a.toImage()==texture._tile('#241E19',dpr,2,kind).toImage()
    image=a.toImage()
    for y in range(image.height()):
        for x in range(image.width()):
            c=image.pixelColor(x,y)
            assert 34<=c.red()<=38 and 28<=c.green()<=32 and 23<=c.blue()<=27


def test_palette_change_does_not_repolish_virtual_list(window,qapp):
    from PyQt6.QtCore import QEvent
    class Watcher(QObject):
        def __init__(self):
            super().__init__(); self.styles=[]
        def eventFilter(self,watched,event):
            if event.type()==QEvent.Type.StyleChange:self.styles.append(event.type())
            return False
    watcher=Watcher();window.view.installEventFilter(watcher)
    window.model.set_count(50000);qapp.processEvents()
    for name in PALETTES:
        window.palette_selector.setCurrentText(name);qapp.processEvents()
    assert watcher.styles==[]

@pytest.mark.parametrize('name',PALETTES)
@pytest.mark.parametrize('mode',['neutral','contrast','current','pigment'])
def test_artwork_byte_translation_matches_reference(qapp,name,mode):
    # Fractional DPR produces RGB888 row padding: the LUT must preserve it.
    set_palette(name)
    try:
        source=artwork(0,17,1.25,'original').toImage()
        result=artwork(0,17,1.25,mode).toImage()
        tint=QColor(PALETTES[name]['accent' if mode=='pigment' else 'ink'])
        for y in range(source.height()):
            for x in range(source.width()):
                gray=max(8,min(248 if mode=='current' else 242,
                    round(128+(source.pixelColor(x,y).red()-128)*(1.26 if mode=='current' else 1.2))))
                weight=(.22 if mode=='pigment' else .12)*(gray/248)
                expected=(gray,gray,gray) if mode=='neutral' else tuple(
                    max(8,min(250,round(gray+(v-255)*weight))) for v in (tint.red(),tint.green(),tint.blue()))
                color=result.pixelColor(x,y)
                assert (color.red(),color.green(),color.blue())==expected
    finally:set_palette(DEFAULT_PALETTE)
