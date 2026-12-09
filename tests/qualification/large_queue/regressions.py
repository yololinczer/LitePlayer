#!/usr/bin/env python3
"""Run selected unchanged D2/D2.1 suites against an isolated Q0 candidate."""
import argparse,json,subprocess,sys,shutil,uuid,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT/'tests/qualification'))
p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--out',type=Path,default=ROOT/'reports/rust_core/nui02d3q0');a=p.parse_args();b=a.binary.resolve();e=a.out.resolve();e.mkdir(parents=True,exist_ok=True);prior=ROOT/'reports/rust_core/nui02d21';runner=ROOT/'tests/qualification/large_queue/run.py';commands=[]
def run(name,cmd,env=None):
 commands.append({'suite':name,'command':list(map(str,cmd))});(e/'regression-commands.json').write_text(json.dumps(commands,indent=2)+'\n')
 with (e/(name+'.log')).open('w') as f:
  q=subprocess.run(list(map(str,cmd)),stdout=f,stderr=subprocess.STDOUT,env=env)
 print(name,q.returncode,flush=True)
 if q.returncode:raise SystemExit(q.returncode)
def suite(name,mode,test,from_suite):
 cases=','.join(x['case'] for x in json.loads((prior/from_suite/'results.json').read_text()))
 run(name,[sys.executable,runner,'--binary',b,'--out',e/name,'--mode',mode,'--test',test,'--cases',cases])
run('runtime-unit',[b,'--test-threads=1'])
suite('d2-regression','d2','qualification::d2_tests::d2_native','d2-regression')
suite('pcm-regression','baseline','qualification::application_tests::headless_authority','pcm-regression')
suite('aac-compatibility','d2','qualification::d21_tests::d21_native','codec-matrix-qualified')
suite('aac-seek-controls','d2','qualification::d21_tests::d21_native','seek-controls-qualified')
suite('security-negatives','d2','qualification::local_prepared_tests::qualified_local_pipeline','protocol-negatives')

run("remote-regression",[sys.executable,ROOT/"tests/qualification/large_queue/remote.py","--out",e,"--binary",b,"--cases","transport-expired,transport-refresh,failure-changed-etag,failure-refresh-changed,recovery-mutation,refresh-stop,shutdown-headers,request-budget"])
