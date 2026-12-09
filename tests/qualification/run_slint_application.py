#!/usr/bin/env python3
"""RCG-07: owned audio fixture, real Slint UI boundary and private PCM oracle.

No Python module is loaded by the application. This file only orchestrates processes.
"""
import argparse, hashlib, json, os, shutil, socket, subprocess, sys, time
from pathlib import Path
from isolated_pipewire import Server
import run_local_prepared as q

ROOT=q.ROOT
REPORT=ROOT/'reports/rust_core/rcg07-native-slint'
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def write(p,x):Path(p).write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n')
def sample(pid):
 p=Path('/proc')/str(pid)
 stats=p.joinpath('stat').read_text().rsplit(')',1)[1].split()
 smaps={line.split(':')[0]:int(line.split()[1]) for line in p.joinpath('smaps_rollup').read_text().splitlines() if ':' in line and len(line.split())>=2 and line.split()[1].isdigit()}
 peak = next(int(line.split()[1]) for line in (p / 'status').read_text().splitlines()
             if line.startswith('VmHWM:'))
 return dict(at_ns=time.monotonic_ns(),rss_kib=smaps['Rss'],pss_kib=smaps['Pss'],peak_rss_kib=peak,threads=int(stats[17]),fds=len(list(p.joinpath('fd').iterdir())),cpu_ticks=int(stats[11])+int(stats[12]))
def desktop_env(server,platform):
 env=server.env.copy()
 if platform=='x11':env.pop('WAYLAND_DISPLAY',None)
 else:
  display=os.environ.get('WAYLAND_DISPLAY','wayland-0')
  env['WAYLAND_DISPLAY']=str(Path(os.environ.get('XDG_RUNTIME_DIR','/run/user/1000'))/display) if not display.startswith('/') else display
  env.pop('DISPLAY',None)
 return env
def record(row):
 with (REPORT/'commands.jsonl').open('a') as f:f.write(json.dumps(row)+'\n')

