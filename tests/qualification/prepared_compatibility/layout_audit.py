#!/usr/bin/env python3
"""Record actual fixed corpus layout/packet facts; no admission certificate."""
from pathlib import Path
import argparse,json,hashlib,subprocess
p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();root=Path(__file__).resolve().parents[3];a.out.mkdir(exist_ok=False);rows=[]
for name in ['16-48000-stereo.flac','24-44100-mono.flac','cbr-48000-stereo.mp3','vbr-44100-stereo.mp3','no-xing-48000.mp3','oversized-id3.mp3','oversized-metadata.flac']:
 path=root/'tests/qualification/fixtures/local-codecs'/name;b=path.read_bytes();row={'file':name,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()}
 if b.startswith(b'fLaC'):
  blocks=[];at=4
  while at+4<=len(b):
   head=b[at:at+4];n=int.from_bytes(head[1:],'big');kind=head[0]&127;block={'offset':at,'type':kind,'length':n,'last':bool(head[0]&128),'complete':at+4+n<=len(b)};blocks.append(block)
   if kind==0 and n==34 and block['complete']:
    info=b[at+4:at+38];bits=int.from_bytes(info[10:18],'big');row['streaminfo']={'min_block_samples':int.from_bytes(info[:2],'big'),'max_block_samples':int.from_bytes(info[2:4],'big'),'min_frame_bytes':int.from_bytes(info[4:7],'big'),'max_frame_bytes':int.from_bytes(info[7:10],'big'),'rate':bits>>44,'channels':((bits>>41)&7)+1,'bits_per_sample':((bits>>36)&31)+1,'total_samples':bits&((1<<36)-1)}
   at+=4+n
   if head[0]&128:break
  row['metadata_blocks']=blocks;row['payload_offset']=at
 elif b.startswith(b'ID3') and len(b)>=10:
  row['id3']={'version':list(b[3:5]),'flags':b[5],'declared_payload_bytes':sum((b[6+i]&127)<<(7*(3-i)) for i in range(4)),'syncsafe_bytes_valid':all(v<128 for v in b[6:10])}
 cmd=['ffprobe','-v','error','-show_streams','-show_format','-show_packets','-of','json',str(path)];r=subprocess.run(cmd,capture_output=True,text=True);(a.out/(name+'.probe.json')).write_text(r.stdout);row['probe_exit']=r.returncode;row['probe_stderr']=r.stderr
 if r.returncode==0:
  v=json.loads(r.stdout);packets=v.get('packets',[]);row['packet_count']=len(packets);row['packet_side_data']=[{'pts':x.get('pts'),'duration':x.get('duration'),'side_data_list':x.get('side_data_list')} for x in packets if x.get('side_data_list')];row['streams']=v.get('streams',[])
 rows.append(row)
(a.out/'layouts.json').write_text(json.dumps(rows,indent=2)+'\n');print([(v['file'],v['bytes'],v.get('packet_count'),v['probe_exit']) for v in rows])
