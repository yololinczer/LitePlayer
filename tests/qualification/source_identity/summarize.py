#!/usr/bin/env python3
"""Summarize raw samples without inventing cold-cache or native guarantees."""
import argparse,json,math,statistics,os
from pathlib import Path

def read(p):return [json.loads(s) for s in p.read_text().splitlines()]
def dist(values):
 v=sorted(values);return {'n':len(v),'min':min(v),'p50':statistics.median(v),'p95_nearest_rank':v[math.ceil(.95*len(v))-1],'max':max(v),'p99':None,'p99_reason':'suppressed: fewer than 1000 samples'}
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def main():
 a=argparse.ArgumentParser();a.add_argument('--evidence',type=Path,required=True);e=a.parse_args().evidence.resolve();out={'units':{'latency':'ns','memory':'KiB unless rust_* bytes','sha_bytes':'actual instrumented pread bytes'},'load_at_summary':os.getloadavg(),'perf':[],'native':[],'operations':[],'scale':[],'root_cap_scale':[],'pins':[]}
 for cache in ['warm','advisory_cold']:
    rows=read(e/f'perf-{cache}.jsonl')
    for path in sorted(set(r['path'] for r in rows)):
        s=[r for r in rows if r['path']==path];assert all(r['bytes']==r['size'] for r in s)
        out['perf'].append({'path':path,'file':Path(path).name,'cache':cache,'size':s[0]['size'],'wall':dist([r['wall_ns'] for r in s]),'cpu':dist([r['cpu_ns'] for r in s]),'hash_wall':dist([r['hash_wall_ns'] for r in s]),'hash_cpu':dist([r['hash_cpu_ns'] for r in s]),'all_full_digest':True,'aggregate_proc_read_bytes':s[-1]['after']['io_read_bytes']-s[0]['base']['io_read_bytes'],'peak_observed_rss':max(r['live']['Rss'] for r in s),'peak_observed_pss':max(r['live']['Pss'] for r in s),'rss_hwm':max(r['live']['rss_hwm_kib'] for r in s),'fd_base':s[0]['base']['fd'],'fd_during':max(r['live']['fd'] for r in s),'fd_after':s[-1]['after']['fd']})
 for r in read(e/'operations.jsonl'):
    pass
 rows=read(e/'operations.jsonl')
 for path,op in sorted(set((r['path'],r['operation']) for r in rows)):
    s=[r for r in rows if r['path']==path and r['operation']==op];out['operations'].append({'path':path,'file':Path(path).name,'operation':op,'wall':dist([r['wall_ns'] for r in s]),'cpu':dist([r['cpu_ns'] for r in s]),'all_bytes':sorted(set(r['hash_bytes'] for r in s))})
 for prefix,key in [('scale','scale'),('capabilities','root_cap_scale'),('pins','pins')]:
    for path in sorted(e.glob(prefix+'-*.jsonl')):out[key].extend(read(path))
 rows=read(e/'native-cold/samples.jsonl')
 for item in sorted(set(r['item'] for r in rows)):
    s=[r for r in rows if r['item']==item];out['native'].append({'item':item,'n':len(s),**{k:dist([r[k] for r in s]) for k in ['selected_resolved_ns','pin_ready_ns','admitted_ns','first_pcm_receipt_upper_ns']},'scope':'first accepted PCM receipt upper bound; no independent PCM equality oracle; BoundLocal prepared NOT QUALIFIED'})
 out['cancellation']={'after_cancel':dist([r['after_cancel_ns'] for r in read(e/'cancellation.jsonl')]),'total':dist([r['wall_ns'] for r in read(e/'cancellation.jsonl')]),'hash_bytes':sorted(set(r['bytes'] for r in read(e/'cancellation.jsonl'))),'scope':'cancel at first completed warm pread chunk; not interruptibility of blocked disk I/O'}
 out['concurrent']=[];rows=read(e/'concurrent.jsonl')
 for w in sorted(set(r['workers'] for r in rows)):
    s=[r for r in rows if r['workers']==w];out['concurrent'].append({'workers':w,'file_bytes':sorted(set(r['bytes'] for r in s)),'wall':dist([r['wall_ns'] for r in s]),'cpu':dist([r['cpu_ns'] for r in s])})
 out['alloc_scale']=[r for p in sorted(e.glob('alloc-scale-*.jsonl')) for r in read(p)]
 out['alloc_perf']=[];rows=read(e/'alloc-perf.jsonl')
 for path in sorted(set(r['path'] for r in rows)):
    s=[r for r in rows if r['path']==path];out['alloc_perf'].append({'file':Path(path).name,'n':len(s),'requested_bytes_over_whole_5_sample_batch':s[-1]['after']['rust_total_requested']-s[0]['base']['rust_total_requested'],'alloc_calls_over_batch':s[-1]['after']['rust_calls']-s[0]['base']['rust_calls'],'rust_peak_process':max(r['live']['rust_peak_bytes'] for r in s),'note':'counts Rust global allocator requests, includes observation/JSON overhead; excludes C/SQLite/codec allocations; peak is process cumulative, not isolated per-op peak'})
 table=[]
 for filesystem in ['btrfs','tmpfs']:
    for r in read(e/f'truth-{filesystem}.jsonl'):
        if r['kind']!='truth':continue
        r['filesystem']=filesystem;r['scope']='candidate/authority acceptance and frozen identity at this checkpoint; raw error namespace preserved; public cold-native error compatibility not implemented'
        r['classifications']={}
        for col in ['shared_pin','cold_r1','cold_r2','root_r3']:
            a=r['baseline_pin']['ok'];b=r[col]['ok'];classification='EQUIVALENT' if a==b else ('STRICTER_REJECTION' if a and not b else 'WEAKER_SECURITY')
            if r['scenario'] in ['revoked_cap','wrong_database']:classification='DIFFERENT_SEMANTICS'
            r['classifications'][col]={'versus_pinned_at_checkpoint':classification,'cold_public_native_error_compatibility':'UNPROVEN' if col!='shared_pin' else 'same mechanism'}
        r['root_r3_vs_fresh_authority']='WEAKER_SECURITY' if r['root_r3']['ok'] and not r['fresh_current']['ok'] else 'no extra acceptance observed'
        table.append(r)
 dump(e/'identity-truth-table.json',table);dump(e/'measurement-summary.json',out)
 dump(e/'unqualified.json',[
 {'case':'100k combined A current / B prepared / X delayed auth + revision + replacement + Previous + Undo + late completion','status':'NOT QUALIFIED','reason':'no production cold owner or BoundLocal prepared admission; no model substituted for native proof'},
 {'case':'cold BoundLocal prepared successor, short-track gapless and current+successor timing','status':'NOT QUALIFIED','reason':'existing ApplicationOwner diagnostic PrepareSuccessor explicitly rejects bound targets'},
 {'case':'new 72 public native starts','status':'mechanism only','reason':'accepted PCM receipt, no independent PCM equality oracle; old baseline has independent 68 PCM checks'},
 {'case':'exact original open-file-description after closing its last FD','status':'UNPROVEN / generally cannot reconstruct','reason':'metadata and digest are not a persistent object capability; inode reuse / absent birth time / malicious FS not qualified'},
 {'case':'global cold page cache / production disk and network distributions','status':'NOT QUALIFIED','reason':'owned-fixture POSIX_FADV_DONTNEED only, no drop_caches; btrfs and tmpfs only'},
 {'case':'remote cold renewal/new credential store','status':'NOT IMPLEMENTED','reason':'existing bounded request/entity/refresh authority tested; no new URL-only authority'},
 {'case':'exact cold Undo/Previous and persistent restart restore','status':'DESIGN DECISION REQUIRED','reason':'warm source retains original SessionSource; cold reauthorization changes availability; no deserialization capability construction'},
 {'case':'production source owner / cap / performance regression for a migrated system','status':'NOT QUALIFIED','reason':'production is unchanged; no installation or migration performed'},
 {'case':'continuous root ancestry under concurrent directory renames; hostile FS and post-verification writes','status':'UNPROVEN','reason':'existing traversal uses component FDs, not an atomic immutable filesystem snapshot'},
 {'case':'current Library root anchor is atomically bound to opened root descriptor','status':'NEGATIVE RESULT','reason':'deterministic root-swap checkpoint accepts the same original hardlinked media object through a different root'}])
 baseline=json.loads((e/'baseline-native-pcm/result.json').read_text());execs=json.loads((e/'baseline-native-pcm/executions.json').read_text());pcms=[json.loads(p.read_text()) for p in (e/'baseline-native-pcm').glob('*/pcm-result.json')];assert len(execs)==len(pcms)==68 and all(r['returncode']==0 for r in execs) and all(r['different_frames']==0 and not r['overflow'] for r in pcms)
 assert json.loads((e/'baseline-remote/result.json').read_text())['all_pass'];assert len(read(e/'native-cold/samples.jsonl'))==72
 dump(e/'qualification-summary.json',{'baseline_pcm_cases':68,'pcm_different_frames':0,'baseline_runner_status':baseline['status'],'production_certificate':False,'remote_cases':8,'experimental_native_starts':72,'experimental_previous_undo_cases':5,'truth_scenarios':44,'fault_scenarios':8,'cancellation_samples':30,'library_tests':23,'isolated_negative_tests':2,'D1_SOURCE_IDENTITY':'PASS (audit and observed contract)','D1_COLD_REFERENCE':'PARTIAL (C validates frozen candidate through full existing authorization; availability and atomic-root limitations explicit)','D1_PREVIOUS_UNDO':'DESIGN DECISION REQUIRED','D1_AUTHORIZATION_PERFORMANCE':'PARTIAL','D1_NATIVE_COMPATIBILITY':'PASS only for executed baseline and listed native probes; cold prepared pipeline NOT QUALIFIED','D1_OVERALL':'PARTIAL','D2_READINESS':'NOT_READY','confidence':'MEDIUM: isolated copies and deterministic faults, one Linux host; no migrated owner/gapless qualification'})
 # Root race facts after the deterministic swap: the media inode is the SAME.
 facts=[]
 for f in [e/'runs/truth-btrfs/faults/root_swap_after_anchor']:
    import sqlite3
    conn=sqlite3.connect(f/'lib.db');stored=conn.execute('select anchor from nl_roots').fetchone()[0];conn.close();facts.append({'path':str(f),'stored_original_root_anchor':stored,'original_root_stat':list(os.stat(f/'oldroot')),'replacement_root_stat':list(os.stat(f/'root')),'original_media_stat':list(os.stat(f/'oldroot/sub/a.flac')),'replacement_media_stat':list(os.stat(f/'root/sub/a.flac')),'same_media_inode':os.stat(f/'oldroot/sub/a.flac').st_ino==os.stat(f/'root/sub/a.flac').st_ino,'different_root_inode':os.stat(f/'oldroot').st_ino!=os.stat(f/'root').st_ino})
 dump(e/'root-race-facts.json',facts)
if __name__=='__main__':main()
