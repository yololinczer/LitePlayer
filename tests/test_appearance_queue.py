"""Offline production Queue characterization, appearance and interaction checks."""
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QModelIndex, QObject, QRect, Qt
from PyQt6.QtGui import QPixmap, QPainter
from PyQt6.QtWidgets import QStyleOptionViewItem, QWidget, QStyle
from PyQt6.QtTest import QSignalSpy, QTest

from test_appearance_foundation import production_window
from test_queue_ux_scenarios import track
from test_release_scenarios import drain
from ui.queue_view import QueueDelegate


def evidence():
    value = os.environ.get('LITEPLAYER_QUEUE_EVIDENCE_DIR')
    if value:
        path = Path(value); path.mkdir(parents=True, exist_ok=True)
        return path


def fill(window, count):
    window._playlist.set_tracks([track(f'Композиция {i:04d}') for i in range(count)])
    window._playlist.play_at_index(0)
    window._update_queue_widget()
    return window._queue_widget


def accepted(window, row):
    item = window._playlist.items[row]
    window._playing_queue_entry = item
    window._playing_queue_key = window._playlist._track_key(item)
    window._queue_is_playing = True
    window._current_track_info = item
    window._player_bar.set_track_info(item.title, item.artist, {})
    window._player_bar.set_playing(True)
    with patch.object(window._engine, "has_source", return_value=True):
        window._update_queue_widget()


def test_characterization(production_window):
    w, _, _ = production_window
    q = w._playlist; first, second, third = track('A'), track('A'), track('A')
    q.set_tracks([first, second, third]); q.play_at_index(1); accepted(w, 1)
    model = w._queue_model; view = w._queue_widget
    assert model is w._queue_page.view.model() is view.model()
    assert model.rowCount() == 3 and model.data(model.index(1), Qt.ItemDataRole.UserRole) is second
    assert 'Играет' in model.data(model.index(1)) and 'Играет' not in model.data(model.index(0))
    assert model.data(model.index(1), Qt.ItemDataRole.AccessibleTextRole) == model.data(model.index(1))
    assert isinstance(view.itemDelegate(), QueueDelegate)
    assert view.itemDelegate().sizeHint(QStyleOptionViewItem(), model.index(0)).height() == 60
    assert w._queue_panel.width() == 300 and view.uniformItemSizes()
    mime = model.mimeData([model.index(1)])
    assert model.dropMimeData(mime, Qt.DropAction.MoveAction, 0, 0, QModelIndex())
    assert q.items[0] is second and q.current_index == 0
    accepted(w, 0); assert 'Играет' in model.data(model.index(0))
    snapshot = q.session_snapshot()
    assert q.restore_session(snapshot) and q.session_snapshot() == snapshot


@pytest.mark.parametrize('count', [100, 500, 1000])
def test_capture_performance(production_window, count, record_property):
    w, _, _ = production_window; w.resize(1280, 720); w.show()
    attach_start=perf_counter(); view = fill(w, count); attach_ms=(perf_counter()-attach_start)*1000; drain()
    counts = {'objects': len(view.findChildren(QObject)), 'widgets': len(view.findChildren(QWidget))}
    measurements = {'attach': attach_ms}
    for name, operation in (
        ('repaint', view.viewport().repaint),
        ('capture', view.viewport().grab),
        ('scroll', lambda: (view.verticalScrollBar().setValue((view.verticalScrollBar().value()+7) % view.verticalScrollBar().maximum()), view.viewport().grab())),
        ('resize', lambda: (view.resize(view.width(), view.height()+1 if view.height()%2==0 else view.height()-1), view.viewport().grab())),
        ('refresh', lambda: view.apply_theme(w._appearance.theme) if hasattr(view, 'apply_theme') else view.viewport().update()),
    ):
        values=[]
        for _ in range(50):
            start=perf_counter(); operation(); values.append((perf_counter()-start)*1000)
        measurements[name]=median(values)
    measurements.update(counts)
    assert counts['widgets'] < 20 and counts['objects'] < 50
    record_property(f'queue_{count}', measurements)
    if evidence(): (evidence()/f'performance-{count}.json').write_text(json.dumps(measurements, indent=2))


