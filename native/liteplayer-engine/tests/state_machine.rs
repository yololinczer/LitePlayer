#![forbid(unsafe_code)]

use liteplayer_core::*;
use liteplayer_engine::{ENGINE_GENERATION, Player};

const STATES: [PlaybackState; 10] = [
    PlaybackState::Closed,
    PlaybackState::Opening,
    PlaybackState::Ready,
    PlaybackState::Playing,
    PlaybackState::Paused,
    PlaybackState::Seeking,
    PlaybackState::Ended,
    PlaybackState::Failed,
    PlaybackState::ShuttingDown,
    PlaybackState::Shutdown,
];

fn commands() -> [PlaybackCommand; 7] {
    [
        PlaybackCommand::Open {
            source: SourceId::new(2),
        },
        PlaybackCommand::Play,
        PlaybackCommand::Pause,
        PlaybackCommand::Resume,
        PlaybackCommand::Seek {
            position: MediaPosition::from_millis(1000),
        },
        PlaybackCommand::Stop,
        PlaybackCommand::Shutdown,
    ]
}

fn facts(generation: PlaybackGeneration) -> [BackendEvent; 7] {
    [
        BackendEvent::OpenSucceeded { generation },
        BackendEvent::OpenFailed {
            generation,
            reason: BackendFailure::Unavailable,
        },
        BackendEvent::SeekSucceeded {
            generation,
            request: SeekRequestId::FIRST,
            position: MediaPosition::from_millis(900),
        },
        BackendEvent::SeekFailed {
            generation,
            request: SeekRequestId::FIRST,
            reason: BackendFailure::OperationFailed,
        },
        BackendEvent::EndReached { generation },
        BackendEvent::BackendError {
            generation,
            reason: BackendFailure::Unsupported,
        },
        BackendEvent::ShutdownComplete,
    ]
}

/// All states are reached through public commands/facts, never private mutation.
fn in_state(state: PlaybackState) -> Player {
    let mut player = Player::new();
    if state == PlaybackState::Closed {
        return player;
    }
    player
        .apply(PlaybackCommand::Open {
            source: SourceId::new(1),
        })
        .unwrap();
    if state == PlaybackState::Opening {
        return player;
    }
    let generation = player.generation().unwrap();
    if state == PlaybackState::Failed {
        player
            .observe(BackendEvent::OpenFailed {
                generation,
                reason: BackendFailure::Unavailable,
            })
            .unwrap();
        return player;
    }
    player
        .observe(BackendEvent::OpenSucceeded { generation })
        .unwrap();
    if state == PlaybackState::Ready {
        return player;
    }
    player.apply(PlaybackCommand::Play).unwrap();
    match state {
        PlaybackState::Playing => {}
        PlaybackState::Paused => {
            player.apply(PlaybackCommand::Pause).unwrap();
        }
        PlaybackState::Seeking => {
            player
                .apply(PlaybackCommand::Seek {
                    position: MediaPosition::from_millis(500),
                })
                .unwrap();
        }
        PlaybackState::Ended => {
            player
                .observe(BackendEvent::EndReached { generation })
                .unwrap();
        }
        PlaybackState::ShuttingDown | PlaybackState::Shutdown => {
            player.apply(PlaybackCommand::Shutdown).unwrap();
            if state == PlaybackState::Shutdown {
                player.observe(BackendEvent::ShutdownComplete).unwrap();
            }
        }
        _ => unreachable!("fixture already returned for this state"),
    }
    assert_eq!(player.state(), state);
    player
}

#[test]
fn engine_marker_and_default_are_public() {
    assert_eq!(ENGINE_GENERATION, "audio-engine-v2");
    assert_eq!(Player::default(), Player::new());
    assert_eq!(Player::new().state(), PlaybackState::Closed);
    assert_eq!(Player::new().generation(), None);
    assert_eq!(Player::new().source(), None);
    // A thin facade consumer can use engine alone to name its public contracts.
    Player::new()
        .apply(liteplayer_engine::PlaybackCommand::Open {
            source: liteplayer_engine::SourceId::new(1),
        })
        .unwrap();
}

