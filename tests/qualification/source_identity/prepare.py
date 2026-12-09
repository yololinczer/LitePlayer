#!/usr/bin/env python3
"""Install research-only extensions in the preserved copy; never patch production."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil


def replace(path, old, new):
    s = path.read_text(); assert s.count(old) == 1, (path, old)
    path.write_text(s.replace(old, new))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--isolated', type=Path, required=True)
    ap.add_argument('--evidence', type=Path, required=True)
    a = ap.parse_args(); iso = a.isolated.resolve(); evidence = a.evidence.resolve()
    assert iso == evidence / 'isolated' and (evidence / 'initial-hashes.json').exists()
    here = Path(__file__).resolve().parent
    lib = iso / 'native/liteplayer-library'; ff = iso / 'native/liteplayer-ffmpeg'
    shutil.copy2(here / 'cold.rs', lib / 'src/d1_research.rs')
    shutil.copy2(here / 'probe.rs', ff / 'src/d1_probe.rs')
    with (lib / 'src/lib.rs').open('a') as f:
        f.write('\n// NUI-02D1 isolated research; absent from production.\npub mod d1_research;\n')
    with (ff / 'src/lib.rs').open('a') as f:
        f.write('\n// NUI-02D1 isolated observation hooks.\npub mod d1_probe;\n')
    scanner = lib / 'src/scanner.rs'
    replace(scanner, '    let mut file = OpenOptions::new()', '    let file = OpenOptions::new()')
    replace(scanner, '        .open(root)?;\n    let parts:',
            '        .open(root)?;\n    liteplayer_ffmpeg::d1_probe::event("root_fd_open", file.as_raw_fd() as u64);\n    d1_open_from_root(file, relative)\n}\n\npub(crate) fn d1_open_from_root(mut file: File, relative: &Path) -> Result<File> {\n    let parts:')
    authorize = lib / 'src/authorization.rs'
    replace(authorize, '        let file = open_beneath(&root, &relative)?;',
            '        liteplayer_ffmpeg::d1_probe::event("after_root_anchor", 0);\n        let file = open_beneath(&root, &relative)?;')
    replace(authorize, '        if self.revision()? != expected {',
            '        liteplayer_ffmpeg::d1_probe::event("before_publish", 0);\n        if self.revision()? != expected {')
    pinned = ff / 'src/library.rs'
    replace(pinned, '        let mut sha = Sha256::new();',
            '        let d1_start = std::time::Instant::now();\n        let d1_cpu = crate::d1_probe::cpu();\n        crate::d1_probe::event("hash_begin", 0);\n        let mut sha = Sha256::new();')
    # Constrain substitutions to PinnedLocalFile::verify, not inspection code.
    s = pinned.read_text(); end = s.index('    pub fn check(&self)')
    part = s[:end]; rest = s[end:]
    old = '            if n == 0 {'; assert part.count(old) == 1
    part = part.replace(old, '            crate::d1_probe::read(n);\n'+old)
    old = '        let actual: [u8; 32] = sha.finalize().into();'; assert part.count(old) == 1
    part = part.replace(old, old+'\n        crate::d1_probe::hash_end(d1_start.elapsed().as_nanos() as u64, crate::d1_probe::cpu()-d1_cpu);')
    pinned.write_text(part+rest)
    with (lib / 'Cargo.toml').open('a') as f:
        f.write('\n[features]\nd1-countalloc = []\n')
    replace(ff / 'Cargo.toml', '[dependencies]', '[dependencies]\nlibc = "0.2"')
    (lib / 'examples').mkdir(exist_ok=True)
    shutil.copy2(here / 'capabilities.rs', lib / 'examples/nui02d1_capabilities.rs')
    shutil.copy2(here / 'comparison.rs', lib / 'examples/nui02d1_comparison.rs')
    for name in ['study.rs']:
        dest = lib / 'examples/nui02d1.rs'; dest.parent.mkdir(exist_ok=True)
        shutil.copy2(here / name, dest)
    runtime = iso / 'native/liteplayer-runtime'
    (runtime / 'examples').mkdir(exist_ok=True)
    shutil.copy2(here / 'native.rs', runtime / 'examples/nui02d1_native.rs')
    shutil.copy2(here.parent / 'queue_architecture_previous.rs', runtime / 'examples/nui02d1_previous.rs')
    for dest, source in [('src/application.rs', 'wire.rs'), ('src/application_owner.rs', 'owner_negative.rs'), ('src/remote_session.rs','remote_negative.rs')]:
        with (runtime / dest).open('a') as f:
            f.write('\n' + (here / source).read_text())
    modified = ['native/liteplayer-runtime/src/application.rs',
                'native/liteplayer-runtime/src/application_owner.rs', 'native/liteplayer-runtime/src/remote_session.rs', 'native/Cargo.lock',
                'native/liteplayer-ffmpeg/Cargo.toml', 'native/liteplayer-library/src/lib.rs', 'native/liteplayer-library/src/scanner.rs',
                'native/liteplayer-library/src/authorization.rs', 'native/liteplayer-library/Cargo.toml',
                'native/liteplayer-ffmpeg/src/lib.rs', 'native/liteplayer-ffmpeg/src/library.rs']
    evidence.joinpath('isolated-install.json').write_text(json.dumps({
        'isolated': str(iso), 'modified_copy_only': modified,
        'source_files': {str(p.name): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in here.glob('*.rs')},
        'note': 'No production file modified; original traversal and SHA verification reused; hooks are observation/fault injection only.',
    }, indent=2)+'\n')


if __name__ == '__main__':
    main()
