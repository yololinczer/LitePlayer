#!/usr/bin/env python3
"""UI1-A2 real Slint callback/key acceptance with an owned profile/audio server."""
import argparse,json,os,shutil,subprocess,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from PIL import Image
from isolated_pipewire import Server
from run_slint_application import desktop_env
from run_ui0_lifecycle import App

def fixtures(path):
    if (path/'complete').exists(): return
    path.mkdir(parents=True,exist_ok=True)
    base=path/'base.flac'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','sine=frequency=330:duration=30:sample_rate=44100','-ac','1',str(base)],check=True)
    music=path/'music';music.mkdir(exist_ok=True)
    rows=[(f'browse-{i:03}',f'Browse song {i:03}',f'Artist {i:03}','Duplicate Album',1,1,'') for i in range(270)]
    rows += [(f'focus-{i:02}',f'Focus track {i:02}','Focus Artist','Focus Album',1 if i<3 else 2,i if i<3 else 1,'2024') for i in range(1,4)]
    rows += [(f'oversized-{i:03}',f'Oversized track {i:03}','Oversized Artist','Oversized Album',1,i,'') for i in range(257)]
    def make(row):
        name,title,artist,album,disc,track,year=row
        args=['ffmpeg','-v','error','-y','-i',str(base),'-c','copy']
        for k,v in dict(title=title,artist=artist,album=album,album_artist=artist,disc=disc,track=track,date=year).items():args+=['-metadata',f'{k}={v}']
        subprocess.run([*args,str(music/(name+'.flac'))],check=True)
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(make,rows))
    (path/'complete').touch()

