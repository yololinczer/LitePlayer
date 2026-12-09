//! RCG-06 uses the existing QueueReducer, owner, decode and accepted PCM trace.
use super::{remote_tests::*, *};
use crate::{application::*, *};
use liteplayer_library::{
    Cancellation, Library, LibraryReader, OverrideField, SearchQuery, SearchService, Sort,
};
use std::{io::Write, thread};
struct Release(Arc<QualificationRun>, Arc<crate::tests::Hooks>);
impl Drop for Release {
    fn drop(&mut self) {
        self.0.release();
        self.1.release();
    }
}
#[test]
#[ignore = "RCG-06 private owned PipeWire qualification only"]
fn qualified_library_pipeline() {
    let scenario = std::env::var("RCG06_SCENARIO").unwrap();
    let file = std::env::var("RCG06_FILE").unwrap();
    let run = QualificationRun::load().unwrap();
    let initial_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let initial_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    let music = run.fixtures.join("library-media");
    fs::create_dir(&music).unwrap();
    let source = music.join(&file);
    fs::copy(path(&run, &file), &source).unwrap();
    let mut library = Library::open(run.out.join("library.db")).unwrap();
    let root = library.add_root(&music).unwrap();
    let scan = library
        .scan(root, &Cancellation::default(), false, |_| {})
        .unwrap();
    assert_eq!(scan.parsed, 1);
    assert_eq!(scan.errors, 0);
    let item = library
        .reader()
        .unwrap()
        .page(Sort::Title, 1, None)
        .unwrap()
        .rows[0]
        .id;
    library
        .set_override(item, OverrideField::Title, Some("RCG six searchable track"))
        .unwrap();
    let revision = library.revision().unwrap();
    let mut reader = library.reader().unwrap();
    let results = reader
        .search(
            &SearchQuery::new("RCG six searchable track", 10),
            &Cancellation::default(),
        )
        .unwrap();
    assert_eq!(results.hits[0].item.id, item);
    let auth = reader
        .authorize(item, results.revision, &Cancellation::default())
        .unwrap();
    let mut entries = Vec::new();
    let mut sources = Vec::new();
    for i in 1..=3u8 {
        let (e, p) = auth
            .queue_source(QueueEntryId::new([i; 16]).unwrap())
            .unwrap();
        entries.push(e.clone());
        sources.push(SessionSource::BoundLocal(
            ResolvedLocalSource::new(e, p).unwrap(),
        ));
    }
    assert_ne!(entries[0].id, entries[1].id);
    assert_eq!(entries[0].canonical, entries[1].canonical);
    assert_eq!(entries[0].representation, entries[1].representation);
    let hooks = crate::tests::application_hooks(run.clone());
    let release = Release(run.clone(), hooks.clone());
    let mut host = SessionHost::new().unwrap();
    let h = host.handle();
    let n = host.native_handle();
    assert_eq!(
        done(&h.replace_sources(0, sources).unwrap()),
        CommandOutcome::Completed
    );
    let mut segments = Vec::new();
    let mut outcomes = String::new();
    if matches!(
        scenario.as_str(),
        "changed-after-authorization" | "deleted-before-play"
    ) {
        if scenario == "deleted-before-play" {
            fs::remove_file(&source).unwrap();
        } else {
            fs::rename(&source, music.join("old.media")).unwrap();
            fs::copy(path(&run, "16-48000-stereo.flac"), &source).unwrap();
        }
        let result = done(
            &h.submit(SessionCommand::PlayOccurrence {
                expected_revision: 1,
                occurrence: entries[0].id,
            })
            .unwrap(),
        );
        assert!(matches!(
            result,
            CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::LocalSource(
                crate::LocalSourceFailure::SourceChanged
            )))
        ));
        assert!(h.snapshot().accepted.is_none());
        assert_eq!(ns(&n).output.accepted_media_frames, 0);
        outcomes.push_str(&format!("changed-source={result:?}\n"));
    } else if scenario == "stop-pending-lookup" {
        let pending = Cancellation::default();
        let worker_cancel = pending.clone();
        let db = library.path().to_path_buf();
        let (ready_tx, ready_rx) = std::sync::mpsc::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let lookup = thread::spawn(move || {
            let mut r = LibraryReader::open(db).unwrap();
            let _candidate = r.resolve(item, revision).unwrap();
            ready_tx.send(()).unwrap();
            release_rx.recv().unwrap();
            r.authorize(item, revision, &worker_cancel)
        });
        ready_rx.recv().unwrap();
        ok(&h, SessionCommand::Stop);
        pending.cancel();
        release_tx.send(()).unwrap();
        assert!(matches!(
            lookup.join().unwrap(),
            Err(liteplayer_library::Error::Cancelled)
        ));
        assert!(h.snapshot().accepted.is_none());
        assert_eq!(ns(&n).output.accepted_media_frames, 0);
    } else {
        ok(
            &h,
            SessionCommand::PlayOccurrence {
                expected_revision: 1,
                occurrence: entries[0].id,
            },
        );
        segments.push(segment(&file, false));
        if scenario == "next-during-write" {
            let c = rusqlite::Connection::open(library.path()).unwrap();
            c.execute_batch("BEGIN IMMEDIATE;UPDATE nl_roots SET status=status")
                .unwrap();
            let mut search = SearchService::start(library.path()).unwrap();
            let g = search.submit(SearchQuery::new("searchable", 10)).unwrap();
            assert_eq!(
                search
                    .wait(g, Duration::from_secs(2))
                    .unwrap()
                    .unwrap()
                    .results
                    .unwrap()
                    .hits
                    .len(),
                1
            );
            let start = Instant::now();
            ok(&h, SessionCommand::Next);
            assert!(start.elapsed() < Duration::from_secs(2));
            c.execute_batch("ROLLBACK").unwrap();
            search.shutdown().unwrap();
            outcomes.push_str(&format!(
                "next-during-writer-ns={}\n",
                start.elapsed().as_nanos()
            ));
        } else if scenario == "play-during-rescan" {
            // Real parsing/hashing runs on a scanner owner while Native consumes PCM.
            for i in 0..64 {
                fs::copy(
                    &source,
                    music.join(format!("copy-{i}.{}", file.rsplit('.').next().unwrap())),
                )
                .unwrap();
            }
            let db = library.path().to_path_buf();
            let cancel = Cancellation::default();
            let token = cancel.clone();
            let scan = thread::spawn(move || {
                Library::open(db)
                    .unwrap()
                    .scan(root, &token, true, |_| {})
                    .unwrap()
            });
            ok(&h, SessionCommand::Next);
            let result = scan.join().unwrap();
            assert!(result.completed);
            assert_eq!(result.parsed, 65);
        } else if scenario == "queue-mutation-during-scan" {
            let db = library.path().to_path_buf();
            let scan = thread::spawn(move || {
                Library::open(db)
                    .unwrap()
                    .scan(root, &Cancellation::default(), true, |_| {})
                    .unwrap()
            });
            ok(
                &h,
                SessionCommand::ReplaceQueue {
                    expected_revision: 1,
                    entries: vec![entries[0].clone(), entries[2].clone(), entries[1].clone()],
                },
            );
            ok(&h, SessionCommand::Next);
            scan.join().unwrap();
            assert_eq!(
                h.snapshot().accepted.as_ref().unwrap().entry.id,
                entries[2].id
            );
        } else {
            ok(&h, SessionCommand::Next);
        }
        let last = if scenario == "queue-mutation-during-scan" {
            entries[2].id
        } else {
            entries[1].id
        };
        // Prevent natural EOF from opening a third occurrence; this mutation
        // preserves the current occurrence and its native generation.
        let rev = h.snapshot().queue_revision;
        let active = entries.iter().find(|e| e.id == last).unwrap().clone();
        ok(
            &h,
            SessionCommand::ReplaceQueue {
                expected_revision: rev,
                entries: vec![active],
            },
        );
        segments.push(segment(&file, true));
        ended(&h, &n, last);
        let accepted = h.snapshot().accepted.unwrap();
        assert_eq!(accepted.entry.canonical, entries[0].canonical);
        assert_ne!(accepted.entry.id, entries[0].id);
        if scenario == "stale-revision" {
            library
                .set_override(item, OverrideField::Title, Some("new title"))
                .unwrap();
            assert!(matches!(
                reader.authorize(item, revision, &Cancellation::default()),
                Err(liteplayer_library::Error::StaleRevision)
            ));
        }
        if scenario == "remote-placeholder" {
            let imported = library
                .import_metadata(&[liteplayer_library::Metadata {
                    title: "Future remote metadata".into(),
                    ..Default::default()
                }])
                .unwrap()[0];
            assert!(matches!(
                reader.authorize(
                    imported,
                    library.revision().unwrap(),
                    &Cancellation::default()
                ),
                Err(liteplayer_library::Error::Unavailable)
            ));
        }
    }
    let final_session = host.shutdown().unwrap();
    assert_eq!(final_session.retirement, Retirement::Quiescent);
    let events = h.shared.hub.lock().unwrap().audit.clone();
    save(&run, &segments, &host.final_native(), &events);
    let mut f = fs::File::create(run.out.join("library-integration.txt")).unwrap();
    writeln!(f,"scenario={scenario}\nitem={item:?}\nrevision={revision:?}\nentries={entries:#?}\n{outcomes}\n{events:#?}").unwrap();
    drop(f);
    library.integrity_check().unwrap();
    drop(reader);
    drop(library);
    drop(auth);
    drop(entries);
    drop(n);
    drop(h);
    drop(host);
    drop(release);
    drop(hooks);
    let after_fds = fs::read_dir("/proc/self/fd").unwrap().count();
    let after_tasks = fs::read_dir("/proc/self/task").unwrap().count();
    fs::write(run.out.join("resource-result.json"),format!("{{\"before_fds\":{initial_fds},\"after_fds\":{after_fds},\"before_tasks\":{initial_tasks},\"after_tasks\":{after_tasks}}}\n")).unwrap();
    assert_eq!(initial_fds, after_fds);
    assert_eq!(initial_tasks, after_tasks);
}