def test_capture_screenshots(production_window):
    if evidence() is None: return
    w, _, _ = production_window; w.resize(1280,720); w.show(); view=fill(w, 12); drain()
    def save(name):
        drain(); assert w.grab().save(str(evidence()/f'11b5-queue-{name}.png'))
    save('default'); accepted(w, 2)
    current=w._playlist.items[2]; w._player_bar.set_track_info(current.title,current.artist,{}); w._player_bar.set_playing(True)
    save('playing')
    view.setCurrentIndex(w._queue_model.index(2)); save('selected')
    view.setFocus(); save('focus')
    duplicates=[track('Одинаковая композиция') for _ in range(3)]
    w._playlist.set_tracks(duplicates); w._playlist.play_at_index(1); accepted(w,1); save('duplicate')
    fill(w,1000); save('1000')
    accepted(w,0); view.setCurrentIndex(w._queue_model.index(0)); view.setFocus()
    w.resize(1100,680); save('minimum')
    if os.environ.get('QT_SCALE_FACTOR') == '2': save('200dpi')
    w._queue_model.unavailable_keys.add(w._playlist._track_key(w._playlist.items[1])); w._queue_model.refresh_status(); save('unavailable')
    w._navigate_to_page(w._queue_page); w._queue_page.view.setFocus(); save('screen')
    from ui.appearance import ThemeMode
    w._appearance.set_mode(ThemeMode.LIGHT); save('light-internal')
    w._appearance.set_mode(ThemeMode.DARK); w._playlist.clear(); save('empty')


def presentation(view, row, flags=QStyle.StateFlag.State_Enabled):
    from ui.appearance.track import queue_presentation
    option=QStyleOptionViewItem(); option.rect=QRect(0,0,268,60); option.font=view.font(); option.state=flags
    return queue_presentation(view.model().index(row), option), option


def test_duplicate_occurrences_and_detached_marker(production_window):
    w, _, _=production_window
    rows=[track('Same') for _ in range(3)]; w._playlist.set_tracks(rows); w._playlist.play_at_index(1)
    accepted(w,1); view=w._queue_widget
    presentations=[presentation(view,i)[0] for i in range(3)]
    assert len({p.identity for p in presentations}) == 1
    assert len({p.queue_occurrence for p in presentations}) == 3
    assert [p.playing for p in presentations] == [False,True,False]
    marker=presentations[1].queue_occurrence
    assert w._queue_model.moveRows(QModelIndex(),1,1,QModelIndex(),3)
    accepted(w,2)
    assert marker.row()==2 and presentation(view,2)[0].playing
    w._remove_queue_item(2)
    with patch.object(w._engine,'has_source',return_value=True): w._update_queue_widget()
    assert w._queue_model.rowCount()==2 and w._accepted_queue_index() is None
    assert not any(presentation(view,i)[0].playing for i in range(2))
    assert not marker.isValid()


def test_remove_noncurrent_duplicate(production_window):
    w, _, _=production_window
    rows=[track('Same') for _ in range(3)]; w._playlist.set_tracks(rows); w._playlist.play_at_index(2); accepted(w,2)
    w._remove_queue_item(1); accepted(w,1)
    assert w._playlist.items == [rows[0],rows[2]]
    assert presentation(w._queue_widget,1)[0].playing
    assert not presentation(w._queue_widget,0)[0].playing


def test_removed_audio_continues_then_eof_to_real_item(production_window):
    w, _, _=production_window; view=fill(w,3); accepted(w,0)
    source=w._playing_queue_entry; key=w._playing_queue_key
    with patch.object(w._engine,'has_source',return_value=True), \
         patch.object(w._engine,'stop') as stop, patch.object(w._engine,'play') as play, \
         patch.object(w,'_play_queue_item') as resolve:
        w._remove_queue_item(0)
        assert w._engine.has_source() and w._playing_queue_entry is source and w._playing_queue_key==key
        assert view.model().rowCount()==2 and view.model().accepted_index is None
        assert not any(presentation(view,i)[0].playing for i in range(2))
        assert stop.call_count==play.call_count==resolve.call_count==0
        w._on_playback_finished()
        assert w._playlist.get_current().title=='Композиция 0001'
        resolve.assert_called_once_with(w._playlist.get_current())
        assert view.model().rowCount()==2 and stop.call_count==play.call_count==0