#[test]
fn exhaustive_command_transition_table_is_atomic() {
    use PlaybackState::*;
    // Columns: Open, Play, Pause, Resume, Seek, Stop, Shutdown.
    let table = [
        [
            Some(Opening),
            None,
            None,
            None,
            None,
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            None,
            None,
            None,
            None,
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            Some(Playing),
            None,
            None,
            Some(Seeking),
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            None,
            Some(Paused),
            None,
            Some(Seeking),
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            None,
            None,
            Some(Playing),
            Some(Seeking),
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            None,
            None,
            None,
            None,
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            None,
            None,
            None,
            None,
            Some(Closed),
            Some(ShuttingDown),
        ],
        [
            Some(Opening),
            None,
            None,
            None,
            None,
            Some(Closed),
            Some(ShuttingDown),
        ],
        [None, None, None, None, None, None, Some(ShuttingDown)],
        [None, None, None, None, None, None, Some(Shutdown)],
    ];
    for (row, state) in STATES.into_iter().enumerate() {
        for (column, command) in commands().into_iter().enumerate() {
            let mut player = in_state(state);
            let before = format!("{player:?}");
            let result = player.apply(command);
            if let Some(next) = table[row][column] {
                let transition = result.unwrap();
                assert_eq!(transition.state, next, "{state:?} + {command:?}");
                assert_eq!(player.state(), next);
                let noop = (state == Closed && command == PlaybackCommand::Stop)
                    || (matches!(state, ShuttingDown | Shutdown)
                        && command == PlaybackCommand::Shutdown);
                assert_eq!(transition.event.is_none(), noop);
            } else {
                let expected = if matches!(state, ShuttingDown | Shutdown) {
                    PlaybackError::Shutdown
                } else if state == Closed {
                    PlaybackError::NoSource
                } else {
                    PlaybackError::InvalidCommand {
                        state,
                        command: command.kind(),
                    }
                };
                assert_eq!(result, Err(expected), "{state:?} + {command:?}");
                assert_eq!(format!("{player:?}"), before);
            }
        }
    }
}

#[test]
fn exhaustive_backend_transition_table_is_atomic() {
    use PlaybackState::*;
    // Columns: OpenSucceeded, OpenFailed, SeekSucceeded, SeekFailed, EOF, Error, ShutdownComplete.
    let table = [
        [None, None, None, None, None, None, None],
        [
            Some(Ready),
            Some(Failed),
            None,
            None,
            None,
            Some(Failed),
            None,
        ],
        [None, None, None, None, None, Some(Failed), None],
        [None, None, None, None, Some(Ended), Some(Failed), None],
        [None, None, None, None, None, Some(Failed), None],
        [
            None,
            None,
            Some(Playing),
            Some(Failed),
            None,
            Some(Failed),
            None,
        ],
        [None, None, None, None, None, None, None],
        [None, None, None, None, None, None, None],
        [None, None, None, None, None, None, Some(Shutdown)],
        [None, None, None, None, None, None, None],
    ];
    for (row, state) in STATES.into_iter().enumerate() {
        for (column, fact) in facts(PlaybackGeneration::FIRST).into_iter().enumerate() {
            let mut player = in_state(state);
            let before = format!("{player:?}");
            let result = player.observe(fact);
            if let Some(next) = table[row][column] {
                let transition = result.unwrap();
                assert_eq!(transition.state, next, "{state:?} + {fact:?}");
                assert_eq!(player.state(), next);
                assert!(transition.event.is_some());
            } else {
                let expected = if let Some(received) =
                    fact.generation().filter(|_| player.generation().is_none())
                {
                    PlaybackError::StaleGeneration {
                        current: None,
                        received,
                    }
                } else if matches!(
                    fact,
                    BackendEvent::SeekSucceeded { .. } | BackendEvent::SeekFailed { .. }
                ) {
                    PlaybackError::StaleSeek {
                        current: None,
                        received: SeekRequestId::FIRST,
                    }
                } else {
                    PlaybackError::InvalidBackendEvent {
                        state,
                        event: fact.kind(),
                    }
                };
                assert_eq!(result, Err(expected), "{state:?} + {fact:?}");
                assert_eq!(format!("{player:?}"), before);
            }
        }
    }
}

