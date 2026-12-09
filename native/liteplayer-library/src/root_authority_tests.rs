//! Test-only deterministic filesystem interleavings. No hooks in library artifacts.
use crate::*;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    cell::RefCell,
    fs::{self, File, OpenOptions},
    io::{Seek, SeekFrom, Write},
    os::unix::{fs::symlink, io::AsRawFd},
    path::{Path, PathBuf},
    rc::Rc,
};

type Hook = Box<dyn FnMut(&str, Option<&File>) -> Result<()>>;
thread_local! {static HOOK: RefCell<Option<Hook>> = RefCell::new(None);}
pub(crate) fn checkpoint(point: &str, file: Option<&File>) -> Result<()> {
    HOOK.with(|h| match h.borrow_mut().as_mut() {
        Some(h) => h(point, file),
        None => Ok(()),
    })
}
struct Installed;
impl Installed {
    fn new(h: Hook) -> Self {
        HOOK.with(|v| { assert!(v.borrow().is_none()); *v.borrow_mut() = Some(h); });
        Self
    }
}
impl Drop for Installed {
    fn drop(&mut self) { HOOK.with(|h| *h.borrow_mut() = None); }
}
fn fd_snapshot(base: &Path) -> Vec<Value> {
    let mut result = Vec::new();
    for entry in fs::read_dir("/proc/self/fd").unwrap().flatten() {
        if let Ok(target) = fs::read_link(entry.path()) {
            if target.starts_with(base) {
                result.push(json!({"fd":entry.file_name().to_string_lossy(),"target":target}));
            }
        }
    }
    result
}
fn source_fd_count(snapshot: &[Value]) -> usize {
    snapshot.iter().filter(|v| {
        let path=Path::new(v["target"].as_str().unwrap());
        !path.file_name().unwrap().to_string_lossy().starts_with("library.")
    }).count()
}
fn encoded(path: &Path) -> String {
    Sha256::digest(fs::read(path).unwrap()).iter().map(|b| format!("{b:02x}")).collect()
}
fn swapped(dir: &Path) {
    fs::rename(dir.join("parent/root"), dir.join("original-root")).unwrap();
    fs::rename(dir.join("replacement"), dir.join("parent/root")).unwrap();
}
fn seed(path: &Path) {
    assert!(std::process::Command::new("ffmpeg")
        .args(["-v","error","-nostdin","-f","lavfi","-i",
            "sine=frequency=440:sample_rate=48000:duration=0.2","-ac","2",
            "-c:a","flac","-metadata","title=RootAuthorityFixture","-y"])
        .arg(path).status().unwrap().success());
}

