#!/usr/bin/env python3
import argparse,json,hashlib,subprocess,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from isolated_pipewire import Server

def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);p.add_argument('--previous-fixtures',type=Path,default=Path(__file__).resolve().parents[3]/'reports/rust_core/nui02d0/e0-final/corpus');a=p.parse_args();e=a.evidence.resolve();d=e/'native-cold';d.mkdir(exist_ok=True);b=e/'nui02d1_native'
 with Server(d/'server') as server:
    cmd=[str(b),str(e/'performance-library.db'),str(d/'snapshots')]
    with (d/'samples.jsonl').open('w') as log,(d/'stderr.txt').open('w') as err:result=subprocess.run(cmd,env=server.env,stdout=log,stderr=err,timeout=240)
    (d/'execution.json').write_text(json.dumps({'command':cmd,'returncode':result.returncode,'binary_sha256':hashlib.sha256(b.read_bytes()).hexdigest(),'scope':'public admission->PlayOccurrence completed after first accepted PCM; no independent PCM equality oracle; no BoundLocal prepared target support; host startup excluded'},indent=2)+'\n')
    assert result.returncode==0
 subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/'run_queue_architecture_previous.py'),'--binary',str(e/'nui02d1_previous'),'--fixtures',str(a.previous_fixtures.resolve()),'--out',str(e/'native-previous-undo')],check=True,timeout=180)
if __name__=='__main__':main()
