#!/usr/bin/env python3
"""Owned deterministic, asymmetric PCM; FFmpeg CLI is independent orchestration."""
import hashlib,json,math,shutil,struct,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[4]
OUT=Path(__file__).resolve().parent
commands=[]; rows=[]
def run(args):
    command=['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,args)]
    commands.append(command);subprocess.run(command,check=True)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
for rate in (44100,48000):
 for bits in (16,24):
  for channels,n,label in [(2,rate*36//100,'stereo'),(1,rate*36//100,'mono'),(2,64,'short')]:
   name=f'{bits}-{rate}-{label}'; raw=OUT/f'{name}.s{bits}le'
   data=bytearray()
   for i in range(n):
    for c in range(channels):
     x=((i*1664525+c*1013904223+73129)^(i*i*31+c*27449))&0xffffffff
     v=int((0.16*math.sin((i+1)*(0.053+c*.021)+i*i*0.000017)+((x>>8)/16777216-.5)*.21)*(1<<(bits-1)))
     if bits==24 and i%113==0:v=[-8388608,8388607,-1,1][(i//113+c)%4]
     data.extend(v.to_bytes(bits//8,'little',signed=True))
   raw.write_bytes(data)
   inp=['-f',f's{bits}le','-ar',rate,'-ac',channels,'-i',raw]
   flac=OUT/f'{name}.flac';run([*inp,'-c:a','flac','-compression_level',5,flac])
   decoded=OUT/f'{name}.decoded.s{bits}le';run(['-i',flac,'-f',f's{bits}le',decoded]);assert decoded.read_bytes()==data
   decoded.unlink()
   row={'file':flac.name,'codec':'flac','rate':rate,'channels':channels,'bits':bits,'source_samples':n,'raw':raw.name,'raw_sha256':sha(raw),'source_pcm_exact':True};rows.append(row)
   if bits==16:
    for mode in ('cbr','vbr') if label=='stereo' else ('vbr',):
     mp3=OUT/f'{mode}-{rate}-{label}.mp3';run([*inp,'-c:a','libmp3lame',*(['-b:a','128k'] if mode=='cbr' else ['-q:a', '3']),'-metadata','title=RCG03 deterministic ID3',mp3])
     rows.append({'file':mp3.name,'codec':'mp3','mode':mode,'rate':rate,'channels':channels,'source_samples':n,'padding':'FFmpeg skip/discard side-data','raw':raw.name})
    if label=='stereo':
     mp3=OUT/f'no-xing-{rate}.mp3';run([*inp,'-c:a','libmp3lame','-b:a','128k','-write_xing','0',mp3]);rows.append({'file':mp3.name,'codec':'mp3','rate':rate,'channels':channels,'padding':'UNKNOWN: encoded delay/padding retained'})
for codec,source in [('mp3','vbr-48000-stereo.mp3'),('flac','24-48000-stereo.flac')]:
 p=OUT/f'truncated.{codec}';data=(OUT/source).read_bytes();p.write_bytes(data[:len(data)*4//5]);rows.append({'file':p.name,'codec':codec,'damaged':True})
 p=OUT/f'corrupt.{codec}';p.write_bytes(b'RCG03 invalid source\x00'*35);rows.append({'file':p.name,'codec':codec,'damaged':True})
shutil.copy2(OUT/'vbr-48000-stereo.mp3',OUT/'mp3-renamed.flac');rows.append({'file':'mp3-renamed.flac','codec':'mp3','rate':48000,'channels':2,'padding':'FFmpeg skip/discard side-data'})
shutil.copy2(OUT/'24-48000-stereo.flac',OUT/'flac-wrong.bin');rows.append({'file':'flac-wrong.bin','codec':'flac','rate':48000,'channels':2,'bits':24})
shutil.copy2(ROOT/'tests/qualification/fixtures/local-prepared/a-48000.m4a',OUT/'aac.m4a')
# Explicit unsupported actual media.
run(['-f','s16le','-ar','48000','-ac','2','-i',OUT/'16-48000-stereo.s16le',OUT/'unsupported.wav'])
run(['-f','lavfi','-i','anullsrc=r=48000:cl=5.1','-t','0.36','-c:a','flac',OUT/'surround.flac'])
run(['-f','s16le','-ar','48000','-ac','2','-i',OUT/'16-48000-stereo.s16le','-ar','96000','-c:a','flac',OUT/'rate96.flac'])
run(['-i',OUT/'aac.m4a','-map','0:a','-map','0:a','-c','copy',OUT/'ambiguous.m4a'])
for name,data in [('oversized-id3.mp3',b'ID3\x04\x00\x00'+b'\x7f'*4+b'x'*100),('oversized-metadata.flac',b'fLaC\x84\xff\xff\xff'+b'x'*100)]:
 (OUT/name).write_bytes(data)
run(['-f','s16le','-ar','48000','-ac','2','-i',OUT/'16-48000-stereo.s16le','-c:a','libopus',OUT/'unknown.ogg'])
# Same 3-second content for an instrumented process-cold / same-session warm baseline.
perf_raw=OUT/'perf-48000.s16le';base=(OUT/'16-48000-stereo.s16le').read_bytes();perf_raw.write_bytes((base*9)[:48000*3*4])
for codec,options in [('aac',['-c:a','aac','-b:a','128k']),('mp3',['-c:a','libmp3lame','-b:a','128k']),('flac',['-c:a','flac'])]:
 name='perf.'+('m4a' if codec=='aac' else codec)
 run(['-f','s16le','-ar','48000','-ac','2','-i',perf_raw,*options,OUT/name])
 rows.append({'file':name,'codec':codec,'rate':48000,'channels':2,'source_samples':144000,'bits':16,'raw':perf_raw.name,'performance_fixture':True})
rows.append({'file':'aac.m4a','codec':'aac','rate':48000,'channels':2})
for row in rows:
 p=OUT/row['file'];row['sha256']=sha(p)
 probe=subprocess.run(['ffprobe','-v','error','-show_streams','-show_packets','-show_frames','-of','json',str(p)],capture_output=True)
 (OUT/(p.name+'.probe.json')).write_bytes(probe.stdout)
 if not row.get('damaged'):
  ref=OUT/(p.name+'.reference.f32le')
  run(['-i',p,'-map','0:a:0','-af',('atrim=end_sample='+str(json.loads((OUT/(p.name+'.probe.json')).read_text())['streams'][0]['duration_ts'])+',' if row['codec']=='aac' else '')+'aresample=48000:resampler=swr:filter_size=32:phase_shift=10:exact_rational=1:osf=flt:ochl=stereo','-c:a','pcm_f32le','-f','f32le',ref])
  row.update(reference=ref.name,reference_frames=ref.stat().st_size//8,reference_sha256=sha(ref))
(OUT/'manifest.json').write_text(json.dumps(rows,indent=2)+'\n')
for name,rate in [('vbr-44100-stereo.mp3',44100),('vbr-48000-stereo.mp3',48000),('24-44100-stereo.flac',44100),('24-48000-stereo.flac',48000)]:
 for ms in [0,120,340]:
  target=(ms*rate+999)//1000;history=min(64,target) if rate==44100 else 0
  filters=f'atrim=start_sample={target-history},aresample=48000:resampler=swr:filter_size=32:phase_shift=10:exact_rational=1:osf=flt:ochl=stereo,atrim=start_sample={(history*48000+rate-1)//rate}'
  run(['-i',OUT/name,'-map','0:a:0','-af',filters,'-c:a','pcm_f32le','-f','f32le',OUT/f'{name}.seek-{ms}.f32le'])
(OUT/'commands.json').write_text(json.dumps(commands,indent=2)+'\n')
(OUT/'ffmpeg-version.txt').write_text(subprocess.check_output(['ffmpeg','-version']).decode())

(OUT/"manifest.tsv").write_text("".join(f"{p.name}\t{sha(p)}\n" for p in sorted(OUT.iterdir()) if p.is_file() and p.name not in ["manifest.tsv","generate.py"]))
