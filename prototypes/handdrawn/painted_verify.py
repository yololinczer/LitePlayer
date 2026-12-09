"""Iteration 5 evidence: all palettes, responsive screenshots, switch stress."""
import argparse
import gc
import hashlib
import json
from pathlib import Path
from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QApplication
from .demo import DemoWindow
from .tokens import PALETTES
from .verify import settle, screenshots, benchmark, timed, stress
from . import icons, sketch, texture
from .delegates import artwork

SLUGS=('charcoal','sepia','moss','dusty-blue','terracotta')

def hashes(widget):
    result=[]
    for _ in range(100):
        widget.repaint();image=widget.grab().toImage()
        bits=image.constBits();bits.setsize(image.sizeInBytes())
        result.append(hashlib.sha256(bytes(bits)).hexdigest())
    return {'unique_hashes':len(set(result)),'sha256':result[0]}

def switching(app,window):
    result=[]
    names=list(PALETTES)
    # Prewarm every palette before measuring a sustained switching sequence.
    for name in names:window.palette_selector.setCurrentText(name);settle(app)
    for rows in (50,1000,50000):
        window.model.set_count(rows);settle(app)
        sequence=iter(names*8)
        result.append({'rows':rows,**timed(app,lambda:window.palette_selector.setCurrentText(next(sequence)),40)})
    return result

def switch_stress(app,window):
    snapshots=[]
    window.model.set_count(50)
    for cycle in range(4):
        for name in list(PALETTES)*20:
            window.palette_selector.setCurrentText(name)
            window.player.queue.setChecked(True);settle(app)
            window.player.queue.setChecked(False);settle(app)
            window.view.viewport().repaint()
        gc.collect();settle(app)
        snapshots.append({'cycle':cycle,'qobjects':len(window.findChildren(QObject)),
                          'icons':icons.cache_info(),'paths':sketch.cache_info(),
                          'textures':texture.cache_info(),'artwork':artwork.cache_info()._asdict()})
    return snapshots

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--quick',action='store_true');args=parser.parse_args()
    app=QApplication([]);window=DemoWindow();window.show();settle(app)
    report={'platform':app.platformName(),'dpr':window.devicePixelRatioF(),'palettes':{}}
    for name,slug in zip(PALETTES,SLUGS):
        window.palette_selector.setCurrentText(name);settle(app)
        geometry=screenshots(app,window,args.output/slug,prefix='painted')
        window.player.play.setFocus();settle(app)
        report['palettes'][name]={'geometry':geometry,
          'play_100':hashes(window.player.play),'canvas_100':hashes(window.sidebar),
          'artwork_100':hashes(window.albums[0]),'rows_100':hashes(window.view.viewport())}
        print('palette screenshots complete:',name,flush=True)
    if not args.quick:
        window.palette_selector.setCurrentText('Charcoal Ivory');settle(app)
        report['benchmark']=benchmark(app,window)
        report['palette_switch']=switching(app,window)
        report['switch_stress']=switch_stress(app,window)
        report['memory']=stress(app,window)
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'evidence.json').write_text(json.dumps(report,indent=2))
    window.close();settle(app)

if __name__=='__main__':main()
