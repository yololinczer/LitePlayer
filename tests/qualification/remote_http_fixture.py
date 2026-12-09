#!/usr/bin/env python3
"""Owned loopback HTTP faults. Fake credentials are never logged verbatim."""
import argparse,hashlib,http.server,json,os,signal,socket,threading,time
from pathlib import Path
stop=threading.Event();lock=threading.Lock();counts={};sequence=0;slots=threading.BoundedSemaphore(8)
def record(row):
 with lock:
  with log.open('a') as f:f.write(json.dumps({'unix_ns':time.time_ns(),'pid':os.getpid(),**row})+'\n')
def delay(seconds):return stop.wait(seconds)
class Server(http.server.ThreadingHTTPServer):
 daemon_threads=True;block_on_close=False
 def process_request(self,request,client_address):
  if not slots.acquire(timeout=1):request.close();return
  super().process_request(request,client_address)
 def process_request_thread(self,request,client_address):
  try:super().process_request_thread(request,client_address)
  finally:slots.release()
class Handler(http.server.BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*args):pass
 def do_GET(self):
  global sequence
  with lock:sequence+=1;seq=sequence
  parts=self.path.split('?',1)[0].strip('/').split('/')
  if len(parts)!=2 or any('..' in s for s in parts):self.send_error(404);return
  route_mode,name=parts;mode=route_mode.split('@',1)[0];p=root/name
  if not p.is_file():self.send_error(404);return
  with lock:counts[(route_mode,name)]=counts.get((route_mode,name),0)+1;attempt=counts[(route_mode,name)]
  data=p.read_bytes();etag='"'+hashlib.sha256(data).hexdigest()+'"';ranges=self.headers.get('Range','');offset=int(ranges[6:].split('-')[0]) if ranges.startswith('bytes=') else 0
  auth=self.headers.get('Authorization','');ifrange=self.headers.get('If-Range','');row={'request_id':seq,'mode':mode,'route_mode':route_mode,'file':name,'attempt':attempt,'requested_offset':offset,'range':ranges,'if_range_sha256':hashlib.sha256(ifrange.encode()).hexdigest() if ifrange else None,'authorization_present':bool(auth),'renewed_authorization':auth=='Bearer fixture-renewed','accept_encoding':self.headers.get('Accept-Encoding'),'fixture_sha256':hashlib.sha256(data).hexdigest()}
  status=206;chunked=mode in ['chunked','range-chunked'];length=len(data);headers={};sent=0
  try:
   if mode=='delay-headers' and delay(.2):return
   if ((mode=='recovery-stall' and attempt>1) or (mode=='refresh-stall' and auth=='Bearer fixture-renewed')) and delay(30):return
   if mode in ['redirect','redirect-loop','redirect-cross','redirect-change'] or (mode=='entity-a' and attempt>1):
    status=302;headers['Location']='/normal/'+name
    if mode=='redirect-loop':headers['Location']=self.path
    if mode=='redirect-cross':headers['Location']=f'http://127.0.0.1:{self.server.server_port+1}/normal/'+name
    if mode=='redirect-change':headers['Location']='/entity-a/'+name
    if mode=='entity-a':headers['Location']='/entity-b/'+name
   elif mode in ['416','server-errors-always'] or (mode=='server-error' and attempt==1):status=416 if mode=='416' else 503
   elif mode=='expired' and auth!='Bearer fixture-renewed':status=403
   elif mode in ['refresh','refresh-changed','refresh-stall'] and attempt>1 and auth!='Bearer fixture-renewed':status=403
   elif offset>=len(data):status=416
   elif mode in ['full','chunked'] or (mode=='ignored-range' and attempt>1):status=200;offset=0
   if status in [200,206]:
    if mode not in ['no-validator','date-only','chunked','truncated-no-validator','weak-drop','date-drop']:headers['ETag']=('W/'+etag if mode=='weak' else etag)
    if mode in ['date-only','date-drop']:headers['Last-Modified']='Wed, 21 Oct 2015 07:28:00 GMT'
    if mode=='weak-drop':headers['ETag']='W/'+etag
    if (mode=='changed-etag' and attempt>1) or (mode=='refresh-changed' and auth=='Bearer fixture-renewed'):headers['ETag']='"changed-entity"'
    if mode=='changed-length' and attempt>1:length+=1
    payload=data[offset:]
    if status==206:
     start=offset+1 if mode=='wrong-start' else offset;end=length-2 if mode=='wrong-end' else length-1
     headers['Content-Range']=f'bytes {start}-{end}/{length}' if mode!='bad-range' else 'bytes invalid'
    if chunked:headers['Transfer-Encoding']='chunked'
    else:headers['Content-Length']=str(length-offset)
    if mode=='encoding':headers['Content-Encoding']='gzip'
    if mode=='oversized-header':headers['X-Large']='x'*18000
   else:payload=b'';headers['Content-Length']='0'
   headers['Connection']='close'
   self.send_response(status)
   for k,v in headers.items():self.send_header(k,v)
   self.end_headers();self.wfile.flush()
   row.update(status=status,response_headers={k:v for k,v in headers.items() if k not in ['X-Large']},response_header_bytes=sum(len(k)+len(v) for k,v in headers.items()))
   if mode=='delay-byte' and delay(.2):return
   cutoff=len(payload)
   broken=(mode in ['drop','changed-etag','changed-length','ignored-range','refresh','refresh-changed','refresh-stall','recovery-stall','entity-a'] and attempt==1) or mode in ['drop-always','truncated-no-validator','weak-drop','date-drop']
   if broken:cutoff=min(len(payload)//2,32000) if mode!='drop-always' else 100
   if mode=='truncated-no-validator':headers.pop('ETag',None) # mode normally run with dedicated no-identity handler tests
   size=113 if mode=='partial' else 1024 if mode in ['slow','stall','stall-long'] else 4096
   for i in range(0,cutoff,size):
    if stop.is_set():break
    b=payload[i:min(i+size,cutoff)]
    if chunked:self.wfile.write(f'{len(b):x}\r\n'.encode()+b+b'\r\n')
    else:self.wfile.write(b)
    self.wfile.flush();sent+=len(b)
    if mode=='slow' and delay(.006):break
    if mode in ['stall','stall-long'] and i<48000<=i+len(b):
     record({'event':'stall-start','request_id':seq,'offset':offset+sent});
     if delay(4 if mode=='stall' else 30):break
   if broken:delay(.25 if mode!='drop-always' else .01)
   if chunked:self.wfile.write(b'0\r\n\r\n');self.wfile.flush()
  except (BrokenPipeError,ConnectionResetError,TimeoutError,OSError) as e:row['connection_closed']=type(e).__name__
  finally:
   row['body_bytes_sent']=sent;record(row);self.close_connection=True
if __name__=='__main__':
 ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,required=True);ap.add_argument('--out',type=Path,required=True);a=ap.parse_args();root=a.root.resolve();a.out.mkdir(parents=True,exist_ok=True);log=a.out/'responses.jsonl'
 server=Server(('127.0.0.1',0),Handler)
 for sig in [signal.SIGTERM,signal.SIGINT]:signal.signal(sig,lambda *_:stop.set())
 (a.out/'identity.json').write_text(json.dumps({'pid':os.getpid(),'port':server.server_port,'root':str(root),'start_ticks':Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]},indent=2))
 server.timeout=.1
 while not stop.is_set():server.handle_request()
 server.server_close()