def run(binary,platform,out,fixture):
    out.mkdir(parents=True,exist_ok=True)
    with Server(out/'server') as server:
        env=desktop_env(server,platform);env['XDG_DATA_HOME']=str(server.runtime/'profile');env['LITEPLAYER_UI_TRACE']='1'
        music=server.runtime/'music';shutil.copytree(fixture/'music',music)
        app=App(binary,env,out/'app',args=('--scan',str(music)))
        original=app.request
        trace=(out/'trace.jsonl').open('w')
        def request(line='snapshot'):
            value=original(line);trace.write(json.dumps(dict(at=time.monotonic(),command=line,result=value),ensure_ascii=False)+'\n');trace.flush();return value
        app.request=request
        def ready(check=lambda s:True):return app.until(lambda s:s['ui_query_versions'][0]==s['search_generation'] and s['ui_query_versions'][1]==s['search_generation'] and check(s),timeout=60)
        def snap(name):
            app.request('screenshot '+str(out/(name+'.rgba')))
            with (out/(name+'.rgba')).open('rb') as f:
                w,h=map(int,f.readline().split());Image.frombytes('RGBA',(w,h),f.read()).save(out/(name+'.png'))
        try:
            ready(lambda s:'READY:' in s['setup_status'] and len(s['rows'])==100)
            # Native search, layout-aware focus and actual native key events.
            app.request('key Ctrl+K')
            for ch in 'Focus track':app.request('key '+('Space' if ch==' ' else ch))
            search=ready(lambda s:len(s['rows'])==3 and s['query']=='Focus track')
            app.request('key Down');selected=app.request()['selected'];chosen=search['rows'][selected]['id']
            point=app.request('row-center lib:1')['geometry']
            app.request(f"pointer press {point['x']} {point['y']}");app.request(f"pointer release {point['x']} {point['y']}")
            assert app.request()['selected']==1
            app.request('key Enter');app.until(lambda s:s['transport']=='Playing');app.request('focus')
            app.request('open-track-album');album=ready(lambda s:s['view'].startswith('Album(') and len(s['rows'])==3)
            assert 'Focus Album' in album['heading'] and '2024' in album['heading']
            snap('album-detail')
            # GUI lifetime preserves detail and authoritative owner/occurrence.
            playing=app.request();app.request('release');app.request('show');restored=ready(lambda s:s['visible'] and s['heading']==album['heading'])
            assert restored['occurrence']==playing['occurrence'] and restored['native_generation']==playing['native_generation']
            app.request('back');back=ready(lambda s:s['query']=='Focus track' and len(s['rows'])==3)
            assert back['rows'][back['selected']]['id']==chosen and back['search_focused']
            app.request('open-track-artist');artist=ready(lambda s:s['view'].startswith('Artist(') and len(s['entities'])==1)
            snap('artist-detail');app.request('release');app.request('show');ready(lambda s:s['view']==artist['view'] and s['ui_library']['entities']==1)
            app.request('key Enter');ready(lambda s:s['view'].startswith('Album(') and len(s['rows'])==3)
            before=app.request();app.request('add-album');added=app.until(lambda s:len(s['queue'])==len(before['queue'])+3 and s['ui_can_undo'])
            assert [r['title'] for r in added['queue'][-3:]]==['Focus track 01','Focus track 02','Focus track 03']
            assert added['occurrence']==before['occurrence'] and added['native_generation']==before['native_generation']
            assert all('Album' in row['origin'] for row in added['waiting_origins'][-3:])
            app.request('undo');undone=app.until(lambda s:len(s['queue'])==len(before['queue']));assert undone['occurrence']==before['occurrence']
            app.request('add-album');added=app.until(lambda s:len(s['queue'])==len(before['queue'])+3)
            snap('album-queued')
            app.request('play-album');played=app.until(lambda s:len(s['queue'])==len(added['queue'])+3 and s['transport']=='Playing' and s['occurrence']!=added['occurrence'])
            app.request('next');app.until(lambda s:s['transport']=='Playing' and s['occurrence']!=played['occurrence'])
            # Missing source must reject whole group without a partial insertion.
            original_file=music/'focus-03.flac';hidden=music/'hidden-file';original_file.rename(hidden)
            count=len(app.request()['queue']);app.request('add-album');failed=app.until(lambda s:'nothing added' in s['application_error'])
            assert len(failed['queue'])==count;hidden.rename(original_file)
            app.request('back');ready(lambda s:s['view']==artist['view']);app.request('back');ready(lambda s:s['query']=='Focus track')
            # More than 250 entities; duplicate titles retain distinct identities.
            for category in ('artists','albums'):
                app.request('browse '+category);page=ready(lambda s:len(s['entities'])==100);seen=[]
                app.request('select 30');app.request('scroll -1040');saved=app.request()
                app.request('key Enter');ready(lambda s:s['view']!=saved['view']);app.request('back');page=ready(lambda s:s['view']==saved['view'] and len(s['entities'])==100)
                assert page['entities'][page['selected']]['view']==saved['entities'][30]['view']
                app.until(lambda s:abs(s['ui_library']['entity_scroll']-saved['ui_library']['entity_scroll'])<1)
                while True:
                    seen.extend(e['view'] for e in page['entities'])
                    if not page['has_next']:break
                    app.request('page next');page=ready(lambda s:s['page_continued'] and s['entities'] and s['entities'][0]['view'] not in seen)
                assert len(seen)>=272 and len(seen)==len(set(seen))
            # Search continuation and Back from page 3.
            app.request('browse tracks');ready(lambda s:len(s['rows'])==100)
            app.request('search Browse');ready(lambda s:len(s['rows'])==100 and s['query']=='Browse')
            app.request('page next');ready(lambda s:s['page_continued'] and s['rows'][0]['title']=='Browse song 100')
            app.request('page next');page=ready(lambda s:s['rows'] and s['rows'][0]['title']=='Browse song 200')
            app.request('select 25');app.request('scroll -560');saved=app.request();app.request('open-track-album');ready(lambda s:s['view'].startswith('Album('));app.request('back');page=ready(lambda s:s['query']=='Browse' and s['rows'] and s['rows'][0]['title']=='Browse song 200')
            assert page['rows'][page['selected']]['id']==saved['rows'][25]['id'] and page['page_continued']
            app.until(lambda s:abs(s['ui_library']['track_scroll']-saved['ui_library']['track_scroll'])<1)
            # An old continuation retained in Back is rejected after rescan.
            app.request('open-track-album');ready(lambda s:s['view'].startswith('Album('));rev=app.request()['library_revision']
            app.request('add-folder '+str(music));ready(lambda s:s['library_revision']>rev and 'READY:' in s['setup_status'])
            app.request('back');stale=ready(lambda s:'Refresh / First page' in s['library_status'] or (s['rows'] and s['rows'][0]['title']=='Browse song 000'))
            if not stale['rows']:
                assert 'StaleRevision' in stale['library_status'];app.request('page first')
            ready(lambda s:s['rows'] and s['rows'][0]['title']=='Browse song 000' and not s['page_continued'])
            # Latest query wins and rescan invalidates the old page safely.
            app.request('search Browse');app.request('search Focus');ready(lambda s:s['query']=='Focus' and len(s['rows'])==3)
            app.request('open-track-album');ready(lambda s:s['view'].startswith('Album('));rev=app.request()['library_revision']
            app.request('add-folder '+str(music));ready(lambda s:s['library_revision']>rev and 'READY:' in s['setup_status'] and len(s['rows'])==3)
            app.request('browse albums');ready(lambda s:len(s['entities'])==100);app.request('search Oversized');ready(lambda s:len(s['entities'])==1);app.request('key Enter');ready(lambda s:len(s['rows'])==100 and 'Oversized Album' in s['heading'])
            count=len(app.request()['queue']);app.request('add-album');rejected=app.until(lambda s:'capacity 256' in s['application_error']);assert len(rejected['queue'])==count
            snap('capacity-rejected')
            (out/'result.json').write_text(json.dumps(dict(platform=platform,status='PASS',corpus_tracks=530,gui='real native Slint window; callbacks plus dispatched key and pointer events'),indent=2)+'\n')
        finally:
            app.close();trace.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--platform',choices=['x11','wayland'],required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--fixtures',type=Path,default=Path('/tmp/liteplayer-ui1-a2-fixtures'));a=p.parse_args();fixtures(a.fixtures);run(a.binary.resolve(),a.platform,a.out.resolve(),a.fixtures)
