#!/usr/bin/env python3
import argparse,json,shutil,time
from pathlib import Path
from PIL import Image
from isolated_pipewire import Server
from run_slint_application import desktop_env
from run_ui0_lifecycle import App
from run_ui1_navigation import fixtures

def run(binary,platform,out,fixture):
 out.mkdir(parents=True,exist_ok=True)
 with Server(out/'server') as server:
  env=desktop_env(server,platform);env['XDG_DATA_HOME']=str(server.runtime/'profile')
  music=server.runtime/'music';shutil.copytree(fixture/'music',music)
  app=App(binary,env,out/'app',args=('--scan',str(music)))
  trace=(out/'trace.jsonl').open('w');raw=app.request
  def request(line='snapshot'):
   data=raw(line);trace.write(json.dumps({'at_ns':time.monotonic_ns(),'command':line,'result':data},ensure_ascii=False)+'\n');trace.flush();return data
  app.request=request
  def ready(check):return app.until(lambda s:s['ui_query_versions'][0]==s['search_generation']==s['ui_query_versions'][1] and check(s),timeout=60)
  def shot(name):
   time.sleep(.3)
   ui=request()['ui_library'];x,y,w,h=ui['action_play'];fx,fy,fw,fh=ui['action_first']
   assert fw>=20 and fh>=20,('page geometry',ui)
   app.request('screenshot '+str(out/(name+'.rgba')))
   with (out/(name+'.rgba')).open('rb') as f:
    w,h=map(int,f.readline().split());Image.frombytes('RGBA',(w,h),f.read()).save(out/(name+'.png'))
   return [w,h]
  try:
   ready(lambda s:'READY:' in s['setup_status'] and len(s['rows'])==100)
   # Exercise actual sidebar hit targets, not only the control callbacks.
   for y,view in ((140,'Albums'),(180,'Artists'),(100,'Tracks')):
    request(f'pointer press 40 {y}');request(f'pointer release 40 {y}');ready(lambda s:s['view']==view)
    if view != 'Tracks':shot(view.lower()+'-1200x800')
   request('pointer press 40 240');request('pointer release 40 240');time.sleep(.3);shot('queue-open')
   request('pointer press 40 240');request('pointer release 40 240')
   request('pointer press 40 277');request('pointer release 40 277');time.sleep(.3);shot('sources-open')
   request('pointer press 40 277');request('pointer release 40 277')
   sizes={}
   for size in ('1200x800','1000x700','900x600','760x560'):
    request('resize '+size);time.sleep(.4);sizes[size]=shot('tracks-'+size);assert sizes[size]==[int(n) for n in size.split('x')],sizes
    for section in ('albums','artists'):
     request('browse '+section);ready(lambda s:s['view'].lower()==section and len(s['entities'])>0);assert shot('sized-'+section+'-'+size)==[int(n) for n in size.split('x')]
    request('browse tracks');ready(lambda s:s['view']=='Tracks' and len(s['rows'])==100)
   before=request()
   request('pointer press 630 115');request('pointer release 630 115');time.sleep(.4);shot('dense-760x560')
   after=request();assert [r['id'] for r in before['rows']]==[r['id'] for r in after['rows']] and before['selected']==after['selected']
   request('pointer press 710 115');request('pointer release 710 115');time.sleep(.3);shot('actions-760x560')
   request('key Escape')
   request('resize 900x600');time.sleep(.4)
   request('pointer press 40 277');request('pointer release 40 277');time.sleep(.3);shot('sources-open-900x600');time.sleep(1);shot('sources-open-900x600-repeat')
   request('pointer press 40 277');request('pointer release 40 277')
   request('key Ctrl+K')
   for ch in 'Focus track':request('key '+('Space' if ch==' ' else ch))
   ready(lambda s:s['query']=='Focus track' and len(s['rows'])==3)
   for size in ('1200x800','1000x700','900x600','760x560'):
    request('resize '+size);time.sleep(.3);shot('search-'+size)
   request('key Enter');app.until(lambda s:s['transport']=='Playing')
   request('open-track-album');album=ready(lambda s:s['view'].startswith('Album(') and len(s['rows'])==3)
   for size in ('1200x800','1000x700','900x600','760x560'):
    request('resize '+size);time.sleep(.3);shot('album-'+size)
   request('resize 900x600');time.sleep(.3)
   # Click the visible First page action and verify it reaches the real query.
   before=request();x,y,w,h=before['ui_library']['action_first']
   request(f'pointer press {x+w/2} {y+h/2}');request(f'pointer release {x+w/2} {y+h/2}')
   ready(lambda s:s['search_generation']>before['search_generation'] and s['view'].startswith('Album(') and len(s['rows'])==3)
   before=request();request('add-album');app.until(lambda s:len(s['queue'])==len(before['queue'])+3)
   request('hide');request('show');ready(lambda s:s['visible'] and s['heading']==album['heading'])
   request('release');request('show');ready(lambda s:s['visible'] and s['heading']==album['heading'])
   request('back');ready(lambda s:s['query']=='Focus track' and len(s['rows'])==3)
   request('open-track-artist');artist=ready(lambda s:s['view'].startswith('Artist(') and len(s['entities'])==1);shot('artist-900x600');time.sleep(1);shot('artist-900x600-repeat');request('key Enter');ready(lambda s:s['view'].startswith('Album(') and len(s['rows'])==3);shot('artist-album-900x600')
   request('play-album');app.until(lambda s:s['transport']=='Playing');shot('playing')
   request('pause');app.until(lambda s:s['transport']=='Paused');shot('paused')
   request('stop');app.until(lambda s:s['playback_label']=='Stopped');shot('stopped')
   (out/'result.json').write_text(json.dumps({'status':'PASS','platform':platform,'actual_sizes':sizes},indent=2)+'\n')
  finally:app.close();trace.close()
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--platform',choices=['x11','wayland'],required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();fixture=Path('/tmp/liteplayer-ui1-a2-fixtures');fixtures(fixture);run(a.binary.resolve(),a.platform,a.out.resolve(),fixture)
