"""Offline production CanvasEditor screenshots and measured bounded stress."""
import json
import os
from pathlib import Path
import sys
from dataclasses import replace
from statistics import median
from time import perf_counter
from contextlib import ExitStack
from unittest.mock import patch

# This helper sets an isolated temporary profile before importing MainWindow.
from appearance_background_evidence import profile, cost, rss, fixture, settle
from test_appearance_settings import populate
from test_appearance_background import wait_until, import_ready
from test_release_scenarios import SilentEngine, drain
from PyQt6.QtCore import QObject, QSettings, QTimer, QPointF, Qt, qInstallMessageHandler
from PyQt6.QtGui import QImage, QColor
from PyQt6.QtWidgets import QApplication
from PyQt6.sip import delete
from ui.appearance.canvas import Tool, brush_mask, HISTORY_BUDGET, COLORS
from ui.appearance.state import BackgroundMode, BackgroundScaling, ThemeMode, Pigment
from utils.cover_loader import CoverLoader
import ui.main_window as main


def draw(editor,tool,color,size,points):
    editor.tool=tool;editor.color=color;editor.brush_size=size;editor.opacity=100
    editor.begin_stroke(QPointF(*points[0]))
    for point in points[1:]:editor.move_stroke(QPointF(*point))
    editor.end_stroke()


def artwork(editor):
    draw(editor,Tool.DRY_BRUSH,'#8D9A67',80,[(30,480),(170,390),(320,455),(470,350),(640,440),(920,290)])
    draw(editor,Tool.CHALK,'#C5A462',65,[(45,100),(210,185),(350,90),(570,185),(780,95),(920,180)])
    draw(editor,Tool.INK,'#C27858',12,[(80,310),(210,270),(340,310),(480,270),(620,320),(850,255)])
    draw(editor,Tool.CHALK,'#829DA9',48,[(600,80),(690,200),(650,330),(780,460),(920,390)])