#[test]
fn happy_path_emits_exact_generation_bearing_events() {
    let mut player = Player::new();
    let source = SourceId::new(10);
    let generation = PlaybackGeneration::FIRST;
    assert_eq!(
        player
            .apply(PlaybackCommand::Open { source })
            .unwrap()
            .event,
        Some(PlaybackEvent::Opening { generation, source })
    );
    assert_eq!(player.state(), PlaybackState::Opening);
    assert_eq!(
        player
            .observe(BackendEvent::OpenSucceeded { generation })
            .unwrap()
            .event,
        Some(PlaybackEvent::Opened { generation, source })
    );
    assert_eq!(
        player.apply(PlaybackCommand::Play).unwrap().event,
        Some(PlaybackEvent::Playing { generation })
    );
    assert_eq!(
        player.apply(PlaybackCommand::Pause).unwrap().event,
        Some(PlaybackEvent::Paused { generation })
    );
    assert_eq!(
        player.apply(PlaybackCommand::Resume).unwrap().event,
        Some(PlaybackEvent::Playing { generation })
    );
    assert_eq!(player.generation(), Some(generation));
    assert_eq!(
        player.apply(PlaybackCommand::Stop).unwrap().event,
        Some(PlaybackEvent::Stopped { generation })
    );
    assert_eq!(player.state(), PlaybackState::Closed);
    assert_eq!(player.source(), None);
    assert_eq!(player.generation(), None);
}

#[test]
fn seek_intent_waits_for_fact_and_restores_ready_playing_or_paused() {
    for state in [
        PlaybackState::Ready,
        PlaybackState::Playing,
        PlaybackState::Paused,
    ] {
        let mut player = in_state(state);
        let generation = player.generation().unwrap();
        let requested = MediaPosition::from_millis(1000);
        let observed = MediaPosition::from_millis(975);
        let request = SeekRequestId::FIRST;
        assert_eq!(
            player
                .apply(PlaybackCommand::Seek {
                    position: requested
                })
                .unwrap()
                .event,
            Some(PlaybackEvent::SeekStarted {
                generation,
                request,
                position: requested
            })
        );
        assert_eq!(player.state(), PlaybackState::Seeking);
        assert_eq!(player.generation(), Some(generation));
        assert_eq!(
            player
                .observe(BackendEvent::SeekSucceeded {
                    generation,
                    request,
                    position: observed
                })
                .unwrap()
                .event,
            Some(PlaybackEvent::SeekCompleted {
                generation,
                request,
                position: observed,
                state
            })
        );
        assert_eq!(player.state(), state);
        assert_eq!(player.generation(), Some(generation));
        assert_eq!(player.pending_seek(), None);
    }
}

#[test]
fn seek_failure_is_terminal_for_the_current_generation() {
    for state in [
        PlaybackState::Ready,
        PlaybackState::Playing,
        PlaybackState::Paused,
    ] {
        let mut player = in_state(state);
        let generation = player.generation().unwrap();
        player
            .apply(PlaybackCommand::Seek {
                position: MediaPosition::ZERO,
            })
            .unwrap();
        let request = player.pending_seek().unwrap();
        let reason = BackendFailure::OperationFailed;
        assert_eq!(
            player
                .observe(BackendEvent::SeekFailed {
                    generation,
                    request,
                    reason
                })
                .unwrap()
                .event,
            Some(PlaybackEvent::Failed { generation, reason })
        );
        assert_eq!(player.state(), PlaybackState::Failed);
        assert_eq!(player.pending_seek(), None);
        assert_eq!(player.source(), Some(SourceId::new(1)));
        assert_eq!(player.generation(), Some(generation));
    }
}

#[test]
fn eof_keeps_source_but_restart_requires_a_new_open() {
    let mut player = in_state(PlaybackState::Playing);
    let generation = player.generation().unwrap();
    assert_eq!(
        player
            .observe(BackendEvent::EndReached { generation })
            .unwrap()
            .event,
        Some(PlaybackEvent::Ended { generation })
    );
    assert_eq!(player.source(), Some(SourceId::new(1)));
    assert_eq!(player.generation(), Some(generation));
    assert!(matches!(
        player.apply(PlaybackCommand::Play),
        Err(PlaybackError::InvalidCommand { .. })
    ));
    player
        .apply(PlaybackCommand::Open {
            source: SourceId::new(1),
        })
        .unwrap();
    assert_eq!(player.state(), PlaybackState::Opening);
    assert_eq!(player.generation(), generation.checked_next());
}

#[test]
fn open_failure_emits_failed_and_can_be_replaced() {
    let mut player = in_state(PlaybackState::Opening);
    let generation = player.generation().unwrap();
    let reason = BackendFailure::Unavailable;
    assert_eq!(
        player
            .observe(BackendEvent::OpenFailed { generation, reason })
            .unwrap()
            .event,
        Some(PlaybackEvent::Failed { generation, reason })
    );
    assert_eq!(player.source(), Some(SourceId::new(1)));
    player
        .apply(PlaybackCommand::Open {
            source: SourceId::new(2),
        })
        .unwrap();
    assert_eq!(player.state(), PlaybackState::Opening);
    assert_eq!(player.generation(), generation.checked_next());
}

