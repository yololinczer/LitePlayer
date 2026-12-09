#!/usr/bin/env python3
"""Final read-only authority checks and evidence integrity inventory."""
from pathlib import Path
import json,hashlib,os
ROOT=Path(__file__).resolve().parents[3];e=ROOT/'reports/rust_core/nui02d22';prior=ROOT/'reports/rust_core/nui02d21'
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  while chunk:=f.read(1024*1024):h.update(chunk)
 return h.hexdigest()
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
h=json.loads((e/'initial-hashes.json').read_text());assert all(sha(ROOT/n)==v for n,v in h.items())
old=json.loads((prior/'evidence-integrity.json').read_text())['regular_files'];assert all(sha(prior/n)==v['sha256'] for n,v in old.items())
bindings=[]
for suite in ['flac-handoff','flac-races','flac-desktop']:
 for p in sorted((e/suite).glob('*/owner-events.jsonl')):
  v=[json.loads(x) for x in p.read_text().splitlines()];assert all(x['source_access_class'] in [None,'BoundLocal'] for x in v),p
  grants=[x for x in v if x['event']=='native_grant'];commits=[x for x in v if x['event']=='prepared_committed'];bindings.append({'case':p.parent.name,'suite':suite,'grants':len(grants),'owner_prepared_commits':len(commits),'no_legacy_fallback':True})
  if suite=='flac-handoff':assert len(grants)==len(commits)==1,p
p=e/'flac-handoff/d22-equalbytes/owner-events.jsonl';v=[json.loads(x) for x in p.read_text().splitlines()];a=next(x for x in v if x['event']=='open_requested')['source_candidate_fingerprint'];b=next(x for x in v if x['event']=='native_grant')['source_candidate_fingerprint'];assert a[:32]!=b[:32] and a[64:-64]!=b[64:-64] and a[-64:]==b[-64:]
dump(e/'final-audit.json',{'initial_files_verified':len(h),'d21_regular_evidence_reverified':len(old),'authority_cases':bindings,'equal_bytes_distinct_canonical_and_selected_identities':True,'same_encoded_sha256':a[-64:],'all_original_hashes_unchanged':True,'preservation':json.loads((e/'preservation.json').read_text()),'script_reproduction':json.loads((e/'script-reproduction.json').read_text())['byte_exact']})
regular={};links={}
for folder,dirs,files in os.walk(e,followlinks=False):
 dirs[:]=[n for n in dirs if not Path(folder,n).is_symlink() and n not in ['isolated','__pycache__']]
 for name in files:
  p=Path(folder,name);n=str(p.relative_to(e))
  if p.is_symlink():links[n]=os.readlink(p)
  elif p.is_file() and n!='evidence-integrity.json':regular[n]={'bytes':p.stat().st_size,'sha256':sha(p)}
dump(e/'evidence-integrity.json',{'algorithm':'SHA-256','excluded_directories':['isolated','__pycache__'],'self_excluded':True,'regular_files':regular,'symlinks_not_followed':links})
print(json.dumps({'initial_files':len(h),'d21_evidence_files':len(old),'sealed_d22_files':len(regular),'authority_cases':len(bindings)}))
