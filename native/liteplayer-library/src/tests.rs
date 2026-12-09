use super::*;
use std::{
    fs::{self, File, OpenOptions},
    os::unix::{ffi::OsStringExt, fs::symlink},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};
static NEXT: AtomicU64 = AtomicU64::new(0);
struct Temp(PathBuf);
impl Temp {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "liteplayer-library-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(&path).unwrap();
        Self(path)
    }
    fn db(&self) -> PathBuf {
        self.0.join("library.db")
    }
    fn root(&self) -> PathBuf {
        let p = self.0.join("music");
        fs::create_dir_all(&p).unwrap();
        p
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}
fn meta(title: &str) -> Metadata {
    Metadata {
        title: title.into(),
        artists: vec!["brakence".into(), "Guest".into()],
        album: "hypochondriac".into(),
        album_artist: "Various Artists".into(),
        ..Metadata::default()
    }
}
fn audio(path: &Path, frequency: u32) {
    assert!(
        std::process::Command::new("ffmpeg")
            .args([
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                &format!("sine=frequency={frequency}:sample_rate=48000:duration=0.4"),
                "-ac",
                "2",
                "-c:a",
                "flac",
                "-metadata",
                "title=FileTitle000",
                "-metadata",
                "artist=brakence",
                "-metadata",
                "album=hypochondriac",
                "-metadata",
                "album_artist=Various Artists",
                "-metadata",
                "track=2/8",
                "-metadata",
                "disc=1/2",
                "-y"
            ])
            .arg(path)
            .status()
            .unwrap()
            .success()
    );
}
fn all(l: &Library) -> Vec<ItemSummary> {
    l.reader()
        .unwrap()
        .page(Sort::Title, 100, None)
        .unwrap()
        .rows
}
#[test]
fn unicode_and_punctuation_contract() {
    for (a, b) in [
        ("STRASSE", "Straße"),
        ("Beyoncé", "Beyonce\u{301}"),
        ("ЁЖИК", "ежик"),
        ("10,000 gecs", "10000 gecs"),
        ("BRÁKENCE — Hypochondriac", "brakence hypochondriac"),
        ("ＡＢＣ", "abc"),
    ] {
        assert_eq!(normalize(a), normalize(b));
    }
    for c in 1..1000 {
        let input = format!("Ä{}\u{301}—Ё", char::from_u32(c).unwrap());
        assert_eq!(normalize(&normalize(&input)), normalize(&input));
    }
}
#[test]
fn identity_evidence_and_adversarial_reuse() {
    let a = Stamp {
        dev: 1,
        ino: 2,
        size: 3,
        mtime: 4,
        mtime_ns: 5,
        ctime: 6,
        ctime_ns: 7,
        birth_ns: Some(8),
    };
    let mut b = a;
    b.ctime += 1;
    assert_eq!(
        identity(a, a, [1; 32], [1; 32], [2; 32], [2; 32]),
        IdentityDecision::Unchanged
    );
    assert_eq!(
        identity(a, b, [1; 32], [3; 32], [2; 32], [2; 32]),
        IdentityDecision::SameAudioNewRepresentation
    );
    assert_eq!(
        identity(a, b, [1; 32], [3; 32], [2; 32], [4; 32]),
        IdentityDecision::DifferentAudio
    );
    b.birth_ns = Some(9);
    assert_eq!(
        identity(a, b, [1; 32], [1; 32], [2; 32], [2; 32]),
        IdentityDecision::Ambiguous
    );
    b = a;
    b.birth_ns = None;
    assert_eq!(
        identity(b, b, [1; 32], [3; 32], [2; 32], [2; 32]),
        IdentityDecision::Ambiguous
    );
}
#[test]
fn metadata_distinct_items_multi_credit_and_override() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    let ids = l.import_metadata(&[meta("Same"), meta("Same")]).unwrap();
    assert_ne!(ids[0], ids[1]);
    assert_eq!(
        l.reader().unwrap().detail(ids[0]).unwrap().original.artists,
        vec!["brakence", "Guest"]
    );
    l.set_override(ids[0], OverrideField::Title, Some("User title"))
        .unwrap();
    l.set_override(ids[0], OverrideField::Artist, Some("User artist"))
        .unwrap();
    l.set_override(ids[0], OverrideField::Album, Some("User album"))
        .unwrap();
    l.set_override(
        ids[0],
        OverrideField::AlbumArtist,
        Some("User album artist"),
    )
    .unwrap();
    let mut r = l.reader().unwrap();
    let d = r.detail(ids[0]).unwrap();
    assert_eq!(d.original.title, "Same");
    assert_eq!(d.overrides.artist.as_deref(), Some("User artist"));
    assert_eq!(
        r.search(
            &SearchQuery::new("user title", 100),
            &Cancellation::default()
        )
        .unwrap()
        .hits[0]
            .item
            .id,
        ids[0]
    );
    let a = r.artists("user artist", 100).unwrap().remove(0);
    assert_eq!(
        r.page(Sort::Artist(a.id), 100, None).unwrap().rows[0].id,
        ids[0]
    );
    let old = r.artists("guest", 100).unwrap().remove(0);
    assert_eq!(old.tracks, 1);
    assert_eq!(
        r.page(Sort::Artist(old.id), 100, None).unwrap().rows[0].id,
        ids[1]
    );
    l.integrity_check().unwrap();
}
#[test]
fn bounded_atomic_batches() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    let mut bad = meta("x");
    bad.title = "x".repeat(MAX_TEXT + 1);
    assert!(l.import_metadata(&[meta("ok"), bad]).is_err());
    assert_eq!(l.count().unwrap(), 0);
    assert!(l.import_metadata(&vec![meta("x"); 129]).is_err());
    assert_eq!(l.count().unwrap(), 0);
}
#[test]
fn ranking_multilingual_and_literal_query() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    let mut accent = meta("Beyoncé Étoile");
    accent.artists = vec!["Straße".into()];
    let mut ru = meta("Жёлтые листья");
    ru.album = "Осень".into();
    let ids = l
        .import_metadata(&[
            meta("brakence"),
            meta("brakence hypochondriac"),
            meta("Other"),
            accent,
            ru,
            meta("100 gecs 10,000 gecs"),
        ])
        .unwrap();
    let mut r = l.reader().unwrap();
    for (q, id) in [
        ("brakence", ids[0]),
        ("brakence hypochondriac", ids[1]),
        ("beyonce eto", ids[3]),
        ("STRASSE", ids[3]),
        ("желтые осень", ids[4]),
        ("100 gecs 10000", ids[5]),
    ] {
        let result = r
            .search(&SearchQuery::new(q, 100), &Cancellation::default())
            .unwrap();
        assert!(!result.hits.is_empty(), "{q}");
        assert_eq!(result.hits[0].item.id, id, "{q}");
    }
    for q in ["\" OR title:*", "NEAR(a b)", "-", ""] {
        assert!(
            r.search(&SearchQuery::new(q, 100), &Cancellation::default())
                .is_ok()
        );
    }
    assert!(
        r.search(&SearchQuery::new("x", 101), &Cancellation::default())
            .is_err()
    );
    let mut q = SearchQuery::new("brakence", 100);
    q.field = SearchField::Title;
    assert_eq!(
        r.search(&q, &Cancellation::default()).unwrap().hits.len(),
        2
    );
    q.field = SearchField::AlbumArtist;
    q.text = "various".into();
    assert_eq!(
        r.search(&q, &Cancellation::default()).unwrap().hits.len(),
        6
    );
}
#[test]
fn keyset_revisions_stable_ties_all_sorts() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    for batch in 0..8 {
        l.import_metadata(
            &(0..128)
                .map(|i| {
                    let mut m = meta(&format!("title {}", (batch * 128 + i) % 17));
                    m.disc = i % 3;
                    m.track = i % 8;
                    m
                })
                .collect::<Vec<_>>(),
        )
        .unwrap();
    }
    for sort in [
        Sort::Title,
        Sort::RecentlyAdded,
        Sort::Album(l.reader().unwrap().albums("hypo", 1).unwrap()[0].id),
        Sort::Artist(l.reader().unwrap().artists("brak", 1).unwrap()[0].id),
    ] {
        let mut reader = l.reader().unwrap();
        let mut cursor = None;
        let mut ids = std::collections::BTreeSet::new();
        loop {
            let page = reader.page(sort, 73, cursor.as_ref()).unwrap();
            if matches!(sort, Sort::Album(_)) {
                assert_eq!(page.track_numbers.len(), page.rows.len());
                for row in &page.rows {
                    let index = (row.id.0 - 1) % 128;
                    assert_eq!(page.track_numbers.get(&row.id), Some(&(index % 3, index % 8)));
                }
            } else {
                assert!(page.track_numbers.is_empty());
            }
            for row in page.rows {
                assert!(ids.insert(row.id));
            }
            cursor = page.next;
            if cursor.is_none() {
                break;
            }
        }
        assert_eq!(ids.len(), 1024);
    }
    let mut r = l.reader().unwrap();
    let p = r.page(Sort::Title, 10, None).unwrap();
    assert!(matches!(
        r.page(Sort::RecentlyAdded, 10, p.next.as_ref()),
        Err(Error::StaleRevision)
    ));
    l.set_override(p.rows[0].id, OverrideField::Title, Some("changed"))
        .unwrap();
    assert!(matches!(
        r.page(Sort::Title, 10, p.next.as_ref()),
        Err(Error::StaleRevision)
    ));
}
#[test]
fn repair_cancellation_is_explicit_and_restartable() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    l.import_metadata(&[meta("FindMe")]).unwrap();
    let c = Cancellation::default();
    c.cancel();
    assert!(matches!(l.rebuild_search(&c), Err(Error::Cancelled)));
    assert!(matches!(
        l.reader()
            .unwrap()
            .search(&SearchQuery::new("findme", 10), &Cancellation::default()),
        Err(Error::Unavailable)
    ));
    drop(l);
    let mut l = Library::open(t.db()).unwrap();
    l.rebuild_search(&Cancellation::default()).unwrap();
    assert_eq!(
        l.reader()
            .unwrap()
            .search(&SearchQuery::new("findme", 10), &Cancellation::default())
            .unwrap()
            .hits
            .len(),
        1
    );
    l.integrity_check().unwrap();
}
#[test]
fn hundred_open_close_and_search_supersessions() {
    let t = Temp::new();
    {
        let mut l = Library::open(t.db()).unwrap();
        l.import_metadata(&[meta("brakence")]).unwrap();
    }
    for _ in 0..100 {
        let l = Library::open(t.db()).unwrap();
        l.integrity_check().unwrap();
        let mut service = SearchService::start(t.db()).unwrap();
        let mut old = 0;
        for q in ["b", "br", "bra", "brak", "brakence"] {
            old = service.submit(SearchQuery::new(q, 10)).unwrap();
        }
        let result = service.wait(old, Duration::from_secs(5)).unwrap().unwrap();
        assert_eq!(result.generation, old);
        assert_eq!(result.results.unwrap().hits.len(), 1);
        assert!(matches!(
            service.wait(old - 1, Duration::ZERO),
            Err(Error::Cancelled)
        ));
        service.shutdown().unwrap();
    }
    let c = Cancellation::default();
    c.cancel();
    assert!(matches!(
        LibraryReader::open(t.db())
            .unwrap()
            .search(&SearchQuery::new("b", 10), &c),
        Err(Error::Cancelled)
    ));
}
#[test]
fn real_scanner_incremental_tag_rename_move_hardlink_duplicate() {
    let t = Temp::new();
    let root = t.root();
    audio(&root.join("song.flac"), 440);
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(&root).unwrap();
    let a = l
        .scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!((a.parsed, a.errors), (1, 0));
    let id = all(&l)[0].id;
    l.set_override(id, OverrideField::Title, Some("My title"))
        .unwrap();
    let a = l
        .scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!((a.parsed, a.unchanged), (0, 1));
    let f = root.join("song.flac");
    let mut bytes = fs::read(&f).unwrap();
    let at = bytes
        .windows(12)
        .position(|b| b == b"FileTitle000")
        .unwrap();
    bytes[at..at + 12].copy_from_slice(b"FileTitle111");
    fs::write(&f, bytes).unwrap();
    l.scan(rid, &Cancellation::default(), true, |_| {}).unwrap();
    let d = l.reader().unwrap().detail(id).unwrap();
    assert_eq!(d.original.title, "FileTitle111");
    assert_eq!(d.summary.title, "My title");
    fs::rename(&f, root.join("renamed.flac")).unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!(l.count().unwrap(), 1);
    fs::hard_link(root.join("renamed.flac"), root.join("hard.flac")).unwrap();
    fs::copy(root.join("renamed.flac"), root.join("copy.flac")).unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!(l.count().unwrap(), 2);
    assert!(
        all(&l)
            .iter()
            .any(|x| l.reader().unwrap().detail(x.id).unwrap().possible_duplicate == Some(id))
    );
    let other = t.0.join("second");
    fs::create_dir(&other).unwrap();
    let r2 = l.add_root(&other).unwrap();
    fs::rename(root.join("renamed.flac"), other.join("moved.flac")).unwrap();
    l.scan(r2, &Cancellation::default(), false, |_| {}).unwrap();
    assert_eq!(l.count().unwrap(), 2);
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    l.integrity_check().unwrap();
}
#[test]
fn removed_root_disappears_from_browsing_and_can_be_replaced() {
    let temp = Temp::new();
    let root = temp.root();
    let original_file = root.join("original.flac");
    audio(&original_file, 440);
    let mut library = Library::open(temp.db()).unwrap();
    let root_id = library.add_root(&root).unwrap();
    let cancel = Cancellation::default();
    library.scan(root_id, &cancel, false, |_| {}).unwrap();
    let original = all(&library)[0].id;
    library
        .set_override(original, OverrideField::Title, Some("Original track"))
        .unwrap();
    library.edit_playlist(PlaylistEdit::Create("Favorites".into())).unwrap();
    let playlist = library.reader().unwrap().playlists().unwrap()[0].id;
    library.edit_playlist(PlaylistEdit::Add(playlist, vec![original])).unwrap();

    library.remove_root(&root).unwrap();
    assert!(original_file.is_file());
    let mut reader = library.reader().unwrap();
    assert!(reader.page(Sort::Title, 10, None).unwrap().rows.is_empty());
    assert!(reader.search(&SearchQuery::new("Original", 10), &cancel).unwrap().hits.is_empty());
    for kind in [EntityKind::Artists, EntityKind::Albums] {
        assert!(reader.entity_page(kind, "", 10, None).unwrap().rows.is_empty());
    }
    let (_, _, tracks) = reader.playlist_tracks(playlist).unwrap();
    assert_eq!(tracks[0].item.id, original);
    assert!(!tracks[0].item.available);

    assert_eq!(library.add_root(&root).unwrap(), root_id);
    library.scan(root_id, &cancel, false, |_| {}).unwrap();
    assert_eq!(all(&library)[0].id, original);
    fs::rename(&root, temp.0.join("original-directory")).unwrap();
    fs::create_dir(&root).unwrap();
    audio(&root.join("replacement.flac"), 880);
    assert!(matches!(library.add_root(&root), Err(Error::SourceChanged)));
    library.remove_root(&root).unwrap();
    assert_eq!(library.add_root(&root).unwrap(), root_id);
    library.scan(root_id, &cancel, false, |_| {}).unwrap();
    let rows = all(&library);
    assert_eq!(rows.len(), 1);
    assert_ne!(rows[0].id, original);
    assert!(rows[0].available);
    assert_eq!(reader.playlist_tracks(playlist).unwrap().2[0].item.id, original);
    assert!(!reader.detail(original).unwrap().summary.available);
    assert!(reader.search(&SearchQuery::new("Original", 10), &cancel).unwrap().hits.is_empty());
}

