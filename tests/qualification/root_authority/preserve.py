#!/usr/bin/env python3
"""Separate runtime/test deltas and verify them outside the live Git worktree."""
import argparse,difflib,hashlib,json,os,shutil,subprocess,tarfile,tempfile
from pathlib import Path

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def diff(rel,before,after):
 return ''.join(difflib.unified_diff(before.splitlines(keepends=True),after.splitlines(keepends=True),fromfile='a/'+rel if before else '/dev/null',tofile='b/'+rel))
def without_hooks(s):
 lines=s.splitlines(keepends=True);result=[];i=0
 while i<len(lines):
    if lines[i].strip()=='#[cfg(test)]' and i+1<len(lines) and lines[i+1].strip().startswith('crate::root_authority_tests::checkpoint('):i+=2
    else:result.append(lines[i]);i+=1
 return ''.join(result)
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);r=p.parse_args().root.resolve();e=r/'reports/rust_core/nui02d1_1';initial=json.loads((e/'initial-hashes.json').read_text());changed=['native/liteplayer-library/src/'+n for n in ['authorization.rs','scanner.rs','lib.rs']];newtest='native/liteplayer-library/src/root_authority_tests.rs'
 mismatches=[f for f,h in initial.items() if not (r/f).exists() or sha(r/f)!=h];assert set(mismatches)==set(changed),mismatches
 with tarfile.open(e/'baseline.tar.gz') as tar:old={m.name:tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
 assert all(hashlib.sha256(old[f]).hexdigest()==h for f,h in initial.items())
 clean={f:without_hooks((r/f).read_text()) if f.endswith(('authorization.rs','scanner.rs')) else old[f].decode() for f in changed}
 runtime=''.join(diff(f,old[f].decode(),clean[f]) for f in changed)
 tests=''.join(diff(f,clean[f],(r/f).read_text()) for f in changed)+diff(newtest,'',(r/newtest).read_text())
 (e/'minimal-production.patch').write_text(runtime);(e/'test-only.patch').write_text(tests)
 newfiles=[p for p in (r/'tests/qualification/root_authority').iterdir() if p.is_file()]+[r/newtest,r/'docs/architecture/nui-02d1-1-root-authority-hardening.md'];assert all(str(p.relative_to(r)) not in initial for p in newfiles)
 full=''.join(diff(f,old[f].decode(),(r/f).read_text()) for f in changed)+''.join(diff(str(p.relative_to(r)),'',p.read_text()) for p in sorted(newfiles))
 (e/'nui02d1-1.patch').write_text(full)
 # /tmp is outside this repository. Confirm Git discovery fails before mutation.
 temp=Path(tempfile.mkdtemp(prefix='nui02d1_1-patch-check-',dir='/tmp'));assert subprocess.run(['git','rev-parse','--show-toplevel'],cwd=temp,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0
 log=[]
 for mode in ['split','full']:
    d=temp/mode;d.mkdir()
    with tarfile.open(e/'baseline.tar.gz') as tar:tar.extractall(d,filter='data')
    patches=['minimal-production.patch','test-only.patch'] if mode=='split' else ['nui02d1-1.patch']
    for name in patches:
        for check in [True,False]:
            cmd=['git','apply','--whitespace=error',*(['--check'] if check else []),str(e/name)];p=subprocess.run(cmd,cwd=d,capture_output=True,text=True);log.append({'cwd':str(d),'command':cmd,'returncode':p.returncode,'stdout':p.stdout,'stderr':p.stderr});assert p.returncode==0,p.stderr
    for rel in changed+[newtest]:assert (d/rel).read_bytes()==(r/rel).read_bytes(),(mode,rel)
    if mode=='full':
        for p in newfiles:assert (d/p.relative_to(r)).read_bytes()==p.read_bytes()
 dump(e/'patch-application.json',{'outside_live_git_worktree':True,'applied_not_only_checked':True,'split_and_full_reproduce_current_source':True,'operations':log})
 # No reset of live source is needed to compare the original user diff.
 initial_git={}
 for name,cmd in [('head',['git','rev-parse','HEAD']),('index',['git','ls-files','--stage']),('staged',['git','diff','--cached','--binary'])]:
    data=subprocess.check_output(cmd,cwd=r);(e/f'final-{name}.txt').write_bytes(data);initial_git[name]=data==(e/f'initial-{name}.txt').read_bytes()
 # These three files were clean initially; exclude only our intentional delta.
 for rel in changed:assert subprocess.check_output(['git','show','HEAD:'+rel],cwd=r)==old[rel]
 cmd=['git','diff','--binary','--','.',*[':(exclude)'+rel for rel in changed]];normalized=subprocess.check_output(cmd,cwd=r);(e/'final-original-user-diff.txt').write_bytes(normalized);initial_git['original_unstaged_diff']=normalized==(e/'initial-diff.txt').read_bytes();assert all(initial_git.values()),initial_git
 (e/'final-status.txt').write_bytes(subprocess.check_output(['git','status','--short'],cwd=r))
 dump(e/'preservation.json',{'initial_files':len(initial),'unchanged_initial_files':len(initial)-len(changed),'intentional_modified_initial_files':changed,'unexpected_modifications':[],'initial_user_dirty_edits_preserved':True,'git_unchanged':initial_git,'new_files':[str(p.relative_to(r)) for p in sorted(newfiles)],'patches_apply_outside_git_worktree_and_reproduce_current_files':True,'staging_commit_reset_clean_rebase':'none'})
 # Archive exact source for every measured artifact family, including observations.
 snapshots=e/'measured-sources';snapshots.mkdir(exist_ok=True);manifests={}
 targets={'production':r,'historical-tests':e/'baseline','performance-before':e/'perf-before','performance-after':e/'perf-after','native-previous':e/'native-probes'}
 for name,base in targets.items():
    names=set(initial)
    for crate in ['liteplayer-library','liteplayer-ffmpeg','liteplayer-runtime']:
        for p in (base/'native'/crate).rglob('*.rs'):
            if 'target' not in p.parts:names.add(str(p.relative_to(base)))
    names.update(['native/Cargo.lock','native/Cargo.toml'])
    hashes={}
    for rel in sorted(names):
        p=base/rel
        if p.is_file():hashes[rel]=sha(p)
    manifests[name]=hashes
    # Copy changed/security/benchmark files; baseline archive supplies all others.
    chosen=set(changed+[newtest,'native/Cargo.lock','native/liteplayer-ffmpeg/src/lib.rs','native/liteplayer-ffmpeg/src/library.rs','native/liteplayer-ffmpeg/src/root_observe.rs','native/liteplayer-library/examples/root_authority_perf.rs','native/liteplayer-runtime/examples/root_authority_previous.rs'])
    for rel in chosen:
        p=base/rel
        if p.is_file():dest=snapshots/name/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,dest)
 instrument=''
 for f,h in manifests['performance-after'].items():
    p=e/'perf-after'/f
    if f in old and p.read_bytes()!=old[f]:instrument+=diff(f,old[f].decode(),p.read_text())
    elif f not in old:instrument+=diff(f,'',p.read_text())
 (e/'instrumentation.patch').write_text(instrument)
 binaries=['patched-library-tests','baseline-library-tests','patched-runtime-tests','patched-app-tests','patched-app-library-tests','perf-before-binary','perf-after-binary','previous-binary']
 hashes={'source_manifests':manifests,'baseline_archive':sha(e/'baseline.tar.gz'),'binaries':{f:sha(e/f) for f in binaries},'drivers':{p.name:sha(p) for p in (r/'tests/qualification/root_authority').iterdir() if p.is_file()}}
 dump(e/'source-binary-hashes.json',hashes)
 statuses=json.loads((e/'status-provisional.json').read_text());statuses['statuses']=statuses.pop('statuses_pending_final_preservation_check');statuses['preservation_verified']=True;dump(e/'final-status.json',statuses)
 os.chmod(e/'baseline.tar.gz',0o444)
 print(json.dumps({'preserved_original_files':len(initial)-len(changed),'intentional_existing_file_delta':len(changed),'outside_worktree_patch_application':'PASS','all_gates':'PASS'}))
if __name__=='__main__':main()
