#!/usr/bin/env python3
"""Stage notices for the dependencies of the native release build."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def collect(manifest, output):
    tree = subprocess.check_output(
        ["cargo", "tree", "--manifest-path", str(manifest), "-p", "liteplayer-app",
         "--locked", "--offline", "--edges", "normal,build", "--prefix", "none",
         "--format", "{p}|{l}"],
        text=True,
    )
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    registry = cargo_home / "registry" / "src"
    # Verified upstream texts for crates that publish no license file;
    # each directory's SOURCE.txt records where the texts came from.
    supplement = Path(manifest).resolve().parent / "third-party-licenses"
    notices = set()
    uncovered = []
    for line in tree.splitlines():
        package, _, expression = line.removesuffix(" (*)").partition("|")
        match = re.match(r"^([A-Za-z0-9_-]+) v([\w.+-]+)", package)
        if not match or match[1].startswith("liteplayer-"):
            continue
        name = f"{match[1]}-{match[2]}"
        source = next(iter(sorted(registry.glob(f"*/{name}"))), None)
        licenses = [] if source is None else sorted(
            p for p in source.iterdir() if p.is_file() and
            p.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT",
                                       "LICENSEREF-", "GPL-", "OFL", "UNLICENSE", "AUTHORS"))
        )
        if source is not None and (source / "LICENSES").is_dir():
            licenses.extend(sorted(p for p in (source / "LICENSES").iterdir() if p.is_file()))
        origin = source
        if not licenses and (supplement / name).is_dir():
            origin = supplement / name
            licenses = sorted(p for p in origin.iterdir() if p.is_file())
        for license_path in licenses:
            dest = output / name / license_path.relative_to(origin)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(license_path, dest)
        if not licenses:
            uncovered.append(name)
        filenames = ", ".join(path.name for path in licenses) or "No top-level notice found"
        if origin != source:
            filenames += " (from native/third-party-licenses)"
        notices.add(f"{name}\t{expression or 'see packaged notices'}\t{filenames}")
    if uncovered:
        sys.exit("No license notice for: " + ", ".join(sorted(set(uncovered)))
                 + ". Add verified texts under native/third-party-licenses/NAME-VERSION/.")
    output.mkdir(parents=True, exist_ok=True)
    (output / "DEPENDENCIES.tsv").write_text(
        "Dependency\tDeclared license expression\tIncluded notices\n"
        + "\n".join(sorted(notices)) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    collect(Path(sys.argv[1]), Path(sys.argv[2]))
