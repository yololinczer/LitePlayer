#!/usr/bin/env python3
"""Summarize measured processes; never turn unsupported/failed PCM into PASS."""
import argparse,json,re,statistics,os,subprocess,platform,hashlib,shutil
from pathlib import Path
def read(p):return json.loads(p.read_text())
def dump(p,v):p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def memory(p):return {k:int(v.split()[0]) for k,v in (l.split(':',1) for l in p.read_text().splitlines() if ':' in l)}
def quantiles(v):
    v=sorted(v)
    return {'count':len(v),'min':v[0],'p50':statistics.median(v),'p95':v[min(len(v)-1,int(.95*len(v)))],'max':v[-1]} if v else None
def main():
    p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();r=Path(__file__).resolve().parents[3]
    suites=['final-native','final-native-completion','boundary-and-retention-qualified']
    native={}
    for suite in suites:
        for case in (e/suite).glob('*/execution.json'):
            item=read(case)
            if item['returncode']==0:
                name=item['case'];row={'case':name,'status':'PASS_TEST','directory':str(case.parent.relative_to(e)),'binary_sha256':item['binary_sha256']}
                for fn in ['pcm-result.json','latency.json','index-metrics.json']:
                    if (case.parent/fn).exists():row[fn.removesuffix('.json')]=read(case.parent/fn)
                if name in ['flac-prepared','flac-mp3-prepared','mp3-prepared']:row['prepared_qualification']='NOT_QUALIFIED: observed PreparedLayoutUnsupported'
                native[name]=row
    resources=[]
    for suite in ['original-baseline-resources','final-resources']:
        for case in sorted((e/suite).glob('*/execution.json')):
            execution=read(case);assert execution['returncode']==0
            d=case.parent;rows=[json.loads(l) for l in (d/'resources.jsonl').read_text().splitlines()]
            for row in rows:
                m=d/f'memory-{row["phase"]}.txt'
                if m.exists():row['rss_kib']=memory(m)['Rss'];row['pss_kib']=memory(m)['Pss']
                snap=d/f'snapshot-{row["phase"]}.txt'
                if snap.exists():
                    for field in ['rust_live_bytes','allocator_in_use']:
                        match=re.search(r'\b'+field+r': (\d+)',snap.read_text())
                        if match:row[field]=int(match[1])
            samples=[json.loads(s) for s in (d/'process-samples.jsonl').read_text().splitlines()]
            resources.append({'suite':suite,'case':execution['case'],'states':rows,'sampled_peak_media_fd':max((s['media_fd'] for s in samples),default=None),'sampled_peak_rss_kib':max((s['rss_kib'] for s in samples),default=None),'sampled_peak_pss_kib':max((s['pss_kib'] for s in samples),default=None),'cpu_s':(samples[-1]['cpu_ticks']-samples[0]['cpu_ticks'])/os.sysconf('SC_CLK_TCK') if samples else None,'transitions':read(d/'transitions.json') if (d/'transitions.json').exists() else None,'cleanup':read(d/'cleanup.json') if (d/'cleanup.json').exists() else None})
    scale=[]
    for suite in ['final-scale','scale-retention-measured']:
        for case in (e/suite).glob('*/context.json'):
            row=read(case);row['case']=case.parent.name;row['directory']=str(case.parent.relative_to(e));row['undo']=read(case.parent/'undo.json')
            for phase in ['table','native-with-table','undo-only']:
                if (case.parent/f'memory-{phase}.txt').exists():row['memory-'+phase]=memory(case.parent/f'memory-{phase}.txt')
            scale=[x for x in scale if x['case']!=row['case']];scale.append(row)
    timings=[]
    for suite in suites:
        for file in (e/suite).glob('*/owner-events.authorization.tsv'):
            for line in file.read_text().splitlines():
                values=dict((k,int(v)) for k,v in re.findall(r'(wall_ns|cpu_ns|bytes)=(\d+)',line))
                if len(values)==3:timings.append({'case':file.parent.name,**values,'cancelled':'cancelled=true' in line,'successful':'ok=true' in line})
    traces=0;trace_fields=None
    for suite in suites:
        for file in (e/suite).glob('*/owner-events.jsonl'):
            events=[json.loads(l) for l in file.read_text().splitlines()]
            assert [v['event_id'] for v in events]==sorted(set(v['event_id'] for v in events))
            assert all(v['source_access_class'] in [None,'BoundLocal'] for v in events),file
            traces+=len(events);trace_fields=sorted(events[0]) if events else trace_fields
    aac=read(e/'final-aac-seek-failure/seek-near-eof/pcm-result.json');assert aac['different_frames']>0
    aac_baseline=read(e/'original-aac-seek-control/warm-aac-seek/seek-control.json')
    assert aac_baseline['actual_frames']==aac_baseline['expected_frames']
    assert aac_baseline['different_frames']==aac['different_frames']==2044
    dump(e/'measurements.json',{'native_cases':list(sorted(native.values(),key=lambda v:v['case'])),'resources':resources,'scale':sorted(scale,key=lambda v:v['case']),'authorization_samples':timings,'authorization_wall_ns':quantiles([v['wall_ns'] for v in timings if not v['cancelled'] and v['successful']]),'authorization_cpu_ns':quantiles([v['cpu_ns'] for v in timings if not v['cancelled'] and v['successful']]),'raw_owner_events':traces,'raw_trace_fields':trace_fields,'aac_seek_failed_oracle':aac,'aac_seek_original_warm_control':aac_baseline,'measurement_limits':['10ms external FD/RSS/PSS sampling can miss transient peaks','CPU includes diagnostic/fixture orchestration unless worker CPU explicitly named','Runs overlap other controlled processes; wall-time values are observations, not uncontended performance certification','Original baseline and D2 both use private accepted-PCM trace allocations','No hardware latency or cold-disk throughput certificate']})
    # Copy the exact remote execution evidence into the D2 bundle.
    remote_root=r/'reports/rust_core_migration_gate_review/rcg01/runs/nui02d2-final-remote'
    remote=next(remote_root.glob('*/result.json'));remote_result=read(remote);assert remote_result['all_pass'] and remote_result['completed']==8
    shutil.copytree(remote.parent,e/'final-remote',dirs_exist_ok=True)
    dump(e/'environment.json',{'client_date':'2026-11-06','timezone':'Asia/Almaty','platform':platform.platform(),'rustc':subprocess.check_output(['rustc','-Vv'],text=True),'cargo':subprocess.check_output(['cargo','-V'],text=True),'linked_final_native':subprocess.check_output(['ldd',str(e/'final-qualified-runtime-tests')],text=True),'graphify':read(e/'graphify.json')})
    dump(e/'unqualified.json',{
        'prepared_flac_mp3':'Actual existing CRE rejects these target layouts; no parser/profile bypass permitted.',
        'aac_seek_sample_exact':aac,
        'aac_seek_original_warm_control':aac_baseline,
        'actual_slint_release_during_prepared_handoff':'Actual Slint/Adapter release is tested on ordinary pinned playback; private native prepared handoff uses subscriber release. Combined live Slint+prepared authority is not qualified.',
        'native_100k':'NOT_QUALIFIED: source contexts 1k/10k/100k; actual authoritative queue remains <=256. Scale harness admits one occurrence and proves Undo detachment/bind.',
        'authorization_performance':'Warm-cache small fixtures measured. Long FLAC, advisory-cold/slow disk and concurrent-current+successor authorization throughput not certified; concurrency deliberately capped at one.',
        'latency_edges':'Worker wall/CPU/bytes, native preparation counters/timings and first-PCM receipt upper bound recorded. Full selected/start/ready/commit/hardware-latency chain not certified.',
        'longrun':'Finite 200 manual transitions +10 natural EOF; no claim of multi-hour soak or sample-by-sample long-run oracle.',
        'warm_undo':'Exact pins retained in journal AND after restore until occurrence removal/shutdown; a constant 4-FD bound with arbitrary warm restorations is false.',
        'product_policy':'Cold admission, R1/R2, Cold Previous/Undo availability and hot-retention policies remain product decisions for D3.'})
    print(json.dumps({'new_native_successful_tests':len(native),'resource_cases':len(resources),'scale_cases':len(scale),'raw_owner_events':traces,'remote':8}))
if __name__=='__main__':main()