@pytest.mark.parametrize('source,destination', [(900,10),(0,500),(500,0)])
def test_thousand_row_native_drop(production_window, source, destination):
    w, _, _=production_window; view=fill(w,1000); w.show(); drain()
    q=w._playlist; chosen=q.items[source]; q.play_at_index(source); accepted(w,source)
    view.setCurrentIndex(w._queue_model.index(source)); view.setFocus()
    mime=w._queue_model.mimeData([w._queue_model.index(source)])
    assert w._queue_model.dropMimeData(mime,Qt.DropAction.MoveAction,destination,0,QModelIndex())
    final=destination-(destination>source)
    assert q.items[final] is chosen and q.current_index==final
    assert view.currentIndex().row()==final and view.hasFocus()
    accepted(w,final); assert presentation(view,final)[0].playing
    assert not w._queue_model.dropMimeData(mime,Qt.DropAction.MoveAction,999,0,QModelIndex())


def test_appearance_refresh_preserves_queue_selection_focus_scroll(production_window):
    from contextlib import ExitStack
    from ui.appearance import AppearanceState, Pigment, ThemeMode
    from ui.appearance import icons,sketch,texture
    w, settings, _=production_window; w.show(); view=fill(w,1000); drain()
    view.setCurrentIndex(w._queue_model.index(500)); view.scrollTo(view.currentIndex()); view.setFocus(); drain()
    state=(w._playlist.session_snapshot(),view.currentIndex(),view.selectionModel().selectedIndexes(),view.verticalScrollBar().value())
    count=len(w.findChildren(QObject)); delegate=view.itemDelegate(); model=view.model()
    settings_before={k:settings.value(k) for k in settings.allKeys()}
    spies=[QSignalSpy(signal) for signal in (model.modelReset,model.rowsMoved,view.selectionModel().selectionChanged,view.selectionModel().currentChanged)]
    with ExitStack() as stack:
        mocks=[stack.enter_context(patch.object(obj,method)) for obj,methods in (
            (w._playlist,('move','remove_at','insert_next','insert_next_batch','clear','set_tracks','add_track')),
            (w._engine,('play','pause','stop','set_volume')),
            (settings,('setValue',)),
        ) for method in methods]
        for i in range(100):
            w._appearance.set_state(AppearanceState(list(ThemeMode)[i%2],list(Pigment)[i%5]))
            assert state==(w._playlist.session_snapshot(),view.currentIndex(),view.selectionModel().selectedIndexes(),view.verticalScrollBar().value())
        assert all(m.call_count==0 for m in mocks)
    assert all(len(s)==0 for s in spies)
    assert view.hasFocus() and delegate is view.itemDelegate() and model is view.model()
    assert count==len(w.findChildren(QObject))
    assert settings_before=={k:settings.value(k) for k in settings.allKeys()}
    assert icons._cache_info()['entries']<=128 and sketch._cache_info()['currsize']<=256 and texture._cache_info()['entries']<=32
    assert len(model._decorations)<=32


def test_paint_has_no_io_or_decoding(production_window):
    from contextlib import ExitStack
    from PyQt6.QtGui import QImage,QIcon
    from utils.cover_loader import CoverLoader
    w, _, _=production_window; view=fill(w,1)
    item=w._playlist.items[0]; item.cover_url='https://example.invalid/art'
    art=QPixmap(44,44); art.fill(Qt.GlobalColor.blue)
    w._queue_model._decorations[item.cover_url]=QIcon(art)
    _,option=presentation(view,0); pixmap=QPixmap(268,60); painter=QPainter(pixmap)
    try:
        with ExitStack() as stack:
            guards=[stack.enter_context(patch(target,side_effect=AssertionError('paint must have no IO'))) for target in (
                'builtins.open','pathlib.Path.open','requests.sessions.Session.request',
                'PyQt6.QtGui.QImage.load','PyQt6.QtGui.QPixmap.load',
                'PyQt6.QtGui.QImage.fromData','PyQt6.QtGui.QPixmap.loadFromData',
            )]
            guards.append(stack.enter_context(patch.object(CoverLoader,'load_cover',side_effect=AssertionError('paint cover request'))))
            for _ in range(100): view.itemDelegate().paint(painter,option,view.model().index(0))
            assert all(m.call_count==0 for m in guards)
    finally: painter.end()


