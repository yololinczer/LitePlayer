#!/usr/bin/env python3
"""RCG-07 same-host resource/search/keyboard/SQLite and renderer measurements."""
import argparse,json,os,shutil,sqlite3,time
from pathlib import Path
from run_slint_application import Product, REPORT, ROOT, Server, desktop_env, write

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--binary',type=Path,required=True);ap.add_argument('--label',required=True);ap.add_argument('--platform',choices=['x11','wayland'],default='x11');a=ap.parse_args()
 out=REPORT/a.label;out.mkdir(parents=True,exist_ok=False)
 source=ROOT/'reports/rust_core/rcg06-native-library/corpora/native-100000.db'
 with Server(out/'server') as server:
  db=server.runtime/'large.db'
  with sqlite3.connect(f'file:{source}?mode=ro',uri=True) as original,sqlite3.connect(db) as copy:original.backup(copy)
  with sqlite3.connect(db) as c:
   count=c.execute('select count(*) from nl_items').fetchone()[0]
   title,artist=c.execute("select i.raw_title,a.name from nl_items i join nl_artists a on a.id=i.effective_artist where length(i.raw_title) between 1 and 200 and length(a.name) between 1 and 100 order by i.id limit 1").fetchone()
   c.execute('pragma journal_mode=delete')
  assert count==100000
  env=desktop_env(server,a.platform)
  head=Product(a.binary,env,out/'headless',db,['--headless'])
  try:head.resource('native-headless-idle',30)
  finally:assert head.close()==0
  p=Product(a.binary,env,out/'large-ui',db)
  try:
   p.until(lambda s:s['model_rows']==100 and len(s['rows'])==100)
   first_ready=time.monotonic_ns();s=p.request()
   p.metrics.append(dict(metric='launch_to_interactive_upper_bound_ns',ns=int((time.monotonic()-p.started)*1e9),cache='fresh process; OS cache warm/uncontrolled'))
   assert p.request('frame')['raster_size'] is not None
   p.metrics.append(dict(metric='launch_to_useful_raster_snapshot_upper_bound_ns',ns=int((time.monotonic()-p.started)*1e9)))
   if s['rendering_observed']:
    p.until(lambda s:s['frame_count']>0)
    p.metrics.append(dict(metric='launch_to_observed_frame_upper_bound_ns',ns=int((time.monotonic()-p.started)*1e9)))
   p.resource('visible-100k',30)
   # 1000 actual native records traversed in 100-row pages; no full collection model.
   ids=set()
   for page in range(10):
    s=p.request();assert s['model_rows']<=100 and len(s['rows'])<=100;ids.update(r['id'] for r in s['rows'])
    old=s['search_generation'];p.request('page next');p.until(lambda s:s['search_generation']>old and s['model_rows']==100)
   assert len(ids)==1000
   for _ in range(20):
    s=p.search(title);assert s['rows'][0]['title']==title
   compound=artist+' '+title
   for _ in range(10):
    s=p.search(compound);assert any(r['title']==title for r in s['rows'])
   broad=title.split()[0]
   for _ in range(10):p.search(broad)
   p.resource('search-100k',20)
   p.request('key Escape');p.until(lambda s:s['query']=='' and s['model_rows']==100)
   for i in range(80):
    before=p.request()['frame_count'];at=time.monotonic_ns();p.request('key Down')
    observed=p.request()['rendering_observed']
    if observed:p.until(lambda s:s['frame_count']>before)
    else:assert p.request('frame')['raster_size'] is not None
    p.metrics.append(dict(metric='keyboard_scroll_to_frame_upper_bound_ns' if observed else 'keyboard_scroll_to_raster_snapshot_upper_bound_ns',iteration=i,ns=time.monotonic_ns()-at))
   # Force read-side busy on this private rollback-journal fixture, then retry.
   with sqlite3.connect(db,timeout=.1) as locked:
    locked.execute('begin exclusive')
    p.request('search '+broad)
    p.until(lambda s:'Busy' in s['library_status'])
    assert p.request()['model_rows']==0
    locked.rollback()
   s=p.search(title);assert s['rows'][0]['title']==title
   # Invalid query must stay visible as an error and cannot play an earlier result.
   p.request('search '+('x'*513));time.sleep(.1);s=p.request()
   assert s['model_rows']==0 and '512' in s['application_error']
   p.request('play');time.sleep(.05);assert p.request()['transport']=='Closed'
   p.search(title)
   p.request('hide');p.resource('hidden-100k',20)
   p.request('release');p.resource('released-100k',20)
   p.request('show');p.until(lambda s:s['model_rows']==1)
   p.request('screenshot '+str(out/'large-screenshot.rgba'))
   from PIL import Image
   with (out/'large-screenshot.rgba').open('rb') as f:w,h=map(int,f.readline().split());Image.frombytes('RGBA',(w,h),f.read()).save(out/'large-screenshot.png')
   write(out/'results.json',dict(status='PASS',native_count=count,unique_native_records_paged=len(ids),max_model_rows=100,queries={'exact':title,'compound':compound,'broad':broad},sqlite_busy='PASS',invalid_query='PASS',platform=a.platform))
  finally:assert p.close()==0
 print(a.label,'PASS',flush=True)
if __name__=='__main__':main()
