#!/usr/bin/env python3
"""RCG-04 owned HTTP/PipeWire orchestration; Rust alone decides playback."""
import argparse,json,os,shutil,subprocess,time,uuid
from pathlib import Path
import run_local_prepared as q
from isolated_pipewire import Server
ROOT=q.ROOT;LOCAL=ROOT/'tests/qualification/fixtures/local-codecs';EXTRA=ROOT/'tests/qualification/fixtures/remote-session';REPORT=ROOT/'reports/rust_core/rcg04-remote-playback';TEST='qualification::remote_tests::native_remote_session'
def inventory():
 rows=[]
 def add(case,scenario,files,modes,seek_ms=120):rows.append(dict(case=case,scenario=scenario,files=files,modes=modes,seek_ms=seek_ms))
 for f in json.loads((LOCAL/'manifest.json').read_text()):
  if not f.get('damaged'):add('open-'+f['file'],'eof',[f['file']],['normal'])
 add('open-aac441','eof',['aac441.m4a'],['normal'])
 for f in ['aac441.m4a','aac.m4a']:add('seek-120-'+f,'seek',[f],['normal'],120)
 for f in ['vbr-44100-stereo.mp3','vbr-48000-stereo.mp3','24-44100-stereo.flac','24-48000-stereo.flac']:
  add('pause-'+f,'pause',[f],['normal'])
  for target in [0,120,340]:add(f'seek-{target}-'+f,'seek',[f],['normal'],target)
  add('seek-active-'+f,'seek-active',[f],['normal'])
 for mode in ['full','no-validator','weak','date-only','chunked']:
  file='perf.flac' if mode=='chunked' else 'perf.mp3'
  add('stream-'+mode,'eof',[file],[mode]);add('seek-denied-'+mode,'seek-unsupported',[file],[mode])
 add('lengthless-mp3-refusal','error',['perf.mp3','16-48000-stereo.flac'],['chunked','normal'])
 for mode in ['range-chunked','partial','slow','delay-headers','delay-byte','redirect','server-error','drop','expired','refresh']:
  add('transport-'+mode,'eof',['perf.mp3'],[mode])
 for mode in ['416','wrong-start','wrong-end','bad-range','encoding','oversized-header','redirect-loop','redirect-cross','drop-always','changed-etag','changed-length','ignored-range','refresh-changed','truncated-no-validator','weak-drop','date-drop','server-errors-always','redirect-change']:
  add('failure-'+mode,'error',['perf.mp3','16-48000-stereo.flac'],[mode,'normal'])
 for f in ['corrupt.mp3','corrupt.flac','unsupported.wav','surround.flac','rate96.flac','ambiguous.m4a']:
  add('failure-'+f,'error',[f,'16-48000-stereo.flac'],['normal','normal'])
 for a,b,ma,mb in [('aac.m4a','vbr-48000-stereo.mp3','normal','normal'),('vbr-44100-stereo.mp3','24-48000-stereo.flac','normal','normal'),('24-44100-stereo.flac','aac.m4a','normal','normal'),('24-48000-stereo.flac','vbr-44100-stereo.mp3','normal','local'),('aac.m4a','24-48000-stereo.flac','local','normal')]:
  add('next-'+ma+'-'+a+'-'+mb+'-'+b,'next',[a,b],[ma,mb])
  add('natural-'+ma+'-'+a+'-'+mb+'-'+b,'natural',[a,b],[ma,mb])
 for f in ['vbr-44100-stereo.mp3','vbr-48000-stereo.mp3','24-44100-stereo.flac','24-48000-stereo.flac']:
  add('rapid-seek-'+f,'rapid-seek',[f],['normal'])
  add('seek-next-'+f,'seek-next',[f,'16-48000-stereo.flac'],['normal','normal'])
 for scenario in ['recovery-stop','recovery-next','recovery-mutation']:
  add(scenario,scenario,['perf.mp3','16-48000-stereo.flac'],['recovery-stall','normal'])
 add('refresh-stop','refresh-stop',['perf.mp3'],['refresh-stall'])
 add('decoded-superseded','decoded-superseded',['aac.m4a','vbr-48000-short.mp3','24-48000-stereo.flac'],['normal']*3)
 add('pending-next','pending-next',['aac.m4a','perf.mp3','24-48000-stereo.flac'],['normal','delay-headers','normal'])
 for scene in ['buffer','stop-buffer','next-buffer','seek-buffer']:
  add(scene,scene,['long.mp3','16-48000-stereo.flac'],['stall','normal']) if scene=='next-buffer' else add(scene,scene,['long.mp3'],['stall'])
 add('shutdown-stall','shutdown-stall',['long.mp3'],['stall-long'])
 add('shutdown-headers','cancel-opening',['perf.mp3'],['delay-headers'])
 add('cost-refusal','seek-cost',['cost.mp3'],['normal'])
 add('stress-open-eof-100','natural',['vbr-48000-short.mp3']*101,['normal']*101)
 add('stress-operations-100','stress-operations',['vbr-48000-stereo.mp3','24-44100-stereo.flac','vbr-44100-stereo.mp3','24-48000-stereo.flac'],['normal']*4)
 add('stress-supersession-100','rapid-supersession',['perf.mp3']*101,['delay-headers']*101)
 add('repeated-correct-recovery','natural',['perf.mp3']*3,[f'drop@{i}' for i in range(3)])
 add('repeated-expiry','natural',['perf.mp3']*3,[f'expired@{i}' for i in range(3)])
 add('repeated-failures','repeated-failures',['perf.mp3','16-48000-stereo.flac'],['drop-always','normal'])
 add('request-budget','request-budget',['perf.mp3'],['normal'])
 add('pinned-redirect-refused','error',['perf.mp3','16-48000-stereo.flac'],['redirect@pinned','normal'])
 add('idempotent-remote','idempotent-transport',['perf.mp3'],['normal'])
 add('idempotent-local','idempotent-transport',['perf.mp3'],['local'])
 add('late-resolver-data','late-resolver-data',['aac.m4a','perf.mp3','24-48000-stereo.flac'],['normal','delay-headers','normal'])
 return rows

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--cases');ap.add_argument('--binary',type=Path);a=ap.parse_args();rows=inventory()
 if a.cases:
  chosen=a.cases.split(',');rows=[r for r in rows if r['case'] in chosen];assert len(rows)==len(chosen)
 out=q.RUNS_ROOT/('rcg04-'+time.strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:6]);out.mkdir(parents=True);REPORT.mkdir(parents=True,exist_ok=True);(REPORT/'latest-run.json').write_text(json.dumps({'directory':str(out)},indent=2))
 q.OUT=out;binary=a.binary or q.build();digest=q.sha(binary);pinned=Path.home()/'.cache/liteplayer-rcg04-qualified'/digest/'runtime-unit-test';pinned.parent.mkdir(parents=True,exist_ok=True)
 if not pinned.exists():shutil.copy2(binary,pinned)
 assert q.sha(pinned)==digest
 results=[]
 for row in rows:
  directory=out/row['case'];directory.mkdir()
  with Server(directory/'server') as server:
   fixtures=server.runtime/'fixtures';fixtures.mkdir(mode=0o700)
   for source in [LOCAL,EXTRA,q.FIXTURES]:
    for p in source.iterdir():
     if p.is_file() and p.suffix!='.py':shutil.copy2(p,fixtures/p.name)
   identity=server.identity();manifest=server.runtime/'run.tsv';manifest.write_text(''.join(f'{k}\t{v}\n' for k,v in dict(runtime=server.runtime,fixtures=fixtures,out=directory,**identity).items()))
   http_out=directory/'http-server';http_out.mkdir();http_command=['python3',str(ROOT/'tests/qualification/remote_http_fixture.py'),'--root',str(fixtures),'--out',str(http_out)]
   with (http_out/'stderr.txt').open('w') as log:
    http=subprocess.Popen(http_command,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
    try:
     start=time.monotonic()
     while not (http_out/'identity.json').exists():
      code=http.poll();elapsed=time.monotonic()-start
      if code is not None or elapsed>=5:
       failure={'status':'BLOCKED_ENV','stage':'owned HTTP fixture startup','http_returncode':code,'elapsed_s':elapsed,'command':http_command,'case':row['case']}
       (directory/'orchestration-failure.json').write_text(json.dumps(failure,indent=2)+'\n')
       raise RuntimeError(str(failure))
      time.sleep(.01)
     http_identity=json.loads((http_out/'identity.json').read_text());assert http_identity['pid']==http.pid
     env={**server.env,'RCG01_RUN_MANIFEST':str(manifest),'RCG04_BASE':f"http://127.0.0.1:{http_identity['port']}",'RCG04_SCENARIO':row['scenario'],'RCG04_FILES':','.join(row['files']),'RCG04_MODES':','.join(row['modes']),'RCG04_SEEK_MS':str(row['seek_ms'])}
     command=[str(pinned),'--exact',TEST,'--ignored','--nocapture','--test-threads=1'];start=time.monotonic();samples=[];mapped=False
     with (directory/'native.txt').open('w') as native_log:
      child=subprocess.Popen(command,cwd=ROOT,env=env,stdout=native_log,stderr=subprocess.STDOUT)
      try:
       while child.poll() is None:
        if time.monotonic()-start>150:child.kill();break
        process=Path('/proc')/str(child.pid)
        try:
         stat=process.joinpath('stat').read_text().rsplit(')',1)[1].split();smaps={line.split(':')[0]:int(line.split()[1]) for line in process.joinpath('smaps_rollup').read_text().splitlines() if ':' in line and len(line.split())>=2 and line.split()[1].isdigit()}
         samples.append(dict(elapsed_s=time.monotonic()-start,unix_ns=time.time_ns(),user_ticks=int(stat[11]),system_ticks=int(stat[12]),threads=int(stat[17]),fds=len(list(process.joinpath('fd').iterdir())),rss_kib=smaps.get('Rss'),pss_kib=smaps.get('Pss')))
         if not mapped:
          maps=process.joinpath('maps').read_text()
          if 'libavcodec' in maps and 'libpipewire' in maps:(directory/'actual-process-maps.txt').write_text(maps);mapped=True
        except (OSError,ValueError,IndexError):pass
        time.sleep(.02)
       code=child.wait(timeout=5)
      finally:
       if child.poll() is None:child.kill();child.wait()
     result={**row,'status':'PASS' if code==0 else 'FAIL','returncode':code,'elapsed_s':time.monotonic()-start,'directory':str(directory),'command':command,'http_command':http_command,'binary_sha256':digest,'pipewire_identity':identity,'http_identity':http_identity,'child_env':{k:v for k,v in env.items() if k.startswith(('RCG','PIPEWIRE_','XDG_'))},'fixture_hashes':{f:q.sha(fixtures/f) for f in set(row['files'])}}
     for name in ['pcm-result','resource-result']:
      p=directory/(name+'.json')
      if p.exists():result[name]=json.loads(p.read_text())
     (directory/'process-samples.json').write_text(json.dumps({'clock_ticks_per_second':os.sysconf('SC_CLK_TCK'),'samples':samples},indent=2)+'\n')
     (directory/'execution.json').write_text(json.dumps(result,indent=2)+'\n');results.append(result)
     (out/'result.json').write_text(json.dumps({'cases':results,'completed':len(results),'planned':len(rows),'all_pass':all(r['status']=='PASS' for r in results)},indent=2)+'\n');print(row['case'],result['status'],flush=True)
    finally:
     if http.poll() is None:http.terminate()
     try:http.wait(timeout=3)
     except subprocess.TimeoutExpired:http.kill();http.wait()
 (out/'evidence-sha256.json').write_text(json.dumps({str(p.relative_to(out)):q.sha(p) for p in sorted(out.rglob('*')) if p.is_file()},indent=2)+'\n')
 if any(r['status']!='PASS' for r in results):raise SystemExit(1)
if __name__=='__main__':main()
