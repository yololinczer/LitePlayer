#!/usr/bin/env python3
import argparse,json,statistics,math,hashlib
from pathlib import Path

def read(p):return [json.loads(l) for l in p.read_text().splitlines()]
def stat(v):
 v=sorted(v);return {'n':len(v),'p50':statistics.median(v),'p95':v[math.ceil(.95*len(v))-1] if len(v)>=20 else None,'min':v[0],'max':v[-1]}
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();timing=[];allocation=[];profiles=[]
 for prefix,out in [('timing-',timing),('alloc-',allocation),('profile-',profiles)]:
    for file in sorted(e.glob(prefix+'*.jsonl')):
        # Exclude drafts and count snapshots outside the completed full matrix.
        if prefix=='alloc-' and len(file.stem.split('-'))!=4:continue
        for r in read(file):
            if r.get('kind')!='benchmark':continue
            x={'artifact':file.name,'mode':r['mode'],'route':r['route'],'n':r['n'],'unique':r['unique_requested'],'verified_sources':r['verified_sources'],'end_to_end_ms':r['end_to_end_ns']/1e6,'select_ms':r['selection']['library_select_total_ns']/1e6,'sql_ms':r['selection']['resolve_sql_ns']/1e6,'candidate_materialization_ms':r['selection']['candidate_materialization_ns']/1e6,'other_selection_ms':r['selection']['other_selection_ns']/1e6,'input_identity_seal_ms':r['input_identity_seal_ns']/1e6,'pure_build_ms':sum(r['phases'].values())/1e6,'pre_resolved_ms':r['build_pre_resolved_ns']/1e6,'phase_ms':{k:v/1e6 for k,v in r['phases'].items()},'verify_all_ms':r['verify_all_original_sources_and_entries_ns']/1e6,'rss_delta_kib':r['retained']['Rss']-r['before']['Rss'],'pss_delta_kib':r['retained']['Pss']-r['before']['Pss'],'after_drop_rss_delta_kib':r['after_drop']['Rss']-r['before']['Rss'],'fd_delta':r['retained']['fd']-r['before']['fd'],'table':r['table'],'lookup_ns':stat(r['lookup_ns_per_op']),'reconstruct_ns':stat(r['reconstruct_ns']),'verify_single_identity_ns':stat(r['verify_identity_ns'])}
            assert x['fd_delta']==0;assert x['verified_sources']==x['unique'];assert r['after_drop']['fd']==r['before']['fd']
            if r['countalloc']:
                x['rust_live_delta']=r['retained']['rust_live']-r['before']['rust_live'];x['rust_peak_over_baseline']=r['retained']['rust_peak']-r['before']['rust_live'];x['rust_allocation_calls']=r['retained']['rust_calls']-r['before']['rust_calls'];x['rust_requested_total']=r['retained']['rust_requested']-r['before']['rust_requested'];x['rust_malloc_usable_delta']=r['retained']['rust_malloc_usable']-r['before']['rust_malloc_usable'];x['rust_live_after_drop_delta']=r['after_drop']['rust_live']-r['before']['rust_live']
            out.append(x)
 assert len(timing)==45 and len(allocation)==45 and len(profiles)==12,(len(timing),len(allocation),len(profiles))
 repeats={}
 for m in ['a','b','c']:
    rows=[read(e/f'timing-{m}-100000-distinct_capped.jsonl')[0]]+[read(p)[0] for p in sorted(e.glob(f'repeat-{m}-100000-*.jsonl'))];repeats[m]={'n':len(rows),'rss_delta_mib':stat([(r['retained']['Rss']-r['before']['Rss'])/1024 for r in rows]),'build_ms':stat([sum(r['phases'].values())/1e6 for r in rows]),'end_to_end_ms':stat([r['end_to_end_ns']/1e6 for r in rows]),'selection_ms':stat([r['selection']['library_select_total_ns']/1e6 for r in rows])}
 resolved=[]
 for m in ['a','b','c']:
    r=read(e/f'resolved-{m}-100000.jsonl')[0];resolved.append({'mode':r['mode'],'pre_resolved_build_ms':r['build_pre_resolved_ns']/1e6,'phase_ms':{k:v/1e6 for k,v in r['phases'].items()},'input_selection_ms':r['selection']['library_select_total_ns']/1e6,'selected_inputs_rss':r['selected_inputs']['Rss'],'retained_rss':r['retained']['Rss'],'verify_all_ms':r['verify_all_original_sources_and_entries_ns']/1e6})
 rebuild={}
 for m in ['a','b','c']:
    rows=read(e/f'rebuild-{m}.jsonl');cycles=[r for r in rows if r['kind']=='rebuild'];assert len(cycles)==8;after=[r['after_release']['rust_live'] for r in cycles];rebuild[m]={'cycles':8,'live_after_release':after,'range_after_release':max(after)-min(after),'after_release_rss':[r['after_release']['Rss'] for r in cycles],'two_generations_rust':[r['two_generations']['rust_live'] for r in cycles],'final_drop':rows[-1],'scope':'100k fixed input pool retained separately; clone 80k + removed/readded same real 20k; new namespace each cycle; old snapshot Weak gone after release; allocator RSS may remain'}
 optimization=[]
 for p in [e/'pre-local-simplification/alloc-c-resolved.jsonl',e/'post-local-simplification-alloc-c.jsonl']:
    r=read(p)[0];optimization.append({'artifact':str(p.relative_to(e)),'build_ms':r['build_pre_resolved_ns']/1e6,'calls_including_same_real_selection':r['retained']['rust_calls']-r['before']['rust_calls'],'retained_rust':r['retained']['rust_live']-r['before']['rust_live']})
 base=next(r for r in allocation if r['mode']=='Baseline' and r['n']==100000 and r['unique']==100000);arena=next(r for r in allocation if r['mode']=='Arena' and r['n']==100000 and r['unique']==100000);reduction=1-arena['rust_live_delta']/base['rust_live_delta']
 exact=[]
 for tag in ['timing','alloc']:
    for p in sorted(e.glob('exact-'+tag+'-*.jsonl')):
        r=read(p)[0];x={'artifact':p.name,'tag':tag,'n':r['n'],'unique':r['unique'],'rss_delta_kib':r['retained']['Rss']-r['before']['Rss'],'pss_delta_kib':r['retained']['Pss']-r['before']['Pss'],'select_ms':r['selection']['library_select_total_ns']/1e6,'source_construct_ms':r['source_construct_ns']/1e6,'entries_ms':r['entries_ns']/1e6,'end_to_end_ms':r['end_to_end_ns']/1e6,'lookup_ns':stat(r['lookup_ns']),'reconstruct_ns':stat(r['reconstruct_ns']),'table':r['table']}
        if r['countalloc']:x.update({'rust_live_delta':r['retained']['rust_live']-r['before']['rust_live'],'rust_peak_over_baseline':r['retained']['rust_peak']-r['before']['rust_live'],'rust_allocation_calls':r['retained']['rust_calls']-r['before']['rust_calls'],'rust_malloc_usable_delta':r['retained']['rust_malloc_usable']-r['before']['rust_malloc_usable']})
        assert r['retained']['fd']==r['before']['fd']==r['after_drop']['fd'];exact.append(x)
 assert len(exact)==30,len(exact)
 legacy=[read(e/'exact-timing-100000-distinct_capped.jsonl')[0]]+[read(p)[0] for p in sorted(e.glob('exact-repeat-*.jsonl'))]
 exact_repeated={'rss_mib':stat([(r['retained']['Rss']-r['before']['Rss'])/1024 for r in legacy]),'source_build_ms':stat([r['source_construct_ns']/1e6 for r in legacy]),'end_to_end_ms':stat([r['end_to_end_ns']/1e6 for r in legacy])}
 exact_base=next(r for r in exact if r['tag']=='alloc' and r['n']==100000 and r['unique']==100000)
 reduction=1-arena['rust_live_delta']/exact_base['rust_live_delta']
 result={'exact_baseline':exact,'exact_baseline_repeated':exact_repeated,'exact_baseline_resolved':read(e/'exact-resolved.jsonl')[0],'normalized_arc_control_note':'Unified Baseline mode stores same ColdLocal objects but uses scoped numeric occurrence references; exact D1 Arc-per-occurrence/growing-source-Vec control is primary A. Both retained, no convenient result discarded.','layout':read(e/'layout.jsonl')[0],'cardinality':{p.stem:read(p)[0] for p in e.glob('cardinality-*.jsonl')},'timing':timing,'allocation':allocation,'profiles':profiles,'repeated_main':repeats,'pre_resolved':resolved,'rebuild':rebuild,'local_simplification':optimization,'requested_live_reduction_fraction':reduction,'p99':'not estimated','confidence':'MEDIUM; same Linux host; four main construction samples, hot-key lookup1000 samples; no compact native owner integration'}
 dump(e/'comparison.json',result)
 exe=json.loads((e/'native-pcm/executions.json').read_text());pcms=[json.loads(p.read_text()) for p in (e/'native-pcm').glob('*/pcm-result.json')];assert len(exe)==len(pcms)==68;assert all(r['returncode']==0 for r in exe);assert all(r['different_frames']==0 and not r['overflow'] for r in pcms);nativehash=hashlib.sha256((e/'baseline-runtime-tests').read_bytes()).hexdigest();assert all(r['binary_sha256']==nativehash for r in exe);assert json.loads((e/'remote/result.json').read_text())['all_pass'];assert len(json.loads((e/'previous-undo/results.json').read_text()))==5
 for p in ['contracts.jsonl','mutations.jsonl','async.jsonl','equal-bytes.jsonl']:
    r=read(e/p)[0];assert r['status']=='PASS',p
 for p in e.glob('contracts-*.jsonl'):assert read(p)[0]['status']=='PASS'
 assert '24 passed; 0 failed' in (e/'library-security.log').read_text()
 statuses={'D1_2_MEMORY_ATTRIBUTION':'PASS','D1_2_FROZEN_IDENTITY':'PASS','D1_2_SOURCEKEY_SAFETY':'PASS','D1_2_SECURITY':'PASS (BoundLocal index scope; legacy/remote rejected by compact constructor)','D1_2_SCALE':'PASS','D1_2_AUTHORIZATION_INTEGRATION':'PASS (isolated B/C adapters only)','D1_2_NATIVE':'BASELINE_PASS; compact prepared pipeline NOT_QUALIFIED','D1_2_PRESERVATION':'PENDING_FINAL_HASH_CHECK','D1_2_OVERALL':'PENDING_FINAL_HASH_CHECK','RECOMMENDATION':'ARENA_COLUMNAR (dense AoS with shared byte arena; no SoA/bit compression)','CONFIDENCE':'MEDIUM','NUI_02D2_READINESS':'READY_WITH_DECISIONS (source-index invariants only; D1 product decisions and native prepared qualification unresolved)'}
 dump(e/'status-provisional.json',statuses)
 dump(e/'unqualified.json',[
 {'case':'compact source index inside production owner / prepared native handoff','status':'NOT_QUALIFIED','reason':'no production migration or new native path; baseline68 only'},
 {'case':'warm Previous/Undo source-lease eviction semantics','status':'DESIGN DECISION REQUIRED','reason':'index does not decide when pinned leases may close; full-generation retention by Undo would violate expected small budget'},
 {'case':'compact Remote/Legacy source records','status':'NOT_QUALIFIED','reason':'BoundLocal-only snapshot constructor rejects both; existing remote8 and class guards tested'},
 {'case':'durable cross-process SourceKey / frozen database schema/recovery','status':'NOT_IMPLEMENTED','reason':'optional D rejected; process-scoped keys, immutable Arc generations only'},
 {'case':'1M independent source identities','status':'NOT_TESTED','reason':'1M occurrences capped at100k real unique source files, explicitly labeled'},
 {'case':'very many roots or arena over4GiB','status':'NOT_TESTED at scale','reason':'capacity errors checked without huge allocations; real root profiles1 and16'},
 {'case':'universal filesystem identity/FD-free exact warm equivalence','status':'NOT_QUALIFIED','reason':'original D1 availability/identity limits remain; D1.1 root guard preserved'},
 {'case':'worst-case adversarial hash-collision build time','status':'NOT_QUALIFIED performance','reason':'correct full equality tested under forced collisions, worst-case chain construction quadratic; ordinary-key lookup O(1)'},
 {'case':'pre-resolved construction target faster than baseline','status':'NOT_MET','reason':'interning/dedup costs exceed simple Arc wrapping; memory/allocation win measured separately'},
 {'case':'<=15MiB stretch target for100k distinct','status':'NOT_MET','reason':'literal source row184 alone17.55MiB plus2.29MiB occurrences before paths; further derived/compressed fields not introduced'}])
 print('comparison complete; requested-live reduction',round(reduction*100,2),'percent')
if __name__=='__main__':main()
