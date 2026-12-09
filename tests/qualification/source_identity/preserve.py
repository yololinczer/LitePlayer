#!/usr/bin/env python3
"""Verify preservation and archive only D1 deltas; never stage or commit."""
import argparse,json,hashlib,subprocess,tarfile,shutil,difflib,os
from pathlib import Path

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def write(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def main():
 ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,required=True);a=ap.parse_args();root=a.root.resolve();e=root/'reports/rust_core/nui02d1';here=Path(__file__).resolve().parent;original=json.loads((e/'initial-hashes.json').read_text());iso=e/'isolated';check=e/'reproduction-check';check.mkdir(exist_ok=True);copy=check/'isolated';copy.mkdir(exist_ok=True)
 with tarfile.open(e/'baseline.tar.gz') as tar:tar.extractall(copy,filter='data')
 mismatches=[p for p,h in original.items() if sha(copy/p)!=h];assert not mismatches,mismatches
 shutil.copy2(e/'initial-hashes.json',check/'initial-hashes.json')
 with (check/'prepare.log').open('w') as log:subprocess.run(['python3',str(here/'prepare.py'),'--isolated',str(copy),'--evidence',str(check)],check=True,stdout=log,stderr=subprocess.STDOUT)
 with (check/'metadata.json').open('w') as log:subprocess.run(['cargo','metadata','--offline','--format-version','1','--manifest-path',str(copy/'native/Cargo.toml')],check=True,stdout=log,stderr=(check/'metadata.stderr').open('w'))
 # Compare all baseline files and every added research Rust/example file.
 paths=set(original)
 for base in ['native/liteplayer-library/src','native/liteplayer-library/examples','native/liteplayer-ffmpeg/src','native/liteplayer-runtime/src','native/liteplayer-runtime/examples']:
    paths.update(str(p.relative_to(copy)) for p in (copy/base).rglob('*') if p.is_file())
 changed=[];fresh_mismatches=[];patch=[];sources={}
 with tarfile.open(e/'baseline.tar.gz') as tar:
    archived={m.name:tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
 for rel in sorted(paths):
    p=iso/rel;q=copy/rel
    if not p.exists() or not q.exists() or p.read_bytes()!=q.read_bytes():fresh_mismatches.append(rel)
    old=archived.get(rel,b'');new=p.read_bytes()
    if old!=new:
        changed.append(rel);sources[rel]={'baseline_sha256':hashlib.sha256(old).hexdigest() if rel in archived else None,'research_sha256':sha(p)}
        patch.extend(difflib.unified_diff(old.decode().splitlines(keepends=True),new.decode().splitlines(keepends=True),fromfile='a/'+rel if rel in archived else '/dev/null',tofile='b/'+rel))
 assert not fresh_mismatches,fresh_mismatches
 (e/'isolated-research.patch').write_text(''.join(patch))
 clean=check/'patch-base';clean.mkdir(exist_ok=True)
 with tarfile.open(e/'baseline.tar.gz') as tar:tar.extractall(clean,filter='data')
 checked=subprocess.run(['git','apply','--check','--whitespace=error',str(e/'isolated-research.patch')],cwd=clean,capture_output=True,text=True)
 (check/'patch-check.log').write_text(checked.stdout+checked.stderr);assert checked.returncode==0
 write(e/'reproduction-check.json',{'baseline_files_verified':len(original),'fresh_prepare_matches_all_measured_research_sources':True,'research_files':changed,'patch_applies_with_whitespace_error':True,'negative_tests':'executed final-negative.log; source preservation distinct from functional qualification'})
 snap=e/'measured-sources';snap.mkdir(exist_ok=True)
 for rel in changed:
    dst=snap/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(iso/rel,dst)
 for p in here.iterdir():
    if p.is_file():shutil.copy2(p,snap/p.name)
 write(e/'source-binary-hashes.json',{'research_sources':sources,'driver_sources':{p.name:sha(p) for p in here.iterdir() if p.is_file()},'baseline_archive_sha256':sha(e/'baseline.tar.gz'),'final_binaries':json.loads((e/'final-binary-hashes.json').read_text())})
 initialchecks={}
 for key,cmd in [('head',['git','rev-parse','HEAD']),('index',['git','ls-files','--stage']),('diff',['git','diff','--binary']),('staged',['git','diff','--cached','--binary'])]:
    r=subprocess.check_output(cmd,cwd=root);(e/f'final-{key}.txt').write_bytes(r);initialchecks[key]=r==(e/f'initial-{key}.txt').read_bytes()
 modified=[p for p,h in original.items() if not (root/p).exists() or sha(root/p)!=h]
 assert not modified,modified;assert all(initialchecks.values()),initialchecks
 new=[p for p in here.rglob('*') if p.is_file() and '__pycache__' not in p.parts]+[root/'docs/architecture/nui-02d1-source-identity-contract.md']
 delta=[]
 for p in sorted(new):
    rel=p.relative_to(root);assert str(rel) not in original
    delta.extend(difflib.unified_diff([],p.read_text().splitlines(keepends=True),fromfile='/dev/null',tofile='b/'+str(rel)))
 (e/'nui02d1-only.patch').write_text(''.join(delta))
 r=subprocess.run(['git','apply','--check','--whitespace=error',str(e/'nui02d1-only.patch')],cwd=clean,capture_output=True,text=True);(check/'new-files-patch-check.log').write_text(r.stdout+r.stderr);assert r.returncode==0
 write(e/'preservation.json',{'initial_files':len(original),'all_initial_hashes_unchanged':not modified,'modified_initial_files':modified,'git_unchanged':initialchecks,'new_d1_source_files':[str(p.relative_to(root)) for p in new],'research_sources_in_isolated_only':changed,'index_staging_commit_reset_clean_rebase':'none','qualification_and_measurements':'see qualification-summary.json; baseline preserved does not qualify cold native pipeline'})
 # Artifact hashes exclude extracted/compiler trees and transient case/fixture copies.
 excluded={'isolated','reproduction-check','measured-sources','fixtures','runs','preliminary-native-cold','preliminary-native-previous-undo'}
 artifacts={str(p.relative_to(e)):sha(p) for p in e.rglob('*') if p.is_file() and not any(x in excluded for x in p.relative_to(e).parts) and p.name not in {'evidence-sha256.json','preservation-run.log'}}
 write(e/'evidence-sha256.json',artifacts)
 os.chmod(e/'baseline.tar.gz',0o444)
 print(json.dumps({'preserved':len(original),'isolated_patch_files':len(changed),'artifact_hashes':len(artifacts),'fresh_reproduction':'PASS'}))
if __name__=='__main__':main()
