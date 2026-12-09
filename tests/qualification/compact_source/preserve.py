#!/usr/bin/env python3
"""Verify zero production edits and apply research-only patches outside live Git."""
import argparse,difflib,hashlib,json,subprocess,tarfile,tempfile,shutil,os
from pathlib import Path

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def diff(name,old,new):return ''.join(difflib.unified_diff(old.splitlines(keepends=True),new.splitlines(keepends=True),fromfile='a/'+name if old else '/dev/null',tofile='b/'+name))
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);r=p.parse_args().root.resolve();e=r/'reports/rust_core/nui02d1_2';iso=e/'isolated';h=json.loads((e/'initial-hashes.json').read_text());bad=[n for n,v in h.items() if not (r/n).exists() or sha(r/n)!=v];assert not bad,bad
 checks={}
 for name,cmd in {'head':['git','rev-parse','HEAD'],'index':['git','ls-files','--stage'],'diff':['git','diff','--binary'],'staged':['git','diff','--cached','--binary']}.items():
    raw=subprocess.check_output(cmd,cwd=r);(e/f'final-{name}.txt').write_bytes(raw);checks[name]=raw==(e/f'initial-{name}.txt').read_bytes()
 assert all(checks.values()),checks
 original_cold=(r/'tests/qualification/source_identity/cold.rs').read_bytes();assert (iso/'native/liteplayer-library/src/d1_research.rs').read_bytes().startswith(original_cold)
 scanner='native/liteplayer-library/src/scanner.rs';assert (iso/scanner).read_bytes().startswith((r/scanner).read_bytes()),'D1.1 body must be unchanged, only compatibility alias appended'
 auth='native/liteplayer-library/src/authorization.rs';without_events=''.join(l for l in (iso/auth).read_text().splitlines(keepends=True) if 'liteplayer_ffmpeg::d1_probe::event(' not in l);assert without_events==(r/auth).read_text()
 with tarfile.open(e/'baseline.tar.gz') as t:old={m.name:t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
 assert all(hashlib.sha256(old[n]).hexdigest()==v for n,v in h.items())
 rels=set(h)
 for crate in ['liteplayer-library','liteplayer-ffmpeg']:
    rels.update(str(p.relative_to(iso)) for p in (iso/'native'/crate).rglob('*.rs') if 'target' not in p.parts)
 changed=[];patch=''
 for name in sorted(rels):
    p=iso/name
    if not p.is_file():continue
    previous=old.get(name,b'');current=p.read_bytes()
    if previous!=current:changed.append(name);patch+=diff(name,previous.decode(),current.decode())
 (e/'isolated-research.patch').write_text(patch)
 new=[p for p in (r/'tests/qualification/compact_source').iterdir() if p.is_file()]+[r/'docs/architecture/nui-02d1-2-compact-frozen-source-index.md'];assert all(str(p.relative_to(r)) not in h for p in new)
 (e/'nui02d1-2-only.patch').write_text(''.join(diff(str(p.relative_to(r)),'',p.read_text()) for p in sorted(new)))
 temp=Path(tempfile.mkdtemp(prefix='d12-patch-check-',dir='/tmp'));assert subprocess.run(['git','rev-parse','--show-toplevel'],cwd=temp,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0;logs=[]
 for label,patchname in [('research','isolated-research.patch'),('new-files','nui02d1-2-only.patch')]:
    d=temp/label;d.mkdir()
    with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(d,filter='data')
    for check in [True,False]:
        cmd=['git','apply','--whitespace=error',*(['--check'] if check else []),str(e/patchname)];p=subprocess.run(cmd,cwd=d,capture_output=True,text=True);logs.append({'cwd':str(d),'command':cmd,'exit':p.returncode,'stderr':p.stderr});assert p.returncode==0,p.stderr
    if label=='research':
        for n in changed:assert (d/n).read_bytes()==(iso/n).read_bytes()
    else:
        for p in new:assert (d/p.relative_to(r)).read_bytes()==p.read_bytes()
 dump(e/'patch-proof.json',{'applied_outside_git_worktree':True,'outputs_verified_byte_exact':True,'operations':logs})
 snapshot=e/'measured-sources';snapshot.mkdir(exist_ok=True)
 for n in changed:
    target=snapshot/n;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(iso/n,target)
 for p in new:
    target=snapshot/'drivers'/p.name;target.parent.mkdir(exist_ok=True);shutil.copy2(p,target)
 manifest={n:sha(iso/n) for n in rels if (iso/n).is_file()};binaries=[p for p in e.iterdir() if p.is_file() and os.access(p,os.X_OK) and not p.suffix]
 dump(e/'source-binary-hashes.json',{'baseline_archive_sha256':sha(e/'baseline.tar.gz'),'isolated_source_manifest':manifest,'research_modified_files':changed,'baseline_cold_prefix_sha256':hashlib.sha256(original_cold).hexdigest(),'D1_1_scanner_unchanged_prefix':True,'D1_1_authorizer_only_observation_added':True,'binaries':{p.name:sha(p) for p in binaries},'final_research_drivers':{str(p.relative_to(r)):sha(p) for p in new},'draft_note':'index-timing-draft/v1 and index-alloc-v1 are retained preliminary artifacts; final comparison uses index-timing/index-alloc and exact-baseline binaries; pre-local-simplification source retained separately'})
 dump(e/'preservation.json',{'initial_files':len(h),'all_initial_hashes_unchanged':True,'production_source_changes':[],'git_unchanged':checks,'new_research_files':[str(p.relative_to(r)) for p in new],'isolated_files':changed,'original_dirty_edits_preserved':True,'staging_commit_reset_clean_rebase':'none','actual_patch_apply_outside_live_git':'PASS'})
 status=json.loads((e/'status-provisional.json').read_text());scope=dict(status)
 for key,value in status.items():status[key]=value.split(' (')[0].split(';')[0]
 status['D1_2_PRESERVATION']='PASS';status['D1_2_OVERALL']='PASS'
 scope['D1_2_PRESERVATION']='PASS (all initial files and Git state unchanged; patches applied and byte-verified)'
 scope['D1_2_OVERALL']='PASS (isolated source-index research only; not a production migration certificate)'
 dump(e/'final-status.json',{'statuses':status,'scope_notes':scope,'compact_native_prepared':'NOT_QUALIFIED','production_migration':False,'owner_D1_decisions':'unresolved; not chosen by layout research'})
 os.chmod(e/'baseline.tar.gz',0o444)
 print(json.dumps({'initial_files_unchanged':len(h),'production_delta':0,'research_patch_files':len(changed),'patches_reproduce_final_sources':True}))
if __name__=='__main__':main()
