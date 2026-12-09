//! Read-only identity checks, entered only by PreparedSource admission.
use super::{Error, digest};
use std::{
    io::Read,
    path::{Path, PathBuf},
    sync::OnceLock,
};
pub fn build_fingerprint() -> &'static str {
    env!("LP_CRE_BUILD_FP")
}
pub(super) struct Identity {
    pub directory: PathBuf,
    pub binary: String,
    pub libraries: String,
    pub platform: String,
}
fn text(path: &Path, limit: usize) -> Result<String, Error> {
    let mut bytes = Vec::with_capacity(limit + 1);
    std::fs::File::open(path)
        .map_err(|_| Error::PreparedRuntimeProfileUncertified)?
        .take((limit + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| Error::PreparedRuntimeProfileUncertified)?;
    if bytes.len() > limit {
        return Err(Error::PreparedRuntimeProfileUncertified);
    }
    String::from_utf8(bytes).map_err(|_| Error::PreparedRuntimeProfileUncertified)
}
fn identity() -> Result<Identity, Error> {
    let versions = liteplayer_ffmpeg::header_versions();
    if versions != liteplayer_ffmpeg::linked_versions() {
        return Err(Error::PreparedRuntimeProfileUncertified);
    }
    // The release desktop loads Qt/VLC as well as the native extension. Keep a
    // fixed cap that includes that ordinary host, not only a bare Python probe.
    // 512KiB maps + 1MiB CPU scratch remain below the inspector design peak.
    let maps = text(Path::new("/proc/self/maps"), 512 * 1024)?;
    let mut binary = None;
    let mut libraries = Vec::with_capacity(8);
    for line in maps.lines() {
        let Some(path) = line.split_whitespace().nth(5) else {
            continue;
        };
        let p = Path::new(path);
        let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
        if name.starts_with("liteplayer_native") && name.ends_with(".so") {
            if binary.as_ref().is_some_and(|old| old != p) {
                return Err(Error::PreparedRuntimeProfileUncertified);
            }
            binary = Some(p.to_path_buf());
        }
        if native_library(name, versions)
            && !libraries.iter().any(|p: &PathBuf| p == Path::new(path))
        {
            if libraries.len() == 8 {
                return Err(Error::PreparedRuntimeProfileUncertified);
            }
            libraries.push(p.to_path_buf());
        }
    }
    if libraries.len() != 5 {
        return Err(Error::PreparedRuntimeProfileUncertified);
    }
    libraries.sort();
    let mut h = digest::Sha256::default();
    for p in libraries {
        h.update(p.to_string_lossy().as_bytes())
            .map_err(|_| Error::PreparedRuntimeProfileUncertified)?;
        h.update(
            digest::file(&p)
                .map_err(|_| Error::PreparedRuntimeProfileUncertified)?
                .as_bytes(),
        )
        .map_err(|_| Error::PreparedRuntimeProfileUncertified)?;
    }
    let binary = binary.ok_or(Error::PreparedRuntimeProfileUncertified)?;
    let directory = binary
        .parent()
        .ok_or(Error::PreparedRuntimeProfileUncertified)?
        .join("assets");
    let cpu = text(Path::new("/proc/cpuinfo"), 1048576)?;
    let mut cpu_hash = digest::Sha256::default();
    for line in cpu.split("\n\n").next().unwrap_or("").lines() {
        let key = line.split(':').next().unwrap_or("").trim();
        if matches!(
            key,
            "vendor_id" | "cpu family" | "model" | "model name" | "stepping" | "flags"
        ) {
            cpu_hash
                .update(line.as_bytes())
                .map_err(|_| Error::PreparedRuntimeProfileUncertified)?;
        }
    }
    let platform = format!(
        "{}:{}:{}:{}:{}",
        std::env::consts::OS,
        std::env::consts::ARCH,
        text(Path::new("/proc/sys/kernel/osrelease"), 256)?.trim(),
        digest::file(Path::new("/etc/os-release"))
            .map_err(|_| Error::PreparedRuntimeProfileUncertified)?,
        cpu_hash.finish()
    );
    Ok(Identity {
        directory,
        binary: digest::file(&binary).map_err(|_| Error::PreparedRuntimeProfileUncertified)?,
        libraries: h.finish(),
        platform,
    })
}
fn native_library(name: &str, versions: liteplayer_ffmpeg::LinkedVersions) -> bool {
    // Qt Multimedia may load its own different FFmpeg ABI into the GUI host.
    // Native's versioned dependencies remain the certified five files. Never
    // combine the unrelated Qt ABI with Native's allocation/runtime identity.
    // Duplicate files for the *same* ABI still make identity() fail closed.
    name == "libc.so.6"
        || [
            ("libavformat.so.", versions.avformat.major),
            ("libavcodec.so.", versions.avcodec.major),
            ("libavutil.so.", versions.avutil.major),
            ("libswresample.so.", versions.swresample.major),
        ]
        .iter()
        .any(|(prefix, major)| {
            name.strip_prefix(prefix).is_some_and(|version| {
                version
                    .split('.')
                    .next()
                    .and_then(|n| n.parse::<u32>().ok())
                    == Some(*major)
            })
        })
}

pub(super) fn current() -> Result<&'static Identity, Error> {
    static CACHE: OnceLock<Result<Identity, Error>> = OnceLock::new();
    CACHE.get_or_init(identity).as_ref().map_err(|e| *e)
}
pub(super) fn manifest() -> Result<String, Error> {
    let identity = current()?;
    text(&identity.directory.join("prepared-cre.profile"), 4096)
}

