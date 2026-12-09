#!/usr/bin/env python3
"""RCG-03 isolated Native execution. No decoding/playback authority in Python."""
import argparse,json,os,shutil,subprocess,time,uuid
from pathlib import Path
import run_local_prepared as q
from isolated_pipewire import Server
ROOT=q.ROOT
FIX=ROOT/'tests/qualification/fixtures/local-codecs'
REPORT=ROOT/'reports/rust_core/rcg03-native-local-codecs'
TEST='qualification::codec_tests::native_local_codecs'

def inventory():
 rows=[]
 for f in json.loads((FIX/'manifest.json').read_text()):
  if not f.get('damaged'):rows.append(dict(case='eof-'+f['file'],scenario='eof',files=[f['file']]))
  else:rows.append(dict(case='error-'+f['file'],scenario='error',files=[f['file'],'24-48000-stereo.flac']))
 for f in ['vbr-44100-stereo.mp3','vbr-48000-stereo.mp3','24-44100-stereo.flac','24-48000-stereo.flac']:
  for scenario in ['pause','reopen','stop','rapid-seek','seek-active']:
   rows.append(dict(case=scenario+'-'+f,scenario=scenario,files=[f],seek_ms=120))
  for target in [0,120,340]:rows.append(dict(case=f'seek-{target}-'+f,scenario='seek',files=[f],seek_ms=target))
 for a,b in [('aac.m4a','vbr-48000-stereo.mp3'),('vbr-48000-stereo.mp3','24-44100-stereo.flac'),('24-48000-stereo.flac','aac.m4a'),('24-44100-stereo.flac','vbr-44100-stereo.mp3'),('vbr-44100-stereo.mp3','vbr-44100-stereo.mp3'),('16-48000-stereo.flac','16-48000-stereo.flac')]:
  for scenario in ['natural','next']:rows.append(dict(case=f'{scenario}-{a}-{b}',scenario=scenario,files=[a,b]))
 for f in ['unsupported.wav','surround.flac','rate96.flac','ambiguous.m4a','oversized-id3.mp3','oversized-metadata.flac','unknown.ogg']:
  rows.append(dict(case='error-'+f,scenario='error',files=[f,'24-48000-stereo.flac']))
 for f in ['vbr-44100-stereo.mp3','vbr-48000-stereo.mp3','24-44100-stereo.flac','24-48000-stereo.flac']:
  for scenario in ['shutdown-opening','stop-opening','decode-error','source-change','seek-error']:
   rows.append(dict(case=scenario+'-'+f,scenario=scenario,files=[f,'16-48000-stereo.flac']))
 for i in range(10):rows.append(dict(case=f'repeat-seek-{i}',scenario='seek',files=['24-44100-stereo.flac'],seek_ms=120))
 rows.append(dict(case='stress-transitions-100',scenario='stress-transitions',files=[['aac.m4a','vbr-48000-stereo.mp3','24-44100-stereo.flac'][i%3] for i in range(101)]))
 rows.append(dict(case='stress-operations-100',scenario='stress-operations',files=['vbr-48000-stereo.mp3','24-44100-stereo.flac','24-48000-stereo.flac','vbr-44100-stereo.mp3']))
 rows.append(dict(case='stress-short-eof-100',scenario='natural',files=[['vbr-48000-short.mp3','24-48000-short.flac'][i%2] for i in range(101)]))
 for scenario in ['missing','permission']:
  for f in ['vbr-48000-stereo.mp3','24-48000-stereo.flac']:rows.append(dict(case=scenario+'-'+f,scenario=scenario,files=[f,'16-48000-stereo.flac']))
 for f in ['vbr-48000-stereo.mp3','24-48000-stereo.flac']:rows.append(dict(case='next-error-'+f,scenario='next-error',files=[f,'unsupported.wav','16-44100-stereo.flac']))
 for f in ['perf.m4a','perf.mp3','perf.flac']:rows.append(dict(case='performance-'+f,scenario='reopen',files=[f]))
 return rows

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--cases');ap.add_argument('--binary',type=Path);args=ap.parse_args()
 rows=inventory()
 if args.cases:
  chosen=args.cases.split(',');rows=[r for r in rows if r['case'] in chosen];assert len(rows)==len(chosen)
 out=q.RUNS_ROOT/('rcg03-'+time.strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:6]);out.mkdir(parents=True)
 (REPORT/'latest-run.json').write_text(json.dumps({'directory':str(out)},indent=2))
 q.OUT=out
 binary=args.binary or q.build();digest=q.sha(binary);pinned=Path.home()/'.cache/liteplayer-rcg03-qualified'/digest/'runtime-unit-test';pinned.parent.mkdir(parents=True,exist_ok=True)
 if not pinned.exists():shutil.copy2(binary,pinned)
 assert q.sha(pinned)==digest
 results=[]
 for row in rows:
  directory=out/row['case'];directory.mkdir()
  with Server(directory/'server') as server:
   fixtures=server.runtime/'fixtures';fixtures.mkdir(mode=0o700)
   for p in FIX.iterdir():
    if p.is_file() and p.suffix!='.py':shutil.copy2(p,fixtures/p.name)
   for p in q.FIXTURES.glob('*.m4a'):shutil.copy2(p,fixtures/p.name)
   owned=server.identity();manifest=server.runtime/'run.tsv';manifest.write_text(''.join(f'{k}\t{v}\n' for k,v in dict(runtime=server.runtime,fixtures=fixtures,out=directory,**owned).items()))
   env={**server.env,'RCG01_RUN_MANIFEST':str(manifest),'RCG03_SCENARIO':row['scenario'],'RCG03_FILES':','.join(row['files']),'RCG03_SEEK_MS':str(row.get('seek_ms',0))}
   command=[str(pinned),'--exact',TEST,'--ignored','--nocapture','--test-threads=1'];start=time.monotonic()
   samples=[];mapped=False
   with (directory/'native.txt').open('w') as log:
    child=subprocess.Popen(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
    try:
     while child.poll() is None:
      if time.monotonic()-start>150:child.kill();break
      process=Path('/proc')/str(child.pid)
      try:
       stat=process.joinpath('stat').read_text().rsplit(')',1)[1].split()
       smaps={line.split(':')[0]:int(line.split()[1]) for line in process.joinpath('smaps_rollup').read_text().splitlines() if ':' in line and len(line.split())>=2 and line.split()[1].isdigit()}
       samples.append(dict(elapsed_s=time.monotonic()-start,unix_ns=time.time_ns(),user_ticks=int(stat[11]),system_ticks=int(stat[12]),threads=int(stat[17]),fds=len(list(process.joinpath('fd').iterdir())),rss_kib=smaps.get('Rss'),pss_kib=smaps.get('Pss')))
       if not mapped:
        maps=process.joinpath('maps').read_text()
        if 'libavcodec' in maps and 'libpipewire' in maps:
         (directory/'actual-process-maps.txt').write_text(maps);mapped=True
      except (OSError,ValueError,IndexError):pass
      time.sleep(.02)
     code=child.wait(timeout=5)
    finally:
     if child.poll() is None:child.kill();child.wait()
   (directory/'process-samples.json').write_text(json.dumps({'clock_ticks_per_second':os.sysconf('SC_CLK_TCK'),'samples':samples},indent=2)+'\n')
   result={**row,'returncode':code,'elapsed_s':time.monotonic()-start,'command':command,'binary_sha256':digest,'fixture_identity':owned,'child_env':{k:v for k,v in env.items() if k.startswith(('RCG','PIPEWIRE_','XDG_'))},'status':'PASS' if code==0 else 'FAIL','directory':str(directory)}
   for name in ['pcm-result','resource-result']:
    p=directory/(name+'.json')
    if p.exists():result[name]=json.loads(p.read_text())
   (directory/'execution.json').write_text(json.dumps(result,indent=2)+'\n');results.append(result)
   (out/'result.json').write_text(json.dumps({'cases':results,'completed':len(results),'planned':len(rows),'all_pass':all(r['status']=='PASS' for r in results)},indent=2)+'\n')
   print(row['case'],result['status'],flush=True)
 (out/'evidence-sha256.json').write_text(json.dumps({str(p.relative_to(out)):q.sha(p) for p in sorted(out.rglob('*')) if p.is_file()},indent=2)+'\n')
 if any(r['status']!='PASS' for r in results):raise SystemExit(1)
if __name__=='__main__':main()
