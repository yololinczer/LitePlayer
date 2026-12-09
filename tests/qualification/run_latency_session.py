#!/usr/bin/env python3
"""RCG-05 sequential baseline: unchanged Native algorithms, bounded callback traces."""
import argparse,json,os,shutil,subprocess,time,uuid
from pathlib import Path
import run_local_prepared as q
import run_remote_session as remote
from isolated_pipewire import Server
ROOT=q.ROOT;LOCAL=ROOT/'tests/qualification/fixtures/local-codecs';EXTRA=ROOT/'tests/qualification/fixtures/remote-session';REPORT=ROOT/'reports/rust_core/rcg05-instant-playback';TEST='qualification::latency_tests::native_latency_session'
def inventory(suite="baseline"):
 if suite == "cancel":
  return [dict(case="cancel-slow-to-fast-100",scenario="cancel-repeat",files=["perf.mp3"]*201,modes=["local" if i%2==0 else "delay-headers" for i in range(201)],seek_ms=120)]
 if suite == "cost":
  return [dict(case=mode+"-cost",scenario="cost-windows",files=["perf.mp3"],modes=[mode],seek_ms=120) for mode in ["local","normal"]]
 if suite == "seek":
  return [dict(case=mode+'-'+f,scenario='seek-repeat',files=[f],modes=[mode],seek_ms=120) for mode in ['local','normal'] for f in ['vbr-48000-stereo.mp3','24-44100-stereo.flac']]
 if suite == "rapid":
  selected=['stress-supersession-100','stress-operations-100','pending-next','decoded-superseded','late-resolver-data','recovery-next','seek-next-vbr-44100-stereo.mp3']
  rows=[{**r,'entrypoint':remote.TEST} for r in remote.inventory() if r['case'] in selected]
  for label,modes in [('variable-delays-100',(['delay-byte','normal','delay-headers','partial']*26)[:101]),('mixed-local-remote-100',(['local','delay-headers','normal']*34)[:101])]:
   rows.append(dict(case=label,scenario='rapid-supersession',files=['perf.mp3']*101,modes=modes,seek_ms=120,entrypoint=remote.TEST))
  rows.append(dict(case='latest-intent-error-100',scenario='rapid-supersession-error',files=['perf.mp3']*100+['corrupt.flac'],modes=['delay-headers']*100+['normal'],seek_ms=120,entrypoint=remote.TEST))
  rows.append(dict(case='output-loss-supersession-100',scenario='output-loss',files=['perf.mp3'],modes=['normal'],seek_ms=120,entrypoint='qualification::latency_tests::output_loss_supersession'))
  rows.append(dict(case='next-pause-next',scenario='next-pause-next',files=['perf.mp3']*3,modes=['local']*3,seek_ms=120))
  rows.append(dict(case='next-stop-next',scenario='next-stop-next',files=['perf.mp3']*3,modes=['local','delay-headers','local'],seek_ms=120))
  return rows
 if suite == "manual":
  rows=[]
  def add(case,scene,files,modes): rows.append(dict(case=case,scenario=scene,files=files,modes=modes,seek_ms=120))
  add("next-paused","next-paused",["perf.mp3","perf.flac"],["local"]*2)
  add("next-after-seek","next-seek",["long.mp3","perf.flac"],["local"]*2)
  add("next-prepared","next-prepared",["a-48000.m4a","b-44100.m4a"],["local"]*2)
  add("next-before-eof","next-before-eof",["16-48000-stereo.flac","24-44100-stereo.flac"],["local"]*2)
  add("next-decoder-failure","next-failure",["perf.mp3","corrupt.flac","perf.flac"],["local"]*3)
  add("stop-after-next","next-stop",["perf.mp3","perf.flac","perf.mp3"],["local","delay-headers","local"])
  add("next-before-first-pcm","next-supersede",["perf.mp3","perf.flac","perf.mp3"],["local","delay-headers","local"])
  add("remote-representation-next","next",["vbr-44100-stereo.mp3","24-48000-stereo.flac"],["normal"]*2)
  add("same-source-new-occurrence","next",["perf.mp3"]*2,["local"]*2)
  add("rate-layout-next","next",["16-44100-mono.flac","vbr-48000-stereo.mp3"],["local"]*2)
  return rows

 rows=[]
 for label,mode,scenario,count in [
  ('local-startup','local','startup',1),
  ('remote-startup','normal','startup',1),
  ('local-next','local','next',101),
  ('remote-next','normal','next',101),
  ('remote-delayed-headers-next','delay-headers','next',101),
  ('remote-delayed-byte-next','delay-byte','next',101),
  ('remote-partial-next','partial','next',101),
 ]:
  rows.append(dict(case=label,scenario=scenario,files=['perf.mp3']*count,modes=[mode]*count,seek_ms=120))
 return rows

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--cases');ap.add_argument('--binary',type=Path);ap.add_argument('--suite',choices=['baseline','manual','rapid','seek','cost','cancel'],default='baseline');a=ap.parse_args();rows=inventory(a.suite)
 if a.cases:
  chosen=a.cases.split(',');rows=[r for r in rows if r['case'] in chosen];assert len(rows)==len(chosen)
 out=q.RUNS_ROOT/('rcg05-'+time.strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:6]);out.mkdir(parents=True);REPORT.mkdir(parents=True,exist_ok=True);(REPORT/(a.suite+'-run.json')).write_text(json.dumps({'directory':str(out)},indent=2))
 q.OUT=out;binary=a.binary or q.build();digest=q.sha(binary);pinned=Path.home()/'.cache/liteplayer-rcg05-qualified'/digest/'runtime-unit-test';pinned.parent.mkdir(parents=True,exist_ok=True)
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
     env={**server.env,'RCG05_TRACE':'1','RCG01_RUN_MANIFEST':str(manifest),'RCG04_BASE':f"http://127.0.0.1:{http_identity['port']}",'RCG04_SCENARIO':row['scenario'],'RCG04_FILES':','.join(row['files']),'RCG04_MODES':','.join(row['modes']),'RCG04_SEEK_MS':str(row['seek_ms'])}
     command=[str(pinned),'--exact',row.get('entrypoint',TEST),'--ignored','--nocapture','--test-threads=1'];start=time.monotonic();samples=[];mapped=False
     with (directory/'native.txt').open('w') as native_log:
      child=subprocess.Popen(command,cwd=ROOT,env=env,stdout=native_log,stderr=subprocess.STDOUT)
      try:
       killed=False
       while child.poll() is None:
        if not killed and (directory/'kill-server.now').exists():server.kill();killed=True
        if time.monotonic()-start>150:child.kill();break
        process=Path('/proc')/str(child.pid)
        try:
         stat=process.joinpath('stat').read_text().rsplit(')',1)[1].split();smaps={line.split(':')[0]:int(line.split()[1]) for line in process.joinpath('smaps_rollup').read_text().splitlines() if ':' in line and len(line.split())>=2 and line.split()[1].isdigit()}
         samples.append(dict(phase='verification' if (directory/'measurement.finished').exists() else (directory/'resource-phase').read_text() if (directory/'resource-phase').exists() else 'playback',elapsed_s=time.monotonic()-start,unix_ns=time.time_ns(),user_ticks=int(stat[11]),system_ticks=int(stat[12]),threads=int(stat[17]),fds=len(list(process.joinpath('fd').iterdir())),rss_kib=smaps.get('Rss'),pss_kib=smaps.get('Pss')))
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
