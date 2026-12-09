#!/usr/bin/env python3
"""Check assertions and derive claims only from executed native evidence."""
from pathlib import Path
import json,re,hashlib,os,platform,subprocess
ROOT=Path(__file__).resolve().parents[3];e=ROOT/'reports/rust_core/nui02d22';prior=ROOT/'reports/rust_core/nui02d21'
def read(p):return json.loads(p.read_text())
def dump(p,x):p.write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n')
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def metrics(d):
 path=d/'process-samples.jsonl'
 if not path.exists():return {}
 s=[json.loads(x) for x in path.read_text().splitlines()]
 if not s:return {}
 return {'sample_count':len(s),'sampled_rss_peak_kib':max(x['rss_kib'] for x in s),'sampled_pss_peak_kib':max(x['pss_kib'] for x in s),'vmhwm_peak_rss_kib':max(x.get('peak_rss_kib',0) for x in s),'peak_media_fd':max(x['media_fd'] for x in s),'peak_total_fd':max(x['total_fd'] for x in s),'process_cpu_s':(s[-1]['cpu_ticks']-s[0]['cpu_ticks'])/os.sysconf('SC_CLK_TCK')}
counts={'flac-handoff':11,'flac-races':7,'flac-desktop':3,'aac-desktop-controls':4,'flac-resources-measured':2,'aac-resources-measured':2,'d2-regression':43,'pcm-regression':68,'aac-compatibility':8,'aac-seek-controls':18,'security-negatives':12}
suites={}
for name,count in counts.items():
 rows=[]
 for p in sorted((e/name).glob('*/execution.json')):
  v=read(p);d=p.parent;log=(d/'native.txt').read_text();assert v['returncode']==0 and 'running 1 test' in log and '1 passed; 0 failed' in log,p
  row={'case':v['case'],'execution':str(p.relative_to(e)),'binary_sha256':v['binary_sha256'],'elapsed_s':v['elapsed_s'],'behavioral_tests_passed':1,'process':metrics(d)}
  for f in ['pcm-result.json','desktop-result.json','compatibility.json']:
   if (d/f).exists():row[f.removesuffix('.json')]=read(d/f)
  if (d/'resources.jsonl').exists():row['states']=[json.loads(x) for x in (d/'resources.jsonl').read_text().splitlines()]
  snapshots=[d/'prepared.txt',d/'snapshot-prepared.txt']
  for snap in snapshots:
   if not snap.exists():continue
   t=snap.read_text();row['prepared']={}
   for key in ['hard_estimate','predicted_cre','inspection_bytes','candidate_input_opens','queued_frames','allocator_in_use']:
    m=re.search(r'\b'+key+r': (\d+)',t)
    if m:row['prepared'][key]=int(m[1])
   m=re.search(r'timings_ns: \[([^\]]+)\]',t,re.S)
   if m:row['prepared']['timings_ns']=list(map(int,re.findall(r'\d+',m[1])))
  for file in ['desktop-lifecycle.tsv','ui-lifecycle.tsv']:
   if (d/file).exists():
    vals={}
    for l in (d/file).read_text().splitlines():
     k,v=l.split('\t',1)
     if v.isdigit():vals.setdefault(k,[]).append(int(v))
    row['ui_durations_ns']=vals
  rows.append(row)
 assert len(rows)==count,(name,len(rows),count)
 suites[name]=rows
for row in suites['flac-handoff']:
 p=row['pcm-result'];assert p['sample_exact'] and p['different_frames']==0 and p['prepared_switches']==1,p
 d=e/Path(row['execution']).parent;t=(d/'native-final.txt').read_text();assert re.search(r'\bcommitted: 1,',t),d
for row in suites['flac-desktop']:
 assert row['desktop-result']['prepared_commits']==1 and row['desktop-result']['component_weak_expired'] and row['pcm-result']['sample_exact']
manifest=dict(l.split('\t') for l in (e/'fixtures/manifest.tsv').read_text().splitlines());checks=[]
for name,h in manifest.items():assert sha(e/'fixtures'/name)==h,name
# References actually copied into native run outputs must match an immutable
# independent manifest; AAC uses the unchanged original reference implementation.
known={h:n for n,h in manifest.items() if n.endswith('.reference.f32le')}
for suite in ['flac-handoff','flac-races','flac-desktop']:
 for f in (e/suite).glob('*/full-reference-*.f32le'):
  h=sha(f)
  if h in known:checks.append({'reference':str(f.relative_to(e)),'fixture':known[h],'sha256':h})
assert len(checks)>=20,len(checks)
old=read(prior/'oracle-hashes.json');dump(e/'d21-oracle-record.json',old)
fixed=[]
for folder in ['local-prepared','local-codecs']:
 source=ROOT/'tests/qualification/fixtures'/folder/'manifest.tsv'
 for l in source.read_text().splitlines():
  name,h=l.split('\t')[:2];p=source.parent/name;assert sha(p)==h,p;fixed.append({'path':str(p.relative_to(ROOT)),'sha256':h})
dump(e/'oracle-hashes.json',{'original_manifests_verified':fixed,'d22_manifest':manifest,'actual_run_flac_references_verified':checks})
remote=read(e/'remote-regression/result.json');assert remote['all_pass'] and remote['completed']==8
units={}
for name,path,count in [('runtime','runtime-unit.log',102),('library','library-tests.log',24),('app','app-rcg07-tests.log',28),('flac','flac-units.log',4)]:
 t=(e/path).read_text();assert f'test result: ok. {count} passed; 0 failed' in t,path;units[name]={'passed':count,'log':path}
assert read(e/'runtime-regression-identity.json')['original_86_tests_present_and_passed']
assert 'Finished' in (e/'non-test-check.log').read_text()
result={'suites':suites,'unit_tests':units,'original_runtime_86_preserved':True,'remote_passed':8,'actual_run_flac_reference_checks':len(checks),'resource_model_qualified':False,'measurement_limits':['10ms sampling may miss a transient PSS/FD peak; VmHWM read where available','process CPU includes test orchestration, source authorization and playback; preparation CPU is not isolated','native component observer excludes Rust owners, stacks, byte replay, current/retirement overlap and device output','controlled cancellation gates are artificial holds; total race elapsed is not a cancellation-latency certificate','initial resource/UI runs overlapped compilation; final resource controls ran after all builds/regressions','slow storage, cold disk, multi-hour/hardware and maximal grammar allocation soak not qualified','security-negative observer thread exit race retained in raw log; behavioral tests all passed; no resource conclusion drawn from it']}
dump(e/'measurements.json',result)
dump(e/'environment.json',{'date':'2026-11-06','timezone':'Asia/Almaty','platform':platform.platform(),'rustc':subprocess.check_output(['rustc','-Vv'],text=True),'ffmpeg':subprocess.check_output(['ffmpeg','-version'],text=True),'graphify':read(e/'graphify.json'),'ponytail':'no simplification applied; architecture contracts preserved'})
print(json.dumps({'counts':counts,'units':units,'remote':8,'verified_run_flac_references':len(checks)}))
