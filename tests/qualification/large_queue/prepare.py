#!/usr/bin/env python3
"""Reconstruct the isolated research candidate; never modify live production."""
from pathlib import Path
import argparse,tarfile,json,hashlib,subprocess
p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);p.add_argument('--source',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();s=a.source.resolve();root=Path(__file__).resolve().parents[3];s.mkdir(parents=True,exist_ok=False)
with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(s,filter='data')
h=json.loads((e/'initial-hashes.json').read_text());assert all(hashlib.sha256((s/n).read_bytes()).hexdigest()==v for n,v in h.items())
for n in ['d22-base.patch','q0-only.patch']:subprocess.run(['git','apply','--whitespace=error',str(e/n)],cwd=s,check=True)
for n,target in [('tests/artifacts',root/'tests/artifacts'),('reports/rust_core_migration_gate_review',root/'reports/rust_core_migration_gate_review'),('tests/qualification/fixtures/native-flac-prepared',root/'reports/rust_core/nui02d22/fixtures')]:
 p=s/n
 if not p.exists():p.parent.mkdir(parents=True,exist_ok=True);p.symlink_to(target,target_is_directory=True)
# The research harness resolves its real catalog beside the isolated copy.
catalog=s.parent/'corpus'
if not catalog.exists():catalog.symlink_to(e/'corpus',target_is_directory=True)
m=e/'source-binary-hashes.json'
if m.exists():assert all(hashlib.sha256((s/n).read_bytes()).hexdigest()==v for n,v in json.loads(m.read_text())['isolated_source'].items())
print('Q0 isolated native source reproduced byte-exact')
