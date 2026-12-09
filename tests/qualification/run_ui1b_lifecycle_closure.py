#!/usr/bin/env python3
"""Sequential native lifecycle invariants, owned profiles/audio, no retry-on-failure."""
import argparse,json,shutil,subprocess,time
from pathlib import Path
from isolated_pipewire import Server
from run_slint_application import desktop_env
from run_ui0_lifecycle import App

def run(binary,platform,out):
 out.mkdir(parents=True)
 with Server(out/'server') as server:
  env=desktop_env(server,platform);env['XDG_DATA_HOME']=str(server.runtime/'profile');env['LITEPLAYER_UI_TRACE']='1'
  music=server.runtime/'music';music.mkdir()
  for name,duration in [('A long',90),('B short',2),('C successor',90)]:
   subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'sine=frequency=330:duration={duration}:sample_rate=48000','-ac','2','-metadata','title='+name,str(music/(name+'.flac'))],check=True)
  app=App(binary,env,out/'app',args=('--scan',str(music)))
  log=(out/'events.jsonl').open('w');raw=app.request
  def request(cmd='snapshot'):
   start=time.monotonic_ns();r=raw(cmd);log.write(json.dumps(dict(request_ns=start,response_ns=time.monotonic_ns(),command=cmd,result=r))+'\n');log.flush();return r
  app.request=request
  def stable(s):
   a=s['authority'];return a and a['occurrence'] and a['generation'] is not None and a['pending'] is None
  def signature(s):
   a=s['authority'];return {k:a[k] for k in ['generation','occurrence','order','queue_revision','transport']}
  def cycle(action):
   before=request();assert stable(before);app.request(action)
   released=request();assert signature(released)==signature(before)
   request('show');after=app.until(lambda s:s['visible'] and s['ui_query_versions'][0]==s['ui_query_versions'][1])
   assert signature(after)==signature(before),(action,before,after)
   assert after['process_id']==before['process_id'] and after['view']==before['view'] and after['selected']==before['selected']
  try:
   app.until(lambda s:len(s['rows'])==3 and s['model_rows']==3)
   request('play-row 0');app.until(lambda s:stable(s) and s['authority']['transport']=='Playing')
   request('pause');app.until(lambda s:s['authority']['transport']=='Paused');cycle('release')
   request('resume');app.until(lambda s:s['authority']['transport']=='Playing');cycle('release');cycle('hide')
   request('browse tracks');app.until(lambda s:s['view']=='Tracks' and len(s['rows'])==3)
   cycle('release')
   # Rapid pending requests; final request must win, without using a late response.
   for _ in range(12):request('browse albums');request('browse tracks')
   final=app.until(lambda s:s['view']=='Tracks' and s['ui_query_versions'][0]==s['search_generation']==s['ui_query_versions'][1] and len(s['rows'])==3)
   # Owned 2s track followed by a long successor: EOF must progress while UI is released.
   request('play-row 1');short=app.until(lambda s:stable(s) and s['authority']['transport']=='Playing' and s['authority']['occurrence']!=final['authority']['occurrence'])
   request('add-row 2');queued=app.until(lambda s:len(s['authority']['order'])>=2 and s['authority']['queue_revision']>short['authority']['queue_revision'])
   index=queued['authority']['order'].index(queued['authority']['occurrence']);expected=queued['authority']['order'][index+1]
   request('release');ended=app.until(lambda s:s['authority']['occurrence']==expected and s['authority']['transport']=='Playing',timeout=15)
   assert ended['authority']['generation']!=short['authority']['generation']
   assert ended['authority']['cause']=='Some(AutomaticContinuation)'
   assert ended['process_id']==short['process_id']
   request('show');restored=app.until(lambda s:s['visible'] and s['authority']['occurrence']==expected)
   assert restored['authority']['order']==ended['authority']['order']
   (out/'result.json').write_text(json.dumps(dict(status='PASS',platform=platform,display_isolation='shared desktop; private XDG and audio',cases=['paused-release','playing-release-no-EOF','playing-hide','tracks-release','rapid-navigation','released-EOF']),indent=2)+'\n')
  finally:app.close();log.close()
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--platform',required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();run(a.binary.resolve(),a.platform,a.out.resolve())