@pytest.mark.parametrize('state',['default','hover','selected','playing','focus','unavailable','duplicate'])
def test_hundred_paints_deterministic(production_window,state):
    import hashlib
    w, _, _=production_window; view=fill(w,2)
    if state=='duplicate': w._playlist.set_tracks([track('Same'),track('Same')])
    if state=='playing': accepted(w,0)
    if state=='unavailable': w._queue_model.unavailable_keys.add(w._playlist._track_key(w._playlist.items[0]))
    flags=QStyle.StateFlag.State_Enabled
    for name,flag in [('hover',QStyle.StateFlag.State_MouseOver),('selected',QStyle.StateFlag.State_Selected),('focus',QStyle.StateFlag.State_HasFocus)]:
        if state==name: flags|=flag
    _,option=presentation(view,0,flags); hashes=set()
    for _ in range(100):
        image=QPixmap(268,60); image.fill(Qt.GlobalColor.transparent); painter=QPainter(image)
        view.itemDelegate().paint(painter,option,view.model().index(0)); painter.end()
        data=image.toImage(); bits=data.bits(); bits.setsize(data.sizeInBytes()); hashes.add(hashlib.sha256(bytes(bits)).hexdigest())
    assert len(hashes)==1


def test_cover_preparation_outside_paint_and_bounded(production_window):
    from utils.cover_loader import CoverLoader
    w, _, _=production_window; view=fill(w,1000)
    for i,item in enumerate(w._playlist.items): item.cover_url=f'https://example.invalid/{i}'
    w.show(); drain()
    callbacks=[]
    with patch.object(CoverLoader,'load_cover',side_effect=lambda url,callback:callbacks.append((url,callback))):
        view._prepare_visible_covers()
        assert len(callbacks)<=view.viewport().height()//60+2
        before=len(callbacks); view.viewport().grab(); assert len(callbacks)==before
        view.verticalScrollBar().setValue(view.verticalScrollBar().maximum()); drain()
    assert len(callbacks)<30
    assert any(int(url.rsplit('/',1)[1])>950 for url,_ in callbacks)
    image=QPixmap(44,44); image.fill(Qt.GlobalColor.green)
    for _,callback in callbacks:callback(image)
    assert len(w._queue_model._decorations)<=32


def test_keyboard_and_context_actions(production_window):
    w, _, _=production_window; view=fill(w,3); w.show(); view.setFocus(); view.setCurrentIndex(view.model().index(1)); drain()
    play,remove=QSignalSpy(view.play_requested),QSignalSpy(view.remove_requested)
    with patch.object(w, '_command_toggle') as toggle:
        for key in (Qt.Key.Key_Return,Qt.Key.Key_Enter,Qt.Key.Key_Space):QTest.keyClick(view,key)
        toggle.assert_called_once()
    assert list(play)==[[1],[1]]
    QTest.keyClick(view,Qt.Key.Key_Delete); assert list(remove)==[[1]]
    view.setCurrentIndex(view.model().index(0)); QTest.keyClick(view,Qt.Key.Key_Down)
    assert view.currentIndex().row()==1
    QTest.keyClick(view,Qt.Key.Key_Up,Qt.KeyboardModifier.AltModifier)
    assert view.currentIndex().row()==0
    menu=view.context_menu(view.model().index(0))
    assert [a.text() for a in menu.actions()]==['Воспроизвести','Следующим','Удалить','Избранное','В плейлист','Выше','Ниже']
    menu.deleteLater()
    assert view.accessibleName()=='Очередь воспроизведения'


