"""Offline 11B.10 production captures/measurements; run as a script, not pytest.

QT_QPA_PLATFORM=offscreen PYTHONPATH=. .venv/bin/python tests/appearance_background_evidence.py OUTPUT [--child]
Use a separate process with QT_SCALE_FACTOR for each DPR.
"""
import json
import os
from pathlib import Path
import resource
import sys
import tempfile
from dataclasses import replace
from contextlib import ExitStack
from statistics import median
from time import perf_counter
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
profile=tempfile.TemporaryDirectory(prefix='lp-background-evidence-')
os.environ['LITEPLAYER_DATA_DIR']=profile.name

from PyQt6.QtCore import QObject, QSettings, QTimer, QSize, Qt, qInstallMessageHandler
from PyQt6.QtGui import QImage, QPainter, QColor, QLinearGradient, QPen
from PyQt6.QtWidgets import QApplication
from PyQt6.sip import delete
from test_appearance_settings import populate, state_snapshot
from test_appearance_background import import_ready, wait_until, picture
from test_release_scenarios import SilentEngine, drain
from ui.appearance import ThemeMode, Pigment
from ui.appearance.state import BackgroundMode, BackgroundScaling
from ui.appearance.background import effective_opacity
from utils.cover_loader import CoverLoader
import ui.main_window as main


def cost(operation, count=8):
    samples=[]
    for _ in range(count):
        started=perf_counter();operation();samples.append((perf_counter()-started)*1000)
    return {'median_ms':median(samples),'p95_ms':sorted(samples)[min(count-1,int(count*.95))],'samples':count}


def rss():
    return int(Path('/proc/self/statm').read_text().split()[1])*os.sysconf('SC_PAGE_SIZE')


