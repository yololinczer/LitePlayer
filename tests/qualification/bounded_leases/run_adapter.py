#!/usr/bin/env python3
import argparse,sys,subprocess,json,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from isolated_pipewire import Server
def main():
    p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--test',default='d2_adapter_lifecycle');a=p.parse_args();out=a.out.resolve();out.mkdir(parents=True,exist_ok=False)
    root=Path(__file__).resolve().parents[3]
    with Server(out/'server') as server:
        env={**server.env,'D2_AUTO_PREPARE':'0','D2_APP_DIR':str(out),'D2_APP_FIXTURE':str(root/'tests/qualification/fixtures/local-prepared/a-48000.m4a')}
        cmd=[str(a.binary.resolve()),'--exact','d2_tests::'+a.test,'--ignored','--nocapture','--test-threads=1']
        with (out/'native.txt').open('w') as log:result=subprocess.run(cmd,env=env,cwd=root,stdout=log,stderr=subprocess.STDOUT,timeout=90)
        (out/'execution.json').write_text(json.dumps({'command':cmd,'returncode':result.returncode,'private_server':server.identity()},indent=2)+'\n');assert result.returncode==0
if __name__=='__main__':main()
