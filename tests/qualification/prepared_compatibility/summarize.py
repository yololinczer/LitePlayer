#!/usr/bin/env python3
"""Selected evidence only: behavioral PASS never implies codec/seek qualification."""
from pathlib import Path
import argparse,json,os,re,statistics,subprocess,hashlib,platform

def read(p):return json.loads(p.read_text())
def dump(p,x):p.write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n')
def memory(p):return {k:int(v.split()[0]) for k,v in (s.split(':',1) for s in p.read_text().splitlines() if ':' in s)}
def main():
 a=argparse.ArgumentParser();a.add_argument('--evidence',type=Path,required=True);e=a.parse_args().evidence.resolve();root=Path(__file__).resolve().parents[3]
 def cases(suite):
  rows=[]
  for p in sorted((e/suite).glob('*/execution.json')):
   v=read(p);log=(p.parent/'native.txt').read_text();assert v['returncode']==0 and 'running 1 test' in log and '1 passed; 0 failed' in log,(suite,p)
   row={'case':v['case'],'execution':str(p.relative_to(e)),'binary_sha256':v['binary_sha256'],'elapsed_s':v['elapsed_s'],'behavioral_tests':1}
   for f in ['pcm-result.json','compatibility.json','slint-result.json','desktop-result.json','authority.json','hash-cancellation.json','seek-control.json','window-control.json']:
    if (p.parent/f).exists():row[f.removesuffix('.json')]=read(p.parent/f)
   snapshot=p.parent/'prepared.txt'
   if snapshot.exists():
    text=snapshot.read_text();metrics={}
    for field in ['hard_estimate','predicted_cre','inspection_bytes','inspection_atoms','candidate_input_opens','rust_live_bytes','allocator_in_use']:
     hit=re.search(r'\b'+field+r': (\d+)',text)
     if hit:metrics[field]=int(hit[1])
    hit=re.search(r'timings_ns: \[([^\]]+)\]',text,re.S)
    if hit:metrics['timings_ns']=list(map(int,re.findall(r'\d+',hit[1])))
    row['native_preparation_metrics']=metrics
   rows.append(row)
  return rows
 suites={s:cases(s) for s in ['codec-matrix-qualified','seek-controls-qualified','original-seek-controls','slint-qualified','desktop-measured','desktop-window-control','authority-final','hash-cancellation-qualified','late-mp3-races','protocol-negatives','d2-regression','pcm-regression','d2-resource-control','d21-resource-control']}
 expected=[8,18,6,4,4,1,1,1,2,12,43,68,2,2];assert list(map(len,suites.values()))==expected
 remote=read(e/'remote-regression/result.json');assert remote['all_pass'] and remote['completed']==8
 tests={}
 for name,path,count in [('runtime','runtime-unit.log',86),('library','library-tests.jsonl',24),('app','app-tests.jsonl',28),('ffmpeg_seek','ffmpeg-seek-tests.jsonl',3)]:
  text=(e/path).read_text();match=re.search(r'test result: ok\. (\d+) passed; 0 failed',text);assert match and int(match[1])==count;tests[name]={'passed':count,'log':path}
 resources=[]
 for suite in ['d2-resource-control','d21-resource-control']:
  for case in suites[suite]:
   d=e/Path(case['execution']).parent;states=[json.loads(s) for s in (d/'resources.jsonl').read_text().splitlines()];samples=[json.loads(s) for s in (d/'process-samples.jsonl').read_text().splitlines()]
   for s in states:s.update({k.lower()+'_kib':v for k,v in memory(d/f'memory-{s["phase"]}.txt').items() if k in ['Rss','Pss']})
   resources.append({'suite':suite,'case':case['case'],'states':states,'sampled_peak_rss_kib':max(x['rss_kib'] for x in samples),'sampled_peak_pss_kib':max(x['pss_kib'] for x in samples),'sampled_peak_media_fd':max(x['media_fd'] for x in samples),'cpu_s':(samples[-1]['cpu_ticks']-samples[0]['cpu_ticks'])/os.sysconf('SC_CLK_TCK'),'elapsed_s':case['elapsed_s']})
 ui=[]
 for suite,file in [('slint-qualified','ui-lifecycle.tsv'),('desktop-measured','desktop-lifecycle.tsv')]:
  for case in suites[suite]:
   d=e/Path(case['execution']).parent;times={}
   for line in (d/file).read_text().splitlines():
    f=line.split('\t')
    if len(f)==2 and f[1].isdigit():times.setdefault(f[0],[]).append(int(f[1]))
   memories={p.stem:memory(p) for p in d.glob('memory-*.txt')};samples=[json.loads(s) for s in (d/'process-samples.jsonl').read_text().splitlines()]
   intervals=[];group=[]
   stop_hidden=False
   for sample in samples+[{'phase':'end'}]:
    if sample.get('phase') in ['ui-restoring','desktop-restored']:stop_hidden=True
    hidden_phases=['ui-released','ui-hidden']+(['desktop-armed'] if case['case']=='ui-auth-hide' else [])
    if not stop_hidden and sample.get('phase') in hidden_phases:group.append(sample)
    elif group:
     if len(group)>1:intervals.append({'phase':group[0]['phase'],'sampled_wall_s':(group[-1]['t_ns']-group[0]['t_ns'])/1e9,'cpu_s':(group[-1]['cpu_ticks']-group[0]['cpu_ticks'])/os.sysconf('SC_CLK_TCK'),'max_rss_kib':max(v['rss_kib'] for v in group),'max_pss_kib':max(v['pss_kib'] for v in group)})
     group=[]
   ui.append({'hidden_intervals':intervals,'suite':suite,'case':case['case'],'durations_ns':times,'rss_pss_kib':{k:{x:m[x] for x in ['Rss','Pss']} for k,m in memories.items()},'cpu_s':(samples[-1]['cpu_ticks']-samples[0]['cpu_ticks'])/os.sysconf('SC_CLK_TCK'),'pcm':case['pcm-result']})
 # Compare declared current-source tails, excluding pre-seek prefix and declared AAC successor.
 tails=[]
 for sample in [0,9600,28800,52800,53248,57599]:
  origin=(e/'original-seek-controls'/f'original-warm-{sample}'/'accepted.f32le').read_bytes();remain=(57600-sample)*8;origin=origin[-remain:];row={'target_sample':sample,'original_current_tail_frames':len(origin)//8}
  for mode in ['warm','cold','prepared']:
   data=(e/'seek-controls-qualified'/f'seek-{mode}-{sample}'/'accepted.f32le').read_bytes();end=len(data)-(19200*8 if mode=='prepared' else 0);row[mode+'_current_tail_byte_exact_to_original']=data[end-remain:end]==origin
  assert all(row[k] for k in row if k.endswith('_current_tail_byte_exact_to_original'));tails.append(row)
 dump(e/'aac-source-tail-comparison.json',tails)
 result={'suites':suites,'ordinary_unit_tests':tests,'remote':{'passed':8,'record':'remote-regression/result.json'},'resources':resources,'ui_measurements':ui,'seek_decoder_controls':read(e/'aac-probe-v2/comparisons.json'),'cli_control':read(e/'independent-cli-normalized/comparison.json'),'aac_tail_controls':tails,'measurement_limits':['10ms sampling can miss short peaks','UI snapshots/trace orchestration affect CPU and memory','Resource controls run sequentially; ordinary regression cases may overlap controlled processes','No hardware route latency or acoustic gap claim','No prepared FLAC/MP3 resource/performance qualification','No cold-disk or multi-hour soak certificate']}
 dump(e/'measurements.json',result)
 dump(e/'environment.json',{'date':'2026-11-06','timezone':'Asia/Almaty','platform':platform.platform(),'rustc':subprocess.check_output(['rustc','-Vv'],text=True),'cargo':subprocess.check_output(['cargo','-V'],text=True),'ffmpeg':subprocess.check_output(['ffmpeg','-version'],text=True),'actual_desktop_backend':'X11 winit/software; WAYLAND_DISPLAY removed, DISPLAY=:0','graphify':read(e/'graphify.json')})
 print(json.dumps({'codec_matrix':8,'actual_desktop_scenarios':4,'d2_regression':43,'pcm_regression':68,'remote':8,'unit_tests':tests}))
if __name__=='__main__':main()
