#![forbid(unsafe_code)]
use liteplayer_core::{
    DurationKnowledge, MediaPosition, PlaybackGeneration, PlaybackState, SourceId,
};
use liteplayer_engine::*;
use std::num::NonZeroU64;
struct Empty;
impl SessionResources for Empty {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        Ok(())
    }
}
fn time(n: u128) -> MonotonicTime {
    MonotonicTime::from_nanos(n)
}
fn open(c: &mut SessionController<Empty>, n: u128) -> TerminalIdentity {
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(1),
        },
        time(n),
    )
    .unwrap();
    c.quiesce_retired().unwrap();
    c.construct(|_| Ok(Empty), time(n)).unwrap();
    let generation = c.player().generation().unwrap();
    let native_epoch = NonZeroU64::new(generation.get()).unwrap();
    c.bind_output(generation, native_epoch).unwrap();
    c.apply(PlaybackCommand::Play, time(n)).unwrap();
    TerminalIdentity {
        generation,
        native_epoch,
        batch: NonZeroU64::new(1).unwrap(),
    }
}
#[test]
fn terminal_commit_guard_precedes_presentation_and_preserves_cancellation() {
    for cancel in [
        PlaybackCommand::Stop,
        PlaybackCommand::Open {
            source: SourceId::new(2),
        },
        PlaybackCommand::Shutdown,
    ] {
        let mut c = SessionController::new();
        let id = open(&mut c, 0);
        c.anchor_presentation(
            id.generation,
            MediaPosition::ZERO,
            time(0),
            DurationKnowledge::Unknown,
        )
        .unwrap();
        c.start_presentation(id.generation, time(0), MediaPosition::from_millis(100))
            .unwrap();
        let epoch = c.current().unwrap().media_epoch();
        let token = c.current().unwrap().token();
        c.apply(PlaybackCommand::Pause, time(1)).unwrap();
        assert_eq!(
            c.terminal_commit_allowed(id),
            Err(SessionError::InvalidPhase)
        );
        assert_eq!(c.await_terminal(id), Err(SessionError::InvalidPhase));
        assert_eq!(
            c.presentation_at(time(2)).unwrap().unwrap().mode,
            PresentationMode::Frozen
        );
        c.apply(PlaybackCommand::Resume, time(3)).unwrap();
        c.start_presentation(id.generation, time(3), MediaPosition::from_millis(100))
            .unwrap();
        assert!(c.terminal_commit_allowed(id).unwrap());
        // Fake native flush succeeds here, serialized before the next command.
        assert!(c.await_terminal(id).unwrap());
        for _ in 0..4 {
            assert_eq!(
                c.apply(PlaybackCommand::Pause, time(4)),
                Err(SessionError::TerminalCompletionCommitted)
            );
            assert_eq!(c.player().state(), PlaybackState::Playing);
            assert_eq!(c.current().unwrap().media_epoch(), epoch);
            assert_eq!(c.current().unwrap().generation(), id.generation);
            assert!(token.checkpoint().is_ok());
        }
        assert_eq!(
            c.presentation_at(time(5)).unwrap().unwrap().mode,
            PresentationMode::Advancing
        );
        assert_eq!(c.await_terminal(id), Err(SessionError::InvalidPhase));
        c.apply(cancel, time(6)).unwrap();
        assert!(token.checkpoint().is_err());
        assert!(
            c.terminal(id, MediaPosition::ZERO, time(7))
                .unwrap()
                .is_none()
        );
    }
}
#[test]
fn committed_first_failure_wins_and_duplicate_completion_is_silent() {
    let mut c = SessionController::new();
    let id = open(&mut c, 0);
    c.await_terminal(id).unwrap();
    c.native_failure(
        id.generation,
        id.native_epoch,
        BackendFailure::Unavailable,
        time(1),
    )
    .unwrap();
    assert_eq!(c.player().state(), PlaybackState::Failed);
    assert!(
        c.terminal(id, MediaPosition::ZERO, time(2))
            .unwrap()
            .is_none()
    );
    c.quiesce_retired().unwrap();
    let id = open(&mut c, 3);
    c.await_terminal(id).unwrap();
    assert!(matches!(
        c.terminal(id, MediaPosition::ZERO, time(4))
            .unwrap()
            .unwrap()
            .event,
        Some(PlaybackEvent::Ended { .. })
    ));
    assert!(
        c.terminal(id, MediaPosition::ZERO, time(5))
            .unwrap()
            .is_none()
    );
}
#[derive(Clone, Copy, Debug)]
enum Event {
    Sealed,
    Empty,
    Pause,
    Resume,
    Commit,
    Drained,
    Stop,
    Replacement,
    Shutdown,
}
#[derive(Default)]
struct Counts {
    permutations: u64,
    operations: u64,
    commits: u64,
    pauses: u64,
    rejected: u64,
    ended: u64,
}
fn execute(events: &[Event; 9], counts: &mut Counts) {
    let mut c = SessionController::new();
    let id = open(&mut c, 0);
    let mut sealed = false;
    let mut empty = false;
    let mut committed = false;
    let mut ended = false;
    for (i, event) in events.iter().enumerate() {
        let n = (i + 1) as u128;
        counts.operations += 1;
        let owns_a = c.current().is_some_and(|s| s.generation() == id.generation);
        match event {
            Event::Sealed => sealed = true,
            Event::Empty => empty = true,
            Event::Pause => {
                let before = c.player().state();
                let result = c.apply(PlaybackCommand::Pause, time(n));
                if owns_a && committed {
                    assert_eq!(result, Err(SessionError::TerminalCompletionCommitted));
                    assert_eq!(c.player().state(), before);
                    counts.rejected += 1;
                } else if result.is_ok() {
                    counts.pauses += 1;
                }
            }
            Event::Resume => {
                let _ = c.apply(PlaybackCommand::Resume, time(n));
            }
            Event::Commit
                if owns_a && sealed && empty && c.player().state() == PlaybackState::Playing =>
            {
                assert!(!committed);
                assert!(c.terminal_commit_allowed(id).unwrap());
                assert!(c.await_terminal(id).unwrap());
                committed = true;
                counts.commits += 1;
                assert_eq!(c.await_terminal(id), Err(SessionError::InvalidPhase));
            }
            Event::Drained => {
                // Wrong epoch, batch and generation can never consume the match.
                for wrong in [
                    TerminalIdentity {
                        batch: NonZeroU64::new(2).unwrap(),
                        ..id
                    },
                    TerminalIdentity {
                        native_epoch: NonZeroU64::new(99).unwrap(),
                        ..id
                    },
                    TerminalIdentity {
                        generation: PlaybackGeneration::new(99).unwrap(),
                        ..id
                    },
                ] {
                    let before = c.player().state();
                    assert!(
                        c.terminal(wrong, MediaPosition::ZERO, time(n))
                            .unwrap()
                            .is_none()
                    );
                    assert_eq!(c.player().state(), before);
                }
                if let Some(t) = c.terminal(id, MediaPosition::ZERO, time(n)).unwrap() {
                    assert!(committed && owns_a && !ended);
                    ended = true;
                    counts.ended += 1;
                    assert!(matches!(t.event, Some(PlaybackEvent::Ended { .. })));
                }
                assert!(
                    c.terminal(id, MediaPosition::ZERO, time(n))
                        .unwrap()
                        .is_none()
                );
            }
            Event::Stop => {
                let _ = c.apply(PlaybackCommand::Stop, time(n));
            }
            Event::Replacement => {
                let _ = c.apply(
                    PlaybackCommand::Open {
                        source: SourceId::new(2),
                    },
                    time(n),
                );
            }
            Event::Shutdown => {
                c.apply(PlaybackCommand::Shutdown, time(n)).unwrap();
            }
            _ => {}
        }
        if c.player().generation().is_some_and(|g| g != id.generation) {
            assert!(
                c.terminal(id, MediaPosition::ZERO, time(n))
                    .unwrap()
                    .is_none()
            );
        }
        c.quiesce_retired().unwrap();
    }
    counts.permutations += 1;
}
fn permute(events: &mut [Event; 9], at: usize, counts: &mut Counts) {
    if at == events.len() {
        execute(events, counts);
        return;
    }
    for i in at..events.len() {
        events.swap(at, i);
        permute(events, at + 1, counts);
        events.swap(at, i);
    }
}
#[test]
fn exhaustive_terminal_boundary_orderings() {
    let mut counts = Counts::default();
    permute(
        &mut [
            Event::Sealed,
            Event::Empty,
            Event::Pause,
            Event::Resume,
            Event::Commit,
            Event::Drained,
            Event::Stop,
            Event::Replacement,
            Event::Shutdown,
        ],
        0,
        &mut counts,
    );
    assert_eq!(counts.permutations, 362880);
    assert!(counts.commits > 0 && counts.rejected > 0 && counts.ended > 0);
    println!(
        "AE210R2_MODEL {{\"permutations\":{},\"operations\":{},\"terminal_commits\":{},\"pause_accepted\":{},\"pause_rejected_postcommit\":{},\"ended\":{},\"duplicate_commit\":0,\"duplicate_ended\":0,\"stale_mutations\":0,\"deadlocks\":0}}",
        counts.permutations,
        counts.operations,
        counts.commits,
        counts.pauses,
        counts.rejected,
        counts.ended
    );
}
