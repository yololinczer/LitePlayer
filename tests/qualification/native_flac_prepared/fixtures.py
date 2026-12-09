#!/usr/bin/env python3
"""Independent CLI encoder/decoder references plus synthetic RFC 9639 constant frames."""
from pathlib import Path
import subprocess,hashlib,json,math,struct,shutil
ROOT=Path(__file__).resolve().parents[3];out=ROOT/'reports/rust_core/nui02d22/fixtures';out.mkdir(exist_ok=True)
commands=[]
def call(args):
 commands.append(args);subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
def crc(data,width,poly):
 c=0
 for b in data:
  c^=b<<(width-8)
  for _ in range(8):c=((c<<1)^poly if c&(1<<(width-1)) else c<<1)&((1<<width)-1)
 return c
def number(n):
 if n<128:return bytes([n])
 for k in range(2,7):
  if n<1<<(5*k+1):
   tail=[]
   for _ in range(k-1):tail.append(128|(n&63));n>>=6
   return bytes([(256-(1<<(8-k)))|n]+list(reversed(tail)))
 raise ValueError(n)
def constant(name,blocks,variable=False):
 frames=[];sample=0
 for i,block in enumerate(blocks):
  h=bytes([255,249 if variable else 248,0x7a,0x08])+number(sample if variable else i)+(block-1).to_bytes(2,'big');h+=bytes([crc(h,8,7)])
  frame=h+b'\x00\x00\x00';frame+=crc(frame,16,0x8005).to_bytes(2,'big');frames.append(frame);sample+=block
 si=min(blocks).to_bytes(2,'big')+max(blocks).to_bytes(2,'big')+min(map(len,frames)).to_bytes(3,'big')+max(map(len,frames)).to_bytes(3,'big')+((48000<<44)|(15<<36)|sample).to_bytes(8,'big')+b'\0'*16
 (out/name).write_bytes(b'fLaC\x80\x00\x00\x22'+si+b''.join(frames))
for name in ['16-48000-stereo.flac','24-44100-mono.flac']:
 for suffix in ['', '.reference.f32le']:shutil.copy2(ROOT/'tests/qualification/fixtures/local-codecs'/(name+suffix),out/(name+suffix))
# A different signal and native encoder; references are decoded separately by CLI.
raw=out/'independent.s16le';raw.write_bytes(b''.join(struct.pack('<hh',int(13000*math.sin(i*.043)),int(11000*math.cos(i*.031))) for i in range(19000)))
call(['ffmpeg','-v','error','-y','-f','s16le','-ar','48000','-ac','2','-i',str(raw),'-map_metadata','-1','-c:a','flac','-compression_level','5',str(out/'independent-stereo.flac')])
constant('independent-short.flac',[63]);constant('independent-variable.flac',[1024,2048,512,4096,123],True);constant('independent-quiet.flac',[4608]*32);constant('frame-budget.flac',[4608]*400);constant('frame-limit.flac',[16]*1025)
base=(out/'independent-quiet.flac').read_bytes();si=base[:4]+bytes([0])+base[5:42];audio=base[42:]
comment=b'd22 independent CLI/RFC fixture';entry=b'TITLE=Bounded native FLAC';vorbis=len(comment).to_bytes(4,'little')+comment+(1).to_bytes(4,'little')+len(entry).to_bytes(4,'little')+entry
seek=b''.join(sample.to_bytes(8,'big')+offset.to_bytes(8,'big')+(4608).to_bytes(2,'big') for sample,offset in [(0,0),(4608,13)])
(out/'independent-metadata.flac').write_bytes(si+b'\x03'+len(seek).to_bytes(3,'big')+seek+b'\x84'+len(vorbis).to_bytes(3,'big')+vorbis+audio)
for name in ['24-48000-stereo.flac','16-44100-mono.flac']:
 shutil.copy2(ROOT/'tests/qualification/fixtures/local-codecs'/name,out/name)
for name in ['equal-a.flac','equal-b.flac']:shutil.copy2(out/'16-48000-stereo.flac',out/name)
for p in out.glob('*.flac'):
 if p.name in ['frame-limit.flac','frame-budget.flac']:continue
 call(['ffmpeg','-v','error','-y','-i',str(p),'-map_metadata','-1','-ac','2','-ar','48000','-c:a','pcm_f32le','-f','f32le',str(p)+'.reference.f32le'])
(out/'manifest.tsv').write_text(''.join(p.name+'\t'+hashlib.sha256(p.read_bytes()).hexdigest()+'\n' for p in sorted(out.iterdir()) if p.is_file() and p.name not in ['manifest.tsv','generation-commands.json']))
(out/'generation-commands.json').write_text(json.dumps(commands,indent=2)+'\n')
