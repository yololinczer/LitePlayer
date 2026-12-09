#!/usr/bin/env python3
"""Assert selected behavioral evidence; keep native and synthetic metrics apart."""
from pathlib import Path
import json,re,os,hashlib,statistics,platform,subprocess
ROOT=Path(__file__).resolve().parents[3];e=ROOT/'reports/rust_core/nui02d3q0';prior=ROOT/'reports/rust_core/nui02d21'
def load(p):return json.loads(p.read_text())
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  while c:=f.read(1024*1024):h.update(c)
 return h.hexdigest()
def process(d):
 p=d/'process-samples.jsonl';s=[json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
 if not s:return {}
 return dict(samples=len(s),sampled_peak_rss_kib=max(x['rss_kib'] for x in s),sampled_peak_pss_kib=max(x['pss_kib'] for x in s),observed_vmhwm_kib=max(x.get('peak_rss_kib',0) for x in s),peak_media_fd=max(x['media_fd'] for x in s),peak_total_fd=max(x['total_fd'] for x in s),peak_root_fd=max(x.get('root_fd',0) for x in s),cpu_s=(s[-1]['cpu_ticks']-s[0]['cpu_ticks'])/os.sysconf('SC_CLK_TCK'))
counts={'final-scale':11,'races-qualified':5,'live-edit':1,'slint-controls':4,'d2-regression':43,'pcm-regression':68,'aac-compatibility':8,'aac-seek-controls':18,'security-negatives':12,'d22-resource-baseline':2,'q0-resource-control':1,'baseline-warm':1}
suites={}
for name,count in counts.items():
 rows=[]
 for p in sorted((e/name).glob('*/execution.json')):
  d=p.parent;v=load(p);text=(d/'native.txt').read_text();assert v['returncode']==0 and 'running 1 test' in text and '1 passed; 0 failed' in text,p
  row={'case':v['case'],'execution':str(p.relative_to(e)),'binary_sha256':v['binary_sha256'],'elapsed_s':v['elapsed_s'],'behavioral_test_passed':True,'process':process(d)}
  for fn in ['pcm-result.json','result.json','race-result.json','generation-proof.json','warm-proof.json','long-result.json','desktop-result.json','live-edit.json','callback-result.json','table.json']:
   if (d/fn).exists():row[fn.removesuffix('.json')]=load(d/fn)
  for fn in ['states.jsonl','resources.jsonl','timings.jsonl']:
   if (d/fn).exists():row[fn.removesuffix('.jsonl')]=[json.loads(x) for x in (d/fn).read_text().splitlines()]
  if (d/'desktop-lifecycle.tsv').exists():
   vals={}
   for l in (d/'desktop-lifecycle.tsv').read_text().splitlines():
    k,v=l.split('\t',1)
    if v.isdigit():vals.setdefault(k,[]).append(int(v))
   row['ui_durations_ns']=vals
  rows.append(row)
 assert len(rows)==count,(name,len(rows),count)
 suites[name]=rows
for row in suites['final-scale']+suites['live-edit']:
 result=row['result'];pcm=row['pcm-result'];assert result['actual_reducer'] and result['weak_generation_released'] and result['final_media_fd']==0
 assert pcm['sample_exact'] and pcm['different_frames']==0 and pcm['prepared_switches']==1
 assert result['entry_bytes']==24 and result['default_product_cap']==256 and result['selected_research_cap']==100000
 assert all(x['media_fd']==0 for x in row['states'] if x['phase']=='admitted')
for row in suites['races-qualified']:assert row['race-result']['all_generation_weaks_released'] and row['race-result']['final_media_fd']==0
micro=[]
for path in sorted((e/'micro-qualified').glob('*.jsonl')):
 rows=[json.loads(x) for x in path.read_text().splitlines()];label=path.stem.split('-')[0];groups={}
 for r in rows:assert r['correctness'];groups.setdefault(r['operation'],[]).append(r)
 assert len(groups)==11
 for op,rs in groups.items():
  assert len(rs)==101;times=sorted(x['wall_ns'] for x in rs);micro.append({'variant':label,'n':rs[0]['n'],'operation':op,'samples':101,'p50_ns':times[50],'p95_ns':times[95],'p99_ns':times[99],'worst_ns':times[-1],'allocation_count_median':statistics.median(x['allocations'] for x in rs),'allocated_bytes_median':statistics.median(x['allocated_bytes'] for x in rs),'peak_growth_bytes_max':max(x['peak_growth_bytes'] for x in rs),'entry_bytes':rs[0]['entry_bytes'],'scope':'actual QueueReducer; synthetic source metadata; no native IO; counted allocator overhead included'})
assert len(micro)==88
# Original test identities, not just an aggregate count.
def passing(p):return set(re.findall(r'^test (\S+) \.\.\. ok$',p.read_text(),re.M))
old=passing(prior/'runtime-unit.log');new=passing(e/'runtime-unit.log');assert len(old)==86 and old<=new and len(new)==102
units={'runtime':102,'original_runtime_identities':86}
for name,file,n in [('library','library-tests.log',24),('app','app-tests.log',28),('queue','queue-final-tests.log',22)]:
 assert f'test result: ok. {n} passed; 0 failed' in (e/file).read_text();units[name]=n
assert 'test result: ok. 2 passed; 0 failed' in (e/'queue-final-tests.log').read_text()
remote=load(e/'remote-regression/result.json');assert remote['all_pass'] and remote['completed']==8
oracles={}
for folder in ['local-prepared','local-codecs']:
 p=ROOT/'tests/qualification/fixtures'/folder/'manifest.tsv';rows=[]
 for l in p.read_text().splitlines():
  n,h=l.split('\t')[:2];assert sha(p.parent/n)==h,n;rows.append({'file':n,'sha256':h})
 oracles[folder]={'manifest_sha256':sha(p),'verified':rows}
dump(e/'oracle-hashes.json',oracles)
# Validate source class and real Grant/Commit traces from every actual large run.
authority=[]
for suite in ['final-scale','races-qualified','live-edit']:
 for p in (e/suite).glob('*/owner-events.jsonl'):
  rows=[json.loads(x) for x in p.read_text().splitlines()];assert all(x['source_access_class'] in [None,'BoundLocal'] for x in rows),p
  authority.append({'suite':suite,'case':p.parent.name,'no_legacy_fallback':True,'native_grants':sum(x['event']=='native_grant' for x in rows),'owner_commits':sum(x['event']=='prepared_committed' for x in rows),'stale_results_dropped':sum(x['event']=='stale_successor_dropped' for x in rows)})
limits=['Native performance samples are individual observations; no native p99 claim','Micro quantiles are empirical n=101 with a counting allocator; synthetic source metadata, actual reducer only','Final native measurements include the 432-byte SessionSource caller vector (43.2MB at 100k) and diagnostic PCM capture; neither is subtracted','Source build timer excludes prior LibraryReader SQL selection; full child elapsed and process CPU include it','Legacy full snapshot/Adapter path remains O(N); only owner-derived window queries were qualified','Actual 100k Slint viewport/handoff release/recreate was not run; four original 256-cap AAC desktop controls passed','The historical dev54 corpus catalog was preserved; fresh dev53 root registration/scan created new frozen identities','Root FD/path sampling is richer in final-scale than older runs; 10ms sampling may miss transient peaks','Background CPU, per-operation native allocation counts/copy counts and isolated preparation/cancel latency not certified','No multi-hour/hardware/cold-storage soak certificate; long run is five extra cycles','Large reorder Undo exceeds unchanged 64KiB journal; history stays 256; restored exact warm rights remain explicit retentions','D22 warm/cold and Q0 cold 256 controls use the same resource harness and Slint-enabled binaries; D22 warm is production-like compatibility, not a production migration']
dump(e/'measurements.json',{'suites':suites,'micro':micro,'unit_tests':units,'queue_differential_tests':2,'remote':8,'old_runtime_identities':sorted(old),'authority_checks':authority,'limits':limits})
dump(e/'environment.json',{'date':'2026-11-07','timezone':'Asia/Almaty','platform':platform.platform(),'rustc':subprocess.check_output(['rustc','-Vv'],text=True),'ffmpeg':subprocess.check_output(['ffmpeg','-version'],text=True),'graphify':load(e/'graphify.json'),'ponytail':'No local simplification applied; representation and lookup changes serve measured scaling, not LOC reduction'})
print(json.dumps({'suites':counts,'units':units,'micro_groups':len(micro),'remote':8,'authority_runs':len(authority)}))
