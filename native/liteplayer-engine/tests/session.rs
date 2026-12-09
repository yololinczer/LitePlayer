#![forbid(unsafe_code)]
use liteplayer_core::*;
use liteplayer_engine::*;
use std::{cell::RefCell, rc::Rc};
type Log = Rc<RefCell<Vec<&'static str>>>;
struct Resources {
    log: Log,
    fail: bool,
}
impl SessionResources for Resources {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        self.log.borrow_mut().push("quiesce");
        if self.fail {
            self.fail = false;
            Err(QuiescenceError)
        } else {
            Ok(())
        }
    }
}
impl Drop for Resources {
    fn drop(&mut self) {
        self.log.borrow_mut().push("drop");
    }
}
fn now() -> MonotonicTime {
    MonotonicTime::from_nanos(0)
}
fn open(c: &mut SessionController<Resources>, source: u64) -> PlaybackGeneration {
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(source),
        },
        now(),
    )
    .unwrap();
    c.player().generation().unwrap()
}
fn ready(c: &mut SessionController<Resources>, log: &Log, fail: bool) {
    c.construct(
        |_| {
            Ok(Resources {
                log: log.clone(),
                fail,
            })
        },
        now(),
    )
    .unwrap();
    c.bind_output(c.player().generation().unwrap(), 7.try_into().unwrap())
        .unwrap();
}
fn terminal(generation: PlaybackGeneration) -> TerminalIdentity {
    TerminalIdentity {
        generation,
        native_epoch: 7.try_into().unwrap(),
        batch: 9.try_into().unwrap(),
    }
}
#[test]
fn token_first_reason_wins_and_is_shared_send_sync() {
    fn shared<T: Send + Sync + Clone>() {}
    shared::<CancellationToken>();
    let t = CancellationToken::new();
    let child = t.clone();
    std::thread::spawn(move || assert!(child.cancel(CancellationReason::Stop)))
        .join()
        .unwrap();
    for r in [
        CancellationReason::Shutdown,
        CancellationReason::FatalFailure,
        CancellationReason::ReplacedByOpen,
    ] {
        assert!(!t.cancel(r));
    }
    assert_eq!(t.checkpoint(), Err(CancellationReason::Stop));
}
#[test]
fn replacement_invalidates_immediately_and_factory_waits_for_quiescence() {
    let log = Log::default();
    let mut c = SessionController::new();
    let a = open(&mut c, 1);
    ready(&mut c, &log, false);
    let token = c.current().unwrap().token();
    let epoch = c.current().unwrap().media_epoch();
    c.apply(PlaybackCommand::Play, now()).unwrap();
    c.anchor_presentation(a, MediaPosition::ZERO, now(), DurationKnowledge::Unknown)
        .unwrap();
    c.start_presentation(a, now(), MediaPosition::from_millis(100))
        .unwrap();
    let b = open(&mut c, 2);
    assert_ne!(a, b);
    assert_eq!(token.reason(), Some(CancellationReason::ReplacedByOpen));
    assert_eq!(c.player().state(), PlaybackState::Opening);
    assert_eq!(c.presentation_at(now()).unwrap(), None);
    assert!(!c.media_fact(a, epoch));
    assert_eq!(
        c.construct(|_| panic!("overlap"), now()),
        Err(SessionError::ReplacementBarrier)
    );
    for fact in [
        BackendEvent::OpenSucceeded { generation: a },
        BackendEvent::OpenFailed {
            generation: a,
            reason: BackendFailure::Unavailable,
        },
        BackendEvent::BackendError {
            generation: a,
            reason: BackendFailure::Unavailable,
        },
        BackendEvent::EndReached { generation: a },
    ] {
        assert_eq!(c.observe(fact, now()).unwrap(), None);
        assert_eq!(c.player().generation(), Some(b));
    }
    assert_eq!(
        c.terminal(terminal(a), MediaPosition::ZERO, now()).unwrap(),
        None
    );
    c.quiesce_retired().unwrap();
    assert_eq!(&*log.borrow(), &["quiesce", "drop"]);
    ready(&mut c, &log, false);
    assert_eq!(c.player().state(), PlaybackState::Ready);
    assert_ne!(c.current().unwrap().media_epoch(), epoch);
}
#[test]
fn stop_repeated_no_duplicate_event_and_late_seek_failure_is_silent() {
    let log = Log::default();
    let mut c = SessionController::new();
    let a = open(&mut c, 1);
    ready(&mut c, &log, false);
    c.apply(
        PlaybackCommand::Seek {
            position: MediaPosition::from_millis(4),
        },
        now(),
    )
    .unwrap();
    let request = c.player().pending_seek().unwrap();
    assert!(matches!(
        c.apply(PlaybackCommand::Stop, now()).unwrap().event,
        Some(PlaybackEvent::Stopped { .. })
    ));
    assert_eq!(c.player().generation(), None);
    for _ in 0..3 {
        assert_eq!(c.apply(PlaybackCommand::Stop, now()).unwrap().event, None);
    }
    for e in [
        BackendEvent::SeekSucceeded {
            generation: a,
            request,
            position: MediaPosition::ZERO,
        },
        BackendEvent::SeekFailed {
            generation: a,
            request,
            reason: BackendFailure::OperationFailed,
        },
    ] {
        assert_eq!(c.observe(e, now()).unwrap(), None);
    }
    c.quiesce_retired().unwrap();
    c.quiesce_retired().unwrap();
    assert_eq!(&*log.borrow(), &["quiesce", "drop"]);
}
#[test]
fn cleanup_failure_blocks_new_resources_and_shutdown_complete() {
    let log = Log::default();
    let mut c = SessionController::new();
    open(&mut c, 1);
    ready(&mut c, &log, true);
    c.apply(PlaybackCommand::Shutdown, now()).unwrap();
    assert_eq!(c.quiesce_retired(), Err(SessionError::Quiescence));
    assert_eq!(
        c.finish_shutdown(|| panic!("runtime before child")),
        Err(SessionError::ReplacementBarrier)
    );
    assert!(c.retired().is_some());
    c.quiesce_retired().unwrap();
    assert_eq!(
        c.finish_shutdown(|| Err(QuiescenceError)),
        Err(SessionError::Quiescence)
    );
    assert_eq!(c.player().state(), PlaybackState::ShuttingDown);
    c.finish_shutdown(|| Ok(())).unwrap();
    assert_eq!(c.player().state(), PlaybackState::Shutdown);
    assert_eq!(
        c.apply(PlaybackCommand::Shutdown, now()).unwrap().event,
        None
    );
    assert!(
        c.apply(
            PlaybackCommand::Open {
                source: SourceId::new(3)
            },
            now()
        )
        .is_err()
    );
    assert!(c.observe(BackendEvent::ShutdownComplete, now()).is_err());
}
#[test]
fn failure_once_cleanup_does_not_surface_late_error() {
    let log = Log::default();
    let mut c = SessionController::new();
    let a = open(&mut c, 1);
    ready(&mut c, &log, false);
    let token = c.current().unwrap().token();
    let fact = BackendEvent::BackendError {
        generation: a,
        reason: BackendFailure::OperationFailed,
    };
    assert!(matches!(
        c.observe(fact, now()).unwrap().unwrap().event,
        Some(PlaybackEvent::Failed { .. })
    ));
    assert_eq!(token.reason(), Some(CancellationReason::FatalFailure));
    for _ in 0..4 {
        assert_eq!(c.observe(fact, now()).unwrap(), None);
    }
    assert_eq!(c.player().state(), PlaybackState::Failed);
    c.apply(PlaybackCommand::Stop, now()).unwrap();
    c.quiesce_retired().unwrap();
}
#[test]
fn cancellation_during_construction_never_publishes_ready() {
    for success in [false, true] {
        let log = Log::default();
        let mut c = SessionController::new();
        open(&mut c, 1);
        let outcome = c
            .construct(
                |t| {
                    t.cancel(CancellationReason::Stop);
                    if success {
                        Ok(Resources {
                            log: log.clone(),
                            fail: false,
                        })
                    } else {
                        Err(BackendFailure::Unavailable)
                    }
                },
                now(),
            )
            .unwrap();
        assert_eq!(outcome, None);
        assert_eq!(c.player().state(), PlaybackState::Opening);
        assert_ne!(c.current().map(|s| s.phase()), Some(SessionPhase::Active));
        c.apply(PlaybackCommand::Stop, now()).unwrap();
        c.quiesce_retired().unwrap();
        assert_eq!(
            log.borrow().iter().filter(|&&s| s == "drop").count(),
            usize::from(success)
        );
    }
}
#[test]
fn opening_replacement_and_cancel_before_factory_acquisition() {
    let mut c: SessionController<Resources> = SessionController::new();
    let a = open(&mut c, 1);
    let t = c.current().unwrap().token();
    let b = open(&mut c, 2);
    assert_ne!(a, b);
    assert_eq!(t.reason(), Some(CancellationReason::ReplacedByOpen));
    c.current()
        .unwrap()
        .token()
        .cancel(CancellationReason::Stop);
    assert_eq!(
        c.construct(|_| panic!("cancelled before acquire"), now())
            .unwrap(),
        None
    );
    assert_eq!(
        c.observe(BackendEvent::OpenSucceeded { generation: b }, now())
            .unwrap(),
        None
    );
}
#[test]
fn natural_terminal_exact_identity_once_then_stop() {
    let log = Log::default();
    let mut c = SessionController::new();
    let a = open(&mut c, 1);
    ready(&mut c, &log, false);
    c.apply(PlaybackCommand::Play, now()).unwrap();
    let token = c.current().unwrap().token();
    let id = terminal(a);
    c.await_terminal(id).unwrap();
    for wrong in [
        TerminalIdentity {
            native_epoch: 8.try_into().unwrap(),
            ..id
        },
        TerminalIdentity {
            batch: 10.try_into().unwrap(),
            ..id
        },
    ] {
        assert_eq!(c.terminal(wrong, MediaPosition::ZERO, now()).unwrap(), None);
    }
    assert!(matches!(
        c.terminal(id, MediaPosition::ZERO, now())
            .unwrap()
            .unwrap()
            .event,
        Some(PlaybackEvent::Ended { .. })
    ));
    assert_eq!(c.player().state(), PlaybackState::Ended);
    assert_eq!(c.terminal(id, MediaPosition::ZERO, now()).unwrap(), None);
    c.quiesce_retired().unwrap();
    assert_eq!(c.player().state(), PlaybackState::Ended);
    assert_eq!(token.reason(), None);
    c.apply(PlaybackCommand::Stop, now()).unwrap();
    assert_eq!(c.player().state(), PlaybackState::Closed);
}
#[test]
fn deterministic_race_matrix_stop_open_shutdown_vs_pending_terminal() {
    for draining in [false, true] {
        for command in [
            PlaybackCommand::Stop,
            PlaybackCommand::Open {
                source: SourceId::new(2),
            },
            PlaybackCommand::Shutdown,
        ] {
            let log = Log::default();
            let mut c = SessionController::new();
            let a = open(&mut c, 1);
            ready(&mut c, &log, false);
            c.apply(PlaybackCommand::Play, now()).unwrap();
            if draining {
                c.await_terminal(terminal(a)).unwrap();
            }
            c.apply(command, now()).unwrap();
            let state = c.player().state();
            let generation = c.player().generation();
            assert_eq!(
                c.terminal(terminal(a), MediaPosition::ZERO, now()).unwrap(),
                None
            );
            assert_eq!(
                c.observe(
                    BackendEvent::BackendError {
                        generation: a,
                        reason: BackendFailure::Unavailable
                    },
                    now()
                )
                .unwrap(),
                None
            );
            assert_eq!(c.player().state(), state);
            assert_eq!(c.player().generation(), generation);
            c.quiesce_retired().unwrap();
        }
    }
}
#[test]
fn shutdown_while_opening_and_pending_seek_is_terminal() {
    let mut c: SessionController<Resources> = SessionController::new();
    let a = open(&mut c, 1);
    c.apply(PlaybackCommand::Shutdown, now()).unwrap();
    assert_eq!(
        c.observe(
            BackendEvent::OpenFailed {
                generation: a,
                reason: BackendFailure::Unavailable
            },
            now()
        )
        .unwrap(),
        None
    );
    c.finish_shutdown(|| Ok(())).unwrap();
    assert!(c.apply(PlaybackCommand::Play, now()).is_err());
}
#[test]
fn drop_is_final_guard_without_event_or_panic() {
    let log = Log::default();
    let token;
    {
        let mut c = SessionController::new();
        open(&mut c, 1);
        ready(&mut c, &log, false);
        token = c.current().unwrap().token();
    }
    assert_eq!(token.reason(), Some(CancellationReason::Shutdown));
    assert_eq!(&*log.borrow(), &["drop"]);
}
#[test]
fn no_fact_can_open_unconstructed_session_or_bypass_terminal_identity() {
    let mut c: SessionController<Resources> = SessionController::new();
    let a = open(&mut c, 1);
    assert_eq!(
        c.observe(BackendEvent::OpenSucceeded { generation: a }, now()),
        Err(SessionError::InvalidPhase)
    );
    assert_eq!(
        c.observe(BackendEvent::EndReached { generation: a }, now()),
        Err(SessionError::InvalidPhase)
    );
    assert_eq!(c.player().state(), PlaybackState::Opening);
}
#[test]
fn injected_time_error_is_atomic_and_does_not_cancel_generation() {
    let mut c: SessionController<Resources> = SessionController::new();
    let a = open(&mut c, 1);
    c.presentation_at(MonotonicTime::from_nanos(20)).unwrap();
    assert!(c.apply(PlaybackCommand::Stop, now()).is_err());
    assert_eq!(c.player().generation(), Some(a));
    assert!(c.current().unwrap().token().checkpoint().is_ok());
}
#[test]
fn model_stress_100000_operations_has_no_stale_mutation_or_duplicate_terminal() {
    let log = Log::default();
    let mut c = SessionController::new();
    let mut operations = 0;
    let mut replacements = 0;
    for i in 0..10000 {
        let a = open(&mut c, i * 2);
        operations += 1;
        ready(&mut c, &log, false);
        operations += 1;
        c.apply(PlaybackCommand::Play, now()).unwrap();
        operations += 1;
        c.await_terminal(terminal(a)).unwrap();
        operations += 1;
        let b = open(&mut c, i * 2 + 1);
        operations += 1;
        replacements += 1;
        assert_eq!(
            c.observe(
                BackendEvent::BackendError {
                    generation: a,
                    reason: BackendFailure::Unavailable
                },
                now()
            )
            .unwrap(),
            None
        );
        operations += 1;
        assert_eq!(
            c.terminal(terminal(a), MediaPosition::ZERO, now()).unwrap(),
            None
        );
        operations += 1;
        assert_eq!(c.player().generation(), Some(b));
        c.quiesce_retired().unwrap();
        operations += 1;
        ready(&mut c, &log, false);
        operations += 1;
        let stop = c.apply(PlaybackCommand::Stop, now()).unwrap();
        assert!(stop.event.is_some());
        operations += 1;
        assert_eq!(c.apply(PlaybackCommand::Stop, now()).unwrap().event, None);
        operations += 1;
        c.quiesce_retired().unwrap();
        operations += 1;
    }
    c.apply(PlaybackCommand::Shutdown, now()).unwrap();
    c.finish_shutdown(|| Ok(())).unwrap();
    operations += 2;
    assert_eq!(log.borrow().iter().filter(|&&s| s == "drop").count(), 20000);
    assert_eq!(c.stale_facts(), 20000);
    println!(
        "AE28_MODEL {{\"operations\":{operations},\"opens\":20000,\"stops\":20000,\"replacements\":{replacements},\"shutdowns\":1,\"late_facts\":20000,\"stale_mutations\":0,\"duplicate_terminal_events\":0}}"
    );
}
#[test]
fn stale_native_epoch_cannot_fail_current_generation() {
    let log = Log::default();
    let mut c = SessionController::new();
    let g = open(&mut c, 1);
    ready(&mut c, &log, false);
    assert_eq!(
        c.native_failure(g, 8.try_into().unwrap(), BackendFailure::Unavailable, now())
            .unwrap(),
        None
    );
    assert_eq!(c.player().state(), PlaybackState::Ready);
    assert!(matches!(
        c.native_failure(g, 7.try_into().unwrap(), BackendFailure::Unavailable, now())
            .unwrap()
            .unwrap()
            .event,
        Some(PlaybackEvent::Failed { .. })
    ));
    assert_eq!(
        c.native_failure(g, 7.try_into().unwrap(), BackendFailure::Unavailable, now())
            .unwrap(),
        None
    );
}
#[test]
fn old_presentation_anchor_and_grant_cannot_migrate_to_same_reopened_source() {
    let log = Log::default();
    let mut c = SessionController::new();
    let a = open(&mut c, 1);
    ready(&mut c, &log, false);
    c.anchor_presentation(a, MediaPosition::ZERO, now(), DurationKnowledge::Unknown)
        .unwrap();
    c.start_presentation(a, now(), MediaPosition::from_millis(1000))
        .unwrap();
    c.apply(PlaybackCommand::Stop, now()).unwrap();
    assert_eq!(
        c.presentation_at(MonotonicTime::from_nanos(100)).unwrap(),
        None
    );
    c.quiesce_retired().unwrap();
    c.apply(
        PlaybackCommand::Open {
            source: SourceId::new(1),
        },
        MonotonicTime::from_nanos(100),
    )
    .unwrap();
    assert!(
        !c.start_presentation(
            a,
            MonotonicTime::from_nanos(100),
            MediaPosition::from_millis(1000)
        )
        .unwrap()
    );
    assert!(
        !c.anchor_presentation(
            a,
            MediaPosition::ZERO,
            MonotonicTime::from_nanos(100),
            DurationKnowledge::Unknown
        )
        .unwrap()
    );
    assert_eq!(
        c.presentation_at(MonotonicTime::from_nanos(200)).unwrap(),
        None
    );
}
#[test]
fn natural_terminal_before_replacement_or_shutdown_preserves_exactly_one_end() {
    for command in [
        PlaybackCommand::Open {
            source: SourceId::new(2),
        },
        PlaybackCommand::Shutdown,
    ] {
        let log = Log::default();
        let mut c = SessionController::new();
        let a = open(&mut c, 1);
        ready(&mut c, &log, false);
        c.apply(PlaybackCommand::Play, now()).unwrap();
        c.await_terminal(terminal(a)).unwrap();
        assert!(
            c.terminal(terminal(a), MediaPosition::ZERO, now())
                .unwrap()
                .unwrap()
                .event
                .is_some()
        );
        c.apply(command, now()).unwrap();
        let state = c.player().state();
        assert_eq!(
            c.terminal(terminal(a), MediaPosition::ZERO, now()).unwrap(),
            None
        );
        assert_eq!(c.player().state(), state);
        assert_eq!(
            c.construct(|_| panic!("retired Ended resources"), now()),
            Err(SessionError::ReplacementBarrier)
        );
        c.quiesce_retired().unwrap();
    }
}
#[test]
fn cancelled_successful_factory_cleanup_failure_keeps_barrier_and_no_ready() {
    let log = Log::default();
    let mut c = SessionController::new();
    let a = open(&mut c, 1);
    assert_eq!(
        c.construct(
            |t| {
                t.cancel(CancellationReason::Stop);
                Ok(Resources {
                    log: log.clone(),
                    fail: true,
                })
            },
            now()
        ),
        Err(SessionError::Quiescence)
    );
    assert_eq!(
        c.observe(BackendEvent::OpenSucceeded { generation: a }, now())
            .unwrap(),
        None
    );
    assert_eq!(c.player().state(), PlaybackState::Opening);
    open(&mut c, 2);
    assert_eq!(
        c.construct(|_| panic!("failed cleanup barrier"), now()),
        Err(SessionError::ReplacementBarrier)
    );
    c.quiesce_retired().unwrap();
    ready(&mut c, &log, false);
}
