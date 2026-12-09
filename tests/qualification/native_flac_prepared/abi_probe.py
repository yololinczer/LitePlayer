#!/usr/bin/env python3
"""Compile sizeof-only private-structure inventory from pinned FFmpeg source."""
from pathlib import Path
import argparse,subprocess,json,hashlib
p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(exist_ok=False);src=a.source.resolve();ops=[]
units=[('core',['config.h','libavformat/internal.h','libavformat/avformat_internal.h','libavformat/demux.h','libavformat/avio_internal.h','libavcodec/internal.h','libavcodec/packet_internal.h','libavcodec/flac_parse.h','libavcodec/flacdsp.h'],['FormatContextInternal','FFFormatContext','FFStream','FFStreamInfo','FFIOContext','AVCodecContext','AVCodecParameters','AVPacket','AVFrame','AVDictionaryEntry','AVCodecInternal','FLACFrameInfo','FLACStreaminfo','FLACDSPContext']),('parser',['config.h','libavcodec/flac_parser.c'],['FLACParseContext','FLACHeaderMarker','FifoBuffer']),('decoder',['config.h','libavcodec/flacdec.c'],['FLACContext']),('demux',['config.h','libavformat/flacdec.c'],['FLACDecContext']),('decode',['config.h','libavcodec/decode.c'],['DecodeContext']),('pool',['config.h','libavcodec/get_buffer.c'],['FramePool'])]
objects=[];names=[]
for unit,headers,types in units:
 code='\n'.join('#include "'+h+'"' for h in headers)+'\n#include <stddef.h>\n'
 for t in types:code+=f'_Static_assert(sizeof({t})<=4096,"{t} exceeds model object slot");\nsize_t bound_{t}(void){{return sizeof({t});}}\n'
 names.extend(types)
 path=a.out/(unit+'.c');path.write_text(code);obj=a.out/(unit+'.o');cmd=['cc','-std=c11','-O2','-ffunction-sections','-fdata-sections','-DHAVE_AV_CONFIG_H','-I'+str(src),'-c',str(path),'-o',str(obj)];r=subprocess.run(cmd,capture_output=True,text=True);ops.append({'command':cmd,'returncode':r.returncode,'stderr':r.stderr});(a.out/'commands.json').write_text(json.dumps(ops,indent=2)+'\n');assert r.returncode==0,r.stderr;objects.append(obj)
code='#include <stdio.h>\n#include <stddef.h>\n'+''.join('size_t bound_'+n+'(void);\n' for n in names)+'int main(void){puts("{");'+''.join(f'printf("\\\"{n}\\\":%zu,\\n",bound_{n}());' for n in names)+'puts("\\\"object_slot_limit\\\":4096}");}\n';main=a.out/'main.c';main.write_text(code);binary=a.out/'abi-probe';cmd=['cc','-O2','-ffunction-sections','-fdata-sections',str(main),*map(str,objects),'-Wl,--gc-sections','-o',str(binary)];r=subprocess.run(cmd,capture_output=True,text=True);ops.append({'command':cmd,'returncode':r.returncode,'stderr':r.stderr});(a.out/'commands.json').write_text(json.dumps(ops,indent=2)+'\n');assert r.returncode==0,r.stderr
result=subprocess.check_output([str(binary.resolve())],text=True);json.loads(result);(a.out/'sizes.json').write_text(result);print(result)