#[test]
fn deterministic_root_authority_matrix() {
    // This env is set only when compiling the isolated historical test artifact.
    let historical = option_env!("NUI_D1_1_BASELINE").is_some();
    let preserve = std::env::var_os("NUI_ROOT_CASE_DIR").is_some();
    let base = std::env::var_os("NUI_ROOT_CASE_DIR").map(PathBuf::from).unwrap_or_else(|| {
        PathBuf::from("/tmp").join(format!("liteplayer-root-authority-{}-{}", std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()))
    });
    fs::create_dir_all(&base).unwrap();
    let base = base.canonicalize().unwrap();
    let audio = base.join("seed.flac"); seed(&audio);
    let mut rows = Vec::new();
    for mode in ["unchanged", "authorized_hardlink", "swap_before_path_check",
        "swap_before_root_open", "swap_after_root_open", "swap_after_root_validation",
        "root_symlink", "root_symlink_before_open", "intermediate_symlink", "final_symlink",
        "parent_renamed", "media_inode", "media_bytes", "digest_mismatch",
        "cancel_traversal", "root_open_error", "root_metadata_error_injected",
        "stale_revision"] {
        let dir = base.join(mode); assert!(!dir.exists(), "fresh case directory required");
        fs::create_dir_all(dir.join("parent/root/sub")).unwrap();
        fs::create_dir_all(dir.join("replacement/sub")).unwrap();
        let root_path = dir.join("parent/root"); let media = root_path.join("sub/track.flac");
        fs::copy(&audio, &media).unwrap();
        // Hardlink BEFORE scan: link-count/ctime changes must not cause rejection.
        fs::hard_link(&media, dir.join("replacement/sub/track.flac")).unwrap();
        let mut lib = Library::open(dir.join("library.db")).unwrap();
        let root = lib.add_root(&root_path).unwrap();
        lib.scan(root, &Cancellation::default(), true, |_| {}).unwrap();
        let mut reader = lib.reader().unwrap();
        let item = reader.page(Sort::Title, 100, None).unwrap().rows[0].id;
        let revision = lib.revision().unwrap();
        let candidate = reader.resolve(item, revision).unwrap();
        let initial_media = Stamp::read(&fs::metadata(&media).unwrap());
        let digest = encoded(&media);
        let expected_anchor: String = lib.conn.query_row("SELECT anchor FROM nl_roots WHERE id=?",[root.0],|q|q.get(0)).unwrap();
        let other_anchor = crate::scanner::root_anchor(&fs::metadata(dir.join("replacement")).unwrap());
        assert_ne!(expected_anchor, other_anchor);
        assert_eq!(initial_media, Stamp::read(&fs::metadata(dir.join("replacement/sub/track.flac")).unwrap()));
        if mode == "digest_mismatch" {
            let mut bytes = fs::read(&media).unwrap();
            *bytes.last_mut().unwrap() ^= 255;
            fs::write(&media, bytes).unwrap();
            let stamp = Stamp::read(&fs::metadata(&media).unwrap());
            lib.conn.execute("UPDATE nl_locations SET stamp=?", [format!("{stamp:?}")]).unwrap();
            assert_ne!(encoded(&media), digest);
        }
        let trace = Rc::new(RefCell::new(Vec::new())); let log = trace.clone();
        let cancel = Cancellation::default(); let stop = cancel.clone(); let d = dir.clone();
        let db = lib.path().to_owned(); let mut fired = false;
        let before = fd_snapshot(&dir);
        let hook = Installed::new(Box::new(move |point, file| {
            let mut event = json!({"point":point});
            if let Some(file) = file {
                event["fd"] = json!(file.as_raw_fd());
                event["target"] = json!(fs::read_link(format!("/proc/self/fd/{}",file.as_raw_fd())).unwrap());
                event["anchor"] = json!(crate::scanner::root_anchor(&file.metadata()?));
                event["stamp"] = json!(format!("{:?}", Stamp::read(&file.metadata()?)));
                event["fdinfo"] = json!(fs::read_to_string(format!("/proc/self/fdinfo/{}",file.as_raw_fd())).unwrap());
            }
            log.borrow_mut().push(event);
            let target = match mode {
                "swap_before_path_check" | "root_symlink" => point == "before_pathname_check",
                "swap_before_root_open" | "root_symlink_before_open" | "root_open_error" => point == "after_pathname_check",
                "swap_after_root_open" => point == "root_open",
                "swap_after_root_validation" | "parent_renamed" => point == if historical {"root_unchecked"} else {"root_validated"},
                "root_metadata_error_injected" => point == "before_root_validation",
                "intermediate_symlink" | "final_symlink" | "media_inode" | "media_bytes" | "cancel_traversal" => point == "before_component",
                "stale_revision" => point == "before_publish",
                _ => false,
            };
            if !target || fired { return Ok(()); } fired = true;
            match mode {
                "swap_before_path_check" | "swap_before_root_open" | "swap_after_root_open" | "swap_after_root_validation" => swapped(&d),
                "root_symlink" | "root_symlink_before_open" => {fs::rename(d.join("parent/root"),d.join("original-root")).unwrap();symlink(d.join("original-root"),d.join("parent/root")).unwrap();},
                "parent_renamed" => {fs::rename(d.join("parent"),d.join("original-parent")).unwrap();fs::create_dir(d.join("parent")).unwrap();fs::rename(d.join("replacement"),d.join("parent/root")).unwrap();},
                "intermediate_symlink" => {fs::rename(d.join("parent/root/sub"),d.join("original-sub")).unwrap();symlink(d.join("original-sub"),d.join("parent/root/sub")).unwrap();},
                "final_symlink" => {fs::rename(d.join("parent/root/sub/track.flac"),d.join("original.flac")).unwrap();symlink(d.join("original.flac"),d.join("parent/root/sub/track.flac")).unwrap();},
                "media_inode" => {fs::copy(d.join("replacement/sub/track.flac"),d.join("new.flac")).unwrap();fs::rename(d.join("new.flac"),d.join("parent/root/sub/track.flac")).unwrap();},
                "media_bytes" => {let p=d.join("parent/root/sub/track.flac");let last=fs::read(&p).unwrap().last().copied().unwrap() ^ 255;let mut f=OpenOptions::new().write(true).open(&p).unwrap();f.seek(SeekFrom::End(-1)).unwrap();f.write_all(&[last]).unwrap();},
                "cancel_traversal" => stop.cancel(),
                "root_open_error" => {fs::rename(d.join("parent/root"),d.join("original-root")).unwrap();fs::write(d.join("parent/root"),b"not a directory").unwrap();},
                "root_metadata_error_injected" => return Err(Error::Io(std::io::Error::other("test-only root metadata failure"))),
                "stale_revision" => {Library::open(&db).unwrap().set_override(item,OverrideField::Title,Some("revision changed")).unwrap();},
                _ => unreachable!(),
            }
            Ok(())
        }));
        let result = reader.authorize(item, revision, &cancel); drop(hook);
        let events = trace.borrow();
        let success = matches!(mode,"unchanged"|"authorized_hardlink"|"swap_after_root_open"|"swap_after_root_validation"|"parent_renamed") || (historical && mode=="swap_before_root_open");
        assert_eq!(result.is_ok(), success, "{mode}: {result:?} {events:?}");
        match mode {
            "swap_before_root_open" if !historical => {assert!(matches!(result,Err(Error::SourceChanged)));assert!(events.iter().any(|e|e["point"]=="root_mismatch"));assert!(!events.iter().any(|e|e["point"]=="before_component"));},
            "cancel_traversal" => assert!(matches!(result,Err(Error::Cancelled))),
            "stale_revision" => assert!(matches!(result,Err(Error::StaleRevision))),
            "root_metadata_error_injected" | "root_open_error" => assert!(matches!(result,Err(Error::Io(_)))),
            _ => {},
        }
        if success {
            let granted = result.as_ref().unwrap().candidate();
            assert_eq!(granted.canonical,candidate.canonical); assert_eq!(granted.selected,candidate.selected);
            assert_eq!(granted.digest,candidate.digest); assert_eq!(granted.stamp,candidate.stamp);
            let stage=if historical {"root_unchecked"} else {"root_validated"};
            let validated=events.iter().find(|e|e["point"]==stage).unwrap();
            let traversal=events.iter().find(|e|e["point"]=="before_component").unwrap();
            assert_eq!(validated["fd"],traversal["fd"]);
            assert_eq!(validated["anchor"],traversal["anchor"]);
            if !(historical && mode=="swap_before_root_open") {assert_eq!(validated["anchor"],expected_anchor);}
        }
        let error = result.as_ref().err().map(|e|format!("{e:?}"));
        let during = fd_snapshot(&dir);
        assert_eq!(source_fd_count(&during),source_fd_count(&before)+usize::from(success),"{mode} source FD publication");
        drop(result); let after = fd_snapshot(&dir); assert_eq!(source_fd_count(&after),source_fd_count(&before),"{mode} source cleanup");
        let stored: String=lib.conn.query_row("SELECT anchor FROM nl_roots WHERE id=?",[root.0],|q|q.get(0)).unwrap();assert_eq!(stored,expected_anchor,"anchor never auto-renewed");
        if mode.starts_with("swap_") || mode=="parent_renamed" {assert_eq!(Stamp::read(&fs::metadata(&media).unwrap()),initial_media);assert_eq!(encoded(&media),digest);}
        drop(reader); drop(lib);
        let retired=fd_snapshot(&dir);assert!(retired.is_empty(),"{mode}: all owner FD cleanup {retired:?}");
        rows.push(json!({"mode":mode,"historical":historical,"expected_root_anchor":expected_anchor,"replacement_root_anchor":other_anchor,"media_stamp":format!("{initial_media:?}"),"encoded_sha256":digest,"candidate":format!("{candidate:?}"),"accepted":success,"error":error,"trace":*events,"fd_before":before,"fd_during":during,"fd_after":after,"fd_after_owners_drop":retired}));
    }
    // Retain original public utility restrictions without a library DB.
    for path in ["", "../x", "/tmp/x"] {assert!(open_beneath(&base,Path::new(path)).is_err());}
    assert!(open_beneath(&base,Path::new(&vec!["x";65].join("/"))).is_err());
    let output=base.join("results.json");fs::write(&output,serde_json::to_vec_pretty(&rows).unwrap()).unwrap();
    println!("root authority matrix: {} cases PASS; historical={historical}; {}",rows.len(),output.display());
    if !preserve {fs::remove_dir_all(&base).unwrap();}
}
