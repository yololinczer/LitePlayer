#!/usr/bin/env python3
"""Run after every compiler has exited; keeps timed executions sequential."""
import argparse,subprocess,sys,shutil,os,json,hashlib
from pathlib import Path
from run import run

def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();here=Path(__file__).resolve().parent;root=here.parents[2]
 for name in ['nui02d1_capabilities','nui02d1_comparison','nui02d1_native','nui02d1_previous']:shutil.copy2(root/'native/target/release/examples'/name,e/name)
 for n in [1000,10000,100000]:
    for mode in ['same','mixed','distinct']:run([e/'nui02d1_capabilities',e/'corpus-library.db',n,mode],e/f'capabilities-{mode}-{n}.jsonl')
 print('retained capabilities complete',flush=True)
 run([e/'nui02d1_comparison',e/'performance-library.db'],e/'operations.jsonl')
 subprocess.run([sys.executable,str(here/'run.py'),'--binary',str(e/'study-validated'),'--out',str(e),'--phase','perf'],check=True)
 run([e/'study-validated','cancel_perf',e/'performance-library.db',30],e/'cancellation.jsonl')
 print('uncontended authorization measurements complete',flush=True)
 for name in ['native-cold','native-previous-undo']:
    if (e/name).exists():(e/name).rename(e/('preliminary-'+name))
 subprocess.run([sys.executable,str(here/'native_run.py'),'--evidence',str(e)],check=True)
 d=e/'runs/owner-negative';env=os.environ.copy();env['D1_OWNER_FIXTURE_DIR']=str(d)
 exe=next((e/'isolated/native/target/debug/deps').glob('liteplayer_runtime-f0820ee6429409c4'));shutil.copy2(exe,e/'final-negative-tests')
 with (e/'final-negative.log').open('w') as log:p=subprocess.run([str(e/'final-negative-tests'),'d1_','--nocapture'],env=env,stdout=log,stderr=subprocess.STDOUT)
 assert p.returncode==0
 binaries=['study-validated','study-alloc','nui02d1_capabilities','nui02d1_comparison','nui02d1_native','nui02d1_previous','final-negative-tests','baseline-runtime-tests']
 (e/'final-binary-hashes.json').write_text(json.dumps({name:hashlib.sha256((e/name).read_bytes()).hexdigest() for name in binaries},indent=2)+'\n')
if __name__=='__main__':main()