#[test]
fn registered_folder_101_can_be_listed_and_removed() {
    let temp = Temp::new();
    let mut library = Library::open(temp.db()).unwrap();
    let paths = (0..101)
        .map(|index| {
            let path = temp.0.join(format!("folder-{index:03}"));
            fs::create_dir(&path).unwrap();
            library.add_root(&path).unwrap();
            path
        })
        .collect::<Vec<_>>();
    assert_eq!(library.roots().unwrap(), paths);
    let last = paths.last().unwrap();
    library.remove_root(last).unwrap();
    assert_eq!(library.roots().unwrap(), paths[..100]);
    assert!(last.is_dir());
}

#[test]
fn resolve_and_authorize_use_another_registered_location() {
    let temp = Temp::new();
    let first_root = temp.root();
    let second_root = temp.0.join("other-music");
    fs::create_dir(&second_root).unwrap();
    let first = first_root.join("track.flac");
    let second = second_root.join("track.flac");
    audio(&first, 440);
    fs::hard_link(&first, &second).unwrap();
    let mut library = Library::open(temp.db()).unwrap();
    let cancel = Cancellation::default();
    for path in [&first_root, &second_root] {
        let root = library.add_root(path).unwrap();
        library.scan(root, &cancel, false, |_| {}).unwrap();
    }
    let rows = all(&library);
    assert_eq!(rows.len(), 1);
    let id = rows[0].id;
    let revision = library.revision().unwrap();
    let mut reader = library.reader().unwrap();
    let preferred = reader.authorize(id, revision, &cancel).unwrap();
    assert_eq!(preferred.candidate().path, first);
    // Moving the containing directory leaves both hard links' file stamps intact.
    fs::rename(&first_root, temp.0.join("moved")).unwrap();
    assert_eq!(reader.resolve(id, revision).unwrap().path, second);
    let alternate = reader.authorize(id, revision, &cancel).unwrap();
    assert_eq!(alternate.candidate().path, second);
    assert_eq!(alternate.candidate().canonical, preferred.candidate().canonical);
    assert_eq!(alternate.candidate().selected, preferred.candidate().selected);

    // A matching file stamp through a replaced root is not enough to authorize it.
    symlink(&second_root, &first_root).unwrap();
    assert_eq!(reader.authorize(id, revision, &cancel).unwrap().candidate().path, second);
    fs::remove_file(temp.0.join("moved/track.flac")).unwrap();
    let after_unlink = reader.authorize(id, revision, &cancel).unwrap();
    assert_eq!(after_unlink.candidate().path, second);
    assert_eq!(after_unlink.candidate().digest, preferred.candidate().digest);
    fs::write(&second, b"not the same track").unwrap();
    assert!(matches!(reader.authorize(id, revision, &cancel), Err(Error::SourceChanged)));
    cancel.cancel();
    assert!(matches!(reader.authorize(id, revision, &cancel), Err(Error::Cancelled)));
}

