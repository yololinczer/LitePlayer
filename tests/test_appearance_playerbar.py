"""Production PlayerBar signal characterization and scoped rendering checks."""
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QAbstractSlider, QPushButton

from ui.player_bar import PlayerBar
from ui.appearance.player import TransportButton
from test_appearance_foundation import production_window
from test_release_scenarios import drain


@pytest.fixture
def bar(qtbot):
    widget = PlayerBar()
    from ui.appearance import AppearanceState, resolve_theme
    widget.apply_theme(resolve_theme(AppearanceState()))
    widget.resize(1100, 92)
    qtbot.addWidget(widget)
    widget.show(); drain()
    return widget


def directory():
    value = os.environ.get('LITEPLAYER_PLAYER_EVIDENCE_DIR')
    if value:
        path = Path(value); path.mkdir(parents=True, exist_ok=True)
        return path


def test_play_pause_signal_contract(bar):
    play, pause = QSignalSpy(bar.play_clicked), QSignalSpy(bar.pause_clicked)
    bar.set_playing(False); bar.play_button.click()
    assert len(play) == 1 and len(pause) == 0
    for _ in range(10): bar.set_playing(True)
    assert len(play) == 1 and len(pause) == 0
    bar.play_button.click()
    assert len(play) == len(pause) == 1
    for _ in range(10): bar.set_playing(False)
    assert len(play) == len(pause) == 1


def test_other_signal_contract(bar):
    for control, signal in ((bar._prev_btn, bar.prev_clicked), (bar._next_btn, bar.next_clicked),
                            (bar._repeat_btn, bar.repeat_clicked), (bar._fav_btn, bar.favorite_toggled),
                            (bar._mute_btn, bar.mute_toggled)):
        spy = QSignalSpy(signal); control.click(); assert len(spy) == 1
        control.setEnabled(False); control.click(); assert len(spy) == 1
    spy = QSignalSpy(bar.shuffle_toggled)
    bar.set_shuffle(True); assert len(spy) == 0
    bar.shuffle_button.click(); assert list(spy) == [[False]]


def test_progress_update_and_action_contract(bar):
    spy = QSignalSpy(bar.seek_changed)
    for position in (0, 60000, 120000):
        before = len(spy)
        bar.set_progress(position, 120000)
        assert len(spy) == before and bar.progress_slider.value() == position
        bar._on_seek_end()
        assert spy[-1] == [position]
    assert bar.progress_slider.minimum() == 0 and bar.progress_slider.maximum() == 120000
    bar.set_progress(60000, 120000)
    before = len(spy)
    bar.progress_slider.triggerAction(QAbstractSlider.SliderAction.SliderSingleStepAdd)
    assert len(spy) == before+1 and spy[-1] == [65000]
    assert bar._time_elapsed.text() == '01:00' and bar._time_total.text() == '02:00'


def test_volume_mute_contract(bar):
    spy = QSignalSpy(bar.volume_changed)
    for value in (0, 50, 100):
        bar.set_volume(value)
        assert spy[-1] == [value] and bar.volume_slider.value() == value
    before = len(spy)
    bar.set_muted(True); bar.set_muted(False)
    assert len(spy) == before
    assert bar.volume_slider.value() == 100
    bar.force_volume_sync(); assert len(spy) == before+1 and spy[-1] == [100]


def test_capture_player_screenshots_and_performance(production_window):
    path = directory()
    if path is None: return
    from time import perf_counter
    window, _, _ = production_window
    bar = window._player_bar
    window.resize(1280,720); window.show(); drain()
    bar.set_track_info('Тестовая композиция', 'Исполнитель', {})
    bar.set_progress(45000, 180000); bar.set_volume(50)
    for name, playing in (('playing',True),('paused',False),('neutral',False)):
        bar.set_playing(playing); drain()
        assert window.grab().save(str(path/f'11b4-dark-{name}.png'))
    geometry={name:[w.width(),w.height()] for name,w in vars(bar).items() if isinstance(w,QPushButton)}
    start=perf_counter()
    for _ in range(100): bar.grab()
    (path/'characterization.json').write_text(json.dumps({'height':bar.height(),'controls':geometry,
        'repaint_capture_ms':(perf_counter()-start)*1000/100},indent=2))


