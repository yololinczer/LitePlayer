#!/usr/bin/env python3
"""Bounded fresh-process comparison. Same catalog and requests for every layout."""
import argparse,subprocess,json,hashlib,time,sqlite3,tempfile
from pathlib import Path

def run(cmd,out,timeout=240):
 with out.open('w') as log,out.with_suffix('.stderr').open('w') as err:r=subprocess.run(list(map(str,cmd)),stdout=log,stderr=err,timeout=timeout)
 assert r.returncode==0,(cmd,out,out.with_suffix('.stderr').read_text()[-3000:])
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);p.add_argument('--binary',type=Path,required=True);p.add_argument('--phase',choices=['scan','smoke','timing','allocation','profiles','rebuild'],required=True);a=p.parse_args();e=a.evidence.resolve();b=a.binary.resolve();manifest=json.loads((e/'corpus-manifest.json').read_text());db=e/'corpus/library.db';tag='alloc' if a.phase=='allocation' else 'timing'
 if a.phase=='scan':
    for profile,m in manifest.items():
        roots=e/f'roots-{profile}.json';roots.write_text(json.dumps(m['roots']))
        assert not Path(m['database']).exists(), 'scan requires a fresh catalog; never silently renew frozen identities'
        temp=Path(tempfile.mkdtemp(prefix='d12-scan-',dir='/tmp'))/'library.db'
        run([b,'scan',temp,roots],e/f'scan-{profile}.jsonl',600)
        src=sqlite3.connect(temp);dst=sqlite3.connect(m['database']);src.backup(dst);dst.close();src.close()
 elif a.phase=='smoke':
    run([b,'layout'],e/'layout.jsonl');run([b,'contracts',db,e/'contracts'],e/'contracts.jsonl');run([b,'mutations',e.parent/'nui02d1/fixtures/perf/small.flac',e/'mutations'],e/'mutations.jsonl');run([b,'async',e.parent/'nui02d1/fixtures/perf/small.flac',e/'async'],e/'async.jsonl')
    for profile,m in manifest.items():run([b,'cardinality',m['database']],e/f'cardinality-{profile}.jsonl')
 elif a.phase in ['timing','allocation']:
    for n in [1000,10000,100000,500000,1000000]:
        for distribution in ['same','mixed','distinct_capped']:
            k=1 if distribution=='same' else min(n//10 if distribution=='mixed' else n,100000)
            for mode in ['a','b','c']:
                output=e/f'{tag}-{mode}-{n}-{distribution}.jsonl';run([b,'bench',db,n,k,mode,'stream',23456789],output);print(tag,mode,n,distribution,'unique',k,flush=True)
    if a.phase=='timing':
        for mode in ['a','b','c']:run([b,'bench',db,100000,100000,mode,'resolved',23456789],e/f'resolved-{mode}-100000.jsonl')
 elif a.phase=='profiles':
    for profile,m in manifest.items():
        if profile=='main':continue
        for mode in ['a','b','c']:run([b,'bench',m['database'],100000,m['real_files'],mode,'stream',23456789],e/f'profile-{mode}-{profile}.jsonl')
 elif a.phase=='rebuild':
    for mode in ['a','b','c']:run([b,'rebuild',db,mode],e/f'rebuild-{mode}.jsonl',600)
 (e/f'last-{a.phase}-execution.json').write_text(json.dumps({'binary':str(b),'sha256':hashlib.sha256(b.read_bytes()).hexdigest(),'phase':a.phase,'seed':23456789,'completed':time.time()},indent=2)+'\n')
if __name__=='__main__':main()
