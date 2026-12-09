//! Rebuffer owner operations on the actual session/clock model. No fake output.
use liteplayer_core::{DurationKnowledge, MediaPosition, SourceId};
use liteplayer_engine::*;
use std::num::NonZeroU64;
struct Empty;
impl SessionResources for Empty {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        Ok(())
    }
}
fn at(n: u128) -> MonotonicTime {
    MonotonicTime::from_nanos(n)
}
fn buffering() -> SessionController<Empty> {
    let mut c = SessionController::new();
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(1),
        },
        at(0),
    )
    .unwrap();
    let generation = c.current().unwrap().generation();
    c.construct(|_| Ok(Empty), at(1)).unwrap();
    c.bind_output(generation, NonZeroU64::new(1).unwrap())
        .unwrap();
    c.apply(PlaybackCommand::Play, at(2)).unwrap();
    c.anchor_presentation(
        generation,
        MediaPosition::ZERO,
        at(3),
        DurationKnowledge::Unknown,
    )
    .unwrap();
    c.start_presentation(generation, at(4), MediaPosition::from_millis(1000))
        .unwrap();
    c.freeze_presentation(generation, at(100_000_004)).unwrap();
    c
}
#[test]
fn pause_during_buffering_does_not_auto_resume_on_media_grant() {
    let mut c = buffering();
    let g = c.current().unwrap().generation();
    let e = c.current().unwrap().media_epoch();
    let frozen = c.presentation_at(at(100_000_004)).unwrap().unwrap().media;
    c.apply(PlaybackCommand::Pause, at(200_000_004)).unwrap();
    assert!(
        !c.grant_presentation(g, e, at(5_000_000_004), MediaPosition::from_millis(2000))
            .unwrap()
    );
    assert_eq!(c.player().state(), PlaybackState::Paused);
    assert_eq!(
        c.presentation_at(at(5_000_000_004)).unwrap().unwrap().media,
        frozen
    );
    c.apply(PlaybackCommand::Resume, at(5_000_000_005)).unwrap();
    c.grant_presentation(g, e, at(5_000_000_005), MediaPosition::from_millis(2000))
        .unwrap();
    assert_eq!(
        c.presentation_at(at(5_000_000_005)).unwrap().unwrap().media,
        frozen
    );
}
#[test]
fn seek_during_buffering_supersedes_old_media_authority() {
    let mut c = buffering();
    let g = c.current().unwrap().generation();
    let old = c.current().unwrap().media_epoch();
    let id = c
        .begin_seek(MediaPosition::from_millis(10000), at(200_000_004))
        .unwrap();
    assert_eq!(id.generation, g);
    assert_ne!(id.epoch, old);
    assert_eq!(c.player().state(), PlaybackState::Seeking);
    assert!(!c.media_fact(g, old));
}
#[test]
fn stop_during_buffering_revokes_clock_and_stale_terminal() {
    let mut c = buffering();
    let g = c.current().unwrap().generation();
    let token = c.current().unwrap().token();
    c.apply(PlaybackCommand::Stop, at(200_000_004)).unwrap();
    assert!(token.checkpoint().is_err());
    assert!(c.presentation_at(at(5_000_000_004)).unwrap().is_none());
    let old = TerminalIdentity {
        generation: g,
        native_epoch: NonZeroU64::new(1).unwrap(),
        batch: NonZeroU64::new(1).unwrap(),
    };
    assert!(
        c.terminal(old, MediaPosition::from_millis(1000), at(5_000_000_005))
            .unwrap()
            .is_none()
    );
    assert_eq!(c.player().state(), PlaybackState::Closed);
}
#[test]
fn terminal_commit_precludes_any_new_buffer_freeze_or_seek() {
    let mut c = buffering();
    let g = c.current().unwrap().generation();
    let id = TerminalIdentity {
        generation: g,
        native_epoch: NonZeroU64::new(1).unwrap(),
        batch: NonZeroU64::new(1).unwrap(),
    };
    assert!(c.await_terminal(id).unwrap());
    assert!(matches!(
        c.freeze_presentation(g, at(200_000_004)),
        Err(SessionError::TerminalCompletionCommitted)
    ));
    assert!(matches!(
        c.begin_seek(MediaPosition::ZERO, at(200_000_005)),
        Err(SessionError::TerminalCompletionCommitted)
    ));
}
