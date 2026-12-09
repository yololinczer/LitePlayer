#!/usr/bin/env python3
"""Copy real D1 catalog; add owned path/root distributions using valid FLAC bytes."""
import argparse,sqlite3,json,hashlib,os
from pathlib import Path

def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();r=Path(__file__).resolve().parents[3];(e/'corpus').mkdir(exist_ok=True);source=r/'reports/rust_core/nui02d1/corpus-library.db';src=sqlite3.connect(f'file:{source}?mode=ro',uri=True);dst=sqlite3.connect(e/'corpus/inherited-stale.db');src.backup(dst);dst.close();count=src.execute('select count(*) from nl_items').fetchone()[0];src.close();assert count==100000
 seed=(r/'reports/rust_core/nui02d1/fixtures/perf/small.flac').read_bytes();assert seed.count(b'Source000000')==1;result={'main':{'database':str(e/'corpus/library.db'),'real_files':100000,'original_manifest':str(r/'reports/rust_core/nui02d1/fixtures/manifest.json'),'roots':[os.fsdecode(row[0]) for row in sqlite3.connect(f'file:{source}?mode=ro',uri=True).execute('select path from nl_roots order by id')], 'scope':'real D1 files, NEW registration/scan needed; inherited catalog stored separately and never silently renewed'}}
 for profile,n,roots in [('many_roots',2048,16),('deep_shared',2048,1),('long_unique',2048,1),('unix_bytes',16,1)]:
    base=e/'corpus'/profile;base.mkdir(exist_ok=True);paths=[];root_paths=[]
    for k in range(roots):
        root=base/f'root-{k:02d}';root.mkdir(exist_ok=True);root_paths.append(str(root))
    for i in range(n):
        root=Path(root_paths[i%roots]);relative=None
        if profile=='many_roots':relative=Path(f'disc-{i//(roots*64):02d}')/f'track-{i//roots:05d}.flac'
        elif profile=='deep_shared':relative=Path(*[(f'階層{j}-'+'d'*42) for j in range(8)])/f'音楽-{i:06d}.flac'
        elif profile=='long_unique':relative=Path('common-'+'x'*120)/('unique-'+str(i).zfill(6)+'-'+'y'*100)/f'track-{i%16:02d}.flac'
        else:
            names=[b'nonutf-\xff.flac',b'\xfe-raw.flac','Unicode-歌曲.flac'.encode(),'slash∕like.flac'.encode(),b'back\\slash.flac',b'sub//double.flac']
            relative=Path(os.fsdecode(names[i%len(names)])) if i<len(names) else Path(f'dir-{i}')/f'{i}.flac'
        target=root/relative;target.parent.mkdir(parents=True,exist_ok=True);data=seed.replace(b'Source000000',f'Source{i:06d}'.encode());target.write_bytes(data);paths.append({'root':i%roots,'relative_hex':os.fsencode(relative).hex(),'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest(),'dev':target.stat().st_dev,'inode':target.stat().st_ino})
    result[profile]={'database':str(base/'library.db'),'roots':root_paths,'real_files':n,'files':paths,'note':'root/file ownership entirely experimental; no user music touched'}
 (e/'corpus-manifest.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
if __name__=='__main__':main()
