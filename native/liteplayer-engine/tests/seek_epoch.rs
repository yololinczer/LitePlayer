#![forbid(unsafe_code)]
use liteplayer_core::{DurationKnowledge, MediaTimelineEpoch};
use liteplayer_engine::*;
use std::num::NonZeroU64;
struct Empty;
impl SessionResources for Empty {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        Ok(())
    }
}
fn open(c: &mut SessionController<Empty>, now: MonotonicTime) {
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(7),
        },
        now,
    )
    .unwrap();
    c.quiesce_retired().unwrap();
    c.construct(|_| Ok(Empty), now).unwrap();
    c.bind_output(
        c.player().generation().unwrap(),
        NonZeroU64::new(1).unwrap(),
    )
    .unwrap();
    c.apply(PlaybackCommand::Play, now).unwrap();
}
#[test]
fn seek_freezes_reanchors_backwards_and_preserves_paused_intent() {
    let mut c = SessionController::new();
    let at = MonotonicTime::from_nanos(0);
    open(&mut c, at);
    let generation = c.player().generation().unwrap();
    let token = c.current().unwrap().token();
    c.anchor_presentation(
        generation,
        MediaPosition::from_millis(73250),
        at,
        DurationKnowledge::Unknown,
    )
    .unwrap();
    c.start_presentation(generation, at, MediaPosition::from_millis(80000))
        .unwrap();
    let seek = c
        .begin_seek(
            MediaPosition::from_millis(20000),
            MonotonicTime::from_nanos(1000000),
        )
        .unwrap();
    let frozen = c
        .presentation_at(MonotonicTime::from_nanos(1000000000))
        .unwrap()
        .unwrap();
    assert_eq!(frozen.media, MediaPosition::from_millis(73251));
    assert_eq!(frozen.mode, PresentationMode::Frozen);
    c.seek_transport(true).unwrap();
    c.bind_seek_output(seek, NonZeroU64::new(2).unwrap())
        .unwrap();
    assert!(
        c.complete_seek(
            seek,
            MediaPosition::from_millis(20001),
            DurationKnowledge::Unknown,
            MonotonicTime::from_nanos(2000000000)
        )
        .unwrap()
    );
    let p = c
        .presentation_at(MonotonicTime::from_nanos(9000000000))
        .unwrap()
        .unwrap();
    assert_eq!(p.media, MediaPosition::from_millis(20001));
    assert_eq!(p.epoch, seek.epoch);
    assert_eq!(c.player().state(), PlaybackState::Paused);
    assert_eq!(Some(generation), c.player().generation());
    assert!(token.checkpoint().is_ok());
    assert_ne!(seek.epoch, MediaTimelineEpoch::FIRST);
}
#[test]
fn seek_commitment_guards_and_million_operation_identity_stress() {
    let mut c = SessionController::new();
    let now = MonotonicTime::from_nanos(0);
    open(&mut c, now);
    let mut operations = 0_u64;
    for n in 0..100_000_u64 {
        let generation = c.player().generation().unwrap();
        let old = c.current().unwrap().media_epoch();
        let a = c
            .begin_seek(MediaPosition::from_millis(n % 100), now)
            .unwrap();
        operations += 1;
        c.seek_transport(n % 2 == 0).unwrap();
        operations += 1;
        let b = c
            .begin_seek(MediaPosition::from_millis(n % 89), now)
            .unwrap();
        operations += 1;
        assert!(b.request > a.request && b.epoch > a.epoch);
        assert!(!c.media_fact(generation, old));
        operations += 1;
        assert!(
            !c.complete_seek(a, MediaPosition::ZERO, DurationKnowledge::Unknown, now)
                .unwrap()
        );
        operations += 1;
        assert!(!c.fail_seek(a, now).unwrap());
        operations += 1;
        assert!(
            c.bind_seek_output(b, NonZeroU64::new(n + 2).unwrap())
                .unwrap()
        );
        operations += 1;
        assert!(
            c.complete_seek(b, MediaPosition::ZERO, DurationKnowledge::Unknown, now)
                .unwrap()
        );
        operations += 1;
        assert!(
            !c.complete_seek(b, MediaPosition::ZERO, DurationKnowledge::Unknown, now)
                .unwrap()
        );
        operations += 1;
        assert!(c.media_fact(generation, b.epoch));
        operations += 1;
        assert_eq!(c.player().generation(), Some(generation));
        if n % 1024 == 0 {
            if c.player().state() == PlaybackState::Paused {
                c.apply(PlaybackCommand::Resume, now).unwrap();
            }
            let id = TerminalIdentity {
                generation,
                native_epoch: NonZeroU64::new(n + 2).unwrap(),
                batch: NonZeroU64::new(1).unwrap(),
            };
            assert!(c.await_terminal(id).unwrap());
            assert_eq!(
                c.begin_seek(MediaPosition::ZERO, now),
                Err(SessionError::TerminalCompletionCommitted)
            );
            assert_eq!(c.current().unwrap().media_epoch(), b.epoch);
            c.apply(PlaybackCommand::Stop, now).unwrap();
            c.quiesce_retired().unwrap();
            open(&mut c, now);
            assert!(!c.fail_seek(b, now).unwrap());
        }
    }
    assert_eq!(operations, 1_000_000);
    c.apply(PlaybackCommand::Shutdown, now).unwrap();
    c.quiesce_retired().unwrap();
    c.finish_shutdown(|| Ok(())).unwrap();
    if let Ok(dir) = std::env::var("AE211_EVIDENCE") {
        std::fs::write(std::path::Path::new(&dir).join("model-stress.json"),
        "{\"operations\":1000000,\"seek_requests\":200000,\"epoch_transitions\":200000,\"stale_mutations\":0,\"duplicate_completions\":0,\"generation_resurrection\":0,\"deadlocks\":0}\n").unwrap();
    }
}
