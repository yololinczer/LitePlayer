#!/usr/bin/env python3
"""Recreate the exact candidate from preserved dirty bytes and verified deltas."""
from pathlib import Path
import argparse,tarfile,json,hashlib,subprocess
p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);p.add_argument('--source',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();source=a.source.resolve();root=Path(__file__).resolve().parents[3];source.mkdir(parents=True,exist_ok=False)
with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(source,filter='data')
h=json.loads((e/'initial-hashes.json').read_text());assert all(hashlib.sha256((source/n).read_bytes()).hexdigest()==v for n,v in h.items())
for name in ['d2-base.patch','d21-only.patch']:subprocess.run(['git','apply','--whitespace=error',str(e/name)],cwd=source,check=True)
for name in ['tests/artifacts','reports/rust_core_migration_gate_review']:
 path=source/name
 if not path.exists():path.parent.mkdir(parents=True,exist_ok=True);path.symlink_to(root/name,target_is_directory=True)
manifest=e/'source-binary-hashes.json'
if manifest.exists():
 m=json.loads(manifest.read_text())['isolated_source'];assert all(hashlib.sha256((source/n).read_bytes()).hexdigest()==v for n,v in m.items())
print('candidate native source reproduced byte-exact')