/// The reviewed allocator is the pinned glibc default. Instrumented evidence
/// permits only these exact read-only counting interposers, never an arbitrary
/// preload or allocator replacement. These files are not shipped with product.
pub(super) fn allocator_environment() -> Result<(), Error> {
    // vars_os() snapshots the entire environment. An unrelated large environment
    // must not allocate an uncharged vector during admission. Query only the
    // allocator/loader settings recognized by the pinned glibc profile instead.
    for key in [
        "MALLOC_ARENA_MAX",
        "MALLOC_ARENA_TEST",
        "MALLOC_CHECK_",
        "MALLOC_MMAP_MAX_",
        "MALLOC_MMAP_THRESHOLD_",
        "MALLOC_MXFAST_",
        "MALLOC_PERTURB_",
        "MALLOC_TOP_PAD_",
        "MALLOC_TRIM_THRESHOLD_",
        "MALLOC_TRACE",
        "GLIBC_TUNABLES",
        "LD_AUDIT",
    ] {
        if std::env::var_os(key).is_some_and(|value| !value.is_empty()) {
            return Err(Error::PreparedRuntimeProfileUncertified);
        }
    }
    if let Some(preload) = std::env::var_os("LD_PRELOAD") {
        let preload = preload
            .to_str()
            .ok_or(Error::PreparedRuntimeProfileUncertified)?;
        if preload.len() > 4096 {
            return Err(Error::PreparedRuntimeProfileUncertified);
        }
        for path in preload.split([':', ' ']).filter(|p| !p.is_empty()) {
            let hash = digest::file(Path::new(path))
                .map_err(|_| Error::PreparedRuntimeProfileUncertified)?;
            if ![
                "23a1df1183a71cd0302708ee67cb23ff28950db383cfe58aa63bfa8a9614b4ad",
                "9fb3de86bede562f05cb76b1484118115e14d52e41832743480a56bf7b806142",
                "ce8a9ccfee5031f34c54c02dc4ab2558c4e408601514f147557f078c4618b8a7",
                "212c82f294015ca41ce7a518e64bed090498fd918934064362537212f6573ee6",
            ]
            .contains(&hash.as_str())
            {
                return Err(Error::PreparedRuntimeProfileUncertified);
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod abi_tests {
    use super::*;
    #[test]
    fn separate_qt_abi_cannot_replace_native_library_identity() {
        let versions = liteplayer_ffmpeg::header_versions();
        for (name, v) in [
            ("libavformat", versions.avformat),
            ("libavcodec", versions.avcodec),
            ("libavutil", versions.avutil),
            ("libswresample", versions.swresample),
        ] {
            assert!(native_library(&format!("{name}.so.{}", v.major), versions));
            assert!(native_library(
                &format!("{name}.so.{}.1.2", v.major),
                versions
            ));
            assert!(!native_library(
                &format!("{name}.so.{}", v.major + 1),
                versions
            ));
            assert!(!native_library(
                &format!("{name}.so.{}.1.2", v.major - 1),
                versions
            ));
            assert!(!native_library(
                &format!("{name}.so.{}x", v.major),
                versions
            ));
        }
        assert!(native_library("libc.so.6", versions));
        assert!(!native_library("libc.so.60", versions));
    }
}
