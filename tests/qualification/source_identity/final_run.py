#!/usr/bin/env python3
"""Final measurements use one pinned timing executable and a separate allocator build."""
import argparse,subprocess,json,hashlib,sys,shutil
from pathlib import Path
from run import run

def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();here=Path(__file__).resolve().parent;b=e/'study-validated';alloc=e/'study-alloc'
 old=e/'runs/truth-btrfs'
 if old.exists():old.rename(e/'runs/preliminary-truth-btrfs')
 for phase in ['truth','scale','perf']:
    subprocess.run([sys.executable,str(here/'run.py'),'--binary',str(b),'--out',str(e),'--phase',phase],check=True);print(phase,'complete',flush=True)
 run([b,'extras',e/'runs/final-extras',e/'fixtures/perf/small.flac'],e/'extras.jsonl')
 run([b,'cancel_perf',e/'performance-library.db',30],e/'cancellation.jsonl')
 for n,mode,db in [(256,'independent_same','performance-library.db'),(100000,'shared_same','performance-library.db'),(256,'independent_distinct','corpus-library.db')]:run([b,'pins',e/db,n,mode],e/f'pins-{mode}-{n}.jsonl')
 for n in [1000,10000,100000]:
    for mode in ['same','mixed','distinct']:run([alloc,'scale',e/'corpus-library.db',n,mode],e/f'alloc-scale-{mode}-{n}.jsonl')
 run([alloc,'perf',e/'performance-library.db',5,'warm'],e/'alloc-perf.jsonl')
 (e/'measurement-binaries.json').write_text(json.dumps({'timing':{'path':str(b),'sha256':hashlib.sha256(b.read_bytes()).hexdigest()},'allocation':{'path':str(alloc),'sha256':hashlib.sha256(alloc.read_bytes()).hexdigest()},'source':{'path':str(here/'study.rs'),'sha256':hashlib.sha256((here/'study.rs').read_bytes()).hexdigest()},'note':'same source, allocator feature only difference; final truth, faults, performance, pins, scale and extras all regenerated; no production code modified'},indent=2)+'\n')
if __name__=='__main__':main()
