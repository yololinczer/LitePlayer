#!/usr/bin/env python3
"""Untouched dirty implementation plus observation-only test, in a second copy."""
from pathlib import Path
import argparse,tarfile,hashlib,json,shutil
def main():
    p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();r=Path(__file__).resolve().parents[3];out=e/'baseline-resource-source';out.mkdir(exist_ok=False)
    with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(out,filter='data')
    hashes=json.loads((e/'initial-hashes.json').read_text());assert all(hashlib.sha256((out/n).read_bytes()).hexdigest()==h for n,h in hashes.items())
    for n in ['tests/artifacts','reports/rust_core_migration_gate_review']:
        target=out/n
        if not target.exists():target.parent.mkdir(parents=True,exist_ok=True);target.symlink_to(r/n,target_is_directory=True)
    rt=out/'native/liteplayer-runtime'
    shutil.copy2(Path(__file__).resolve().parent/'baseline_resource.rs',rt/'src/qualification/d2_resources.rs')
    shutil.copy2(Path(__file__).resolve().parent/'baseline_seek.rs',rt/'src/qualification/d2_baseline_seek.rs')
    with (rt/'src/qualification.rs').open('a') as f:f.write('\nmod d2_resources;\nmod d2_baseline_seek;\n')
    (e/'baseline-resource-source-proof.json').write_text(json.dumps({'original_files_hash_verified':len(hashes),'implementation_edits':[],'observation_only':['qualification.rs module declarations','qualification/d2_resources.rs','qualification/d2_baseline_seek.rs']},indent=2)+'\n')
if __name__=='__main__':main()