@pytest.mark.parametrize('playing', [False, True])
@pytest.mark.parametrize('text', ['', '▶', '⏸', 'arbitrary'])
def test_no_glyph_dependency(bar, playing, text):
    bar.set_playing(playing); bar.play_button.setText(text)
    play,pause=QSignalSpy(bar.play_clicked),QSignalSpy(bar.pause_clicked)
    bar.play_button.click()
    assert (len(play),len(pause)) == ((0,1) if playing else (1,0))


@pytest.mark.parametrize('key', [Qt.Key.Key_Space,Qt.Key.Key_Return,Qt.Key.Key_Enter])
def test_keyboard_transport_and_sliders(bar,qtbot,key):
    bar.set_playing(False)
    spy=QSignalSpy(bar.play_clicked)
    bar.play_button.setFocus(); qtbot.keyClick(bar.play_button,key)
    assert len(spy)==1
    bar.set_progress(50000,100000)
    seek=QSignalSpy(bar.seek_changed)
    bar.progress_slider.setFocus(); qtbot.keyClick(bar.progress_slider,Qt.Key.Key_Right)
    assert list(seek)==[[55000]]
    volume=QSignalSpy(bar.volume_changed)
    bar.volume_slider.setFocus(); before=bar.volume_slider.value()
    qtbot.keyClick(bar.volume_slider,Qt.Key.Key_Left)
    assert list(volume)==[[before-1]]
    qtbot.keyClick(bar.volume_slider,Qt.Key.Key_Tab)


