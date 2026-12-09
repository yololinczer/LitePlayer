"""Offline evidence generator. Run as module, see README for commands."""
import argparse
import gc
import hashlib
import json
import statistics
import time
import tracemalloc
from pathlib import Path
from PyQt6.QtCore import QCoreApplication, QEvent, QObject, Qt
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from . import icons, sketch, texture
from .delegates import artwork
from .demo import DemoWindow


def settle(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def timed(app, action, samples=20):
    times=[]
    for _ in range(samples):
        start=time.perf_counter(); action(); settle(app)
        times.append((time.perf_counter()-start)*1000)
    return {'median_ms':round(statistics.median(times),3),
            'p95_ms':round(sorted(times)[int(.95*(len(times)-1))],3)}


def benchmark(app, window):
    result=[]
    for rows in (50,1000,50000):
        for enabled in (False,True):
            window.set_sketch(enabled); window.model.set_count(rows); settle(app)
            scrollbar=window.view.verticalScrollBar()
            record={'rows':rows,'sketch':enabled}
            record['attach']=timed(app,lambda:window.model.set_count(rows),10)
            sizes=iter([(1280,720),(1440,900)]*10)
            record['resize']=timed(app,lambda:window.resize(*next(sizes)))
            # Warm caches before comparing steady-state paint costs.
            window.view.viewport().repaint(); settle(app)
            window.delegate.paint_count=0
            record['repaint']=timed(app,window.view.viewport().repaint,40)
            record['painted_rows_per_repaint']=window.delegate.paint_count/40
            values=iter([i*58 for i in range(40)])
            record['scroll']=timed(app,lambda:scrollbar.setValue(next(values)),40)
            toggle_states=iter([True,False]*20)
            record['drawer_toggle']=timed(app,lambda:window.player.queue.setChecked(next(toggle_states)),40)
            result.append(record)
            print('benchmark complete:', rows, enabled, flush=True)
    return result


def stress(app, window):
    def cycle():
        # Exercise controls at the visual-demo size; separately reset 50k rows below.
        window.model.set_count(50); settle(app)
        for i in range(100):
            window.resize(*( (1100,680),(1280,720),(1440,900),(1920,1080) )[i%4])
            window.player.queue.setChecked(True); settle(app)
            window.player.queue.setChecked(False); settle(app)
        for i in range(500):
            window.states.setCurrentIndex(i%5); settle(app)
        for rows in (50,1000,50000)*3:
            window.model.set_count(rows); settle(app)
        gc.collect(); settle(app)
    # Warm each state and responsive mode before measuring retained memory.
    cycle()
    tracemalloc.start()
    snapshots=[]
    for i in range(3):
        cycle()
        current,peak=tracemalloc.get_traced_memory()
        prototype_root=str(Path(__file__).parent)
        application_bytes=sum(stat.size for stat in tracemalloc.take_snapshot().statistics('filename')
            if stat.traceback[0].filename.startswith(prototype_root)
            and Path(stat.traceback[0].filename).name != 'verify.py')
        print('memory cycle complete:', i+1, flush=True)
        snapshots.append({'cycle':i+1,'retained_python_bytes':current,'peak_python_bytes':peak,
                          'application_owned_python_bytes':application_bytes,
                          'qobjects':len(window.findChildren(QObject)),
                          'icon_cache':icons.cache_info(),'path_cache':sketch.cache_info(),
                          'artwork_cache':artwork.cache_info()._asdict(),
                          'texture_cache':texture.cache_info()})
    tracemalloc.stop()
    return {'interaction_rows':50,'drawer_cycles_per_pass':100,
            'state_switches_per_pass':500,'row_count_switches_per_pass':9,
            'warmup_passes':1,'measured_passes':3,'snapshots':snapshots}


def screenshots(app, window, directory, prefix="warm"):
    directory.mkdir(parents=True,exist_ok=True)
    window.resize(1440,900); window.model.set_count(50)
    window.view.verticalScrollBar().setValue(0); window.states.setCurrentText('Default')
    window.set_sketch(True); window.nav[2].setFocus(); settle(app)
    window.grab().save(str(directory/f'{prefix}-wide.png'))
    window.player.queue.setChecked(True); settle(app)
    window.grab().save(str(directory/f'{prefix}-queue.png'))
    window.resize(1100,680); settle(app)
    window.grab().save(str(directory/f'{prefix}-minimum.png'))
    window.player.queue.setChecked(False); window.resize(1440,1080)
    window.states.setCurrentText('Selected'); window.view.setFocus(); settle(app)
    QTest.mouseMove(window.view.viewport(), window.view.visualRect(window.model.index(3)).center())
    settle(app)
    window.grab().save(str(directory/f'{prefix}-states.png'))
    geometry=[]
    for size in ((1100,680),(1280,720),(1440,900),(1920,1080)):
        window.resize(*size); window.player.queue.setChecked(True); settle(app)
        geometry.append({'size':list(size),'drawer':window.drawer_mode,
                         'inside_body':window.drawer.geometry().right()<=window.body.width(),
                         'player_height':window.player.height(),
                         'list_width':window.view.width()})
        window.player.queue.setChecked(False)
    return geometry


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--benchmark-only',action='store_true')
    parser.add_argument('--memory-only',action='store_true')
    parser.add_argument('--quick',action='store_true',help='Only screenshots and scale/geometry evidence')
    args=parser.parse_args()
    app=QApplication([]); window=DemoWindow(); window.show(); settle(app)
    report={'platform':app.platformName(),'dpr':window.devicePixelRatioF(),
            'resize':screenshots(app,window,args.output)}
    window.player.play.setFocus(); settle(app)
    hashes=[]
    for _ in range(100):
        window.player.play.repaint(); image=window.player.play.grab().toImage()
        bits=image.constBits(); bits.setsize(image.sizeInBytes())
        hashes.append(hashlib.sha256(bytes(bits)).hexdigest())
    report['repaint_100']={'unique_hashes':len(set(hashes)),'sha256':hashes[0]}
    canvas_hashes=[]
    for _ in range(100):
        window.sidebar.repaint(); image=window.sidebar.grab().toImage()
        bits=image.constBits(); bits.setsize(image.sizeInBytes())
        canvas_hashes.append(hashlib.sha256(bytes(bits)).hexdigest())
    report['canvas_repaint_100']={'unique_hashes':len(set(canvas_hashes)),
                                'sha256':canvas_hashes[0]}
    report['texture_cache']=texture.cache_info()
    if not args.quick:
        if not args.memory_only:
            report['benchmark']=benchmark(app,window)
        if not args.benchmark_only:
            report['memory']=stress(app,window)
    (args.output/'evidence.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    window.close(); settle(app)

if __name__=='__main__': main()
