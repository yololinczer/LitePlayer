#!/usr/bin/env python3
"""Deterministic remote-only fixtures; local RCG-03 corpus is read-only."""
import hashlib,json,shutil,subprocess,tempfile
from pathlib import Path
OUT=Path(__file__).resolve().parent;LOCAL=OUT.parent/'local-codecs';commands=[]
def run(args):
 c=['ffmpeg','-hide_banner','-v','error','-y',*map(str,args)];commands.append(c);subprocess.run(c,check=True)
base=(LOCAL/'16-48000-stereo.s16le').read_bytes()
with tempfile.TemporaryDirectory(prefix='rcg04-pcm-') as tmp:
 for name,seconds in [('long',8),('cost',35)]:
  raw=Path(tmp)/(name+'.s16le');raw.write_bytes((base*(seconds*100//36+1))[:48000*seconds*4]);p=OUT/(name+'.mp3')
  run(['-f','s16le','-ar','48000','-ac','2','-i',raw,'-c:a','libmp3lame','-b:a','128k',p])
  run(['-i',p,'-af','aresample=48000:resampler=swr:filter_size=32:phase_shift=10:exact_rational=1:osf=flt:ochl=stereo','-c:a','pcm_f32le','-f','f32le',OUT/(p.name+'.reference.f32le')])
  if name=='long':
   for ms in [0,120,340]:
    run(['-i',p,'-af',f'atrim=start_sample={ms*48},aresample=48000:osf=flt:ochl=stereo','-c:a','pcm_f32le','-f','f32le',OUT/(p.name+f'.seek-{ms}.f32le')])
# Both AAC rates are independently exercised remotely, without editing RCG-03.
shutil.copy2(LOCAL.parent/'local-prepared/a-44100.m4a',OUT/'aac441.m4a')
for name,p in [('aac441.m4a',OUT/'aac441.m4a'),('aac.m4a',LOCAL/'aac.m4a')]:
 info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(p)]))['streams'][0];rate=int(info['sample_rate']);total=int(info['duration_ts'])
 if name=='aac441.m4a':run(['-i',p,'-af',f'atrim=end_sample={total},aresample=48000:resampler=swr:filter_size=32:phase_shift=10:exact_rational=1:osf=flt:ochl=stereo','-c:a','pcm_f32le','-f','f32le',OUT/(name+'.reference.f32le')])
 target=rate*120//1000;history=min(64,target) if rate==44100 else 0
 filters=f'atrim=start_sample={target-history}:end_sample={total},aresample=48000:resampler=swr:filter_size=32:phase_shift=10:exact_rational=1:osf=flt:ochl=stereo,atrim=start_sample={(history*48000+rate-1)//rate}'
 run(['-i',p,'-af',filters,'-c:a','pcm_f32le','-f','f32le',OUT/(name+'.seek-120.f32le')])
# Leave the original manifest unchanged. Pin both audio and independent references.
(OUT/'recipe.json').write_text(json.dumps({'base_sha256':hashlib.sha256(base).hexdigest(),'commands':commands,'loop':'repeat existing asymmetric signed PCM, truncate to exact source samples'},indent=2)+'\n')
(OUT/'manifest.tsv').write_text(''.join(f'{p.name}\t{hashlib.sha256(p.read_bytes()).hexdigest()}\n' for p in sorted(OUT.iterdir()) if p.is_file() and p.name not in ['manifest.tsv','generate.py']))
