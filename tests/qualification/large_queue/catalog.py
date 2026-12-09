#!/usr/bin/env python3
"""Fresh trusted library scan; never renew frozen rows by editing their stamps."""
from pathlib import Path
import argparse,json,subprocess,tempfile,sqlite3,hashlib,time,shutil
p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();root=Path(__file__).resolve().parents[3];a.out.mkdir(parents=True,exist_ok=False);corpus=root/'reports/rust_core/nui02d1/fixtures/distinct';binary=root/'reports/rust_core/nui02d1_2/index-timing';roots=a.out/'roots.json';roots.write_text(json.dumps([str(corpus)])+'\n');temp=Path(tempfile.mkdtemp(prefix='q0-catalog-',dir='/dev/shm'))/'library.db';cmd=[str(binary),'scan',str(temp),str(roots.resolve())];start=time.monotonic()
with (a.out/'scan.stdout').open('w') as out,(a.out/'scan.stderr').open('w') as err:r=subprocess.run(cmd,stdout=out,stderr=err)
assert r.returncode==0,r.returncode
src=sqlite3.connect(temp);assert src.execute('select count(*) from nl_items').fetchone()[0]==100000;dst=sqlite3.connect(a.out/'library.db');src.backup(dst);dst.close();src.close()
(a.out/'execution.json').write_text(json.dumps({'command':cmd,'binary_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),'source_root':str(corpus),'current_dev':corpus.stat().st_dev,'new_trusted_registration_and_scan':True,'original_catalog_unmodified':True,'count':100000,'elapsed_s':time.monotonic()-start,'temporary_catalog':str(temp)},indent=2)+'\n')
shutil.rmtree(temp.parent)
print('new actual catalog scanned: 100000 files; owned staging removed',flush=True)