#[test]
fn backend_error_fails_all_active_nonterminal_states() {
    for state in [
        PlaybackState::Opening,
        PlaybackState::Ready,
        PlaybackState::Playing,
        PlaybackState::Paused,
        PlaybackState::Seeking,
    ] {
        let mut player = in_state(state);
        let generation = player.generation().unwrap();
        let reason = BackendFailure::Unsupported;
        assert_eq!(
            player
                .observe(BackendEvent::BackendError { generation, reason })
                .unwrap()
                .event,
            Some(PlaybackEvent::Failed { generation, reason })
        );
        assert_eq!(player.state(), PlaybackState::Failed);
        assert_eq!(player.pending_seek(), None);
    }
}

#[test]
fn replacing_opening_source_rejects_late_success_and_only_opens_b() {
    let mut player = in_state(PlaybackState::Opening);
    let a = player.generation().unwrap();
    let source = SourceId::new(2);
    player.apply(PlaybackCommand::Open { source }).unwrap();
    let b = player.generation().unwrap();
    let before = format!("{player:?}");
    assert_eq!(
        player.observe(BackendEvent::OpenSucceeded { generation: a }),
        Err(PlaybackError::StaleGeneration {
            current: Some(b),
            received: a
        })
    );
    assert_eq!(format!("{player:?}"), before);
    assert_eq!(
        player
            .observe(BackendEvent::OpenSucceeded { generation: b })
            .unwrap()
            .event,
        Some(PlaybackEvent::Opened {
            generation: b,
            source
        })
    );
}

#[test]
fn replacement_rejects_all_old_facts_from_every_loaded_state() {
    for state in &STATES[1..8] {
        let mut player = in_state(*state);
        let a = player.generation().unwrap();
        player
            .apply(PlaybackCommand::Open {
                source: SourceId::new(2),
            })
            .unwrap();
        let b = player.generation().unwrap();
        let before = format!("{player:?}");
        for fact in &facts(a)[..6] {
            assert_eq!(
                player.observe(*fact),
                Err(PlaybackError::StaleGeneration {
                    current: Some(b),
                    received: a
                })
            );
            assert_eq!(format!("{player:?}"), before);
        }
    }
}

#[test]
fn stale_eof_never_ends_replacement_source() {
    let mut player = in_state(PlaybackState::Playing);
    let a = player.generation().unwrap();
    player
        .apply(PlaybackCommand::Open {
            source: SourceId::new(2),
        })
        .unwrap();
    let b = player.generation().unwrap();
    assert!(matches!(
        player.observe(BackendEvent::EndReached { generation: a }),
        Err(PlaybackError::StaleGeneration { .. })
    ));
    assert_eq!(player.state(), PlaybackState::Opening);
    player
        .observe(BackendEvent::OpenSucceeded { generation: b })
        .unwrap();
    player.apply(PlaybackCommand::Play).unwrap();
    assert!(matches!(
        player.observe(BackendEvent::EndReached { generation: a }),
        Err(PlaybackError::StaleGeneration { .. })
    ));
    assert_eq!(player.state(), PlaybackState::Playing);
    assert_eq!(player.source(), Some(SourceId::new(2)));
}

#[test]
fn unknown_generation_is_rejected_in_every_state_before_mutation() {
    let received = PlaybackGeneration::new(99).unwrap();
    for state in STATES {
        let mut player = in_state(state);
        let current = player.generation();
        let before = format!("{player:?}");
        for fact in &facts(received)[..6] {
            assert_eq!(
                player.observe(*fact),
                Err(PlaybackError::StaleGeneration { current, received })
            );
            assert_eq!(format!("{player:?}"), before);
        }
    }
}

