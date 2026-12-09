"""Offline prototype tests, run explicitly; not part of production test discovery."""
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QStyle, QStyleOptionSlider
from prototypes.handdrawn import icons, sketch
from prototypes.handdrawn.demo import DemoWindow
from prototypes.handdrawn.widgets import InkSlider
import pytest

@pytest.fixture
def window(qtbot):
    w = DemoWindow(); qtbot.addWidget(w); w.show(); qtbot.wait(1)
    yield w
    from prototypes.handdrawn.tokens import set_palette, DEFAULT_PALETTE
    set_palette(DEFAULT_PALETTE)

def test_path_determinism_and_bounded_cache(qapp):
    a = sketch.geometry('line', 201, 3)
    assert a == sketch.geometry('line', 201, 3)
    a.lineTo(999, 999)
    assert a != sketch.geometry('line', 201, 3)
    for i in range(1000): sketch.geometry('circle', 10+i, 10+i)
    assert sketch.cache_info()['currsize'] <= 256

def test_icon_cache_bounded_and_dpr_key(qapp):
    for i in range(160): icons.icon('play', 20, 1, f'#{i:06x}')
    assert icons.cache_info()['size'] <= 128
    assert icons.icon('play',20,2).devicePixelRatioF() == 2

def test_virtual_model_50k(window):
    window.model.set_count(50000)
    assert window.model.rowCount() == 50000
    assert window.model.index(49999).data()
    assert not window.view.findChildren(DemoWindow)
    assert window.view.indexWidget(window.model.index(0)) is None

@pytest.mark.parametrize('size,mode', [((1100,680),'overlay'), ((1280,720),'overlay'),
                                      ((1440,900),'column'), ((1920,1080),'column')])
def test_drawer_resize(window, qtbot, size, mode):
    window.resize(*size); qtbot.wait(1)
    QTest.mouseClick(window.player.queue, Qt.MouseButton.LeftButton); qtbot.wait(1)
    assert window.drawer.isVisible() and window.drawer_mode == mode
    assert window.drawer.geometry().right() <= window.body.width()
    assert window.drawer.hasFocus() or window.drawer.close.hasFocus()
    QTest.mouseClick(window.drawer.close, Qt.MouseButton.LeftButton)
    assert not window.drawer.isVisible()
    assert window.player.queue.hasFocus()

@pytest.mark.parametrize('name', ['play','queue','slider','volume'])
def test_keyboard_focus_and_activation(window, name):
    control = getattr(window.player,name); control.setFocus()
    assert control.hasFocus()
    if name == 'queue':
        QTest.keyClick(control, Qt.Key.Key_Space)
        assert window.drawer_open
    elif name == 'play':
        QTest.keyClick(control, Qt.Key.Key_Space)
        assert control.isChecked() and control.asset == 'pause'

def test_slider_keyboard_endpoints_and_zero(qtbot):
    s=InkSlider(); qtbot.addWidget(s); s.resize(320,30); s.show(); s.setFocus()
    s.setRange(0,222); s.setValue(64)
    QTest.keyClick(s, Qt.Key.Key_Right); assert s.value()==65
    QTest.keyClick(s, Qt.Key.Key_End); assert s.value()==222
    QTest.keyClick(s, Qt.Key.Key_Home); assert s.value()==0
    s.setRange(0,0); assert s.value()==0
    assert not s.grab().isNull()

@pytest.mark.parametrize('target', [0,222])
def test_slider_drag_uses_native_geometry(window, target):
    s=window.player.slider; s.setValue(100)
    center=s.handle_rect().center(); endpoint=s.handle_rect(target).center()
    QTest.mousePress(s,Qt.MouseButton.LeftButton,pos=center)
    QTest.mouseMove(s,endpoint)
    QTest.mouseRelease(s,Qt.MouseButton.LeftButton,pos=endpoint)
    assert s.value()==target
    option=QStyleOptionSlider(); s.initStyleOption(option)
    assert s.style().hitTestComplexControl(QStyle.ComplexControl.CC_Slider,option,
        s.handle_rect().center(),s)==QStyle.SubControl.SC_SliderHandle

def test_slider_rtl_endpoints(window):
    s=window.player.slider; s.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    assert s.handle_rect(0).center().x()>s.handle_rect(222).center().x()

def test_demo_states_and_missing_track(window):
    window.states.setCurrentText('Selected')
    assert window.view.currentIndex().row()==2
    assert window.model.playing==0
    window.states.setCurrentText('Unavailable')
    window.accept_track(2); assert window.model.playing==0
    window.states.setCurrentText('Loading'); assert 'Загрузка' in window.status.text()
    window.states.setCurrentText('Playing'); assert window.model.playing==1

def test_repeat_pixels(window):
    window.player.play.setFocus()
    first=window.player.play.grab().toImage()
    for _ in range(100):
        window.player.play.repaint()
        assert window.player.play.grab().toImage()==first

def test_state_switch_limits_invalidated_rows(window):
    window.model.set_count(50000)
    affected=[]
    window.model.dataChanged.connect(lambda first,last,roles: affected.append((first.row(),last.row())))
    window.model.set_state('Unavailable')
    assert sum(last-first+1 for first,last in affected)<=2
    assert window.model.index(2).data().endswith('недоступен')

