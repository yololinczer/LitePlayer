//! Isolated NUI-02D0 experiment. Copy to the frozen library's examples directory.
//! Uses the existing authorization API; introduces no replacement authority.
use liteplayer_library::*;
use liteplayer_queue::QueueEntryId;
use std::{fs, os::unix::fs::symlink, path::Path, time::Instant};

fn fds() -> usize {
    fs::read_dir("/proc/self/fd").unwrap().count()
}
fn occurrence(n: u128) -> QueueEntryId {
    QueueEntryId::new(n.to_le_bytes()).unwrap()
}
fn row(name: &str, value: impl std::fmt::Display) {
    println!("{name}\t{value}");
}
fn setup(dir: &Path, fixture: &Path) -> (Library, ItemId) {
    fs::create_dir_all(dir.join("music")).unwrap();
    fs::copy(fixture, dir.join("music/a.flac")).unwrap();
    let mut library = Library::open(dir.join("library.db")).unwrap();
    let root = library.add_root(&dir.join("music")).unwrap();
    library.scan(root, &Cancellation::default(), false, |_| {}).unwrap();
    let id = library.reader().unwrap().page(Sort::Title, 100, None).unwrap().rows[0].id;
    (library, id)
}
fn main() {
    let args = std::env::args().collect::<Vec<_>>();
    let out = Path::new(&args[1]);
    let fixture = Path::new(&args[2]);
    fs::create_dir_all(out).unwrap();
    let (mut library, id) = setup(&out.join("leases"), fixture);
    let rev = library.revision().unwrap();
    let mut reader = library.reader().unwrap();
    let before = fds();
    let at = Instant::now();
    let auth = reader.authorize(id, rev, &Cancellation::default()).unwrap();
    row("first_authorize_ns", at.elapsed().as_nanos());
    let single = fds();
    let shared = (1..=100_000).map(|n| auth.queue_source(occurrence(n)).unwrap()).collect::<Vec<_>>();
    assert_eq!(fds(), single);
    assert_ne!(shared[0].0.id, shared[1].0.id);
    assert_eq!(shared[0].0.representation, shared[1].0.representation);
    row("100k_duplicate_shared_lease_fd_delta", fds() - before);
    row("100k_shared_queue_entries_vm", fs::read_to_string("/proc/self/status").unwrap().replace('\n', ";"));
    drop(shared);
    let independent = (0..256).map(|_| reader.authorize(id, rev, &Cancellation::default()).unwrap()).collect::<Vec<_>>();
    assert_eq!(fds() - single, 256);
    row("256_independent_duplicate_authorizations_fd_delta", fds() - single);
    drop(independent);
    let (entry, pinned) = auth.queue_source(occurrence(1)).unwrap();
    let refreshed = reader.authorize(id, rev, &Cancellation::default()).unwrap();
    let (fresh_entry, fresh_pin) = refreshed.queue_source(occurrence(1)).unwrap();
    assert_eq!(entry, fresh_entry);
    assert!(pinned.equivalent(&fresh_pin));
    row("unchanged_reauthorize_identity", "PASS");
    drop(refreshed); drop(fresh_pin);
    // Drop every old lease, then use the existing authority. This is a separate
    // feasibility point, not an exact source-restoring Undo implementation.
    drop(auth); drop(pinned);
    assert_eq!(fds(), before);
    let at = Instant::now();
    let reopened = reader.authorize(id, rev, &Cancellation::default()).unwrap();
    assert_eq!(reopened.queue_source(occurrence(1)).unwrap().0, entry);
    row("unchanged_reopen_after_all_leases_dropped_ns", at.elapsed().as_nanos());
    let (_, pin) = reopened.queue_source(occurrence(1)).unwrap();
    library.set_override(id, OverrideField::Title, Some("unrelated metadata revision")).unwrap();
    assert!(pin.check().is_ok());
    assert!(matches!(reader.authorize(id, rev, &Cancellation::default()), Err(Error::StaleRevision)));
    let current = reader.authorize(id, library.revision().unwrap(), &Cancellation::default()).unwrap();
    assert_eq!(current.queue_source(occurrence(1)).unwrap().0, entry);
    row("revision_drift", "old pin valid; old revision rejected; current revision same entry");
    let cancel = Cancellation::default(); cancel.cancel();
    assert!(reader.authorize(id, library.revision().unwrap(), &cancel).is_err());
    row("cancelled_authorization", "PASS");
    drop(current); drop(reopened); drop(pin);
    assert_eq!(fds(), before);

    for mode in ["deleted", "different_bytes", "same_bytes_new_inode", "symlink", "root_symlink"] {
        let dir = out.join(mode);
        let (library, id) = setup(&dir, fixture);
        let rev = library.revision().unwrap();
        let mut reader = library.reader().unwrap();
        let auth = reader.authorize(id, rev, &Cancellation::default()).unwrap();
        let (entry, pin) = auth.queue_source(occurrence(1)).unwrap();
        let path = dir.join("music/a.flac");
        match mode {
            "deleted" => fs::remove_file(&path).unwrap(),
            "different_bytes" => {
                fs::write(dir.join("replacement"), b"unrelated source").unwrap();
                fs::rename(dir.join("replacement"), &path).unwrap();
            }
            "same_bytes_new_inode" => {
                fs::copy(fixture, dir.join("replacement")).unwrap();
                fs::rename(dir.join("replacement"), &path).unwrap();
            }
            "symlink" => {
                fs::remove_file(&path).unwrap();
                symlink(fixture, &path).unwrap();
            }
            "root_symlink" => {
                fs::rename(dir.join("music"), dir.join("original-root")).unwrap();
                symlink(dir.join("original-root"), dir.join("music")).unwrap();
            }
            _ => unreachable!(),
        }
        let baseline_allowed = pin.check().is_ok();
        let reauthorization_allowed = reader.authorize(id, rev, &Cancellation::default()).is_ok();
        if mode == "root_symlink" {
            // PinnedFile's pathname check follows parent symlinks, whereas the
            // library reopening authority checks the root anchor again.
            assert!(baseline_allowed);
            assert!(!reauthorization_allowed);
        } else {
            assert!(!baseline_allowed);
            assert!(!reauthorization_allowed);
        }
        row(&format!("{mode}_baseline_pin_allowed"), baseline_allowed);
        row(&format!("{mode}_existing_reauthorization_allowed"), reauthorization_allowed);
        if mode == "same_bytes_new_inode" {
            let unchecked_reopen = liteplayer_ffmpeg::PinnedLocalFile::verify(
                fs::File::open(&path).unwrap(), path.clone(), entry.representation.bytes(), || false,
            ).unwrap();
            assert!(!pin.equivalent(&unchecked_reopen));
            row("path_plus_digest_reopen", "REJECTED_WITH_EVIDENCE: different original stamp; original authority rejected");
        }
    }
    // Distinct sources cannot share the same exact descriptor lease. Measure
    // actual retained descriptors, not an extrapolation from Rust type sizes.
    let dir = out.join("distinct");
    fs::create_dir_all(dir.join("music")).unwrap();
    let mut library = Library::open(dir.join("library.db")).unwrap();
    let data = fs::read(fixture).unwrap();
    let needle = b"Track 000";
    let at = data.windows(needle.len()).position(|v| v == needle).unwrap();
    for i in 0..256 {
        let mut bytes = data.clone();
        bytes[at..at+needle.len()].copy_from_slice(format!("Track {i:03}").as_bytes());
        fs::write(dir.join(format!("music/{i}.flac")), bytes).unwrap();
    }
    let root = library.add_root(&dir.join("music")).unwrap();
    library.scan(root, &Cancellation::default(), false, |_| {}).unwrap();
    let rev = library.revision().unwrap();
    let mut reader = library.reader().unwrap();
    let mut cursor = None;
    let mut ids = Vec::new();
    loop {
        let page = reader.page(Sort::Title, 100, cursor.as_ref()).unwrap();
        ids.extend(page.rows.into_iter().map(|v| v.id));
        cursor = page.next;
        if cursor.is_none() { break; }
    }
    assert_eq!(ids.len(), 256);
    let before = fds();
    let leases = ids.into_iter().map(|id| reader.authorize(id, rev, &Cancellation::default()).unwrap()).collect::<Vec<_>>();
    row("256_distinct_sources_retained_fd_delta", fds() - before);
    assert_eq!(fds() - before, 256);
    drop(leases);
    assert_eq!(fds(), before);
    row("distinct_drop_cleanup", "PASS");
    row("exact_lease_release_generalization", "NEEDS_DESIGN_DECISION: root/path and revision revalidation changes availability; Undo must retain exact sources");
    row("status", "PASS_EXPERIMENT_NOT_PRODUCTION_QUALIFICATION");
}
