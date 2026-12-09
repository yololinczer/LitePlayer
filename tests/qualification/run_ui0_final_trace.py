#!/usr/bin/env python3
import argparse,json,time
from pathlib import Path
import run_ui0_lifecycle as lifecycle
p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);p.add_argument('--platform',required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
a.out.parent.mkdir(parents=True,exist_ok=True)
raw=lifecycle.App.request
with a.out.with_suffix('.events.jsonl').open('w') as trace:
 def request(self,line='snapshot'):
  start=time.monotonic_ns();result=raw(self,line)
  trace.write(json.dumps(dict(start_ns=start,end_ns=time.monotonic_ns(),command=line,view=result.get('view'),generation=result.get('search_generation'),ui_versions=result.get('ui_query_versions'),visible=result.get('visible'),released=result.get('released'),result=result))+'\n');trace.flush()
  return result
 lifecycle.App.request=request
 lifecycle.run(a.binary.resolve(),a.platform,a.out.resolve())