def test_warm_monochrome_artwork(qapp):
    from prototypes.handdrawn.delegates import artwork
    for variant in range(4):
        image=artwork(variant,40,1).toImage()
        for y in range(image.height()):
            for x in range(image.width()):
                color=image.pixelColor(x,y)
                assert color.red()>=color.green()>=color.blue()
                assert color.red()-color.blue()<=9

def test_canvas_tile_deterministic_subtle_and_bounded(qapp):
    from prototypes.handdrawn.texture import _tile, cache_info
    tile=_tile('#181818',1).toImage()
    assert tile==_tile('#181818',1).toImage()
    for y in range(tile.height()):
        for x in range(tile.width()):
            color=tile.pixelColor(x,y)
            assert 23<=color.red()<=25
            assert color.red()==color.green()==color.blue()
    for i in range(40): _tile(f'#{i+40:02x}{i+40:02x}{i+40:02x}',1)
    assert cache_info()['currsize']<=32

def test_canvas_repaint_reuses_prepared_texture(window,qapp):
    from prototypes.handdrawn.texture import cache_info
    first=window.sidebar.grab().toImage()
    misses=cache_info()['misses']
    for _ in range(100):
        window.sidebar.repaint()
        assert window.sidebar.grab().toImage()==first
    assert cache_info()['misses']==misses

def test_charcoal_palette_retains_near_monochrome_direction():
    from PyQt6.QtGui import QColor
    from prototypes.handdrawn.tokens import COLORS
    assert 'accent' in COLORS
    for token,value in COLORS.items():
        c=QColor(value)
        assert c.red()>=c.green()>=c.blue(),token
        assert c.red()-c.blue()<=(8 if token in ("deep","base","canvas","surface","elevated") else 32),token

def test_small_text_contrast_in_selected_row():
    from PyQt6.QtGui import QColor
    from prototypes.handdrawn.tokens import COLORS
    def luminance(value):
        c=QColor(value)
        channels=[v/255 for v in (c.red(),c.green(),c.blue())]
        rgb=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in channels]
        return sum(v*w for v,w in zip(rgb,(.2126,.7152,.0722)))
    assert (luminance(COLORS['muted'])+.05)/(luminance(COLORS['selected'])+.05)>=4.5

def test_checked_icon_retains_visible_monochrome_state(window):
    button=window.player.favorite
    button.setChecked(False)
    before=button.grab().toImage()
    button.setChecked(True)
    after=button.grab().toImage()
    assert after!=before
    from prototypes.handdrawn.tokens import COLORS
    assert after.pixelColor(3,18).name()==COLORS['button_active'].lower()

def test_artwork_contrast_preserves_details_and_highlights(qapp):
    from prototypes.handdrawn.delegates import artwork
    before=artwork(0,40,1,'original').toImage()
    after=artwork(0,40,1,'contrast').toImage()
    old=[before.pixelColor(x,y).red() for x in range(40) for y in range(40)]
    new=[after.pixelColor(x,y).red() for x in range(40) for y in range(40)]
    assert min(new)>=8 and max(new)<=250
    assert max(new)-min(new)>max(old)-min(old)
    assert len(set(new))>30

def test_artwork_processing_is_warmed_before_repaint(window,qapp):
    from prototypes.handdrawn.delegates import artwork
    qapp.processEvents()
    misses=artwork.cache_info().misses
    for _ in range(20):
        window.view.viewport().repaint()
        for card in window.albums: card.repaint()
    assert artwork.cache_info().misses==misses

@pytest.mark.parametrize('level',[0,1,2])
def test_texture_levels_are_bounded_and_deterministic(qapp,level):
    from prototypes.handdrawn.texture import _tile
    image=_tile('#111111',1,level).toImage()
    assert image==_tile('#111111',1,level).toImage()
    values={image.pixelColor(x,y).red() for x in range(64) for y in range(64)}
    assert values==({17} if level==0 else {17-level,17,17+level})

@pytest.mark.parametrize('background',['base','surface','selected'])
def test_text_contrast_on_three_surfaces(background):
    from PyQt6.QtGui import QColor
    from prototypes.handdrawn.tokens import COLORS
    def lum(hexvalue):
        c=QColor(hexvalue)
        values=[v/255 for v in (c.red(),c.green(),c.blue())]
        return sum((v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4)*w
                   for v,w in zip(values,(.2126,.7152,.0722)))
    for text in ('text','secondary','muted'):
        assert (lum(COLORS[text])+.05)/(lum(COLORS[background])+.05)>=4.5

@pytest.mark.parametrize('kind',['neutral','paper','fiber'])
def test_material_variants_are_subtle_and_cached(qapp,kind):
    from prototypes.handdrawn.texture import _tile
    a=_tile('#181614',1,1,kind)
    assert a.toImage()==_tile('#181614',1,1,kind).toImage()
    image=a.toImage()
    for y in range(64):
        for x in range(64):
            c=image.pixelColor(x,y)
            assert 23<=c.red()<=25 and 21<=c.green()<=23 and 18<=c.blue()<=21

@pytest.mark.parametrize('background',['elevated','selected'])
def test_warm_focus_and_button_label_contrast(background):
    from PyQt6.QtGui import QColor
    from prototypes.handdrawn.tokens import COLORS
    def lum(value):
        c=QColor(value); rgb=[v/255 for v in (c.red(),c.green(),c.blue())]
        return sum((v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4)*w for v,w in zip(rgb,(.2126,.7152,.0722)))
    for token in ('text','secondary','muted','focus','ink'):
        assert (lum(COLORS[token])+.05)/(lum(COLORS[background])+.05)>=4.5