def fixture(path):
    image=QImage(1200,900,QImage.Format.Format_RGB32)
    painter=QPainter(image)
    gradient=QLinearGradient(0,0,1200,900)
    gradient.setColorAt(0,QColor('#347DA6'));gradient.setColorAt(.5,QColor('#BA7064'));gradient.setColorAt(1,QColor('#DEC876'))
    painter.fillRect(image.rect(),gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    for x,y,r,color in [(240,240,150,'#F5E8C5'),(600,650,320,'#587864'),(1150,620,270,'#365B70')]:
        painter.setBrush(QColor(color));painter.drawEllipse(x-r,y-r,2*r,2*r)
    painter.setPen(QPen(QColor('#EEDAC3'),8))
    for y in range(60,900,130):painter.drawLine(0,y,1200,y+230)
    painter.end();assert image.save(str(path),'PNG');return path


def settle(renderer):
    wait_until(lambda:not renderer._active and not renderer._timer.isActive(),timeout=12)
    drain()


def main_run(output, child=False):
    output.mkdir(parents=True,exist_ok=True)
    app=QApplication([])
    warnings=[]
    previous=qInstallMessageHandler(lambda kind,context,message:warnings.append(message))
    settings=QSettings(str(Path(profile.name)/'settings.ini'),QSettings.Format.IniFormat)
    metrics={}
    with ExitStack() as stack:
        stack.enter_context(patch.object(main,'QSettings',return_value=settings))
        stack.enter_context(patch.object(main,'AudioEngine',SilentEngine))
        stack.enter_context(patch.object(main,'GlobalHotkeys',return_value=None))
        stack.enter_context(patch.object(CoverLoader,'load_cover'))
        stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('offline evidence')))
        window=main.MainWindow();window._tick.stop();populate(window)
        owner=window._appearance_settings.background;renderer=owner.renderer
        source=fixture(Path(profile.name)/'external-fixture.png')
        metrics['dpr']=window.devicePixelRatioF()
        def capture(name):
            drain();assert window.grab().save(str(output/(name+'.png')))
        window._stacked_widget.setCurrentWidget(window._dashboard_page)
        for mode in ThemeMode:
            window._appearance.set_mode(mode);drain()
            capture('11b10-default-'+mode.value)
        window._stacked_widget.setCurrentWidget(window._settings_page)
        window._appearance.set_mode(ThemeMode.DARK);drain();capture('11b10-settings-default')
        import_ready(owner,source)
        metrics['import']=owner.import_timings
        if not child:
            for mode in ThemeMode:
                window._appearance.set_mode(mode);settle(renderer)
                for pigment in Pigment:
                    window._appearance.set_pigment(pigment);drain()
                    for background_mode in BackgroundMode:
                        window._appearance.set_state(replace(window._appearance.state,background_mode=background_mode))
                        settle(renderer)
                        capture('matrix-'+background_mode.value+'-'+mode.value+'-'+pigment.value)
        window._appearance.set_pigment(Pigment.MOSS)
        window._stacked_widget.setCurrentWidget(window._dashboard_page)
        for mode in ThemeMode:
            window._appearance.set_mode(mode)
            for scaling in BackgroundScaling:
                window._appearance.set_state(replace(window._appearance.state,background_mode=BackgroundMode.IMPORTED,
                    background_scaling=scaling,background_intensity=100))
                settle(renderer);capture('11b10-import-'+mode.value+'-'+scaling.value)
        window._stacked_widget.setCurrentWidget(window._settings_page)
        window._appearance.set_mode(ThemeMode.DARK);settle(renderer);capture('11b10-settings-imported')
        for width,height in [(1100,680),(1280,720),(1440,900),(1920,1080)]:
            window.resize(width,height);drain();settle(renderer)
            capture('geometry-'+str(width)+'x'+str(height))
            metrics.setdefault('geometry',{})[f'{width}x{height}']={
                'cache_bytes':renderer.cache_bytes,'entries':len(renderer.cache),'rss_bytes':rss(),
                'raster_size':[renderer.raster.width(),renderer.raster.height()]}
        if metrics['dpr']==2:
            capture('11b10-200dpi')
        window.resize(1280,720);drain();settle(renderer)
        if not child:
            window._stacked_widget.setCurrentWidget(window._dashboard_page)
            for name,color,mode in [('white-image-dark','#FFFFFF',ThemeMode.DARK),('black-image-light','#000000',ThemeMode.LIGHT)]:
                path=picture(Path(profile.name)/(name+'.png'),color=color)
                import_ready(owner,path);window._appearance.set_mode(mode);settle(renderer)
                capture('11b10-'+name)
            checker=QImage(640,480,QImage.Format.Format_RGB32);p=QPainter(checker)
            for y in range(0,480,32):
                for x in range(0,640,32):p.fillRect(x,y,32,32,QColor('white' if ((x+y)//32)%2 else 'black'))
            p.end();path=Path(profile.name)/'checker.png';checker.save(str(path),'PNG')
            import_ready(owner,path);window._appearance.set_mode(ThemeMode.DARK);settle(renderer);capture('11b10-checkerboard')
            import_ready(owner,source)
            # Same populated page, warmed surfaces/caches, synchronous user-call
            # cost separately from asynchronous composition/debounce latency.
            window._stacked_widget.setCurrentWidget(window._settings_page)
            for name,bg,scaling in [('Default',BackgroundMode.DEFAULT,BackgroundScaling.FILL),
                                    ('Imported Fill',BackgroundMode.IMPORTED,BackgroundScaling.FILL),
                                    ('Imported Fit',BackgroundMode.IMPORTED,BackgroundScaling.FIT)]:
                window._appearance.set_state(replace(window._appearance.state,background_mode=bg,background_scaling=scaling))
                for mode in ThemeMode:window._appearance.set_mode(mode);settle(renderer)
                repaint=cost(lambda:window._settings_page.grab(),30)
                costs={}
                for mode,label in [(ThemeMode.LIGHT,'dark_to_light'),(ThemeMode.DARK,'light_to_dark')]:
                    def switch():
                        window._appearance.set_mode(ThemeMode.DARK if mode is ThemeMode.LIGHT else ThemeMode.LIGHT)
                        settle(renderer)
                        started=perf_counter();window._appearance.set_mode(mode)
                        elapsed=(perf_counter()-started)*1000
                        settle(renderer)
                        return elapsed
                    samples=[switch() for _ in range(5)]
                    costs[label]={'median_ms':median(samples),'p95_ms':max(samples),'samples':5}
                iterator=iter(list(Pigment)*4)
                costs['pigment']=cost(lambda:window._appearance.set_pigment(next(iterator)),20)
                metrics.setdefault('runtime',{})[name]={'repaint':repaint,**costs}
            metrics['composition_worker_ms']=renderer.timings
            sizes=iter([(1280,720),(1440,900)]*10)
            metrics['warm_resize_dispatch']=cost(lambda:window.resize(*next(sizes)),20)
            settle(renderer)
            source_key=renderer.source.cacheKey();prepare_count=renderer.prepare_count
            object_count=len(window.findChildren(QObject))
            for n in range(100):window._appearance.set_state(replace(window._appearance.state,background_intensity=n))
            settle(renderer)
            metrics['stability']={'source_unchanged':renderer.source.cacheKey()==source_key,
                'prepare_delta_100_changes':renderer.prepare_count-prepare_count,
                'qobjects_before':object_count,'qobjects_after':len(window.findChildren(QObject)),
                'cache_bytes':renderer.cache_bytes,'cache_entries':len(renderer.cache),
                'active_workers':int(owner._active)+int(renderer._active),'rss_bytes':rss(),
                'rss_peak_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024}
        owner.shutdown();wait_until(owner.is_idle)
        window._library_service.shutdown();window._lyrics_manager.clear()
        window._streamer.shutdown(0);window._recommendations.shutdown(0);window._discord_rpc.cleanup()
        for timer in window.findChildren(QTimer):timer.stop()
        window.hide();delete(window);drain()
    qInstallMessageHandler(previous)
    parser_warnings=[s for s in warnings if any(v in s.lower() for v in ('unknown property','could not parse stylesheet','invalid property'))]
    metrics['qss_warnings']=parser_warnings
    (output/'measurements.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2))
    (output/'qt-messages.json').write_text(json.dumps(warnings,ensure_ascii=False,indent=2))
    assert not parser_warnings,parser_warnings
    print(json.dumps({'dpr':metrics['dpr'],'output':str(output),'qss_warnings':len(parser_warnings)}))


if __name__=='__main__':main_run(Path(sys.argv[1]),'--child' in sys.argv)
