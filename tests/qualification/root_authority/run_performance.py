#!/usr/bin/env python3
import argparse,subprocess,shutil,json,hashlib
from pathlib import Path

def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();r=Path(__file__).resolve().parents[3];f=e/'performance-fixtures';f.mkdir(exist_ok=True);manifest={}
 for original in (r/'reports/rust_core/nui02d1/fixtures/perf').iterdir():
    dest=f/original.name;shutil.copy2(original,dest);manifest[dest.name]={'size':dest.stat().st_size,'sha256':hashlib.sha256(dest.read_bytes()).hexdigest()}
 (e/'performance-fixtures.json').write_text(json.dumps(manifest,indent=2)+'\n');db=e/'performance.db'
 assert not db.exists()
 subprocess.run([str(e/'perf-after-binary'),'scan',str(db),str(f)],check=True,timeout=90)
 for cycle,order in enumerate([['before','after'],['after','before']]):
    for variant in order:
        with (e/f'performance-{variant}-{cycle}.jsonl').open('w') as out,(e/f'performance-{variant}-{cycle}.stderr').open('w') as err:p=subprocess.run([str(e/f'perf-{variant}-binary'),variant,str(db)],check=True,stdout=out,stderr=err,timeout=90)
        print(cycle,variant,'PASS',flush=True)
 subprocess.run(['python3',str(r/'tests/qualification/run_queue_architecture_previous.py'),'--binary',str(e/'previous-binary'),'--fixtures',str(r/'reports/rust_core/nui02d0/e0-final/corpus'),'--out',str(e/'previous-undo')],check=True,timeout=180)
if __name__=='__main__':main()
