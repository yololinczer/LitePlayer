"""Reproducible offline RC certification; not collected as a unit test.

QT_QPA_PLATFORM=offscreen PYTHONPATH=.:tests .venv/bin/python tests/rc_certification_evidence.py OUTPUT
Installed Python: use PYTHONPATH=tests only, outside checkout, with --quick.
"""
from appearance_background_evidence import profile, cost, rss, fixture, settle
from appearance_canvas_evidence import draw, artwork
from pathlib import Path
import sys, os, json, gc, weakref, threading, hashlib
from time import perf_counter
from contextlib import ExitStack
from dataclasses import replace
from unittest.mock import patch
from PyQt6.QtCore import QObject, QSettings, QTimer, QThread, QThreadPool, QPointF, Qt, qInstallMessageHandler
from PyQt6.QtGui import QPixmap, QColor
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.sip import delete, isdeleted
from test_release_scenarios import SilentEngine, drain
from test_appearance_settings import populate
from test_appearance_library_search import snapshot
from test_appearance_artist_album_lyrics import synced, album_data
from test_appearance_home_recommendations import items, TAGS
from test_appearance_queue import fill
from test_appearance_background import import_ready, wait_until
from ui.appearance import ThemeMode, Pigment, icons, sketch, texture
from ui.appearance.state import BackgroundMode
from ui.appearance.canvas import Tool, brush_mask, HISTORY_BUDGET
from utils.cover_loader import CoverLoader
import ui.main_window as main

out=Path(sys.argv[1]);out.mkdir(parents=True,exist_ok=True)
quick='--quick' in sys.argv;app=QApplication([]);started=perf_counter();messages=[]
old=qInstallMessageHandler(lambda kind,context,message:messages.append(message))
metrics={'mode':'installed quick' if quick else 'checkout stress','samples':[],'operations':{}}
settings=QSettings(str(Path(profile.name)/'settings.ini'),QSettings.Format.IniFormat)
def sample(label):
    gc.collect();drain()
    metrics['samples'].append(dict(label=label,elapsed_s=perf_counter()-started,rss_bytes=rss(),
        objects=len(w.findChildren(QObject)),widgets=len(w.findChildren(QWidget)),
        non_daemon_workers=[t.name for t in threading.enumerate() if t is not threading.main_thread() and not t.daemon],
        background_active=int(owner._active)+int(owner.renderer._active),
        timers=sum(t.isActive() for t in w.findChildren(QTimer))))
    (out/'stress-progress.json').write_text(json.dumps(metrics,indent=2,default=str))
def capture(page,name):
    w._navigate_to_page(page);drain();assert w.grab().save(str(out/(name+'.png')))
