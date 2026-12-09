from pathlib import Path
import subprocess,tempfile
source=(Path.home()/'Загрузки'/'liteplayer_library_04.html').read_text();out=Path(__file__).resolve().parent
for view in ['tracks','albums','artists']:
 for w,h in [(1200,800),(760,560)]:
  with tempfile.TemporaryDirectory(prefix='lp-browser-ref-') as tmp:
   profile=Path(tmp)/'profile';profile.mkdir()
   page=Path(tmp)/'reference.html';page.write_text(source.replace('render();renderPlayer();updateWorkspaceVisual();',f"state.view='{view}';state.playingId=null;state.playing=false;render();renderPlayer();updateWorkspaceVisual();"))
   with (out/f'reference-{view}-{w}x{h}.log').open('w') as log:
    subprocess.run(['firefox','--headless','--no-remote','--profile',str(profile),'--window-size',f'{w},{h}','--screenshot',str(out/f'reference-{view}-{w}x{h}.png'),page.as_uri()],stdout=log,stderr=log,timeout=45,check=True)
