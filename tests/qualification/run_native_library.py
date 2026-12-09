#!/usr/bin/env python3
"""RCG-06: private daemon orchestration, no Python PCM or queue authority."""
import argparse,json,os,shutil,subprocess,sys,time
from pathlib import Path
import run_local_prepared as q
from isolated_pipewire import Server
ROOT=q.ROOT
REPORT=ROOT/'reports/rust_core/rcg06-native-library'
TEST='qualification::library_tests::qualified_library_pipeline'
def inventory():
 return [(f'duplicate-{file}', 'duplicate',file) for file in ['24-48000-stereo.flac','vbr-44100-stereo.mp3','aac.m4a']]+[(s,s,'perf.flac')for s in ['next-during-write','play-during-rescan','queue-mutation-during-scan','stale-revision','remote-placeholder','changed-after-authorization','deleted-before-play','stop-pending-lookup']]
def main():
 ap=argparse.ArgumentParser();ap.add_argument('--binary',type=Path,required=True);ap.add_argument('--cases');args=ap.parse_args()
 rows=inventory()
 if args.cases:rows=[r for r in rows if r[0] in args.cases.split(',')]
 out=REPORT/'raw-native'/('library-'+time.strftime('%Y%m%dT%H%M%S'));out.mkdir(parents=True)
 source_hashes=q.source_hashes();results=[]
 for case,scenario,file in rows:
  directory=out/case;directory.mkdir()
  with Server(directory/'server')as server:
   fixtures=server.runtime/'fixtures';fixtures.mkdir(mode=0o700)
   # PCM oracle and original fixture stay outside the scanner root.
   for name in set([file,file+'.reference.f32le','16-48000-stereo.flac']):shutil.copy2(ROOT/'tests/qualification/fixtures/local-codecs'/name,fixtures/name)
   identity=server.identity();manifest=server.runtime/'run.tsv';manifest.write_text(''.join(f'{k}\t{v}\n'for k,v in dict(runtime=server.runtime,fixtures=fixtures,out=directory,**identity).items()))
   env={**server.env,'RCG01_RUN_MANIFEST':str(manifest),'RCG06_SCENARIO':scenario,'RCG06_FILE':file}
   command=[str(args.binary),'--exact',TEST,'--ignored','--nocapture','--test-threads=1'];started=time.monotonic()
   with(directory/'native.txt').open('w')as log:
    process=subprocess.Popen(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
    try:code=process.wait(timeout=90)
    except subprocess.TimeoutExpired:process.kill();process.wait();code=-9
   row=dict(case=case,scenario=scenario,file=file,status='PASS'if code==0 else'FAIL',returncode=code,elapsed_s=time.monotonic()-started,directory=str(directory),binary_sha256=q.sha(args.binary),pipewire_identity=identity,command=command)
   results.append(row);(out/'executions.json').write_text(json.dumps(results,indent=2)+'\n');print(case,row['status'],flush=True)
   assert code==0,(directory/'native.txt').read_text()[-6000:]
 assert source_hashes==q.source_hashes()
 result=dict(status='PASS',planned=len(inventory()),completed=len(results),cases=results,source_hashes=source_hashes)
 (out/'result.json').write_text(json.dumps(result,indent=2)+'\n');(REPORT/'queue-integration-matrix.json').write_text(json.dumps(result,indent=2)+'\n')
 print('PASS',out,flush=True)
if __name__=='__main__':main()
