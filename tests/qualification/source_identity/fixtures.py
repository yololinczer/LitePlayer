#!/usr/bin/env python3
"""Deterministic owned media corpus. No user files changed; no cache sysctls."""
import argparse,hashlib,json,subprocess,time
from pathlib import Path

def ff(path,source,extra=()):
    cmd=['ffmpeg','-v','error','-nostdin','-f','lavfi','-i',source,'-ac','2',*extra,'-metadata','title=Source000000','-y',str(path)]
    subprocess.run(cmd,check=True);return cmd

def compact(path):
    b=path.read_bytes();assert b[:4]==b'fLaC';at=4;blocks=[]
    while True:
        t=b[at];n=int.from_bytes(b[at+1:at+4],'big');data=b[at+4:at+4+n];at+=4+n
        if t&127!=1:blocks.append((t&127,data))
        if t&128:break
    path.write_bytes(b'fLaC'+b''.join(bytes([t|(128 if i==len(blocks)-1 else 0)])+len(data).to_bytes(3,'big')+data for i,(t,data) in enumerate(blocks))+b[at:])

def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);p.add_argument('--count',type=int,default=100000);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);perf=a.out/'perf';perf.mkdir(exist_ok=True);cmds=[]
    for name,source,codec in [('small.flac','sine=frequency=440:sample_rate=48000:duration=0.03','flac'),('normal.flac','sine=frequency=440:sample_rate=48000:duration=240','flac'),('long.flac','sine=frequency=440:sample_rate=48000:duration=2400','flac'),('large.flac','anoisesrc=color=white:seed=440:sample_rate=48000:duration=300','flac'),('sample.mp3','sine=frequency=440:sample_rate=48000:duration=30','libmp3lame'),('sample.m4a','sine=frequency=440:sample_rate=48000:duration=30','aac')]:
        f=perf/name
        if not f.exists():cmds.append(ff(f,source,['-c:a',codec]));
        if codec=='flac':compact(f)
    seed=(perf/'small.flac').read_bytes();assert seed.count(b'Source000000')==1
    corpus=a.out/'distinct';corpus.mkdir(exist_ok=True);at=time.monotonic();manifest=hashlib.sha256();inodes=set()
    for i in range(a.count):
        directory=corpus/f'{i//1000:03d}';directory.mkdir(exist_ok=True);path=directory/f'{i:06d}.flac';b=seed.replace(b'Source000000',f'Source{i:06d}'.encode());path.write_bytes(b);inodes.add((path.stat().st_dev,path.stat().st_ino));manifest.update(f'{i:06d} {hashlib.sha256(b).hexdigest()}\n'.encode())
    assert len(inodes)==a.count
    (a.out/'manifest.json').write_text(json.dumps({'commands':cmds,'ffmpeg_version':subprocess.check_output(['ffmpeg','-version'],text=True).splitlines()[0],'count':a.count,'unique_inodes':len(inodes),'digest_manifest_sha256':manifest.hexdigest(),'creation_seconds':time.monotonic()-at,'perf':{p.name:{'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in perf.iterdir()},'recipe':'same valid short FLAC PCM; unique fixed length title; stripped padding; real independent files, unique encoded SHA'},indent=2)+'\n')
if __name__=='__main__':main()
