#!/usr/bin/env python3
"""Sequential measured runs of the frozen isolated experimental candidate."""
import subprocess,sys,os,json,argparse
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--binary',type=Path,required=True);a=p.parse_args();root=Path(__file__).resolve().parents[3];e=root/'reports/rust_core/nui02d22';binary=a.binary.resolve();runner=root/'tests/qualification/native_flac_prepared/run.py';commands=[]
def call(name,args,env=None):
 cmd=list(map(str,args));commands.append({'suite':name,'command':cmd});(e/'qualification-commands.json').write_text(json.dumps(commands,indent=2)+'\n')
 with (e/(name+'.log')).open('w') as f:r=subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT,env=env)
 print(name,r.returncode,flush=True)
 if r.returncode:raise SystemExit(r.returncode)
def owned(name,test,cases,env=None):call(name,[sys.executable,runner,'--binary',binary,'--out',e/name,'--mode','d2','--test',test,'--cases',cases],env)
call('flac-units',[binary,'cre::flac_tests','--nocapture','--test-threads=1'])
owned('flac-handoff','qualification::d22_tests::d22_native',','.join('d22-'+s for s in ['flac-flac','aac-flac','flac-same','short-target','variable','long-quiet','duplicate','equalbytes','short-current','flac-aac','seek']))
owned('flac-races','qualification::d22_tests::d22_race',','.join('d22-'+s for s in ['stop-inspect','previous-inspect','stale-revision','remove','replace','stop-ready','source-mutation']))
owned('flac-resources','qualification::d22_resources::d22_resources','d22-cold-16,d22-cold-256')
env=dict(os.environ);env.pop('WAYLAND_DISPLAY',None)
owned('flac-desktop','qualification::slint_tests::d22::d22_slint_desktop','d22-ui-auth-hide,d22-ui-armed-release,d22-ui-commit-release',env)
owned('aac-desktop-controls','qualification::slint_tests::d21::d21_slint_desktop','ui-auth-hide,ui-armed-release,ui-commit-release,ui-replan',env)
