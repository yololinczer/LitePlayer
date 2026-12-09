#!/usr/bin/env python3
"""Check that fresh preparation reproduces measured copy-local sources exactly."""
from pathlib import Path
import argparse,tarfile,tempfile,shutil,subprocess,json,hashlib
def main():
    p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();here=Path(__file__).resolve().parent
    temp=Path(tempfile.mkdtemp(prefix='d2-script-proof-',dir='/tmp'));iso=temp/'isolated';iso.mkdir();logs=[]
    try:
        shutil.copy2(e/'initial-hashes.json',temp/'initial-hashes.json')
        with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(iso,filter='data')
        for script in ['prepare.py','strengthen.py']:
            cmd=['python3',str(here/script),'--evidence',str(temp)];r=subprocess.run(cmd,capture_output=True,text=True);logs.append({'command':cmd,'exit':r.returncode,'stderr':r.stderr});assert r.returncode==0,r.stderr
        cmd=['cargo','metadata','--offline','--format-version=1','--manifest-path',str(iso/'native/Cargo.toml')];r=subprocess.run(cmd,capture_output=True,text=True);logs.append({'command':cmd,'exit':r.returncode,'stderr':r.stderr});assert r.returncode==0,r.stderr
        current=e/'isolated';names={str(f.relative_to(current)) for f in (current/'native').rglob('*') if f.is_file() and 'target' not in f.parts}|{str(f.relative_to(iso)) for f in (iso/'native').rglob('*') if f.is_file() and 'target' not in f.parts}
        bad=[n for n in sorted(names) if not (current/n).is_file() or not (iso/n).is_file() or (current/n).read_bytes()!=(iso/n).read_bytes()]
        (e/'script-reproduction.json').write_text(json.dumps({'byte_exact':not bad,'native_files_compared':len(names),'differences':bad,'operations':logs},indent=2)+'\n');assert not bad,bad
    finally:shutil.rmtree(temp)
    print('fresh preparation matches measured native sources')
if __name__=='__main__':main()
