//! Synchronous, deterministic playback lifecycle ownership for Audio Engine v2.
//!
//! No decoder, output device, media bytes, runtime clocks or workers exist.
//! Future backend facts enter through [`Player::observe`], separately from intent.

#![forbid(unsafe_code)]

mod cancellation;
pub mod prepared;
mod session;
pub mod successor;
pub use cancellation::{CancellationReason, CancellationToken};
pub use session::{
    CommittedSourceHandoff, PlaybackSession, QuiescenceError, SeekIdentity, SessionController,
    SessionError, SessionPhase, SessionResources, TerminalIdentity,
};
mod presentation;
pub use presentation::{
    MonotonicTime, PresentationClock, PresentationError, PresentationMode, PresentationPosition,
};

pub use liteplayer_core::{
    BackendEvent, BackendFailure, ENGINE_GENERATION, MediaPosition, PlaybackCommand, PlaybackError,
    PlaybackEvent, PlaybackGeneration, PlaybackState, SeekRequestId, SourceId,
};

/// One input produces at most one notification, without any event queue.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Transition {
    pub state: PlaybackState,
    pub event: Option<PlaybackEvent>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct PendingSeek {
    request: SeekRequestId,
    restore: PlaybackState,
}

/// Central owner of logical source, generation, pending intent and lifecycle.
/// It is not a media backend and cannot open, decode or play real media.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Player {
    state: PlaybackState,
    generation: Option<PlaybackGeneration>,
    last_generation: Option<PlaybackGeneration>,
    source: Option<SourceId>,
    seek: Option<PendingSeek>,
    last_seek: Option<SeekRequestId>,
    shutdown_generation: Option<PlaybackGeneration>,
}

impl Default for Player {
    fn default() -> Self {
        Self::new()
    }
}

impl Player {
    pub const fn new() -> Self {
        Self {
            state: PlaybackState::Closed,
            generation: None,
            last_generation: None,
            source: None,
            seek: None,
            last_seek: None,
            shutdown_generation: None,
        }
    }

    pub const fn state(&self) -> PlaybackState {
        self.state
    }
    pub const fn generation(&self) -> Option<PlaybackGeneration> {
        self.generation
    }
    pub const fn source(&self) -> Option<SourceId> {
        self.source
    }
    pub fn pending_seek(&self) -> Option<SeekRequestId> {
        self.seek.map(|seek| seek.request)
    }

    /// Apply intent. Invalid intent returns a typed error with no mutation.
    pub fn apply(&mut self, command: PlaybackCommand) -> Result<Transition, PlaybackError> {
        if command == PlaybackCommand::Shutdown {
            return Ok(self.shutdown());
        }
        if self.is_shutdown() {
            return Err(PlaybackError::Shutdown);
        }
        match command {
            PlaybackCommand::Open { source } => self.open(source),
            PlaybackCommand::Stop => self.stop(),
            PlaybackCommand::Play if self.state == PlaybackState::Ready => {
                let generation = self.active_generation()?;
                self.state = PlaybackState::Playing;
                Ok(self.transition(Some(PlaybackEvent::Playing { generation })))
            }
            PlaybackCommand::Pause if self.state == PlaybackState::Playing => {
                let generation = self.active_generation()?;
                self.state = PlaybackState::Paused;
                Ok(self.transition(Some(PlaybackEvent::Paused { generation })))
            }
            PlaybackCommand::Resume if self.state == PlaybackState::Paused => {
                let generation = self.active_generation()?;
                self.state = PlaybackState::Playing;
                Ok(self.transition(Some(PlaybackEvent::Playing { generation })))
            }
            PlaybackCommand::Seek { position }
                if matches!(
                    self.state,
                    PlaybackState::Ready | PlaybackState::Playing | PlaybackState::Paused
                ) =>
            {
                self.seek(position)
            }
            _ if self.state == PlaybackState::Closed => Err(PlaybackError::NoSource),
            _ => Err(PlaybackError::InvalidCommand {
                state: self.state,
                command: command.kind(),
            }),
        }
    }

    /// Apply an observed backend fact. AE2.1 callers/tests supply all facts.
    pub fn observe(&mut self, event: BackendEvent) -> Result<Transition, PlaybackError> {
        // Identity validation precedes every playback mutation and notification.
        match event.generation() {
            Some(received) if self.generation != Some(received) => {
                return Err(PlaybackError::StaleGeneration {
                    current: self.generation,
                    received,
                });
            }
            _ => {}
        }
        match event {
            BackendEvent::ShutdownComplete if self.state == PlaybackState::ShuttingDown => {
                self.state = PlaybackState::Shutdown;
                Ok(self.transition(Some(PlaybackEvent::ShutdownComplete {
                    generation: self.shutdown_generation,
                })))
            }
            BackendEvent::OpenSucceeded { generation } if self.state == PlaybackState::Opening => {
                let source = self.source.ok_or(PlaybackError::InternalInvariant)?;
                self.state = PlaybackState::Ready;
                Ok(self.transition(Some(PlaybackEvent::Opened { generation, source })))
            }
            BackendEvent::OpenFailed { generation, reason }
                if self.state == PlaybackState::Opening =>
            {
                Ok(self.fail(generation, reason))
            }
            BackendEvent::SeekSucceeded {
                generation,
                request,
                position,
            } => {
                let seek = self.match_seek(request)?;
                self.state = seek.restore;
                self.seek = None;
                Ok(self.transition(Some(PlaybackEvent::SeekCompleted {
                    generation,
                    request,
                    position,
                    state: self.state,
                })))
            }
            BackendEvent::SeekFailed {
                generation,
                request,
                reason,
            } => {
                self.match_seek(request)?;
                Ok(self.fail(generation, reason))
            }
            BackendEvent::EndReached { generation } if self.state == PlaybackState::Playing => {
                self.state = PlaybackState::Ended;
                Ok(self.transition(Some(PlaybackEvent::Ended { generation })))
            }
            BackendEvent::BackendError { generation, reason }
                if matches!(
                    self.state,
                    PlaybackState::Opening
                        | PlaybackState::Ready
                        | PlaybackState::Playing
                        | PlaybackState::Paused
                        | PlaybackState::Seeking
                ) =>
            {
                Ok(self.fail(generation, reason))
            }
            _ => Err(PlaybackError::InvalidBackendEvent {
                state: self.state,
                event: event.kind(),
            }),
        }
    }

