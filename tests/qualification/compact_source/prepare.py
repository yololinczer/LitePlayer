#!/usr/bin/env python3
import argparse,shutil,hashlib,json
from pathlib import Path

def replace(p,a,b):
 s=p.read_text();assert s.count(a)==1,(p,a);p.write_text(s.replace(a,b))
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();r=Path(__file__).resolve().parents[3];iso=e/'isolated';lib=iso/'native/liteplayer-library';ff=iso/'native/liteplayer-ffmpeg';here=Path(__file__).resolve().parent
 cold=(r/'tests/qualification/source_identity/cold.rs').read_bytes();(lib/'src/d1_research.rs').write_bytes(cold+b'\n#[path="d12_index.rs"]\npub mod index;\n')
 shutil.copy2(here/'index.rs',lib/'src/d12_index.rs');shutil.copy2(here/'contracts.rs',lib/'src/d12_contracts.rs');shutil.copy2(r/'tests/qualification/source_identity/probe.rs',ff/'src/d1_probe.rs')
 for d,name in [(lib,'d1_research'),(ff,'d1_probe')]:
    with (d/'src/lib.rs').open('a') as f:f.write(f'\n// Isolated D1.2 research only.\npub mod {name};\n')
 with (lib/'src/scanner.rs').open('a') as f:f.write('\n// Compatibility for unchanged historical D1 R3 code, not used by D1.2 binds.\npub(crate) fn d1_open_from_root(file: File, relative: &Path)->Result<File>{open_relative(file, relative)}\n')
 replace(ff/'Cargo.toml','[dependencies]','[dependencies]\nlibc = "0.2"')
 replace(lib/'Cargo.toml','[dependencies]','[dependencies]\nserde_json = "1"')
 with (lib/'Cargo.toml').open('a') as f:f.write('\n[features]\nd12-countalloc=[]\n')
 store=lib/'src/store.rs';replace(store,'    ) -> Result<ResolvedPlayableCandidate> {\n        let t = self.conn.transaction()?;', '    ) -> Result<ResolvedPlayableCandidate> {\n        let d12_start=std::time::Instant::now();\n        let t = self.conn.transaction()?;')
 # This commit/path transition is unique to resolve.
 replace(store,'        t.commit()?;\n        let path = PathBuf::from','        t.commit()?;\n        let d12_sql=d12_start.elapsed().as_nanos() as u64;\n        let d12_materialize=std::time::Instant::now();\n        let path = PathBuf::from')
 replace(store,'        Ok(ResolvedPlayableCandidate {','        crate::d1_research::index::note_resolve(d12_sql,d12_materialize.elapsed().as_nanos() as u64);\n        Ok(ResolvedPlayableCandidate {')
 # Observation and deterministic cancellation/retirement checkpoints only.
 auth=lib/'src/authorization.rs';replace(auth,'        let file = crate::scanner::open_authorized_beneath', '        liteplayer_ffmpeg::d1_probe::event("after_root_anchor",0);\n        let file = crate::scanner::open_authorized_beneath');replace(auth,'        if self.revision()? != expected {','        liteplayer_ffmpeg::d1_probe::event("before_publish",0);\n        if self.revision()? != expected {')
 pinned=ff/'src/library.rs';replace(pinned,'        let mut sha = Sha256::new();','        let d12_start=std::time::Instant::now();\n        let d12_cpu=crate::d1_probe::cpu();\n        let mut sha = Sha256::new();')
 replace(pinned,'            if n == 0 {','            crate::d1_probe::read(n);\n            if n == 0 {')
 replace(pinned,'        let actual: [u8; 32] = sha.finalize().into();','        let actual: [u8; 32] = sha.finalize().into();\n        crate::d1_probe::hash_end(d12_start.elapsed().as_nanos() as u64,crate::d1_probe::cpu()-d12_cpu);')
 (lib/'examples').mkdir(exist_ok=True);shutil.copy2(here/'exact_baseline.rs',lib/'examples/d12_exact_baseline.rs');shutil.copy2(here/'real_equal_bytes.rs',lib/'examples/d12_equal_bytes.rs');shutil.copy2(here/'bench.rs',lib/'examples/d12_index.rs')
 shutil.copy2(here/'authorization_latency.rs',lib/'examples/d12_authorization_latency.rs')
 (e/'isolated-install.json').write_text(json.dumps({'baseline_cold_source_sha256':hashlib.sha256(cold).hexdigest(),'unchanged_prefix_bytes':len(cold),'root_hardening_preserved':'authorization still uses open_authorized_beneath; existing scanner verifier untouched','isolated':str(iso)},indent=2)+'\n')
if __name__=='__main__':main()
