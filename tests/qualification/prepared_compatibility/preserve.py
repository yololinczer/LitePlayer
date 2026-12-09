#!/usr/bin/env python3
"""Preserve current dirty tree, prove layered/full patches, hash selected artifacts."""
from pathlib import Path
import argparse,json,hashlib,tarfile,subprocess,tempfile,shutil,difflib

def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  while b:=f.read(1024*1024):h.update(b)
 return h.hexdigest()
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def diff(name,a,b):return ''.join(difflib.unified_diff(a.decode().splitlines(keepends=True),b.decode().splitlines(keepends=True),fromfile='a/'+name if a else '/dev/null',tofile='b/'+name))
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();root=Path(__file__).resolve().parents[3];iso=e/'isolated';d2=root/'reports/rust_core/nui02d2/isolated';h=json.loads((e/'initial-hashes.json').read_text());assert all(sha(root/n)==v for n,v in h.items())
 git={}
 for n,c in {'head':['git','rev-parse','HEAD'],'branch':['git','branch','--show-current'],'index':['git','ls-files','--stage'],'diff':['git','diff','--binary'],'staged':['git','diff','--cached','--binary']}.items():
  b=subprocess.check_output(c,cwd=root);(e/f'final-{n}.txt').write_bytes(b);git[n]=b==(e/f'initial-{n}.txt').read_bytes()
 assert all(git.values()),git
 with tarfile.open(e/'baseline.tar.gz') as t:original={m.name:t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
 assert all(hashlib.sha256(original[n]).hexdigest()==v for n,v in h.items())
 def native(base):return {str(p.relative_to(base)):p for p in (base/'native').rglob('*') if p.is_file() and 'target' not in p.parts}
 current=native(iso);prior=native(d2);changed=[n for n in current if current[n].read_bytes()!=((prior[n]).read_bytes() if n in prior else b'')];full=[n for n in current if current[n].read_bytes()!=original.get(n,b'')]
 (e/'d21-only.patch').write_text(''.join(diff(n,prior[n].read_bytes() if n in prior else b'',current[n].read_bytes()) for n in sorted(changed)))
 (e/'isolated-research.patch').write_text(''.join(diff(n,original.get(n,b''),current[n].read_bytes()) for n in sorted(full)))
 drivers=[p for p in (root/'tests/qualification/prepared_compatibility').iterdir() if p.is_file()]+[root/'docs/architecture/nui-02d2-1-prepared-compatibility-pcm-closure.md'];assert all(str(p.relative_to(root)) not in h for p in drivers)
 (e/'nui02d21-only.patch').write_text(''.join(diff(str(p.relative_to(root)),b'',p.read_bytes()) for p in sorted(drivers)))
 temp=Path(tempfile.mkdtemp(prefix='d21-proof-',dir='/tmp'));ops=[]
 try:
  for label,patches in [('layered',['d2-base.patch','d21-only.patch']),('full',['isolated-research.patch']),('drivers',['nui02d21-only.patch'])]:
   folder=temp/label;folder.mkdir()
   with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(folder,filter='data')
   for patch in patches:
    for check in [True,False]:
     cmd=['git','apply','--whitespace=error',*(['--check'] if check else []),str(e/patch)];r=subprocess.run(cmd,cwd=folder,capture_output=True,text=True);ops.append({'command':cmd,'returncode':r.returncode,'stderr':r.stderr});assert r.returncode==0,r.stderr
   expected={str(p.relative_to(root)):p for p in drivers} if label=='drivers' else current
   assert all((folder/n).read_bytes()==p.read_bytes() for n,p in expected.items())
 finally:shutil.rmtree(temp)
 # D2.1 changes only test/observation inclusion; core contracts remain the verified D2 bytes.
 guarded=['native/liteplayer-runtime/src/control/prepared.rs','native/liteplayer-runtime/src/application_owner.rs','native/liteplayer-runtime/src/media/seek.rs','native/liteplayer-runtime/src/d2_source.rs','native/liteplayer-ffmpeg/src/ffi/decoder.rs']+[n for n in prior if n.startswith(('native/liteplayer-queue/','native/liteplayer-library/','native/liteplayer-runtime/src/cre/'))]
 assert all((iso/n).read_bytes()==(d2/n).read_bytes() for n in guarded)
 oracle=['native/liteplayer-runtime/src/qualification/application_tests.rs','native/liteplayer-runtime/examples/ae32_reference.rs'];assert all((iso/n).read_bytes()==original[n] for n in oracle)
 dump(e/'source-binary-hashes.json',{'isolated_source':{n:sha(p) for n,p in sorted(current.items())},'d21_changed_files':sorted(changed),'full_changed_files':sorted(full),'binaries':{p.name:sha(p) for p in e.iterdir() if p.is_file() and (p.name.endswith('tests') or p.name.startswith('seek-probe') and not p.suffix)},'baseline_archive':sha(e/'baseline.tar.gz'),'patches':{n:sha(e/n) for n in ['d2-base.patch','d21-only.patch','isolated-research.patch','nui02d21-only.patch']},'drivers':{str(p.relative_to(root)):sha(p) for p in sorted(drivers)}})
 dump(e/'patch-proof.json',{'byte_exact_after_apply':True,'operations':ops})
 dump(e/'preservation.json',{'initial_files':len(h),'all_original_hashes_unchanged':True,'git_unchanged':git,'production_source_changes':[],'guarded_d2_files_byte_exact':len(guarded),'original_pcm_oracles_byte_exact':True,'d21_changed_files':sorted(changed),'patches_apply_and_reproduce':True,'staging_commit_reset_clean_rebase':'none'})
 folder=Path(tempfile.mkdtemp(prefix='d21-script-',dir='/tmp'))/'candidate'
 try:
  cmd=['python3',str(root/'tests/qualification/prepared_compatibility/prepare.py'),'--evidence',str(e),'--source',str(folder)];r=subprocess.run(cmd,capture_output=True,text=True);assert r.returncode==0,r.stderr;assert all((folder/n).read_bytes()==p.read_bytes() for n,p in current.items());dump(e/'script-reproduction.json',{'byte_exact':True,'native_files_compared':len(current),'command':cmd,'returncode':r.returncode,'stdout':r.stdout,'stderr':r.stderr})
 finally:shutil.rmtree(folder.parent)
 print(json.dumps({'preserved_initial_files':len(h),'d21_patch_files':len(changed),'full_candidate_patch_files':len(full),'all_patches_applied_byte_exact':True}))
if __name__=='__main__':main()