def test_native_seek_drag_and_click_count(bar,qtbot):
    from PyQt6.QtWidgets import QStyle,QStyleOptionSlider
    bar.set_progress(50000,100000)
    slider=bar.progress_slider; slider.resize(400,24)
    option=QStyleOptionSlider(); slider.initStyleOption(option)
    rect=slider.style().subControlRect(QStyle.ComplexControl.CC_Slider,option,QStyle.SubControl.SC_SliderHandle,slider)
    spy=QSignalSpy(bar.seek_changed)
    qtbot.mousePress(slider,Qt.MouseButton.LeftButton,pos=rect.center())
    qtbot.mouseMove(slider,QPoint(rect.center().x()+40,rect.center().y()))
    qtbot.mouseRelease(slider,Qt.MouseButton.LeftButton,pos=QPoint(rect.center().x()+40,rect.center().y()))
    assert len(spy)==1 and spy[-1]==[slider.value()]
    before=len(spy)
    qtbot.mouseClick(slider,Qt.MouseButton.LeftButton,pos=QPoint(slider.width()-20,slider.height()//2))
    assert len(spy)==before+1


def player_state(bar):
    return (bar._is_playing,bar.progress_slider.minimum(),bar.progress_slider.maximum(),
            bar.progress_slider.value(),bar.volume_slider.value(),bar._muted,
            bar._fav_btn.active,bar._shuffle_btn.isChecked(),bar._repeat_btn.repeat_mode,
            bar._title.text(),bar._artist.text(),bar._current_cover_url,
            bar._cover._source.cacheKey(),tuple(b.isEnabled() for b in bar.findChildren(QPushButton)))


def test_theme_refresh_preserves_all_state_and_zero_signals(production_window,record_property):
    from contextlib import ExitStack
    from time import perf_counter
    from PyQt6.QtCore import QObject
    from PyQt6.QtGui import QPixmap
    from ui.appearance import AppearanceState,Pigment,ThemeMode
    from ui.appearance import icons,sketch,texture
    window,settings,_=production_window; bar=window._player_bar
    window.show(); drain()
    bar.set_playing(True);bar.set_progress(65000,200000);bar.set_volume(50);bar.set_muted(True)
    bar.set_favorite(True);bar.set_shuffle(True);bar.set_repeat(2)
    bar.set_track_info('Очень длинное название композиции '*8,'Исполнитель',{})
    art=QPixmap(56,56);art.fill(Qt.GlobalColor.blue);bar.set_cover(art)
    bar._next_btn.setEnabled(False); drain()
    state=player_state(bar); count=len(window.findChildren(QObject))
    controls=(bar.play_button,bar.progress_slider,bar.volume_slider,bar._cover)
    prefs={key:settings.value(key)for key in settings.allKeys()}
    spies=[QSignalSpy(getattr(bar,name))for name in ('play_clicked','pause_clicked','next_clicked','prev_clicked',
        'seek_changed','volume_changed','mute_toggled','favorite_toggled','shuffle_toggled','repeat_clicked')]
    elapsed=[]
    with ExitStack() as stack:
        mocks=[stack.enter_context(patch.object(obj,name))for obj,names in (
            (window._engine,('play','pause','stop','set_volume','set_muted')),
            (window._playlist,('add_track','set_tracks')),
            (bar,('_load_cover',)),
        )for name in names]
        for i in range(100):
            start=perf_counter()
            window._appearance.set_state(AppearanceState(ThemeMode.DARK,list(Pigment)[i%5]))
            elapsed.append((perf_counter()-start)*1000)
            assert player_state(bar)==state
        assert all(mock.call_count==0 for mock in mocks)
        for mode in (ThemeMode.LIGHT, ThemeMode.DARK):
            window._appearance.set_mode(mode)
            assert player_state(bar)==state
        assert all(mock.call_count==0 for mock in mocks)
    assert all(len(spy)==0 for spy in spies)
    assert controls==(bar.play_button,bar.progress_slider,bar.volume_slider,bar._cover)
    assert count==len(window.findChildren(QObject))
    assert prefs=={key:settings.value(key)for key in settings.allKeys()}
    # Dashboard Search migrates in 11B.6; PlayerBar state guards remain.
    assert icons._cache_info()['entries']<=128 and icons._cache_info()['raster_bytes']<=4*1024*1024
    assert sketch._cache_info()['currsize']<=256
    assert texture._cache_info()['entries']<=32
    perf={'mean_ms':sum(elapsed)/len(elapsed),'max_ms':max(elapsed)}
    record_property('player_refresh',perf)
    if directory(): (directory()/'refresh-performance.json').write_text(json.dumps(perf))


def test_player_paint_performance_and_no_repaint_io(production_window, record_property):
    from time import perf_counter
    from ui.appearance.icons import get_icon
    from PyQt6.QtCore import QSize
    window,_,_=production_window
    window.show(); drain(); bar=window._player_bar
    bar.set_progress(50000,100000)
    bar.grab()
    get_icon('play',size=QSize(22,22),dpr=1,color='#F4EFE5')
    values={}
    with patch('ui.appearance.icons._read_svg',side_effect=AssertionError('repaint IO')):
        for name, operation in (
            ('player_capture',bar.grab),('slider_capture',bar.progress_slider.grab),
            ('cached_icon',lambda:get_icon('play',size=QSize(22,22),dpr=1,color='#F4EFE5')),
        ):
            operation()
            start=perf_counter()
            for _ in range(1000):operation()
            values[name]=(perf_counter()-start)*1000/1000
    record_property('paint_ms',values)
    if directory(): (directory()/'paint-performance.json').write_text(json.dumps(values))


@pytest.mark.parametrize('width,height',[(1100,680),(1280,720),(1440,900),(1920,1080)])
def test_player_geometry_and_long_title(production_window,width,height):
    window,_,_=production_window;bar=window._player_bar
    window.resize(width,height);window.show();drain()
    bar.set_track_info('Очень длинный заголовок '*100,'Исполнитель '*30,{})
    bar.set_progress(100000,100000);drain()
    assert bar.height()==92 and bar.play_button.size().width()==48 and bar.play_button.height()==48
    for control in (bar._cover,bar._title,bar._artist,bar._time_elapsed,bar._time_total,
                    bar._mute_btn,bar.volume_slider,bar.progress_slider):
        rect=control.rect().translated(control.mapTo(bar,QPoint(0,0)))
        assert bar.rect().contains(rect)
    if width==1100 and directory():
        assert window.grab().save(str(directory()/'11b4-minimum.png'))


def test_visual_states_and_internal_light(production_window):
    from ui.appearance import Pigment,ThemeMode
    window,_,_=production_window;bar=window._player_bar
    window.show();drain()
    bar.set_shuffle(True);bar.set_repeat(2);bar.set_favorite(True)
    for volume in (0,100):
        bar.set_volume(volume)
        assert bar._mute_btn.silent==(volume==0)
    window._appearance.set_pigment(Pigment.MOSS)
    if directory(): assert window.grab().save(str(directory()/'11b4-dark-moss.png'))
    window._appearance.set_mode(ThemeMode.LIGHT)
    assert bar.play_button._theme is window._appearance.theme
    if directory(): assert window.grab().save(str(directory()/'11b4-light-internal.png'))
    assert not any(button.asset in ('sun','moon') for button in bar.findChildren(TransportButton))


@pytest.mark.parametrize('scale',['1','1.25','1.5','2'])
def test_actual_qt_dpr(tmp_path,scale):
    import subprocess,sys
    env=os.environ.copy();env['QT_SCALE_FACTOR']=scale;env['LITEPLAYER_DATA_DIR']=str(tmp_path/'profile')
    env['LITEPLAYER_PLAYER_EVIDENCE_DIR']=str(directory()/f'dpi-{scale}' if directory() else tmp_path/'images')
    result=subprocess.run([sys.executable,'-m','pytest','-q',
        'tests/test_appearance_playerbar.py::test_capture_player_screenshots_and_performance',
        'tests/test_appearance_playerbar.py::test_player_geometry_and_long_title[1100-680]',
        'tests/test_appearance_playerbar.py::test_dpr_transport_assets'],
        cwd=Path(__file__).parents[1],env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr


def test_dpr_transport_assets(production_window):
    from math import ceil
    window,_,_=production_window;bar=window._player_bar
    window.show();drain();dpr=window.devicePixelRatioF()
    assert dpr==float(os.environ.get('QT_SCALE_FACTOR','1'))
    for button in bar.findChildren(TransportButton):
        for pixmap in button._icons.values():
            assert pixmap.devicePixelRatio()==dpr and pixmap.width()==ceil(22*dpr)


def test_focus_shapes_and_tab_stop(bar,qtbot,qapp):
    from ui.appearance import AppearanceState,Pigment,resolve_theme
    bar.apply_theme(resolve_theme(AppearanceState(pigment=Pigment.MOSS)))
    for control in (bar.play_button,bar.progress_slider):
        control.clearFocus();qapp.processEvents()
        before=control.grab().toImage()
        control.setFocus(Qt.FocusReason.TabFocusReason);qapp.processEvents()
        assert control.hasFocus()
        assert control.grab().toImage()!=before
        assert control._theme.focus_ink!=control._theme.pigment_primary
    bar.play_button.setFocus();qapp.processEvents()
    qtbot.keyClick(bar.play_button,Qt.Key.Key_Tab)
    assert qapp.focusWidget() is not bar.play_button
    assert qapp.focusWidget() is not None and bar.isAncestorOf(qapp.focusWidget())
    qtbot.keyClick(qapp.focusWidget(),Qt.Key.Key_Tab,modifier=Qt.KeyboardModifier.ShiftModifier)
    assert qapp.focusWidget() is bar.play_button
