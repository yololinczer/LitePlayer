#!/usr/bin/env python3
"""Prove dirty-baseline preservation and reproduce both scoped patches outside Git."""
from pathlib import Path
import argparse, subprocess, hashlib, json, tarfile, tempfile, difflib, shutil

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def diff(n,a,b):return ''.join(difflib.unified_diff(a.splitlines(keepends=True),b.splitlines(keepends=True),fromfile='a/'+n if a else '/dev/null',tofile='b/'+n))
def main():
    a=argparse.ArgumentParser();a.add_argument('--evidence',type=Path,required=True);e=a.parse_args().evidence.resolve();r=Path(__file__).resolve().parents[3];iso=e/'isolated'
    hashes=json.loads((e/'initial-hashes.json').read_text());bad=[n for n,h in hashes.items() if not (r/n).is_file() or sha(r/n)!=h];assert not bad,bad
    git={}
    for n,c in {'head':['git','rev-parse','HEAD'],'branch':['git','branch','--show-current'],'index':['git','ls-files','--stage'],'diff':['git','diff','--binary'],'staged':['git','diff','--cached','--binary']}.items():
        data=subprocess.check_output(c,cwd=r);(e/f'final-{n}.txt').write_bytes(data);git[n]=data==(e/f'initial-{n}.txt').read_bytes()
    assert all(git.values()),git
    with tarfile.open(e/'baseline.tar.gz') as t:original={m.name:t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    assert all(hashlib.sha256(original[n]).hexdigest()==h for n,h in hashes.items())
    names=set(hashes)|{str(p.relative_to(iso)) for p in (iso/'native').rglob('*') if p.is_file() and 'target' not in p.parts}
    changed={n for n in names if (iso/n).is_file() and (iso/n).read_bytes()!=original.get(n,b'')}
    patch=''.join(diff(n,original.get(n,b'').decode(),(iso/n).read_text()) for n in sorted(changed));(e/'isolated-research.patch').write_text(patch)
    research=[p for p in (r/'tests/qualification/bounded_leases').iterdir() if p.is_file()]+[r/'docs/architecture/nui-02d2-bounded-leases-native-prepared.md']
    assert all(str(p.relative_to(r)) not in hashes for p in research)
    (e/'nui02d2-only.patch').write_text(''.join(diff(str(p.relative_to(r)),'',p.read_text()) for p in sorted(research)))
    tmp=Path(tempfile.mkdtemp(prefix='d2-patch-proof-',dir='/tmp'));proof=[]
    try:
        for label,patchname in [('research','isolated-research.patch'),('drivers','nui02d2-only.patch')]:
            folder=tmp/label;folder.mkdir()
            with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(folder,filter='data')
            for check in [True,False]:
                cmd=['git','apply','--whitespace=error',*(['--check'] if check else []),str(e/patchname)]
                p=subprocess.run(cmd,cwd=folder,capture_output=True,text=True);proof.append(dict(command=cmd,exit=p.returncode,stderr=p.stderr));assert p.returncode==0,p.stderr
            expected={n:(iso/n) for n in changed} if label=='research' else {str(p.relative_to(r)):p for p in research}
            assert all((folder/n).read_bytes()==p.read_bytes() for n,p in expected.items())
    finally:shutil.rmtree(tmp)
    # D1.1 body unchanged, only the historical compatibility alias appended.
    scanner='native/liteplayer-library/src/scanner.rs';assert (iso/scanner).read_bytes().startswith(original[scanner])
    auth='native/liteplayer-library/src/authorization.rs';assert ''.join(l for l in (iso/auth).read_text().splitlines(keepends=True) if 'liteplayer_ffmpeg::d1_probe::event(' not in l).encode()==original[auth]
    queue=[n for n in hashes if n.startswith('native/liteplayer-queue/')];assert all((iso/n).read_bytes()==original[n] for n in queue)
    oracle='native/liteplayer-runtime/src/qualification/application_tests.rs';assert (iso/oracle).read_bytes()==original[oracle]
    manifest={str(p.relative_to(iso)):sha(p) for p in (iso/'native').rglob('*') if p.is_file() and 'target' not in p.parts}
    binaries={p.name:sha(p) for p in e.iterdir() if p.is_file() and p.name.endswith('tests')}
    dump(e/'source-binary-hashes.json',{'isolated_source':manifest,'binaries':binaries,'baseline_archive':sha(e/'baseline.tar.gz'),'research_changed_files':sorted(changed),'drivers':{str(p.relative_to(r)):sha(p) for p in research}})
    dump(e/'patch-proof.json',{'byte_exact_after_apply':True,'operations':proof})
    dump(e/'preservation.json',{'initial_files':len(hashes),'all_original_hashes_unchanged':True,'git_unchanged':git,'production_source_changes':[],'root_hardening_body_preserved':True,'queue_contracts_byte_exact':True,'existing_pcm_oracle_byte_exact':True,'isolated_changed_files':sorted(changed),'patches_apply_and_reproduce':True,'staging_commit_reset_clean_rebase':'none'})
    print(json.dumps({'initial_files_preserved':len(hashes),'isolated_patch_files':len(changed),'patches_verified':True}))
if __name__=='__main__':main()
