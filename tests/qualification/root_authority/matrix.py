#!/usr/bin/env python3
"""Bounded deterministic tests on existing btrfs and tmpfs; no mounting/cache changes."""
import argparse,json,subprocess,os,shutil,time,hashlib
from pathlib import Path

def main():
 p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--evidence',type=Path,required=True);p.add_argument('--variant',choices=['baseline','patched'],required=True);a=p.parse_args();e=a.evidence.resolve();binary=a.binary.resolve()
 for name,parent in [('btrfs',e),('tmpfs',Path('/tmp'))]:
    base=parent/f'matrix-{a.variant}-{name}-{time.time_ns()}';base.mkdir()
    fs=subprocess.check_output(['stat','-f','-c','%T',str(base)],text=True).strip();assert fs==name,(base,fs)
    env=os.environ.copy();env['NUI_ROOT_CASE_DIR']=str(base);cmd=[str(binary),'root_authority_tests::deterministic_root_authority_matrix','--exact','--nocapture']
    with (e/f'matrix-{a.variant}-{name}.log').open('w') as log:r=subprocess.run(cmd,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=60)
    assert r.returncode==0,(e/f'matrix-{a.variant}-{name}.log').read_text()
    shutil.copy2(base/'results.json',e/f'matrix-{a.variant}-{name}.json')
    (e/f'matrix-{a.variant}-{name}-execution.json').write_text(json.dumps({'command':cmd,'NUI_ROOT_CASE_DIR':str(base),'filesystem':fs,'returncode':r.returncode,'binary_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),'timeout_seconds':60},indent=2)+'\n')
    print(a.variant,name,'PASS',flush=True)
if __name__=='__main__':main()
