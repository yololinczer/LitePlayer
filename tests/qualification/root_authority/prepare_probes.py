#!/usr/bin/env python3
"""Buildable isolated observation copies; do not patch production for benchmarking."""
import argparse,tarfile,shutil
from pathlib import Path

def replace(p,a,b):
 s=p.read_text();assert s.count(a)==1,(p,a);p.write_text(s.replace(a,b))
def phase(p,name,next_name,phase_name):
 s=p.read_text();start=s.index(name);body=s.index('{',start);end=s.index(next_name,body);part=s[body+1:end];last=part.rfind('}');old=part[:last];part='\n    let observed_start=std::time::Instant::now();\n    let result=(||{'+old+'\n    })();\n    liteplayer_ffmpeg::root_observe::phase("'+phase_name+'", observed_start);\n    result\n}'+part[last+1:];p.write_text(s[:body+1]+part+s[end:])
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();r=Path(__file__).resolve().parents[3];here=Path(__file__).resolve().parent
 for variant in ['before','after','native-probes']:
    d=e/('perf-'+variant if variant!='native-probes' else variant);d.mkdir()
    with tarfile.open(e/'baseline.tar.gz') as t:t.extractall(d,filter='data')
    if variant!='before':
        for f in ['authorization.rs','scanner.rs','lib.rs','root_authority_tests.rs']:shutil.copy2(r/'native/liteplayer-library/src'/f,d/'native/liteplayer-library/src'/f)
    (d/'tests/artifacts').symlink_to(r/'tests/artifacts',target_is_directory=True)
    if variant=='native-probes':
        (d/'native/liteplayer-runtime/examples').mkdir(exist_ok=True);shutil.copy2(r/'tests/qualification/queue_architecture_previous.rs',d/'native/liteplayer-runtime/examples/root_authority_previous.rs');continue
    ff=d/'native/liteplayer-ffmpeg';lib=d/'native/liteplayer-library';(lib/'examples').mkdir(exist_ok=True);shutil.copy2(here/'performance.rs',lib/'examples/root_authority_perf.rs');shutil.copy2(here/'observe.rs',ff/'src/root_observe.rs')
    with (ff/'src/lib.rs').open('a') as f:f.write('\npub mod root_observe;\n')
    p=ff/'src/library.rs';replace(p,'        let mut sha = Sha256::new();','        let observed_start=std::time::Instant::now();\n        let mut sha = Sha256::new();')
    replace(p,'            if n == 0 {','            crate::root_observe::read(n);\n            if n == 0 {')
    replace(p,'        let actual: [u8; 32] = sha.finalize().into();','        let actual: [u8; 32] = sha.finalize().into();\n        crate::root_observe::phase("hash", observed_start);')
    p=lib/'src/scanner.rs'
    if variant=='before':
        replace(p,'pub fn open_beneath(root: &Path, relative: &Path) -> Result<File> {','pub fn open_beneath(root: &Path, relative: &Path) -> Result<File> {\n    let observed_start=std::time::Instant::now();')
        replace(p,'        .open(root)?;\n    let parts:','        .open(root)?;\n    liteplayer_ffmpeg::root_observe::phase("root_open", observed_start);\n    let observed_traversal=std::time::Instant::now();\n    let parts:')
        replace(p,'    Ok(file)\n}\npub fn hash_file','    liteplayer_ffmpeg::root_observe::phase("traversal", observed_traversal);\n    Ok(file)\n}\npub fn hash_file')
    else:
        phase(p,'fn open_root(', 'fn verify_root_anchor(', 'root_open')
        phase(p,'fn verify_root_anchor(', 'fn open_relative(', 'root_validation')
        phase(p,'fn open_relative(', 'pub fn hash_file(', 'traversal')
if __name__=='__main__':main()
