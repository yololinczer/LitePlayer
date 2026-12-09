//! EOF-AUTO-02 temporary probe: full application-path trace of a natural EOF
//! chain across three local sources. Prints every event and snapshot change.
#![forbid(unsafe_code)]
use liteplayer_queue::{
    CanonicalId, QueueEntry, QueueEntryId, RepresentationId, SelectedSourceId,
};
use liteplayer_runtime::application::*;
use liteplayer_core::PlaybackState;
use std::time::{Duration, Instant};

const FIX: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../liteplayer-ffmpeg/tests/fixtures/ae2.12"
);

fn entry(name: &str, n: u8) -> QueueEntry {
    QueueEntry::new(
        QueueEntryId::new([n; 16]).unwrap(),
        CanonicalId::new([1; 16]).unwrap(),
        SelectedSourceId::new([2; 32]).unwrap(),
        RepresentationId::new([3; 32]).unwrap(),
        std::path::PathBuf::from(FIX).join(name),
    )
    .unwrap()
}

fn tagocc(s: &SessionSnapshot) -> String {
    let f = |id: Option<QueueEntryId>| {
        let _ = id;
    };
    let _ = f;
    format!(
        "occ={:?} pend={:?}",
        s.accepted.as_ref().map(|a| a.entry.local_path().file_name().unwrap().to_string_lossy().to_string()),
        s.pending
            .as_ref()
            .and_then(|p| p.entry.local_path_if_any())
            .and_then(|p| p.file_name())
            .map(|f| f.to_string_lossy().to_string())
    )
}

#[test]
#[ignore = "live PipeWire application-path EOF probe; run with --ignored"]
fn eof_three_track_local_chain() {
    let mut host = SessionHost::new().unwrap();
    let h = host.handle();
    let a = entry("short.flac", 1);
    let b = entry("full441.mp3", 2);
    let c = entry("long48.m4a", 3);
    let mut sub = h.subscribe_from(0);
    let r = h
        .replace_sources(
            0,
            vec![
                SessionSource::Local(a.clone()),
                SessionSource::Local(b.clone()),
                SessionSource::Local(c.clone()),
            ],
        )
        .unwrap()
        .wait_timeout(Duration::from_secs(15));
    println!("replace: {:?}", r);
    let r = h
        .submit(SessionCommand::PlayOccurrence {
            expected_revision: 1,
            occurrence: a.id,
        })
        .unwrap()
        .wait_timeout(Duration::from_secs(15));
    println!("play: {:?}", r);
    let start = Instant::now();
    let mut last = String::new();
    while start.elapsed() < Duration::from_secs(30) {
        if let Ok(batch) = sub.poll(32) {
            for ev in batch.events {
                println!("event {ev:?}");
            }
        }
        let s = h.snapshot();
        let line = format!(
            "snap t={:?} gen={:?} rev={} fail={:?} unknown={:?} pos={:?} {}",
            s.transport, s.native_generation, s.queue_revision, s.failure, s.unknown, s.position,
            tagocc(&s)
        );
        if line != last {
            println!("{line}");
            last = line;
        }
        if matches!(
            s.transport,
            PlaybackState::Shutdown | PlaybackState::Closed
        ) {
            break;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    host.shutdown().unwrap();
}
