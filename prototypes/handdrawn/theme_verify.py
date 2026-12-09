"""Iteration 6 native Qt screenshots, performance and bounded stress evidence."""
import argparse,gc,hashlib,json,time,statistics
from pathlib import Path
from PyQt6.QtCore import QPointF,QObject,QVariantAnimation,QAbstractAnimation,QSize,Qt
from PyQt6.QtGui import QImage,QPainter,QColor,QPen,QFont
from PyQt6.QtWidgets import QApplication
from .theme_demo import ThemeWindow
from .theme_manager import PIGMENTS,resolve_theme,contrast
from .canvas_editor import CanvasEditor,brush_mask
from .verify import settle,timed,benchmark
from .painted_verify import hashes
from . import icons,sketch,texture
from .delegates import artwork

SLUGS=('neutral','moss','terracotta','blue','ochre')

def specimen():
    # A repeatable saved drawing, not an external photograph or network fixture.
    editor=CanvasEditor();editor.color='#8D9A67';editor.tool='Dry Brush';editor.brush_size=56
    for i,(color,tool) in enumerate((('#8D9A67','Dry Brush'),('#B77761','Chalk'),('#7790A8','Ink'),('#FFF8EA','Chalk'))):
        editor.color=color;editor.tool=tool;editor.opacity=85
        editor.begin_stroke(QPointF(60,90+i*95))
        for x in range(90,900,25):editor.stroke_to(QPointF(x,90+i*95+((x//25)%7-3)*12))
        editor.end_stroke()
    return editor.image.copy()

def screenshots(app,window,directory):
    directory.mkdir(parents=True,exist_ok=True);manager=window.theme_manager
    manager.set_animations(False);window.resize(1440,900);window.states.setCurrentText('Selected')
    window.player.queue.setChecked(True);window.view.setFocus();settle(app)
    report={}
    for mode in ('Dark','Light'):
        manager.set_mode(mode);manager.set_background('Default')
        for pigment,slug in zip(PIGMENTS,SLUGS):
            manager.set_pigment(pigment);settle(app)
            window.grab().save(str(directory/f'{mode.lower()}-{slug}.png'))
            report[mode+' '+pigment]={'play_100':hashes(window.player.play),
                'canvas_100':hashes(window.sidebar),'rows_100':hashes(window.view.viewport())}
    image=specimen()
    for mode,pigment in (('Dark','Moss'),('Light','Dusty Blue')):
        manager.set_mode(mode);manager.set_pigment(pigment);manager.set_background('Custom canvas',image);manager.set_intensity(100);settle(app)
        window.grab().save(str(directory/f'custom-canvas-{mode.lower()}.png'))
    window.draw_canvas();editor=window.editor_dialog.editor
    editor.image=image.copy();editor.history=[image.copy()];editor.update();settle(app)
    window.editor_dialog.grab().save(str(directory/'canvas-editor.png'));window.editor_dialog.hide()
    window.show_appearance();settle(app)
    window.appearance_dialog.grab().save(str(directory/'appearance-controls.png'));window.appearance_dialog.hide()
    manager.set_mode('Dark');manager.set_animations(True);manager.set_mode('Light')
    window.transition.animation.pause();window.transition.animation.setCurrentTime(110);settle(app)
    window.grab().save(str(directory/'theme-transition-mid.png'))
    window.transition.finish();manager.set_animations(False)
    geometry=[]
    for size in ((1100,680),(1280,720),(1440,900),(1920,1080)):
        window.resize(*size);window.player.queue.setChecked(True);settle(app)
        geometry.append({'size':list(size),'actual':[window.width(),window.height()],
                        'drawer':window.drawer_mode,'inside':window.drawer.geometry().right()<=window.body.width()})
    return {'hashes':report,'geometry':geometry}

def compare(directory):
    sheet=QImage(5*480,2*340,QImage.Format.Format_RGB32);sheet.fill(QColor('#12110F'))
    painter=QPainter(sheet);painter.setFont(QFont('Sans Serif',11));painter.setPen(QColor('#FFF8EA'))
    for row,mode in enumerate(('dark','light')):
        for col,slug in enumerate(SLUGS):
            image=QImage(str(directory/f'{mode}-{slug}.png'))
            painter.drawText(col*480+10,row*340+24,mode+' / '+slug)
            painter.drawImage(col*480,row*340+36,image.scaled(480,300,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
    painter.end();sheet.save(str(directory/'palette-comparison.png'))

def editor_benchmark(app):
    editor=CanvasEditor();editor.resize(960,540);editor.show();settle(app)
    records={}
    for tool in ('Ink','Chalk','Dry Brush','Eraser'):
        editor.tool=tool;editor.begin_stroke(QPointF(20,40));times=[]
        for i in range(100):
            start=time.perf_counter();editor.stroke_to(QPointF(25+i*7,40+i%40));editor.repaint();settle(app)
            times.append((time.perf_counter()-start)*1000)
        editor.end_stroke();records[tool]={'median_ms':round(statistics.median(times),3),'p95_ms':round(sorted(times)[94],3)}
    editor.close();return records

def stress(app,window,directory):
    manager=window.theme_manager;manager.set_animations(False);window.model.set_count(50)
    snapshots=[]
    for cycle in range(3):
        for i in range(100):manager.set_mode('Dark' if i%2 else 'Light');settle(app)
        for i in range(167):manager.set_pigment(list(PIGMENTS)[i%5]);settle(app)
        for i in range(100):window.player.queue.setChecked(True);settle(app);window.player.queue.setChecked(False);settle(app)
        for i in range(167):manager.set_intensity(i%101);settle(app)
        for i in range(34):window.resize(*((1100,680),(1440,900))[i%2]);settle(app)
        gc.collect()
        snapshots.append({'qobjects':len(window.findChildren(QObject)),
                          'animations':len(window.findChildren(QVariantAnimation)),
                          'icons':icons.cache_info(),'paths':sketch.cache_info(),'textures':texture.cache_info(),
                          'artwork':artwork.cache_info()._asdict(),'background':window.background_renderer.cache_info(),
                          'brush_masks':brush_mask.cache_info()._asdict()})
    manager.set_animations(True)
    for i in range(300):
        manager.set_mode('Dark' if manager.mode.value=='Light' else 'Light');settle(app)
    animated_count=len(window.findChildren(QVariantAnimation));manager.set_animations(False)
    window.draw_canvas();editor=window.editor_dialog.editor;start=time.perf_counter()
    for i in range(500):
        editor.tool=('Ink','Chalk','Dry Brush','Eraser')[i%4]
        editor.begin_stroke(QPointF(20+i%900,20+i%500));editor.stroke_to(QPointF(30+i%900,25+i%500));editor.end_stroke()
    for _ in range(20):editor.undo()
    for _ in range(20):editor.redo()
    editor.clear();editor.undo();editor.save(directory/'stress-canvas.png');window.editor_dialog.apply();settle(app)
    return {'theme_switches':300,'pigment_switches':501,'drawer_cycles':300,'intensity_changes':501,'resizes':102,
            'snapshots':snapshots,'editor_strokes':500,'editor_ms':round((time.perf_counter()-start)*1000,2),
            'animated_interruptions':300,'animation_objects_after_interruptions':animated_count,
            'editor_history_states':len(editor.history),'editor_history_bytes':editor.history_bytes()}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);parser.add_argument('--quick',action='store_true');args=parser.parse_args()
    app=QApplication([]);window=ThemeWindow();window.show();settle(app)
    report={'platform':app.platformName(),'dpr':window.devicePixelRatioF(),**screenshots(app,window,args.output)}
    compare(args.output)
    if not args.quick:
        manager=window.theme_manager;window.player.queue.setChecked(False)
        records={}
        for mode in ('Dark','Light'):
            manager.set_background('Default');manager.set_mode(mode);settle(app)
            records[mode]=benchmark(app,window)
        report['static']=records
        report['switch']={}
        for rows in (50,1000,50000):
            window.model.set_count(rows);settle(app)
            modes=iter(['Dark','Light']*20);pigments=iter(list(PIGMENTS)*8)
            report['switch'][rows]={'mode':timed(app,lambda:manager.set_mode(next(modes)),40),
                                   'pigment':timed(app,lambda:manager.set_pigment(next(pigments)),40)}
        window.model.set_count(50);window.resize(1440,900);settle(app)
        report['background']={}
        for kind in ('Default','Custom canvas'):
            manager.set_background(kind,specimen() if kind!='Default' else None);settle(app)
            report['background'][kind]=timed(app,window.view.viewport().repaint,40)
        manager.set_animations(True);manager.set_mode('Dark' if manager.mode.value=='Light' else 'Light')
        window.transition.animation.pause();values=iter(range(0,221,11))
        report['animation_frame']=timed(app,lambda:window.transition.animation.setCurrentTime(next(values)),21)
        window.transition.finish();manager.set_animations(False)
        report['editor']=editor_benchmark(app);report['stress']=stress(app,window,args.output)
    report['contrast']={mode:{pigment:{bg:{fg:round(contrast(resolve_theme(mode,pigment)[fg],resolve_theme(mode,pigment)[bg]),2)
          for fg in ('text','secondary','muted','focus','accent')} for bg in ('base','canvas','surface','selected','elevated')}
          for pigment in PIGMENTS} for mode in ('Dark','Light')}
    (args.output/'evidence.json').write_text(json.dumps(report,indent=2));window.close();settle(app)

if __name__=='__main__':main()
