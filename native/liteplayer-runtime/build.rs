#[path = "src/cre/digest.rs"]
mod digest;
use std::{
    path::{Path, PathBuf},
    process::Command,
};
fn collect(p: &Path, files: &mut Vec<PathBuf>) {
    for item in std::fs::read_dir(p).unwrap() {
        let p = item.unwrap().path();
        if p.is_dir() {
            collect(&p, files);
        } else if p
            .extension()
            .is_some_and(|x| matches!(x.to_str(), Some("rs" | "c" | "h" | "toml" | "slint")))
        {
            files.push(p);
        }
    }
}
fn main() {
    let root = Path::new("..");
    let mut files = Vec::new();
    for item in std::fs::read_dir(root).unwrap() {
        let p = item.unwrap().path();
        if p.is_dir()
            && p.file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with("liteplayer-")
        {
            collect(&p.join("src"), &mut files);
            // Slint markup compiled by a crate's build.rs (liteplayer-app/ui).
            if p.join("ui").is_dir() {
                collect(&p.join("ui"), &mut files);
            }
            files.push(p.join("Cargo.toml"));
            if p.join("build.rs").is_file() {
                files.push(p.join("build.rs"));
            }
        }
    }
    files.extend([root.join("Cargo.lock"), root.join("Cargo.toml")]);
    files.sort();
    let mut h = digest::Sha256::default();
    for p in files {
        println!("cargo:rerun-if-changed={}", p.display());
        h.update(p.strip_prefix(root).unwrap().to_string_lossy().as_bytes())
            .unwrap();
        h.update(std::fs::read(p).unwrap().as_slice()).unwrap();
    }
    let rustc = Command::new(std::env::var("RUSTC").unwrap())
        .arg("-Vv")
        .output()
        .unwrap();
    h.update(&rustc.stdout).unwrap();
    for name in [
        "TARGET",
        "OPT_LEVEL",
        "DEBUG",
        "CARGO_ENCODED_RUSTFLAGS",
        "CARGO_CFG_TARGET_FEATURE",
    ] {
        let value = std::env::var(name).unwrap_or_default();
        h.update(name.as_bytes()).unwrap();
        h.update(value.as_bytes()).unwrap();
    }
    // Diagnostic/default runtime scope has a distinct reviewed fingerprint.
    h.update(
        std::env::var("CARGO_FEATURE_DIAGNOSTICS")
            .unwrap_or_default()
            .as_bytes(),
    )
    .unwrap();
    println!("cargo:rustc-env=LP_CRE_BUILD_FP={}", h.finish());
}