def oracle(binary,platform,files,label,remote=False,output_loss=False,render=False):
 out=REPORT/'raw-native'/label;out.mkdir(parents=True,exist_ok=False)
 with Server(out/'server') as server:
  fixtures=server.runtime/'fixtures';fixtures.mkdir(mode=0o700)
  for directory in [ROOT/'tests/qualification/fixtures/local-codecs',ROOT/'tests/qualification/fixtures/remote-session',q.FIXTURES]:
   for p in directory.iterdir():
    if p.is_file() and p.suffix!='.py':shutil.copy2(p,fixtures/p.name)
  manifest=server.runtime/'run.tsv'
  manifest.write_text(''.join(f'{k}\t{v}\n' for k,v in dict(runtime=server.runtime,fixtures=fixtures,out=out,**server.identity()).items()))
  env={**desktop_env(server,platform),'RCG01_RUN_MANIFEST':str(manifest),'RCG07_FILES':files,'RCG07_RENDERER':os.environ.get('RCG07_RENDERER','femtovg')}
  if render:
   import sqlite3
   database=server.runtime/'large.db'
   with sqlite3.connect(f'file:{REPORT.parent}/rcg06-native-library/corpora/native-100000.db?mode=ro',uri=True) as source,sqlite3.connect(database) as target:source.backup(target)
   env['RCG07_LARGE_LIBRARY']=str(database)
  http=None;http_log=None
  if remote:
   http_out=out/'http-server';http_out.mkdir();http_log=(http_out/'stderr.txt').open('w')
   http=subprocess.Popen(['python3',str(ROOT/'tests/qualification/remote_http_fixture.py'),'--root',str(fixtures),'--out',str(http_out)],stdout=http_log,stderr=subprocess.STDOUT)
   start=time.monotonic()
   while not (http_out/'identity.json').exists():
    assert http.poll() is None and time.monotonic()-start<10;time.sleep(.02)
   identity=json.loads((http_out/'identity.json').read_text())
   env['RCG04_BASE']=f'http://127.0.0.1:{identity["port"]}'
   env['RCG07_OUTPUT_LOSS']='1' if output_loss else '0'
  test='slint_render_workloads' if render else 'native_slint_remote_recovery' if remote else 'native_slint_vertical_slice'
  command=[str(binary),'--exact','qualification::slint_tests::'+test,'--ignored','--nocapture','--test-threads=1']
  started=time.monotonic();samples=[]
  with (out/'native.txt').open('w') as log:
   child=subprocess.Popen(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
   try:
    while child.poll() is None:
     if output_loss and (out/'kill-server.now').exists() and server.proc.poll() is None:server.kill()
     if time.monotonic()-started>90:child.kill();break
     try:
      samples.append(sample(child.pid))
      maps=Path(f'/proc/{child.pid}/maps').read_text()
      if 'libEGL' in maps or 'libGLX' in maps:(out/'actual-process-maps.txt').write_text(maps)
     except (OSError,KeyError,ValueError):pass
     time.sleep(.05)
    code=child.wait(timeout=5)
   finally:
    if child.poll() is None:child.kill();child.wait()
    if http is not None:
     http.terminate()
     try:http.wait(timeout=5)
     except subprocess.TimeoutExpired:http.kill();http.wait()
     http_log.close()
  write(out/'process-samples.json',samples)
  row=dict(command=command,returncode=code,elapsed_s=time.monotonic()-started,binary=str(binary),binary_sha256=sha(binary),platform=platform,files=files,log=str((out/'native.txt').relative_to(REPORT)),environment={k:v for k,v in env.items() if k.startswith(('RCG','PIPEWIRE','XDG','DISPLAY','WAYLAND'))})
  write(out/'execution.json',row);record(row)
  assert code==0,(out/'native.txt').read_text()[-7000:]
  if not render:assert (out/'accepted.f32le').read_bytes()==(out/'reference.f32le').read_bytes()
  print(label,'PASS',flush=True)

class Product:
 def __init__(self,binary,env,out,database,extra=()):
  self.out=out;out.mkdir(parents=True,exist_ok=False);self.socket=out/'control.sock'
  # UNIX socket paths have a 108-byte limit; the repository itself is non-ASCII.
  self.socket=Path('/tmp')/('lp7-'+str(os.getpid())+'-'+str(time.monotonic_ns())+'.sock')
  self.log=(out/'application.txt').open('w');self.trace=[];self.metrics=[]
  self.command=[str(binary),'--library',str(database),'--control',str(self.socket),*extra]
  self.binary_sha256=sha(binary)
  self.started=time.monotonic();self.child=subprocess.Popen(self.command,cwd=ROOT,env=env,stdout=self.log,stderr=subprocess.STDOUT)
  try:self.until(lambda s:s['ready'],timeout=30)
  except BaseException:self.close();raise
 def request(self,line='snapshot'):
  start=time.monotonic_ns()
  with socket.socket(socket.AF_UNIX) as c:
   c.settimeout(4);c.connect(str(self.socket));c.sendall((line+'\n').encode());data=b''
   while not data.endswith(b'\n'):
    part=c.recv(65536)
    if not part:break
    data+=part
  if not data:
   raise ConnectionRefusedError('control request expired before UI became ready')
  result=json.loads(data)
  self.trace.append(dict(command=line,sent_ns=start,received_ns=time.monotonic_ns(),snapshot=result))
  assert result['ok'],result
  return result
 def until(self,predicate,timeout=10):
  start=time.monotonic()
  while time.monotonic()-start<timeout:
   assert self.child.poll() is None,(self.out/'application.txt').read_text()
   try:s=self.request()
   except (FileNotFoundError,ConnectionRefusedError):time.sleep(.02);continue
   if predicate(s):return s
   time.sleep(.015)
  raise AssertionError(('product watchdog',self.trace[-1] if self.trace else None))
 def search(self,text):
  old=self.request()['search_generation'];at=time.monotonic_ns();self.request('search '+text)
  s=self.until(lambda s:s['search_generation']>old and s['model_rows']==len(s['rows']))
  self.metrics.append(dict(metric='search_request_to_presented_upper_bound_ns',query=text,ns=time.monotonic_ns()-at))
  for field in ['search_callback_to_request_ns','search_request_to_projection_ns']:
   if s.get(field) is not None:self.metrics.append(dict(metric=field,query=text,ns=s[field]))
  return s
 def resource(self,label,count=12):
  rows=[]
  for _ in range(count):rows.append(sample(self.child.pid));time.sleep(.1)
  self.metrics.append(dict(metric='resource',state=label,samples=rows))
  (self.out/(label+'-maps.txt')).write_text(Path(f'/proc/{self.child.pid}/maps').read_text())
 def close(self):
  if self.child.poll() is None:
   try:self.request('quit');self.child.wait(timeout=15)
   except BaseException:self.child.kill();self.child.wait()
  self.log.close()
  with (self.out/'trace.jsonl').open('w') as f:
   for row in self.trace:f.write(json.dumps(row,ensure_ascii=False)+'\n')
  write(self.out/'metrics.json',self.metrics)
  row=dict(command=self.command,returncode=self.child.returncode,elapsed_s=time.monotonic()-self.started,log=str((self.out/'application.txt').relative_to(REPORT)),binary_sha256=self.binary_sha256)
  write(self.out/'execution.json',row);record(row)
  return self.child.returncode

def product(binary,platform,label,long_seconds):
 out=REPORT/label;out.mkdir(parents=True,exist_ok=False)
 with Server(out/'server') as server:
  music=server.runtime/'music';music.mkdir()
  for i,title in enumerate(['Golden Lamp','Quiet River','Silver Sky']):
   command=['ffmpeg','-v','error','-f','lavfi','-i',f'sine=frequency={220+i*110}:duration=30:sample_rate=48000','-ac','2','-metadata',f'title={title}','-metadata','artist=RCG Seven','-metadata','album=Native integration',str(music/(str(i)+'.flac'))]
   start=time.monotonic();code=subprocess.run(command,check=False).returncode;record(dict(command=command,returncode=code,elapsed_s=time.monotonic()-start));assert code==0
  database=server.runtime/'library.db'
  env=desktop_env(server,platform)
  p=Product(binary,env,out/'application',database,['--create','--scan',str(music)])
  try:
   p.until(lambda s:len(s['rows'])==3 and s['model_rows']==3)
   p.resource('visible-idle')
   p.request('key Escape');p.until(lambda s:len(s['rows'])==3 and s['query']=='')
   assert not p.request()['search_focused']
   p.request('key Down');assert p.request()['selected']==1
   p.request('key Up');assert p.request()['selected']==0
   p.request('key /');assert p.request()['search_focused']
   p.request('key Down');assert p.request()['selected']==1
   p.request('key Up');assert p.request()['selected']==0
   p.request('key Golden');p.until(lambda s:s['query']=='Golden' and len(s['rows'])==1)
   p.request('key Space');assert p.request()['transport']=='Closed'
   p.request('key Escape');p.until(lambda s:s['query']=='' and len(s['rows'])==3)
   p.request('key Ctrl+K');assert p.request()['search_focused']
   s=p.search('Golden Lamp');assert len(s['rows'])==1 and s['rows'][0]['available']
   p.request('focus');p.request('key Enter')
   s=p.until(lambda s:s['playback_label']=='Playing');first=s['occurrence'];first_gen=s['native_generation']
   p.resource('visible-playing')
   p.search('Quiet River');p.request('add');p.until(lambda s:len(s['queue'])==2)
   p.search('Silver Sky');p.request('add');p.until(lambda s:len(s['queue'])==3)
   p.request('next');s=p.until(lambda s:s['occurrence']!=first and s['playback_label']=='Playing')
   p.request('hide');p.resource('hidden-playing');gen=s['native_generation'];pos=p.request()['position_ms'];time.sleep(.25)
   hidden=p.request();assert not hidden['visible'] and hidden['native_generation']==gen and hidden['position_ms']>pos
   p.request('next');s=p.until(lambda s:s['native_generation']!=gen and s['playback_label']=='Playing')
   p.request('show');s=p.request();assert s['visible'] and s['ui_status']=='Playing'
   p.request('close');s=p.request();assert not s['visible'] and s['playback_label']=='Playing'
   p.request('show')
   p.request('pause');s=p.until(lambda s:s['transport']=='Paused');position=s['position_ms'];time.sleep(.15);assert p.request()['position_ms']==position
   p.request('seek 120');p.until(lambda s:s['transport']=='Paused' and s['position_ms']==120)
   p.request('resume');p.until(lambda s:s['playback_label']=='Playing')
   p.request('release');p.resource('released-playing');s=p.request();assert s['released']
   generation=s['native_generation'];revision=s['queue_revision']
   for i in range(100):
    before=time.monotonic_ns();p.request('show');p.until(lambda s:s['visible'] and s['ui_status']=='Playing');elapsed=time.monotonic_ns()-before
    p.metrics.append(dict(metric='reopen_interactive_upper_bound_ns',cycle=i,ns=elapsed))
    assert p.request()['native_generation']==generation
    p.request('hide')
   p.resource('hidden-after-100')
   for i in range(100):
    before=time.monotonic_ns();p.request('release');p.request('show');s=p.request()
    assert s['native_generation']==generation and s['queue_revision']==revision
    p.metrics.append(dict(metric='recreated_interactive_upper_bound_ns',cycle=i,ns=time.monotonic_ns()-before))
   p.resource('visible-after-100-recreate')
   path=out/'screenshot.rgba';p.request('screenshot '+str(path))
   try:
    from PIL import Image
    with path.open('rb') as f:w,h=map(int,f.readline().split());Image.frombytes('RGBA',(w,h),f.read()).save(out/'screenshot.png')
   except ImportError:pass
   # Real latest-query replacements through the Slint callback, then Stop before late Play.
   for text in ['Golden','Quiet','Silver']:p.request('search '+text)
   p.until(lambda s:s['query']=='Silver' and len(s['rows'])==1 and s['rows'][0]['title']=='Silver Sky')
   p.request('play');p.request('stop');p.until(lambda s:s['transport']=='Closed');time.sleep(.25);assert p.request()['transport']=='Closed'
   p.request('search Golden');p.until(lambda s:len(s['rows'])==1 and s['rows'][0]['title']=='Golden Lamp')
   p.request('play');p.until(lambda s:s['playback_label']=='Playing')
   # 100 real queue additions and owner Next operations, with explicit completion.
   for i in range(100):
    n=len(p.request()['queue']);p.request('add');p.until(lambda s:len(s['queue'])==n+1)
   p.request('burst-next 100')
   p.until(lambda s:s['playback_label']=='Playing' and bool(s['application_error']))
   for i in range(100):
    n=len(p.request()['queue']);p.request('add');p.until(lambda s:len(s['queue'])==n+1)
   for i in range(100):
    generation=p.request()['native_generation'];start=time.monotonic_ns();p.request('next');p.until(lambda s:s['native_generation']!=generation and s['playback_label']=='Playing')
    p.metrics.append(dict(metric='next_to_native_acceptance_upper_bound_ns',iteration=i,ns=time.monotonic_ns()-start))
   p.request('hide')
   # Endurance is reported with its actual duration, never called a multi-hour run.
   start=time.monotonic()
   while time.monotonic()-start<long_seconds:
    if p.request()['transport']=='Ended':
     p.request('play');p.until(lambda s:s['playback_label']=='Playing')
    p.resource('endurance-'+str(int(time.monotonic()-start)),count=10)
   p.request('stop');p.until(lambda s:s['transport']=='Closed')
   # Missing root/file must produce visible errors and never false Playing.
   p.request('show');p.search('Golden Lamp')
   missing=music.with_name('temporarily-missing');music.rename(missing)
   p.request('play');p.until(lambda s:'Source unavailable' in s['application_error'])
   assert p.request()['playback_label']=='Stopped';missing.rename(music)
   (music/'0.flac').unlink()
   p.request('play');p.until(lambda s:'Source unavailable' in s['application_error'])
   assert p.request()['playback_label']=='Stopped'
   write(out/'results.json',dict(status='PASS',hide_cycles=100,recreate_cycles=100,next_count=100,rapid_next_callbacks=100,rapid_backpressure='visible and bounded',queue_add_count=200,long_run_seconds=time.monotonic()-start,physical_key_latency='UNVERIFIED',acoustic='UNVERIFIED'))
  finally:
   code=p.close()
  assert code==0
  print(label,'PASS',flush=True)

def main():
 ap=argparse.ArgumentParser();ap.add_argument('mode',choices=['oracle','remote-oracle','output-loss','render','product']);ap.add_argument('--binary',type=Path,required=True);ap.add_argument('--platform',choices=['x11','wayland'],default='x11');ap.add_argument('--label',required=True);ap.add_argument('--files',default='a-48000.m4a,a-44100.m4a,b-48000.m4a');ap.add_argument('--long-seconds',type=float,default=120);a=ap.parse_args()
 if a.mode in ['oracle','remote-oracle','output-loss','render']:oracle(a.binary,a.platform,a.files,a.label,remote=a.mode in ['remote-oracle','output-loss'],output_loss=a.mode=='output-loss',render=a.mode=='render')
 else:product(a.binary,a.platform,a.label,a.long_seconds)
if __name__=='__main__':main()