with ExitStack() as stack:
    stack.enter_context(patch.object(main,'QSettings',return_value=settings))
    stack.enter_context(patch.object(main,'AudioEngine',SilentEngine))
    stack.enter_context(patch.object(main,'GlobalHotkeys',return_value=None))
    stack.enter_context(patch.object(CoverLoader,'load_cover'))
    stack.enter_context(patch('requests.sessions.Session.request',side_effect=ConnectionError('offline RC')))
    t=perf_counter();w=main.MainWindow();w._tick.stop();w.show();drain()
    metrics['startup_ms']=(perf_counter()-t)*1000
    assert w._appearance.state.mode is ThemeMode.DARK
    assert w._appearance.state.pigment is Pigment.NEUTRAL
    assert w._appearance.state.background_mode is BackgroundMode.DEFAULT
    assert w._appearance.state.animations_enabled
    from ui.appearance.icons import ICON_NAMES, _read_svg, get_icon
    from PyQt6.QtCore import QSize, QEventLoop
    for name in ICON_NAMES:
        assert b'<svg' in _read_svg(name)
        image=get_icon(name,size=QSize(24,24),dpr=w.devicePixelRatioF(),color='#B77761').toImage()
        assert any(image.pixelColor(x,y).alpha() for x in range(image.width()) for y in range(image.height()))
    metrics['svg_resources']=len(ICON_NAMES)
    loop=QEventLoop();QTimer.singleShot(2000,loop.quit);loop.exec()
    metrics['main_module']=main.__file__;metrics['dpr']=w.devicePixelRatioF()
    stack.enter_context(patch.object(w,'_refresh_recommendations'))
    owner=w._appearance_settings.background;renderer=owner.renderer
    sample('startup');populate(w)
    art=QPixmap(56,56);art.fill(QColor('#387AA0'));w._player_bar.set_cover(art)
    w._player_bar._cover._fade_timer.stop();w._player_bar._cover._opacity=1
    assert w._player_bar._cover.grab().toImage().pixelColor(28,28)==QColor('#387AA0')
    capture(w._dashboard_page,'rc-dark-home')
    w._appearance.set_mode(ThemeMode.LIGHT);capture(w._dashboard_page,'rc-light-home')
    w._appearance.set_mode(ThemeMode.DARK)
    for page,name in [(w._library_page,'rc-library'),(w._dashboard_page,'rc-search'),
                      (w._queue_page,'rc-queue'),(w._album_view_page,'rc-album'),
                      (w._lyrics_page,'rc-lyrics'),(w._recommendations_page,'rc-recommendations'),
                      (w._settings_page,'rc-settings')]:
        if page is w._queue_page:fill(w,12)
        capture(page,name)
    source=fixture(Path(profile.name)/'external.png');import_ready(owner,source);settle(renderer)
    capture(w._dashboard_page,'rc-imported-background')
    dialog=owner.open_editor();drain();artwork(dialog.editor)
    dialog.tool_buttons[dialog.editor.tool].click()
    dialog.size_slider.setValue(dialog.editor.brush_size)
    dialog.opacity_slider.setValue(dialog.editor.opacity)
    from ui.appearance.canvas import COLORS
    for label,color in COLORS.items():
        if color == dialog.editor.color: dialog.swatches[label].setChecked(True)
    assert dialog.grab().save(str(out/'rc-canvas-editor.png'))
    dialog.save(False);wait_until(owner.is_idle);settle(renderer);drain()
    capture(w._dashboard_page,'rc-custom-background');dialog=None;sample('populated')
    if not quick:
        performance={}
        for page,name in [(w._dashboard_page,'Home repaint'),(w._queue_page,'Queue repaint'),
            (w._artist_view_page,'Artist repaint'),(w._album_view_page,'Album repaint'),
            (w._lyrics_page,'Lyrics repaint'),(w._recommendations_page,'Recommendations repaint'),
            (w._settings_page,'Settings repaint')]:
            w._navigate_to_page(page);drain();performance[name]=cost(page.grab,20)
        w._navigate_to_page(w._recommendations_page);drain()
        def rebuild():
            for tag in TAGS:w._recommendations_page.set_results(tag,items(20))
            drain()
        performance['Recommendations rebuild 60 rows']=cost(rebuild,5)
        performance['Recommendations QObject']=len(w._recommendations_page.findChildren(QObject))
        performance['Recommendations QWidget']=len(w._recommendations_page.findChildren(QWidget))
        w._navigate_to_page(w._lyrics_page);drain()
        for count in (30,50,200,1000):
            performance[f'Lyrics render {count}']=cost(lambda:(w._lyrics_widget.set_lyrics(synced(count)),drain()),3)
        w._lyrics_widget.set_lyrics(synced(50));drain()
        performance['Lyrics seek']=cost(lambda:w._lyrics_widget.update_current_line(80000),100)
        performance['Album render 10']=cost(lambda:(w._on_album_fetch_completed(album_data()),drain()),5)
        w._navigate_to_page(w._library_page);data=snapshot(50000)
        performance['Library attach 50k']=cost(lambda:w._library_page.set_snapshot(data),3);drain()
        assert w._library_page.model.rowCount()==50000
        performance['Library 50k repaint']=cost(w._library_page.table.viewport().grab,30)
        for query in ('00002','исполнитель 3',''):
            w._library_page.filter.setText(query);drain()
        fill(w,1000);w._navigate_to_page(w._queue_page);drain()
        performance['Queue 1000 repaint']=cost(w._queue_page.view.viewport().grab,30)
        w._navigate_to_page(w._dashboard_page);drain();performance['Search populated repaint']=cost(w._spotify_search.grab,20)
        for mode in BackgroundMode:
            owner.choose_mode(mode,w._appearance_settings);settle(renderer)
            performance['Background '+mode.value+' repaint']=cost(w._dashboard_page.grab,20)
        w._navigate_to_page(w._settings_page);d=owner.open_editor();e=d.editor
        for tool in Tool:
            performance['Canvas '+tool.value]=cost(lambda:draw(e,tool,'#8D9A67',40,[(10,10),(25,20),(40,25)]),20)
        metrics['history']={'bytes':e.history_bytes,'budget':HISTORY_BUDGET}
        d.reject();d=None;e=None;drain()
        metrics['performance']=performance
        (out/'performance.json').write_text(json.dumps(performance,indent=2))
        sample('after measurements')
        # Native QSettings still isolated under a disposable XDG directory.
        os.environ['XDG_CONFIG_HOME']=str(Path(profile.name)/'native-config')
        from ui.appearance.settings import load_appearance, save_appearance
        native=QSettings(QSettings.Format.NativeFormat,QSettings.Scope.UserScope,'LitePlayer-RC-test','isolated')
        native.setValue('unknown','keep');assert save_appearance(native,w._appearance.state)
        assert load_appearance(QSettings(native.fileName(),QSettings.Format.NativeFormat))==w._appearance.state
        assert native.value('unknown')=='keep'
        metrics['native_qsettings']={'file':native.fileName(),'status':'PASS'}
        # Already warmed custom source: paint reads cached raster only.
        owner.choose_mode(BackgroundMode.CUSTOM,w._appearance_settings);settle(renderer)
        with patch('ui.appearance.background_storage.decode_image',side_effect=AssertionError('unexpected decode')):
            with patch('builtins.open',side_effect=AssertionError('paint file IO')),patch.object(Path,'open',side_effect=AssertionError('paint file IO')):
                for _ in range(100):w.grab()
            for i in range(100):w._appearance.set_mode(list(ThemeMode)[i%2])
            settle(renderer);prepared=renderer.prepare_count;source_key=renderer.source.cacheKey()
            for i in range(500):w._appearance.set_pigment(list(Pigment)[i%5])
            settle(renderer)
            assert renderer.prepare_count==prepared and renderer.source.cacheKey()==source_key
        metrics['operations'].update(paint_no_io=100,theme_no_decode=100,pigment_no_decode_rescale=500)
        sample('after no IO stress')
        for i in range(300):w._appearance.set_mode(list(ThemeMode)[i%2])
        metrics['operations']['theme']=300;sample('after theme stress')
        for mode in BackgroundMode:
            owner.choose_mode(mode,w._appearance_settings);settle(renderer)
            for i in range(500):
                w.resize(1100+i%140,680+i%80);drain()
            settle(renderer)
            assert renderer.cache_bytes<=32*1024*1024 and len(renderer.cache)<=8
            metrics['operations']['resize_'+mode.value]=500
        for i in range(300):owner.choose_mode(list(BackgroundMode)[i%3],w._appearance_settings)
        settle(renderer);metrics['operations']['background_mode']=300;sample('after background stress')
        pages=list(w._nav_pages.values())+[w._library_page,w._artist_view_page,w._album_view_page]
        objects=len(w.findChildren(QObject))
        for _ in range(100):
            for page in pages:w._navigate_to_page(page);drain()
        metrics['operations']['navigation_cycles']=100
        assert len(w.findChildren(QObject))==objects
        sample('after navigation stress')
        for _ in range(100):rebuild()
        metrics['operations']['recommendation_refresh']=100;sample('after recommendation stress')
        weak=[];counts=[]
        for i in range(50):
            d=owner.open_editor();drain();e=d.editor;weak.extend([weakref.ref(d),weakref.ref(e)])
            for tool in Tool:draw(e,tool,'#8D9A67',20,[(10,10),(30,25)])
            e.undo();e.redo();e.clear();e.undo()
            if i%2:
                d.save(True);wait_until(owner.is_idle)
                d.save(False);wait_until(owner.is_idle);settle(renderer)
            else:d.reject()
            d=None;e=None;drain();gc.collect();counts.append(len(w.findChildren(QObject)))
        assert all(ref() is None or isdeleted(ref()) for ref in weak)
        metrics['canvas_50']={'qobject_counts':counts,'dead_refs':len(weak),
            'pending_files':len(list(owner.storage.directory.glob('pending-*.png'))),
            'owned_files':len(list(owner.storage.directory.glob('*.png')))}
        assert metrics['canvas_50']['pending_files']==0
        assert counts[-1]==counts[0]
        sample('after Canvas stress / GC')
        metrics['caches']={'icons':icons._cache_info(),'paths':sketch._cache_info(),
            'textures':texture._cache_info(),'background_bytes':renderer.cache_bytes,
            'background_entries':len(renderer.cache),'brush_masks':brush_mask.cache_info().currsize,
            'cover_entries':len(CoverLoader.instance()._cache)}
    if '--soak-seconds' in sys.argv:
        from PyQt6.QtTest import QTest
        duration = float(sys.argv[sys.argv.index('--soak-seconds')+1])
        iterations = 0
        checkpoint = 60
        stable_objects = len(w.findChildren(QObject))
        while perf_counter()-started < duration:
            w._appearance.set_pigment(list(Pigment)[iterations%5])
            w._navigate_to_page(w._dashboard_page if iterations%2 else w._library_page)
            w._lyrics_widget.update_current_line((iterations%50)*2000)
            w.grab()
            QTest.qWait(5000)
            iterations += 1
            assert len(w.findChildren(QObject)) == stable_objects
            if perf_counter()-started >= checkpoint:
                sample('soak '+str(checkpoint)+'s')
                checkpoint += 60
        metrics['operations']['soak_iterations'] = iterations
        sample('after 10 minute soak / GC')
    # Real application exit path, rather than manually stopping each service.
    w._quit_application();wait_until(owner.is_idle);drain()
    metrics['shutdown']={'window_shutdown':w._shutdown_started,
        'background_idle':owner.is_idle(),
        'active_timers':sum(t.isActive() for t in w.findChildren(QTimer)),
        'running_qthreads':sum(t.isRunning() for t in w.findChildren(QThread)),
        'pool_active_threads':sum(p.activeThreadCount() for p in w.findChildren(QThreadPool)),
        'non_daemon_workers':[t.name for t in threading.enumerate() if t is not threading.main_thread() and not t.daemon]}
    w.hide();delete(w);drain();gc.collect()
    metrics['shutdown']['rss_after_delete']=rss()
    metrics['shutdown']['deleted']=isdeleted(w)
qInstallMessageHandler(old)
metrics['duration_s']=perf_counter()-started
metrics['qss_warnings']=[s for s in messages if any(v in s.lower() for v in ('unknown property','could not parse stylesheet','invalid property'))]
assert not metrics['qss_warnings'],metrics['qss_warnings']
(out/'certification.json').write_text(json.dumps(metrics,indent=2,default=str))
(out/'qt-messages.json').write_text(json.dumps(messages,indent=2))
print(json.dumps({'duration_s':metrics['duration_s'],'shutdown':metrics['shutdown'],'output':str(out)},indent=2))
