#!/usr/bin/env python3
"""Instrument only the saved pre-fix source; retain its unverified root behavior."""
import argparse,shutil
from pathlib import Path

def replace(p,a,b):
 s=p.read_text();assert s.count(a)==1,(p,a);p.write_text(s.replace(a,b))
def main():
 p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);a=p.parse_args();e=a.evidence.resolve();b=e/'baseline';repo=Path(__file__).resolve().parents[3]
 assert (e/'initial-hashes.json').exists()
 shutil.copy2(repo/'native/liteplayer-library/src/root_authority_tests.rs',b/'native/liteplayer-library/src/root_authority_tests.rs')
 with (b/'native/liteplayer-library/src/lib.rs').open('a') as f:f.write('\n#[cfg(test)]\nmod root_authority_tests;\n')
 auth=b/'native/liteplayer-library/src/authorization.rs'
 replace(auth,'        if root.join(&relative)','        #[cfg(test)]\n        crate::root_authority_tests::checkpoint("before_pathname_check",None)?;\n        if root.join(&relative)')
 replace(auth,'        let file = open_beneath(&root, &relative)?;','        #[cfg(test)]\n        crate::root_authority_tests::checkpoint("after_pathname_check",None)?;\n        let file = open_beneath(&root, &relative)?;')
 replace(auth,'        if self.revision()? != expected {','        #[cfg(test)]\n        crate::root_authority_tests::checkpoint("before_publish",None)?;\n        if self.revision()? != expected {')
 scanner=b/'native/liteplayer-library/src/scanner.rs'
 replace(scanner,'        .open(root)?;\n    let parts:','        .open(root)?;\n    #[cfg(test)]\n    {\n        crate::root_authority_tests::checkpoint("root_open",Some(&file))?;\n        crate::root_authority_tests::checkpoint("before_root_validation",Some(&file))?;\n        crate::root_authority_tests::checkpoint("root_unchecked",Some(&file))?;\n    }\n    let parts:')
 replace(scanner,'        let path = Path::new("/proc/self/fd")','        #[cfg(test)]\n        crate::root_authority_tests::checkpoint("before_component",Some(&file))?;\n        let path = Path::new("/proc/self/fd")')
 replace(scanner,'            .open(path)?;\n    }','            .open(path)?;\n        #[cfg(test)]\n        crate::root_authority_tests::checkpoint("after_component",Some(&file))?;\n    }')
 target=b/'tests/artifacts'
 if not target.exists():target.symlink_to(repo/'tests/artifacts',target_is_directory=True)
if __name__=='__main__':main()