def test_shared_painter_focus_independent_and_artwork_untinted(production_window):
    from ui.appearance import AppearanceState,Pigment,resolve_theme
    from ui.appearance.track import TrackPainter
    from PyQt6.QtGui import QIcon
    w, _, _=production_window; view=fill(w,1); item=w._playlist.items[0]; item.cover_url='ready'
    art=QPixmap(44,44); art.fill(Qt.GlobalColor.blue); w._queue_model._decorations['ready']=QIcon(art)
    result,option=presentation(view,0,QStyle.StateFlag.State_HasFocus|QStyle.StateFlag.State_Selected)
    images=[]
    for pigment in (Pigment.NEUTRAL,Pigment.MOSS):
        theme=resolve_theme(AppearanceState(pigment=pigment)); canvas=QPixmap(268,60); painter=QPainter(canvas)
        TrackPainter.paint(painter,option.rect,result,theme,1,option.font); painter.end(); images.append(canvas.toImage())
        assert images[-1].pixelColor(35,30)==Qt.GlobalColor.blue
        assert result.focused and theme.focus_ink!=theme.selected_edge
    # Focus corners are ink, not pigment; selection accent changes elsewhere.
    assert images[0].pixelColor(4,5)==images[1].pixelColor(4,5)


@pytest.mark.parametrize('scale',['1','1.25','1.5','2'])
def test_actual_dpi_subprocess(tmp_path,scale):
    import subprocess,sys
    env=os.environ.copy(); env['QT_SCALE_FACTOR']=scale; env['LITEPLAYER_QUEUE_EVIDENCE_DIR']=str(tmp_path)
    result=subprocess.run([sys.executable,'-m','pytest','-q',
        'tests/test_appearance_queue.py::test_capture_screenshots',
        'tests/test_appearance_queue.py::test_dpi_geometry'],env=env,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stdout+result.stderr
    if evidence():
        import shutil
        target=evidence()/f'dpi-{scale}'; shutil.copytree(tmp_path,target,dirs_exist_ok=True)


def test_dpi_geometry(production_window):
    w, _, _=production_window; w.resize(1100,680);w.show();view=fill(w,1000);drain()
    assert view.visualRect(view.model().index(0)).height()==60
    assert w._queue_panel.width()==300 and w._player_bar.height()==92
    ratio=w.devicePixelRatioF()
    expected=float(os.environ.get('QT_SCALE_FACTOR','1'))
    assert ratio==expected
    _,option=presentation(view,0,QStyle.StateFlag.State_HasFocus|QStyle.StateFlag.State_Selected)
    accepted(w,0)
    pixmap=QPixmap(int(268*ratio),int(60*ratio));pixmap.setDevicePixelRatio(ratio);painter=QPainter(pixmap)
    view.itemDelegate().paint(painter,option,view.model().index(0));painter.end()
    if evidence():
        assert pixmap.save(str(evidence()/'dpi-row.png'))
        (evidence()/'dpi-geometry.json').write_text(json.dumps({'dpr':ratio,'row_height':60,'panel_width':300,'raster':[pixmap.width(),pixmap.height()]}))


@pytest.mark.parametrize('count',[0,1])
def test_empty_and_single(production_window,count):
    w, _, _=production_window; view=fill(w,count);w.show();drain()
    assert view.model().rowCount()==count
    assert view.viewport().grab().width()>0
    w._appearance.set_pigment(__import__('ui.appearance',fromlist=['Pigment']).Pigment.MOSS)
    assert view.model().rowCount()==count


def test_native_drop_indicator_palette(production_window):
    from ui.appearance import Pigment
    from PyQt6.QtGui import QPalette
    w, _, _=production_window; view=fill(w,3)
    w._appearance.set_pigment(Pigment.MOSS)
    assert view.showDropIndicator()
    assert view.palette().color(QPalette.ColorRole.Highlight).name()==w._appearance.theme.selected_edge.lower()
    option=QStyleOptionViewItem();option.rect=QRect(0,10,268,2);option.palette=view.palette()
    pixmap=QPixmap(268,24);pixmap.fill(Qt.GlobalColor.transparent);painter=QPainter(pixmap)
    view.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorItemViewItemDrop,option,painter,view)
    painter.end()
    color=pixmap.toImage().pixelColor(100,10)
    assert color.alpha()>0 and color.name()==w._appearance.theme.selected_edge.lower()
    if evidence(): assert pixmap.save(str(evidence()/'drop-indicator.png'))


def test_duration_fraction_preserved_and_display_seconds(production_window):
    w, _, _=production_window;view=fill(w,1);w._playlist.items[0].duration_s=123.456
    value,_=presentation(view,0)
    assert value.duration_ms==123456
    assert '2:03' in view.model().data(view.model().index(0))
