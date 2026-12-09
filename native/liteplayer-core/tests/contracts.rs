#![forbid(unsafe_code)]

use liteplayer_core::*;

#[test]
fn generation_is_nonzero_ordered_and_never_wraps() {
    assert_eq!(PlaybackGeneration::new(0), None);
    let first = PlaybackGeneration::FIRST;
    assert_eq!(first.get(), 1);
    assert_eq!(first.checked_next().unwrap().get(), 2);
    assert!(first < first.checked_next().unwrap());
    assert_eq!(
        PlaybackGeneration::new(u64::MAX).unwrap().checked_next(),
        None
    );
}

#[test]
fn seek_identity_is_nonzero_and_never_wraps() {
    assert_eq!(SeekRequestId::new(0), None);
    assert_eq!(SeekRequestId::FIRST.get(), 1);
    assert_eq!(SeekRequestId::FIRST.checked_next().unwrap().get(), 2);
    assert_eq!(SeekRequestId::new(u64::MAX).unwrap().checked_next(), None);
}

#[test]
fn source_is_an_opaque_handle_and_media_position_has_explicit_units() {
    assert_eq!(SourceId::new(0).get(), 0);
    assert_eq!(SourceId::new(u64::MAX).get(), u64::MAX);
    assert_eq!(MediaPosition::ZERO.as_millis(), 0);
    assert_eq!(MediaPosition::from_millis(u64::MAX).as_millis(), u64::MAX);
    assert!(MediaPosition::ZERO < MediaPosition::from_millis(1));
}

#[test]
fn all_intents_have_payload_free_diagnostic_kinds() {
    let commands = [
        (
            PlaybackCommand::Open {
                source: SourceId::new(1),
            },
            CommandKind::Open,
        ),
        (PlaybackCommand::Play, CommandKind::Play),
        (PlaybackCommand::Pause, CommandKind::Pause),
        (PlaybackCommand::Resume, CommandKind::Resume),
        (
            PlaybackCommand::Seek {
                position: MediaPosition::ZERO,
            },
            CommandKind::Seek,
        ),
        (PlaybackCommand::Stop, CommandKind::Stop),
        (PlaybackCommand::Shutdown, CommandKind::Shutdown),
    ];
    for (command, kind) in commands {
        assert_eq!(command.kind(), kind);
    }
}

#[test]
fn all_backend_facts_are_typed_and_playback_facts_carry_generation() {
    let generation = PlaybackGeneration::FIRST;
    let facts = [
        (
            BackendEvent::OpenSucceeded { generation },
            BackendEventKind::OpenSucceeded,
        ),
        (
            BackendEvent::OpenFailed {
                generation,
                reason: BackendFailure::Unavailable,
            },
            BackendEventKind::OpenFailed,
        ),
        (
            BackendEvent::SeekSucceeded {
                generation,
                request: SeekRequestId::FIRST,
                position: MediaPosition::ZERO,
            },
            BackendEventKind::SeekSucceeded,
        ),
        (
            BackendEvent::SeekFailed {
                generation,
                request: SeekRequestId::FIRST,
                reason: BackendFailure::Unsupported,
            },
            BackendEventKind::SeekFailed,
        ),
        (
            BackendEvent::EndReached { generation },
            BackendEventKind::EndReached,
        ),
        (
            BackendEvent::BackendError {
                generation,
                reason: BackendFailure::OperationFailed,
            },
            BackendEventKind::BackendError,
        ),
    ];
    for (fact, kind) in facts {
        assert_eq!(fact.kind(), kind);
        assert_eq!(fact.generation(), Some(generation));
    }
    assert_eq!(BackendEvent::ShutdownComplete.generation(), None);
    assert_eq!(
        BackendEvent::ShutdownComplete.kind(),
        BackendEventKind::ShutdownComplete
    );
}

#[test]
fn all_outward_instance_events_carry_generation() {
    let generation = PlaybackGeneration::FIRST;
    let events = [
        PlaybackEvent::Opening {
            generation,
            source: SourceId::new(1),
        },
        PlaybackEvent::Opened {
            generation,
            source: SourceId::new(1),
        },
        PlaybackEvent::Playing { generation },
        PlaybackEvent::Paused { generation },
        PlaybackEvent::SeekStarted {
            generation,
            request: SeekRequestId::FIRST,
            position: MediaPosition::ZERO,
        },
        PlaybackEvent::SeekCompleted {
            generation,
            request: SeekRequestId::FIRST,
            position: MediaPosition::ZERO,
            state: PlaybackState::Playing,
        },
        PlaybackEvent::Stopped { generation },
        PlaybackEvent::Ended { generation },
        PlaybackEvent::Failed {
            generation,
            reason: BackendFailure::OperationFailed,
        },
        PlaybackEvent::ShutdownStarted {
            generation: Some(generation),
        },
        PlaybackEvent::ShutdownComplete {
            generation: Some(generation),
        },
    ];
    for event in events {
        assert_eq!(event.generation(), Some(generation));
    }
    assert_eq!(
        PlaybackEvent::ShutdownStarted { generation: None }.generation(),
        None
    );
    assert_eq!(
        PlaybackEvent::ShutdownComplete { generation: None }.generation(),
        None
    );
}

#[test]
fn errors_are_standard_errors_with_sanitized_diagnostics() {
    let generation = PlaybackGeneration::FIRST;
    let errors = [
        PlaybackError::NoSource,
        PlaybackError::Shutdown,
        PlaybackError::InvalidCommand {
            state: PlaybackState::Closed,
            command: CommandKind::Pause,
        },
        PlaybackError::InvalidBackendEvent {
            state: PlaybackState::Ready,
            event: BackendEventKind::EndReached,
        },
        PlaybackError::StaleGeneration {
            current: None,
            received: generation,
        },
        PlaybackError::StaleSeek {
            current: None,
            received: SeekRequestId::FIRST,
        },
        PlaybackError::GenerationExhausted,
        PlaybackError::SeekRequestExhausted,
        PlaybackError::InternalInvariant,
    ];
    for error in errors {
        let error: &dyn std::error::Error = &error;
        assert!(!error.to_string().is_empty());
        assert!(error.source().is_none());
        assert!(!error.to_string().contains("https://"));
    }
}