    fn open(&mut self, source: SourceId) -> Result<Transition, PlaybackError> {
        let generation = match self.last_generation {
            None => PlaybackGeneration::FIRST,
            Some(previous) => previous
                .checked_next()
                .ok_or(PlaybackError::GenerationExhausted)?,
        };
        self.generation = Some(generation);
        self.last_generation = Some(generation);
        self.source = Some(source);
        self.seek = None;
        self.state = PlaybackState::Opening;
        Ok(self.transition(Some(PlaybackEvent::Opening { generation, source })))
    }

    fn stop(&mut self) -> Result<Transition, PlaybackError> {
        if self.state == PlaybackState::Closed {
            return Ok(self.transition(None));
        }
        let generation = self.active_generation()?;
        self.clear_playback();
        self.state = PlaybackState::Closed;
        Ok(self.transition(Some(PlaybackEvent::Stopped { generation })))
    }

    fn seek(&mut self, position: MediaPosition) -> Result<Transition, PlaybackError> {
        let generation = self.active_generation()?;
        let request = match self.last_seek {
            None => SeekRequestId::FIRST,
            Some(previous) => previous
                .checked_next()
                .ok_or(PlaybackError::SeekRequestExhausted)?,
        };
        self.seek = Some(PendingSeek {
            request,
            restore: self.seek.map_or(self.state, |s| s.restore),
        });
        self.last_seek = Some(request);
        self.state = PlaybackState::Seeking;
        Ok(self.transition(Some(PlaybackEvent::SeekStarted {
            generation,
            request,
            position,
        })))
    }

    // Session-level discontinuity transaction can supersede a pending seek.
    // Direct AE2.1 apply keeps its original command matrix and typed rejects.
    pub(crate) fn session_seek(
        &mut self,
        position: MediaPosition,
    ) -> Result<Transition, PlaybackError> {
        if self.state == PlaybackState::Seeking {
            self.seek(position)
        } else {
            self.apply(PlaybackCommand::Seek { position })
        }
    }
    pub(crate) fn seek_transport(&mut self, paused: bool) -> Result<(), PlaybackError> {
        let seek = self.seek.as_mut().ok_or(PlaybackError::InternalInvariant)?;
        seek.restore = if paused {
            PlaybackState::Paused
        } else {
            PlaybackState::Playing
        };
        Ok(())
    }

    fn match_seek(&self, received: SeekRequestId) -> Result<PendingSeek, PlaybackError> {
        match self.seek {
            Some(seek) if seek.request == received && self.state == PlaybackState::Seeking => {
                Ok(seek)
            }
            _ => Err(PlaybackError::StaleSeek {
                current: self.pending_seek(),
                received,
            }),
        }
    }

    fn fail(&mut self, generation: PlaybackGeneration, reason: BackendFailure) -> Transition {
        self.seek = None;
        self.state = PlaybackState::Failed;
        self.transition(Some(PlaybackEvent::Failed { generation, reason }))
    }

    fn shutdown(&mut self) -> Transition {
        if self.is_shutdown() {
            return self.transition(None);
        }
        self.shutdown_generation = self.generation;
        self.clear_playback();
        self.state = PlaybackState::ShuttingDown;
        self.transition(Some(PlaybackEvent::ShutdownStarted {
            generation: self.shutdown_generation,
        }))
    }

    fn clear_playback(&mut self) {
        self.generation = None;
        self.source = None;
        self.seek = None;
    }

    const fn is_shutdown(&self) -> bool {
        matches!(
            self.state,
            PlaybackState::ShuttingDown | PlaybackState::Shutdown
        )
    }

    fn active_generation(&self) -> Result<PlaybackGeneration, PlaybackError> {
        if self.source.is_none() {
            return Err(PlaybackError::InternalInvariant);
        }
        self.generation.ok_or(PlaybackError::InternalInvariant)
    }

    const fn transition(&self, event: Option<PlaybackEvent>) -> Transition {
        Transition {
            state: self.state,
            event,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exhausted_generation_rejects_open_without_mutating_player() {
        let mut player = Player::new();
        player.last_generation = PlaybackGeneration::new(u64::MAX);
        let before = format!("{player:?}");
        assert_eq!(
            player.apply(PlaybackCommand::Open {
                source: SourceId::new(1)
            }),
            Err(PlaybackError::GenerationExhausted)
        );
        assert_eq!(format!("{player:?}"), before);
    }

    #[test]
    fn exhausted_seek_identity_preserves_ready_source() {
        let mut player = Player::new();
        player
            .apply(PlaybackCommand::Open {
                source: SourceId::new(1),
            })
            .unwrap();
        player
            .observe(BackendEvent::OpenSucceeded {
                generation: PlaybackGeneration::FIRST,
            })
            .unwrap();
        player.last_seek = SeekRequestId::new(u64::MAX);
        let before = format!("{player:?}");
        assert_eq!(
            player.apply(PlaybackCommand::Seek {
                position: MediaPosition::ZERO
            }),
            Err(PlaybackError::SeekRequestExhausted)
        );
        assert_eq!(format!("{player:?}"), before);
    }
}