#[test]
fn late_seek_completion_cannot_complete_or_fail_a_new_seek_in_same_generation() {
    let mut player = in_state(PlaybackState::Seeking);
    let generation = player.generation().unwrap();
    let a = player.pending_seek().unwrap();
    player
        .observe(BackendEvent::SeekSucceeded {
            generation,
            request: a,
            position: MediaPosition::ZERO,
        })
        .unwrap();
    player
        .apply(PlaybackCommand::Seek {
            position: MediaPosition::from_millis(2000),
        })
        .unwrap();
    let b = player.pending_seek().unwrap();
    assert!(b > a);
    assert_eq!(player.generation(), Some(generation));
    let before = format!("{player:?}");
    for event in [
        BackendEvent::SeekSucceeded {
            generation,
            request: a,
            position: MediaPosition::ZERO,
        },
        BackendEvent::SeekFailed {
            generation,
            request: a,
            reason: BackendFailure::OperationFailed,
        },
    ] {
        assert_eq!(
            player.observe(event),
            Err(PlaybackError::StaleSeek {
                current: Some(b),
                received: a
            })
        );
        assert_eq!(format!("{player:?}"), before);
    }
    player
        .observe(BackendEvent::SeekSucceeded {
            generation,
            request: b,
            position: MediaPosition::from_millis(2000),
        })
        .unwrap();
    assert_eq!(player.state(), PlaybackState::Playing);
    assert_eq!(
        player.observe(BackendEvent::SeekSucceeded {
            generation,
            request: b,
            position: MediaPosition::ZERO
        }),
        Err(PlaybackError::StaleSeek {
            current: None,
            received: b
        })
    );
}

#[test]
fn stop_cancels_pending_seek_and_never_reuses_generation() {
    let mut player = in_state(PlaybackState::Seeking);
    let old = player.generation().unwrap();
    let request = player.pending_seek().unwrap();
    player.apply(PlaybackCommand::Stop).unwrap();
    assert_eq!(player.pending_seek(), None);
    assert_eq!(player.source(), None);
    assert_eq!(player.generation(), None);
    assert!(matches!(
        player.observe(BackendEvent::SeekSucceeded {
            generation: old,
            request,
            position: MediaPosition::ZERO
        }),
        Err(PlaybackError::StaleGeneration { current: None, .. })
    ));
    assert_eq!(player.apply(PlaybackCommand::Stop).unwrap().event, None);
    player
        .apply(PlaybackCommand::Open {
            source: SourceId::new(1),
        })
        .unwrap();
    assert_eq!(player.generation(), old.checked_next());
}

#[test]
fn shutdown_cancels_every_state_and_completion_is_terminal() {
    for state in &STATES[..8] {
        let mut player = in_state(*state);
        let generation = player.generation();
        assert_eq!(
            player.apply(PlaybackCommand::Shutdown).unwrap().event,
            Some(PlaybackEvent::ShutdownStarted { generation })
        );
        assert_eq!(player.state(), PlaybackState::ShuttingDown);
        assert_eq!(player.source(), None);
        assert_eq!(player.generation(), None);
        assert_eq!(player.pending_seek(), None);
        assert_eq!(player.apply(PlaybackCommand::Shutdown).unwrap().event, None);
        assert_eq!(
            player
                .observe(BackendEvent::ShutdownComplete)
                .unwrap()
                .event,
            Some(PlaybackEvent::ShutdownComplete { generation })
        );
        assert_eq!(player.state(), PlaybackState::Shutdown);
        for command in &commands()[..6] {
            assert_eq!(player.apply(*command), Err(PlaybackError::Shutdown));
        }
        assert_eq!(player.apply(PlaybackCommand::Shutdown).unwrap().event, None);
    }
}

#[test]
fn repeating_open_is_new_intent_even_for_identical_source() {
    let mut player = in_state(PlaybackState::Opening);
    let first = player.generation().unwrap();
    player
        .apply(PlaybackCommand::Open {
            source: SourceId::new(1),
        })
        .unwrap();
    assert_eq!(player.generation(), first.checked_next());
    assert_eq!(player.state(), PlaybackState::Opening);
}

#[test]
fn independent_players_share_no_mutable_state() {
    let mut a = Player::new();
    let mut b = Player::new();
    a.apply(PlaybackCommand::Open {
        source: SourceId::new(1),
    })
    .unwrap();
    assert_eq!(b.state(), PlaybackState::Closed);
    b.apply(PlaybackCommand::Open {
        source: SourceId::new(2),
    })
    .unwrap();
    assert_eq!(a.generation(), Some(PlaybackGeneration::FIRST));
    assert_eq!(b.generation(), Some(PlaybackGeneration::FIRST));
    a.apply(PlaybackCommand::Shutdown).unwrap();
    assert_eq!(b.state(), PlaybackState::Opening);
}