#[test]
fn real_scanner_content_change_missing_unavailable_and_cancel() {
    let t = Temp::new();
    let root = t.root();
    let file = root.join("song.flac");
    audio(&file, 440);
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(&root).unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    let id = all(&l)[0].id;
    let second = t.0.join("new.flac");
    audio(&second, 880);
    fs::write(&file, fs::read(second).unwrap()).unwrap();
    l.scan(rid, &Cancellation::default(), true, |_| {}).unwrap();
    assert_eq!(l.count().unwrap(), 2);
    assert!(!l.reader().unwrap().detail(id).unwrap().summary.available);
    fs::rename(&root, t.0.join("disconnected")).unwrap();
    assert!(matches!(
        l.scan(rid, &Cancellation::default(), false, |_| {}),
        Err(Error::Unavailable)
    ));
    assert_eq!(l.count().unwrap(), 2);
    fs::rename(t.0.join("disconnected"), &root).unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    let c = Cancellation::default();
    let n = l.count().unwrap();
    let result = l.scan(rid, &c, true, |_| c.cancel()).unwrap();
    assert!(result.cancelled && !result.completed);
    assert_eq!(l.count().unwrap(), n);
    fs::remove_file(&file).unwrap();
    let a = l
        .scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!(a.missing, 1);
    assert!(all(&l).iter().all(|r| !r.available));
}
#[test]
fn paths_non_utf8_symlinks_corruption_and_huge_tags() {
    let t = Temp::new();
    let root = t.root();
    let name = std::ffi::OsString::from_vec(b"nonutf-\xff.flac".to_vec());
    audio(&root.join(name), 440);
    symlink(&root, root.join("loop")).unwrap();
    symlink("/etc/passwd", root.join("outside.mp3")).unwrap();
    fs::write(root.join("bad.mp3"), b"not mp3").unwrap();
    let mut id3 = b"ID3\x04\0\0\x7f\x7f\x7f\x7f".to_vec();
    id3.resize(128, 0);
    fs::write(root.join("huge.mp3"), id3).unwrap();
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(&root).unwrap();
    let a = l
        .scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!((a.parsed, a.errors), (1, 2));
    let mut r = l.reader().unwrap();
    let auth = r
        .authorize(
            all(&l)[0].id,
            l.revision().unwrap(),
            &Cancellation::default(),
        )
        .unwrap();
    assert!(
        auth.candidate()
            .path
            .as_os_str()
            .as_encoded_bytes()
            .contains(&255)
    );
    assert!(open_beneath(&root, Path::new("../new.flac")).is_err());
    assert!(open_beneath(&root, Path::new("loop/non.flac")).is_err());
}
#[test]
fn lookup_authentication_rejects_stale_or_changed_and_pins_descriptor() {
    let t = Temp::new();
    let root = t.root();
    audio(&root.join("song.flac"), 440);
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(&root).unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    let id = all(&l)[0].id;
    let rev = l.revision().unwrap();
    let mut r = l.reader().unwrap();
    let auth = r.authorize(id, rev, &Cancellation::default()).unwrap();
    let (e1, p1) = auth
        .queue_source(liteplayer_queue::QueueEntryId::new([1; 16]).unwrap())
        .unwrap();
    let (e2, _) = auth
        .queue_source(liteplayer_queue::QueueEntryId::new([2; 16]).unwrap())
        .unwrap();
    assert_ne!(e1.id, e2.id);
    assert_eq!(e1.representation, e2.representation);
    assert!(p1.check().is_ok());
    l.set_override(id, OverrideField::Title, Some("new"))
        .unwrap();
    assert!(matches!(
        r.authorize(id, rev, &Cancellation::default()),
        Err(Error::StaleRevision)
    ));
    fs::rename(root.join("song.flac"), root.join("old.flac")).unwrap();
    audio(&root.join("song.flac"), 880);
    assert!(p1.check().is_err());
    assert!(matches!(
        r.authorize(id, l.revision().unwrap(), &Cancellation::default()),
        Err(Error::SourceChanged)
    ));
}
#[test]
fn writer_busy_is_bounded_and_reader_is_independent() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    l.import_metadata(&[meta("Old")]).unwrap();
    let other = rusqlite::Connection::open(t.db()).unwrap();
    other.execute_batch("BEGIN IMMEDIATE").unwrap();
    let start = std::time::Instant::now();
    assert!(matches!(
        l.import_metadata(&[meta("New")]),
        Err(Error::Busy)
    ));
    assert!(start.elapsed() < Duration::from_secs(1));
    assert_eq!(all(&l).len(), 1);
    other.execute_batch("ROLLBACK").unwrap();
    l.integrity_check().unwrap();
}
#[test]
fn per_root_scan_lock_releases_and_interrupted_epoch_recovers() {
    let t = Temp::new();
    let root = t.root();
    audio(&root.join("song.flac"), 440);
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(root).unwrap();
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(l.path().with_extension(format!("nl-scan-{}.lock", rid.0)))
        .unwrap();
    lock.try_lock().unwrap();
    assert!(matches!(
        l.scan(rid, &Cancellation::default(), false, |_| {}),
        Err(Error::Busy)
    ));
    drop(lock);
    l.conn
        .execute(
            "INSERT INTO nl_scans(root_id,state) VALUES(?,'running')",
            [rid.0],
        )
        .unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!(
        l.conn
            .query_row(
                "SELECT count(*) FROM nl_scans WHERE state='interrupted'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        1
    );
}
#[test]
fn readonly_corrupt_unknown_version_and_revision_exhaustion() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    l.conn
        .execute("UPDATE nl_meta SET revision=9223372036854775807", [])
        .unwrap();
    assert!(matches!(
        l.import_metadata(&[meta("No commit")]),
        Err(Error::Exhausted)
    ));
    assert_eq!(l.count().unwrap(), 0);
    l.conn
        .execute("UPDATE nl_meta SET version=999", [])
        .unwrap();
    drop(l);
    assert!(matches!(Library::open(t.db()), Err(Error::Migration)));
    fs::write(t.0.join("corrupt.db"), b"not a database").unwrap();
    assert!(Library::open(t.0.join("corrupt.db")).is_err());
    assert!(LibraryReader::open(t.0.join("missing.db")).is_err());
    let _ = File::open(t.db()).unwrap();
}
#[test]
fn disk_full_and_readonly_reject_atomically_then_recover() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    l.import_metadata(&[meta("Confirmed")]).unwrap();
    let pages: i64 = l
        .conn
        .query_row("PRAGMA page_count", [], |r| r.get(0))
        .unwrap();
    l.conn.pragma_update(None, "max_page_count", pages).unwrap();
    let result = l.import_metadata(
        &(0..128)
            .map(|i| {
                let mut m = meta(&format!("unique {i}"));
                m.title.push_str(&"z".repeat(4000));
                m
            })
            .collect::<Vec<_>>(),
    );
    assert!(
        matches!(result,Err(Error::Sql(rusqlite::Error::SqliteFailure(e,_)))if e.code==rusqlite::ErrorCode::DiskFull)
    );
    assert_eq!(l.count().unwrap(), 1);
    l.conn
        .pragma_update(None, "max_page_count", 1000000)
        .unwrap();
    l.conn.execute_batch("PRAGMA query_only=ON").unwrap();
    assert!(
        matches!(l.import_metadata(&[meta("Rejected")]),Err(Error::Sql(rusqlite::Error::SqliteFailure(e,_)))if e.code==rusqlite::ErrorCode::ReadOnly)
    );
    l.conn.execute_batch("PRAGMA query_only=OFF").unwrap();
    l.import_metadata(&[meta("After recovery")]).unwrap();
    assert_eq!(l.count().unwrap(), 2);
    l.integrity_check().unwrap();
}
#[test]
fn repair_removes_orphans_and_duplicate_observations_are_idempotent() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    l.import_metadata(&[meta("Confirmed")]).unwrap();
    l.conn
        .execute("INSERT INTO nl_fts(rowid,title)VALUES(999999,'orphan')", [])
        .unwrap();
    l.rebuild_search(&Cancellation::default()).unwrap();
    assert_eq!(
        l.conn
            .query_row("SELECT count(*) FROM nl_fts", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        1
    );
    let root = t.root();
    audio(&root.join("same.flac"), 440);
    let rid = l.add_root(&root).unwrap();
    for _ in 0..4 {
        l.scan(rid, &Cancellation::default(), true, |_| {}).unwrap();
    }
    assert_eq!(l.count().unwrap(), 2);
    assert_eq!(
        l.conn
            .query_row("SELECT count(*)FROM nl_representations", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        1
    );
    l.integrity_check().unwrap();
}
#[test]
fn field_evidence_rank_exact_prefix_then_title_artist_over_album() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    let a = Metadata {
        title: "alpha beta".into(),
        ..Default::default()
    };
    let b = Metadata {
        title: "alpha beta remix".into(),
        ..Default::default()
    };
    let c = Metadata {
        title: "alpha".into(),
        artists: vec!["beta".into()],
        ..Default::default()
    };
    let d = Metadata {
        title: "another song".into(),
        album: "alpha beta".into(),
        ..Default::default()
    };
    let ids = l.import_metadata(&[a, b, c, d]).unwrap();
    let mut reader = l.reader().unwrap();
    let hits = reader
        .search(
            &SearchQuery::new("alpha beta", 100),
            &Cancellation::default(),
        )
        .unwrap()
        .hits;
    assert_eq!(hits.iter().map(|h| h.item.id).collect::<Vec<_>>(), ids);
    assert_eq!(
        hits.iter().map(|h| h.rank).collect::<Vec<_>>(),
        vec![0, 1, 2, 2]
    );
    assert!(hits[2].score < hits[3].score);
    assert!(reader.artists(&"x".repeat(513), 100).is_err());
    assert!(reader.albums(&"x".repeat(513), 100).is_err());
    let future = PaginationCursor {
        revision: l.revision().unwrap(),
        sort: Sort::Title,
        key: SortKey {
            text: "x".repeat(MAX_TEXT * 16 + 1),
            id: 0,
            disc: 0,
            track: 0,
        },
    };
    assert!(matches!(
        reader.page(Sort::Title, 100, Some(&future)),
        Err(Error::Invalid(_))
    ));
}
#[test]
fn album_artist_override_moves_effective_group_preserving_absent_raw_tag() {
    let t = Temp::new();
    let mut l = Library::open(t.db()).unwrap();
    let mut m = meta("Track");
    m.album_artist.clear();
    let id = l.import_metadata(&[m]).unwrap()[0];
    assert_eq!(
        l.reader()
            .unwrap()
            .detail(id)
            .unwrap()
            .original
            .album_artist,
        ""
    );
    let initial = l
        .reader()
        .unwrap()
        .albums("hypo", 100)
        .unwrap()
        .into_iter()
        .find(|a| a.tracks > 0)
        .unwrap();
    assert_eq!(initial.artist, "brakence");
    l.set_override(
        id,
        OverrideField::AlbumArtist,
        Some("Corrected release artist"),
    )
    .unwrap();
    let after = l
        .reader()
        .unwrap()
        .albums("hypo", 100)
        .unwrap()
        .into_iter()
        .find(|a| a.tracks > 0)
        .unwrap();
    assert_eq!(after.artist, "Corrected release artist");
    assert_ne!(initial.id, after.id);
    l.set_override(id, OverrideField::Album, Some("Corrected album"))
        .unwrap();
    l.set_override(
        id,
        OverrideField::AlbumArtist,
        Some("Another release artist"),
    )
    .unwrap();
    let a = l
        .reader()
        .unwrap()
        .albums("corrected album", 100)
        .unwrap()
        .into_iter()
        .find(|a| a.tracks > 0)
        .unwrap();
    assert_eq!(a.artist, "Another release artist");
    l.set_override(id, OverrideField::AlbumArtist, None)
        .unwrap();
    assert_eq!(
        l.reader()
            .unwrap()
            .albums("corrected album", 100)
            .unwrap()
            .into_iter()
            .find(|a| a.tracks > 0)
            .unwrap()
            .artist,
        "brakence"
    );
    l.integrity_check().unwrap();
}
#[test]
fn detail_exposes_verified_representation_facts() {
    let t = Temp::new();
    let root = t.root();
    audio(&root.join("song.flac"), 440);
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(root).unwrap();
    l.scan(rid, &Cancellation::default(), false, |_| {})
        .unwrap();
    let d = l.reader().unwrap().detail(all(&l)[0].id).unwrap();
    assert_eq!(d.original.codec, "flac");
    assert_eq!(d.original.container, "flac");
    assert_eq!(d.original.sample_rate, 48000);
    assert_eq!(d.original.channels, 2);
    assert!(d.original.duration_ms > 0);
}
#[test]
fn legacy_import_repeat_preserves_revision_and_user_metadata() {
    let t = Temp::new();
    let c = rusqlite::Connection::open(t.db()).unwrap();
    c.execute_batch("PRAGMA user_version=2;CREATE TABLE library_tracks(path TEXT PRIMARY KEY,title TEXT,artist TEXT,album TEXT,album_artist TEXT,duration REAL,disc_no INTEGER,track_no INTEGER);INSERT INTO library_tracks VALUES('/old/song.flac','Original','Artist','Album','',12.5,1,2)").unwrap();
    drop(c);
    let mut l = Library::open(t.db()).unwrap();
    assert_eq!(l.import_legacy().unwrap(), 1);
    let id = all(&l)[0].id;
    l.set_override(id, OverrideField::Title, Some("User title"))
        .unwrap();
    let rev = l.revision().unwrap();
    assert_eq!(l.import_legacy().unwrap(), 0);
    assert_eq!(l.revision().unwrap(), rev);
    let d = l.reader().unwrap().detail(id).unwrap();
    assert_eq!(d.original.title, "Original");
    assert_eq!(d.original.album_artist, "");
    assert_eq!(d.provenance, "legacy-unknown-preserved");
    assert_eq!(d.summary.title, "User title");
    assert!(matches!(
        l.reader()
            .unwrap()
            .authorize(id, rev, &Cancellation::default()),
        Err(Error::Unavailable)
    ));
    assert_eq!(
        l.conn
            .query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        2
    );
}
#[test]
fn unavailable_root_state_and_revision_rollback_together() {
    let t = Temp::new();
    let root = t.root();
    let mut l = Library::open(t.db()).unwrap();
    let rid = l.add_root(&root).unwrap();
    let revision = l.revision().unwrap();
    std::fs::rename(&root, t.0.join("detached")).unwrap();
    l.conn.execute_batch("CREATE TRIGGER fail_change BEFORE INSERT ON nl_changes BEGIN SELECT RAISE(ABORT,'injected change failure'); END;").unwrap();
    assert!(
        l.scan(rid, &Cancellation::default(), false, |_| {})
            .is_err()
    );
    assert_eq!(l.revision().unwrap(), revision);
    assert_eq!(
        l.conn
            .query_row("SELECT status FROM nl_roots WHERE id=?", [rid.0], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        0
    );
    l.conn.execute_batch("DROP TRIGGER fail_change").unwrap();
    assert!(matches!(
        l.scan(rid, &Cancellation::default(), false, |_| {}),
        Err(Error::Unavailable)
    ));
    assert_eq!(l.revision().unwrap().0, revision.0 + 1);
    assert_eq!(
        l.conn
            .query_row("SELECT status FROM nl_roots WHERE id=?", [rid.0], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        2
    );
    l.integrity_check().unwrap();
}

#[test]
fn nui01_detail_links_use_effective_ids_and_survive_overrides() {
    let t = Temp::new();
    let mut library = Library::open(t.db()).unwrap();
    let id = library.import_metadata(&[meta("Linked track")]).unwrap()[0];
    let mut reader = library.reader().unwrap();
    let original = reader.detail(id).unwrap();
    assert_eq!(original.artist_ids.len(), 2);
    assert_eq!(reader.page(Sort::Album(original.album_id), 10, None).unwrap().rows[0].id, id);
    for artist in &original.artist_ids {
        assert_eq!(reader.page(Sort::Artist(*artist), 10, None).unwrap().rows[0].id, id);
    }
    assert_eq!(original.album_artist_id, reader.artists("Various Artists", 1).unwrap()[0].id);
    library.set_override(id, OverrideField::Artist, Some("New artist")).unwrap();
    library.set_override(id, OverrideField::Album, Some("New album")).unwrap();
    library.set_override(id, OverrideField::AlbumArtist, Some("New album artist")).unwrap();
    let effective = reader.detail(id).unwrap();
    assert_eq!(effective.summary.id, id);
    assert_ne!(effective.album_id, original.album_id);
    assert_eq!(effective.artist_ids, vec![reader.artists("New artist", 1).unwrap()[0].id]);
    assert_eq!(effective.album_artist_id, reader.artists("New album artist", 1).unwrap()[0].id);
    let album = reader.albums("New album", 100).unwrap().into_iter()
        .find(|a| a.id == effective.album_id).unwrap();
    assert_eq!(album.artist_id, effective.album_artist_id);
    assert_eq!(reader.page(Sort::Album(effective.album_id), 10, None).unwrap().rows[0].id, id);
    for artist in original.artist_ids {
        assert!(reader.page(Sort::Artist(artist), 10, None).unwrap().rows.is_empty());
    }
}

#[test]
fn ui1_search_cursor_visits_all_results_and_rejects_changed_context() {
    let temp = Temp::new();
    let mut library = Library::open(temp.db()).unwrap();
    let metadata: Vec<_> = (0..251).map(|i| meta(&format!("Common track {:03}", i / 2))).collect();
    let ids: Vec<_> = metadata.chunks(128).flat_map(|chunk| library.import_metadata(chunk).unwrap()).collect();
    let mut reader = library.reader().unwrap();
    let mut query = SearchQuery::new("common", 100);
    let mut seen = Vec::new();
    loop {
        let page = reader.search(&query, &Cancellation::default()).unwrap();
        assert!(page.hits.len() <= 100);
        seen.extend(page.hits.iter().map(|h| h.item.id));
        query.cursor = page.next;
        if query.cursor.is_none() { break; }
    }
    assert_eq!(seen, ids);
    let first = reader.search(&SearchQuery::new("common", 100), &Cancellation::default()).unwrap();
    query.cursor = first.next;
    query.text = "other".into();
    assert!(matches!(reader.search(&query, &Cancellation::default()), Err(Error::Invalid(_))));
    query.text = "common".into();
    library.import_metadata(&[meta("Common new")]).unwrap();
    assert!(matches!(reader.search(&query, &Cancellation::default()), Err(Error::StaleRevision)));
}

#[test]
fn ui1_a2_entity_continuations_keep_ids_order_and_revision() {
    let temp=Temp::new();let mut library=Library::open(temp.db()).unwrap();
    let metadata:Vec<_>=(0..301).map(|i|Metadata {title:format!("Song {i}"),album:format!("Duplicate {:03}",i/2),artists:vec![format!("Artist {i:03}")],album_artist:format!("Artist {i:03}"),..Default::default()}).collect();
    for chunk in metadata.chunks(128){library.import_metadata(chunk).unwrap();}
    let mut reader=library.reader().unwrap();
    for kind in [EntityKind::Albums,EntityKind::Artists] {
        let mut ids=std::collections::HashSet::new();let mut cursor=None;let mut pages=0;let mut previous=None;
        loop {let page=reader.entity_page(kind,"",100,cursor.as_ref()).unwrap();assert!(page.rows.len()<=100);for row in page.rows{let key=(normalize(&row.title),row.id);if let Some(old)=previous {assert!(old<key);}previous=Some(key);assert!(ids.insert(row.id));}pages+=1;cursor=page.next;if cursor.is_none(){break;}}
        assert_eq!(ids.len(),301);assert_eq!(pages,4);
    }
    let first=reader.entity_page(EntityKind::Albums,"",100,None).unwrap();
    assert!(matches!(reader.entity_page(EntityKind::Albums,"other",100,first.next.as_ref()),Err(Error::StaleRevision)));
    assert!(matches!(reader.entity_page(EntityKind::Artists,"",100,first.next.as_ref()),Err(Error::StaleRevision)));
    let artist=reader.entity_page(EntityKind::Artists,"Artist 100",100,None).unwrap().rows[0].id;
    let albums=reader.entity_page(EntityKind::ArtistAlbums(ArtistId(artist)),"",100,None).unwrap();assert_eq!(albums.rows.len(),1);
    assert_eq!(albums.rows[0].title,"Duplicate 050");
    library.import_metadata(&[meta("new")]).unwrap();
    assert!(matches!(reader.entity_page(EntityKind::Albums,"",100,first.next.as_ref()),Err(Error::StaleRevision)));
}

#[test]
fn migrated_playlist_order_and_identity_are_stable() {
    use rusqlite::Connection;
    let temp = Temp::new();
    let conn = Connection::open(temp.db()).unwrap();
    store::configure(&conn).unwrap();
    conn.execute_batch(include_str!("schema.sql")).unwrap();
    let a = store::put_item(&conn, &meta("A"), None, "metadata", None).unwrap();
    let b = store::put_item(&conn, &meta("B"), None, "metadata", None).unwrap();
    conn.execute_batch(
        "CREATE TABLE nl_playlists(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL);
         CREATE TABLE nl_playlist_entries(playlist_id INTEGER NOT NULL REFERENCES nl_playlists(id),
             item_id INTEGER NOT NULL REFERENCES nl_items(id), position INTEGER NOT NULL,
             PRIMARY KEY(playlist_id,item_id));
         INSERT INTO nl_playlists VALUES(7,'Saved');
         CREATE TABLE nl_recordings(conflict TEXT);",
    ).unwrap();
    conn.execute("INSERT INTO nl_playlist_entries VALUES(7,?,2),(7,?,1)", [a.0, b.0]).unwrap();
    assert!(Library::open(temp.db()).is_err());
    assert_eq!(conn.query_row("SELECT version FROM nl_meta", [], |r| r.get::<_, i64>(0)).unwrap(), 1);
    conn.execute("DROP TABLE nl_recordings", []).unwrap();
    let mut library = Library::open(temp.db()).unwrap();
    let playlist = PlaylistId(7);
    let (name, _, tracks) = library.reader().unwrap().playlist_tracks(playlist).unwrap();
    assert_eq!(name, "Saved");
    assert_eq!(tracks.iter().map(|t| t.item.id).collect::<Vec<_>>(), vec![b, a]);
    library.edit_playlist(PlaylistEdit::Add(playlist, vec![a])).unwrap();
    let rows = library.reader().unwrap().playlist_tracks(playlist).unwrap().2;
    assert_eq!(rows[0].entry, tracks[0].entry);
    assert_ne!(rows[1].entry, rows[2].entry);
    let moved = rows[2].entry;
    library.edit_playlist(PlaylistEdit::Move { playlist, entry: moved, before: Some(rows[0].entry) }).unwrap();
    library.edit_playlist(PlaylistEdit::Remove(playlist, rows[1].entry)).unwrap();
    drop(library);
    let library = Library::open(temp.db()).unwrap();
    let rows = library.reader().unwrap().playlist_tracks(playlist).unwrap().2;
    assert_eq!(rows.iter().map(|t| t.entry).collect::<Vec<_>>(), vec![moved, tracks[0].entry]);
    assert_eq!(rows[0].item.id, a);
    library.integrity_check().unwrap();
}

#[test]
fn m3u_preview_preserves_order_and_keeps_network_and_missing_tracks() {
    let t = Temp::new();
    let root = t.root();
    audio(&root.join("a.flac"), 442);
    let path = t.0.join("playlist.m3u8");
    fs::write(&path, "\u{feff}#EXTM3U\r\n#EXTINF:1,Artist - Local first\r\nmusic/./a.flac\r\nmissing.flac\r\nhttps://example.invalid/audio.flac\r\nmusic/a.flac\r\n").unwrap();
    let cancel = Cancellation::default();
    let mut lib = Library::open(t.db()).unwrap();
    let root_id = lib.add_root(root).unwrap();
    lib.scan(root_id, &cancel, false, |_| {}).unwrap();
    let preview = preview_playlist(&path, &cancel).unwrap();
    assert_eq!((preview.len(), preview.duplicates, preview.issues.len()), (4, 1, 1));
    let ImportResult::Created(id) = lib.import_playlist(&preview, "Original", false, &cancel).unwrap() else { panic!("first import") };
    let reader = lib.reader().unwrap();
    let (_, _, tracks) = reader.playlist_tracks(id).unwrap();
    assert_eq!(tracks.iter().map(|t| t.item.available).collect::<Vec<_>>(), vec![true, false, false, true]);
    assert_eq!(tracks[0].item.title, "Local first");
    assert_eq!(tracks[0].item.id, tracks[3].item.id);
    assert_ne!(tracks[0].entry, tracks[3].entry);
    lib.edit_playlist(PlaylistEdit::Rename(id, "My edit".into())).unwrap();
    lib.edit_playlist(PlaylistEdit::Remove(id, tracks[1].entry)).unwrap();
    assert_eq!(lib.import_playlist(&preview, "ignored", false, &cancel).unwrap(), ImportResult::Existing(id));
    assert_eq!(reader.playlist_tracks(id).unwrap().0, "My edit");
    assert_eq!(reader.playlist_tracks(id).unwrap().2.len(), 3);
    assert!(matches!(lib.import_playlist(&preview, "Explicit copy", true, &cancel), Ok(ImportResult::Created(_))));
    cancel.cancel();
    assert!(matches!(lib.import_playlist(&preview, "Cancelled", true, &cancel), Err(Error::Cancelled)));
    assert_eq!(reader.playlists().unwrap().len(), 2);
}

#[test]
fn exportify_fields_matching_version_conflicts_and_manual_choice() {
    let t = Temp::new();
    let root = t.root();
    let original_file = root.join("original.flac");
    let live_file = root.join("live.flac");
    for (path, title, hz) in [(&original_file, "A, \"B\"", "442"), (&live_file, "A, \"B\" (Live)", "660")] {
        assert!(std::process::Command::new("ffmpeg").args([
            "-v", "error", "-nostdin", "-f", "lavfi", "-i", &format!("sine=frequency={hz}:duration=2:sample_rate=48000"),
            "-c:a", "flac", "-metadata", &format!("title={title}"), "-metadata", "artist=Band",
            "-metadata", "album=Record", "-metadata", "date=2024", "-metadata", "ISRC=USABC2400001",
        ]).arg(path).status().unwrap().success());
    }
    let csv = t.0.join("export.csv");
    fs::write(&csv, concat!(
        "\u{feff}Track URI,ISRC,Track Name,Album Name,Artist Name(s),Album Release Date,Track Duration (ms)\r\n",
        "spotify:track:1,USABC2400001,\"A, \"\"B\"\"\",Record,Band,2024-01-02,2000\r\n",
        "spotify:track:2,USABC2400001,\"A, \"\"B\"\" (Remix)\",Record,Band,2024,2000\r\n",
        "spotify:track:3,invalid,\"=HYPERLINK(1)\",,First;Second,,NaN\r\n",
        "spotify:track:4,,\"Multiline\r\ntitle\",,Band,,\r\n",
        "spotify:track:1,USABC2400001,\"A, \"\"B\"\"\",Record,Band,2024,2000\r\n"
    )).unwrap();
    let cancel = Cancellation::default();
    let mut lib = Library::open(t.db()).unwrap();
    let root_id = lib.add_root(root).unwrap();
    lib.scan(root_id, &cancel, false, |_| {}).unwrap();
    let preview = preview_playlist(&csv, &cancel).unwrap();
    assert_eq!((preview.len(), preview.duplicates, preview.issues.len()), (5, 1, 1));
    let metadata = preview.recordings().collect::<Vec<_>>();
    assert_eq!(metadata[2].artists, ["First", "Second"]);
    assert_eq!(metadata[3].title, "Multiline\ntitle");
    let ImportResult::Created(playlist) = lib.import_playlist(&preview, &preview.name, false, &cancel).unwrap() else { panic!("first import") };
    let reader = lib.reader().unwrap();
    let rows = reader.playlist_tracks(playlist).unwrap().2;
    assert_eq!(rows[0].match_kind, "exact");
    assert_eq!(rows[4].item.id, rows[0].item.id);
    assert!(!rows[1].item.available, "same ISRC does not override a version conflict");
    assert_eq!(rows[2].item.title, "=HYPERLINK(1)");
    let review = reader.review_match(rows[1].entry, &cancel).unwrap();
    assert_eq!(review.confidence, Confidence::Ambiguous);
    assert_eq!(review.candidates.len(), 2);
    let chosen = review.candidates.iter().find(|c| c.item.title.contains("Live")).unwrap().item.id;
    lib.confirm_match(review.entry, chosen, review.revision, &cancel).unwrap();
    let rows = reader.playlist_tracks(playlist).unwrap().2;
    assert_eq!(rows[1].match_kind, "manual");
    assert_eq!(rows[1].item.id, chosen);
    assert!(matches!(lib.confirm_match(review.entry, chosen, review.revision, &cancel), Err(Error::StaleRevision)));
}

#[test]
#[ignore = "Requires the user's PlayerBench folder"]
fn playerbench_playlist_acceptance() {
    let root = std::path::PathBuf::from(std::env::var_os("LITEPLAYER_PLAYERBENCH").expect("path to PlayerBench"));
    let cancel = Cancellation::default();
    let t = Temp::new();
    let mut lib = Library::open(t.db()).unwrap();
    let id = lib.add_root(&root).unwrap();
    let scan = lib.scan(id, &cancel, true, |_| {}).unwrap();
    let reader = lib.reader().unwrap();
    let files = std::fs::read_dir(root).unwrap().collect::<std::io::Result<Vec<_>>>().unwrap();
    let mut paths = files.iter().map(std::fs::DirEntry::path)
        .filter(|p| p.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("mp3"))).collect::<Vec<_>>();
    paths.sort();
    let count = paths.len();
    assert!((1..=100).contains(&count));
    let m3u = t.0.join("PlayerBench.m3u");
    fs::write(&m3u, paths.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>().join("\n")).unwrap();
    let rows = preview_playlist(&m3u, &cancel).unwrap();
    let ImportResult::Created(playlist) = lib.import_playlist(&rows, &rows.name, false, &cancel).unwrap() else { panic!("first import") };
    let (_, revision, tracks) = reader.playlist_tracks(playlist).unwrap();
    let mut reader = reader;
    assert_eq!(tracks.len(), count);
    for (track, path) in tracks.iter().zip(&paths) {
        assert!(track.item.available, "{}", path.display());
        let authority = reader.authorize(track.item.id, revision, &cancel).unwrap();
        assert_eq!(authority.candidate().path, *path);
    }
    println!("PlayerBench: {count} files, {} parsed, {count} local sources authorized", scan.parsed);

    // Controlled CSV from these real tags. Independently labelled rows test
    // correct recording selection, wrong-version abstention and missing tracks.
    let csv = t.0.join("PlayerBench-controlled.csv");
    fn quoted(text: &str) -> String {
        format!("\"{}\"", text.replace('"', "\"\""))
    }
    let mut text = String::from("Track Name,Artist Name(s),Album Name,Duration (ms),Release Date,ISRC\n");
    let mut labels = Vec::new();
    for track in &tracks {
        let original = reader.detail(track.item.id).unwrap().original;
        for (title, expected, absent) in [
            (original.title.clone(), Some(track.item.id), false),
            (format!("{} (Verification Remix)", original.title), None, false),
            (format!("LitePlayer absent recording {}", track.entry.0), None, true),
        ] {
            let isrc: Option<String> = reader.conn.query_row(
                "SELECT code FROM nl_item_isrc WHERE item_id=?", [track.item.id.0], |r| r.get(0),
            ).unwrap_or(None);
            let code = if absent { "" } else { isrc.as_deref().unwrap_or("") };
            text.push_str(&format!("{},{},{},{},{},{}\n",
                quoted(&title), quoted(&original.artists.join(";")), quoted(&original.album),
                original.duration_ms, quoted(&original.year), code));
            labels.push((expected, absent));
        }
    }
    fs::write(&csv, &text).unwrap();
    let preview = preview_playlist(&csv, &cancel).unwrap();
    let ImportResult::Created(id) = lib.import_playlist(&preview, &preview.name, false, &cancel).unwrap() else {
        panic!("new fixture")
    };
    let actual = reader.playlist_tracks(id).unwrap().2;
    let (mut correct, mut wrong, mut review, mut not_found) = (0, 0, 0, 0);
    for (row, (expected, absent)) in actual.iter().zip(labels) {
        if row.item.available {
            if Some(row.item.id) == expected { correct += 1; } else { wrong += 1; }
        } else if row.match_kind == "unmatched" { not_found += 1; }
        else { review += 1; }
        if absent { assert_eq!(row.match_kind, "unmatched"); }
    }
    assert_eq!(actual.len(), count * 3);
    assert_eq!(wrong, 0);
    println!("Controlled CSV: {} rows, {correct} correct auto-matches, {wrong} erroneous auto-matches, {review} review, {not_found} unmatched", actual.len());
    assert!(correct > 0 && review > 0);
}