def main_run(output,child=False):
    output.mkdir(parents=True,exist_ok=True);app=QApplication([])
    warnings=[];previous=qInstallMessageHandler(lambda kind,context,message:warnings.append(message))
    settings=QSettings(str(Path(profile.name)/'canvas.ini'),QSettings.Format.IniFormat);metrics={}
    with ExitStack() as stack:
        stack.enter_context(patch.object(main,'QSettings',return_value=settings))
        stack.enter_context(patch.object(main,'AudioEngine',SilentEngine))
        stack.enter_context(patch.object(main,'GlobalHotkeys',return_value=None))
        stack.enter_context(patch.object(CoverLoader,'load_cover'))
        stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('offline evidence')))
        window=main.MainWindow();window._tick.stop();populate(window);window.resize(1280,720);window.show();drain()
        owner=window._appearance_settings.background;renderer=owner.renderer;metrics['dpr']=window.devicePixelRatioF()
        window._appearance.set_pigment(Pigment.MOSS);dialog=owner.open_editor();editor=dialog.editor;drain()
        metrics['backing_size']=[editor.image.width(),editor.image.height()]
        metrics['backing_dpr']=editor.image.devicePixelRatio()
        assert metrics['backing_size']==[960,540] and metrics['backing_dpr']==1
        def capture(widget,name):
            if widget is dialog:
                size, opacity = editor.brush_size, editor.opacity
                dialog.size_slider.setValue(size); dialog.opacity_slider.setValue(opacity)
                for label, color in COLORS.items():
                    if color == editor.color: dialog.swatches[label].setChecked(True)
            drain();assert widget.grab().save(str(output/(name+'.png')))
        capture(dialog,'11b11-editor-empty')
        draw(editor,Tool.CHALK,'#ECE3D1',60,[(90,110),(250,210),(440,100),(600,210),(850,110)])
        dialog.tool_buttons[Tool.CHALK].click();capture(dialog,'11b11-editor-chalk')
        editor.clear();draw(editor,Tool.DRY_BRUSH,'#8D9A67',70,[(60,370),(270,160),(410,390),(650,170),(880,340)])
        dialog.tool_buttons[Tool.DRY_BRUSH].click();capture(dialog,'11b11-editor-drybrush')
        editor.clear();artwork(editor);dialog.tool_buttons[Tool.INK].click();capture(dialog,'11b11-editor-drawing')
        draw(editor,Tool.ERASER,'#ECE3D1',65,[(150,160),(260,260),(330,370)]);dialog.tool_buttons[Tool.ERASER].click();capture(dialog,'11b11-editor-eraser')
        editor.undo();window._appearance.set_mode(ThemeMode.LIGHT);drain();capture(dialog,'11b11-editor-light')
        window._appearance.set_mode(ThemeMode.DARK);drain()
        if metrics['dpr']==2:capture(dialog,'11b11-editor-200dpi')
        if not child:
            # Measure actual drawing methods used by mouse event handlers.
            for tool in Tool:
                editor.tool=tool;editor.brush_size=40;editor.color='#8D9A67';editor.opacity=80
                editor.begin_stroke(QPointF(100,100));editor.move_stroke(QPointF(110,105));editor.end_stroke()
                samples=[];stroke_samples=[]
                for n in range(125):
                    started=perf_counter();editor.begin_stroke(QPointF(100,n%500))
                    for j in range(4):
                        begin=perf_counter();editor.move_stroke(QPointF(110+j*6,n%500+j*3));samples.append((perf_counter()-begin)*1000)
                    editor.end_stroke();stroke_samples.append((perf_counter()-started)*1000)
                metrics.setdefault('editor',{})[tool.value]={'median_ms':median(samples),'p95_ms':sorted(samples)[int(len(samples)*.95)],'completed_stroke_ms':median(stroke_samples),'moves':len(samples),'strokes':125}
            metrics['undo']=cost(editor.undo,8);metrics['redo']=cost(editor.redo,8)
            metrics['clear']=cost(lambda:(editor.clear(),editor.undo()),8)
            metrics['history']={'states':len(editor.undo_stack)+len(editor.redo_stack),'bytes':editor.history_bytes,'budget':HISTORY_BUDGET,'mask_entries':brush_mask.cache_info().currsize,'mask_limit':32,'current_bytes':editor.image.sizeInBytes(), 'undo_bytes':sum(v[0].sizeInBytes() for v in editor.undo_stack),'redo_bytes':sum(v[0].sizeInBytes() for v in editor.redo_stack),'temporary_bytes':editor._before[0].sizeInBytes() if editor._before else 0}
            editor.clear();artwork(editor)
            started=perf_counter();dialog.save(True);wait_until(owner.is_idle)
            metrics['draft']={'end_to_end_ms':(perf_counter()-started)*1000,**owner.import_timings}
        started=perf_counter();dialog.save(False);wait_until(owner.is_idle);settle(renderer)
        metrics['apply']={'end_to_end_ms':(perf_counter()-started)*1000,**owner.import_timings}
        window._stacked_widget.setCurrentWidget(window._dashboard_page)
        for mode in ThemeMode:
            window._appearance.set_mode(mode)
            for scaling in BackgroundScaling:
                window._appearance.set_state(replace(window._appearance.state,background_scaling=scaling,background_intensity=100))
                settle(renderer);capture(window,'11b11-custom-'+mode.value+'-'+scaling.value)
        window._appearance.set_mode(ThemeMode.DARK);settle(renderer)
        window._stacked_widget.setCurrentWidget(window._settings_page);drain();capture(window,'11b11-settings-custom')
        if metrics['dpr']==2:
            window._stacked_widget.setCurrentWidget(window._dashboard_page);capture(window,'11b11-custom-200dpi')
        if not child:
            custom_source=renderer.source.cacheKey();prepare_count=renderer.prepare_count;objects=len(window.findChildren(QObject))
            for i in range(500):window._appearance.set_pigment(list(Pigment)[i%5])
            for _ in range(100):window.grab()
            metrics['stability']={'source_unchanged':custom_source==renderer.source.cacheKey(),'prepare_delta_500_pigments':renderer.prepare_count-prepare_count,'qobjects_before':objects,'qobjects_after':len(window.findChildren(QObject))}
            imported=fixture(Path(profile.name)/'import.png');import_ready(owner,imported)
            for name,mode in [('Default',BackgroundMode.DEFAULT),('Imported',BackgroundMode.IMPORTED),('Custom',BackgroundMode.CUSTOM)]:
                owner.choose_mode(mode,window._appearance_settings);window._appearance.set_state(replace(window._appearance.state,background_scaling=BackgroundScaling.FILL))
                for theme in ThemeMode:window._appearance.set_mode(theme);settle(renderer)
                item={'repaint':cost(window._settings_page.grab,30)}
                for theme,label in [(ThemeMode.LIGHT,'dark_to_light'),(ThemeMode.DARK,'light_to_dark')]:
                    samples=[]
                    for _ in range(5):
                        window._appearance.set_mode(ThemeMode.DARK if theme is ThemeMode.LIGHT else ThemeMode.LIGHT);settle(renderer)
                        start=perf_counter();window._appearance.set_mode(theme);samples.append((perf_counter()-start)*1000);settle(renderer)
                    item[label]={'median_ms':median(samples),'p95_ms':max(samples)}
                pigments=iter(list(Pigment)*4);item['pigment']=cost(lambda:window._appearance.set_pigment(next(pigments)),20)
                metrics.setdefault('runtime',{})[name]=item
            metrics['memory']={'background_cache_bytes':renderer.cache_bytes,'background_cache_entries':len(renderer.cache),'rss_bytes':rss(),'active_workers':int(owner._active)+int(renderer._active)}
        owner.shutdown();wait_until(owner.is_idle)
        window._library_service.shutdown();window._lyrics_manager.clear();window._streamer.shutdown(0);window._recommendations.shutdown(0);window._discord_rpc.cleanup()
        for timer in window.findChildren(QTimer):timer.stop()
        window.hide();delete(window);drain()
    qInstallMessageHandler(previous)
    metrics['qss_warnings']=[s for s in warnings if any(v in s.lower() for v in ('unknown property','could not parse stylesheet','invalid property'))]
    (output/'measurements.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2))
    (output/'qt-messages.json').write_text(json.dumps(warnings,ensure_ascii=False,indent=2))
    assert not metrics['qss_warnings']
    print(json.dumps({'dpr':metrics['dpr'],'output':str(output)}))


if __name__=='__main__':main_run(Path(sys.argv[1]),'--child' in sys.argv)
