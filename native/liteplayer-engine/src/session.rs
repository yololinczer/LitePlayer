//! Serialized, backend-neutral owner model. No worker or native backend integration.
#![forbid(unsafe_code)]
use crate::{
    BackendEvent, BackendFailure, CancellationReason, CancellationToken, MediaPosition,
    MonotonicTime, PlaybackCommand, PlaybackError, PlaybackGeneration, PlaybackState, Player,
    PresentationClock, PresentationError, PresentationPosition, SourceId, Transition,
};
use liteplayer_core::{DurationKnowledge, MediaTimelineEpoch};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SessionPhase {
    Constructing,
    Active,
    Seeking,
    Draining,
    Cancelling,
    Completing,
    Quiescent,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct QuiescenceError;
/// A unique per-generation bundle. Success certifies that no producer or callback
/// can access resources again. On error keep ownership and the replacement barrier.
/// Implementations must close output/listeners before consumer/ring and decoder
/// owners, be idempotent, and provide non-panicking RAII cleanup in Drop.
/// Never report natural EOF, flush media, or emit playback events from cleanup.
pub trait SessionResources {
    fn quiesce(&mut self) -> Result<(), QuiescenceError>;
}

/// Identity of a particular sealed terminal batch, never a global drain boolean.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TerminalIdentity {
    pub generation: PlaybackGeneration,
    pub native_epoch: std::num::NonZeroU64,
    pub batch: std::num::NonZeroU64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SeekIdentity {
    pub generation: PlaybackGeneration,
    pub request: crate::SeekRequestId,
    pub epoch: MediaTimelineEpoch,
}

pub struct PlaybackSession<R: SessionResources> {
    generation: PlaybackGeneration,
    source: SourceId,
    media_epoch: MediaTimelineEpoch,
    token: CancellationToken,
    phase: SessionPhase,
    resources: Option<R>,
    terminal: Option<TerminalIdentity>,
    native_epoch: Option<std::num::NonZeroU64>,
}
/// Proof-bearing control operation after native acceptance or a quiescent paused
/// owner commit. Never invoke this from the audio callback.
pub struct CommittedSourceHandoff<R: SessionResources> {
    pub expected_generation: PlaybackGeneration,
    pub expected_epoch: MediaTimelineEpoch,
    pub successor: bool,
    pub source: SourceId,
    pub token: CancellationToken,
    pub resources: R,
    pub native_epoch: std::num::NonZeroU64,
    pub duration: DurationKnowledge,
    pub horizon: MediaPosition,
    pub paused: bool,
}
impl<R: SessionResources> PlaybackSession<R> {
    pub fn generation(&self) -> PlaybackGeneration {
        self.generation
    }
    pub fn source(&self) -> SourceId {
        self.source
    }
    pub fn media_epoch(&self) -> MediaTimelineEpoch {
        self.media_epoch
    }
    pub fn token(&self) -> CancellationToken {
        self.token.clone()
    }
    pub fn phase(&self) -> SessionPhase {
        self.phase
    }
    pub fn terminal_identity(&self) -> Option<TerminalIdentity> {
        self.terminal
    }
    /// A handoff-retired source is independent of the current logical session.
    /// The caller owns its retiring media actor and callback retirement barrier.
    pub fn quiesce_handoff(&mut self) -> Result<(), QuiescenceError> {
        if self.phase != SessionPhase::Cancelling && self.phase != SessionPhase::Quiescent {
            return Err(QuiescenceError);
        }
        if let Some(resources) = self.resources.as_mut() {
            resources.quiesce()?;
        }
        self.resources = None;
        self.phase = SessionPhase::Quiescent;
        Ok(())
    }
    fn cancel(&mut self, reason: CancellationReason) {
        self.token.cancel(reason);
        self.phase = SessionPhase::Cancelling;
        self.terminal = None;
    }
}
impl<R: SessionResources> Drop for PlaybackSession<R> {
    fn drop(&mut self) {
        // RAII bundles are the final guard; destructors cannot publish events.
        if !matches!(
            self.phase,
            SessionPhase::Completing | SessionPhase::Quiescent
        ) {
            self.token.cancel(CancellationReason::Shutdown);
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SessionError {
    Playback(PlaybackError),
    Presentation(PresentationError),
    ReplacementBarrier,
    InvalidPhase,
    EpochExhausted,
    Quiescence,
    TerminalCompletionCommitted,
}
impl From<PlaybackError> for SessionError {
    fn from(e: PlaybackError) -> Self {
        Self::Playback(e)
    }
}
impl From<PresentationError> for SessionError {
    fn from(e: PresentationError) -> Self {
        Self::Presentation(e)
    }
}

/// Player remains authoritative. A retired bundle is deliberately separate from
/// the logical current session, so late cleanup cannot reactivate its generation.
/// Execution must serialize commands, facts and final publication checks (AE2.9).
/// This model does not imply native resources are Send or Sync.
pub struct SessionController<R: SessionResources> {
    player: Player,
    current: Option<PlaybackSession<R>>,
    retired: Option<PlaybackSession<R>>,
    last_media_epoch: Option<MediaTimelineEpoch>,
    presentation: PresentationClock,
    stale_facts: u64,
}
impl<R: SessionResources> Default for SessionController<R> {
    fn default() -> Self {
        Self::new()
    }
}
impl<R: SessionResources> SessionController<R> {
    /// Reserve identities by value only. No generation/epoch becomes active and
    /// no resource is allocated until the identified native commitment arrives.
    pub fn preview_handoff(
        &self,
        successor: bool,
    ) -> Result<(PlaybackGeneration, MediaTimelineEpoch), SessionError> {
        let s = self.current.as_ref().ok_or(SessionError::InvalidPhase)?;
        if self.retired.is_some()
            || s.phase != SessionPhase::Active
            || s.token.checkpoint().is_err()
            || !matches!(
                self.player.state(),
                PlaybackState::Playing | PlaybackState::Paused
            )
        {
            return Err(SessionError::InvalidPhase);
        }
        let generation = if successor {
            self.player
                .last_generation
                .and_then(PlaybackGeneration::checked_next)
                .ok_or(SessionError::EpochExhausted)?
        } else {
            s.generation
        };
        let epoch = self
            .last_media_epoch
            .and_then(MediaTimelineEpoch::checked_next)
            .ok_or(SessionError::EpochExhausted)?;
        Ok((generation, epoch))
    }
    pub fn commit_handoff(
        &mut self,
        h: CommittedSourceHandoff<R>,
        now: MonotonicTime,
    ) -> Result<PlaybackSession<R>, SessionError> {
        let (generation, epoch) = self.preview_handoff(h.successor)?;
        let old = self.current.as_ref().ok_or(SessionError::InvalidPhase)?;
        if old.generation != h.expected_generation
            || old.media_epoch != h.expected_epoch
            || old.native_epoch != Some(h.native_epoch)
            || h.paused != (self.player.state() == PlaybackState::Paused)
        {
            return Err(SessionError::InvalidPhase);
        }
        let mut player = self.player.clone();
        if h.successor {
            player.apply(PlaybackCommand::Open { source: h.source })?;
            player.observe(BackendEvent::OpenSucceeded { generation })?;
            player.apply(PlaybackCommand::Play)?;
            if h.paused {
                player.apply(PlaybackCommand::Pause)?;
            }
        } else {
            player.source = Some(h.source);
        }
        let mut presentation = self.presentation.clone();
        let position = if h.successor {
            MediaPosition::ZERO
        } else {
            presentation
                .position_at(now)?
                .ok_or(SessionError::InvalidPhase)?
                .media
        };
        presentation.anchor_new_epoch(epoch, position, now, h.duration)?;
        if !h.paused {
            presentation.start(epoch, now, h.horizon)?;
        }
        let mut old = self.current.take().ok_or(SessionError::InvalidPhase)?;
        old.cancel(CancellationReason::ReplacedByOpen);
        self.current = Some(PlaybackSession {
            generation,
            source: h.source,
            media_epoch: epoch,
            token: h.token,
            phase: SessionPhase::Active,
            resources: Some(h.resources),
            terminal: None,
            native_epoch: Some(h.native_epoch),
        });
        self.player = player;
        self.presentation = presentation;
        self.last_media_epoch = Some(epoch);
        Ok(old)
    }
    /// Owner serializes preflight, this commitment, output quarantine and worker
    /// intent. Source mapping/capability checks must precede this destructive call.
    /// Linearization: current media_epoch changes; old media/native/terminal
    /// identities lose authority before FFmpeg is allowed to mutate the input.
    /// Fresh-source commitment before first output construction. No track/generation
    /// transition and no fabricated Playing state; old input must already be gone.
    pub fn refresh_constructing(&mut self) -> Result<MediaTimelineEpoch, SessionError> {
        let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
        if s.phase != SessionPhase::Constructing || s.token.checkpoint().is_err() {
            return Err(SessionError::InvalidPhase);
        }
        let next = self
            .last_media_epoch
            .ok_or(SessionError::InvalidPhase)?
            .checked_next()
            .ok_or(SessionError::EpochExhausted)?;
        self.last_media_epoch = Some(next);
        s.media_epoch = next;
        Ok(next)
    }
    pub fn begin_seek(
        &mut self,
        target: MediaPosition,
        now: MonotonicTime,
    ) -> Result<SeekIdentity, SessionError> {
        self.check_pause()?; // same post-terminal-commit guard, before mutations
        let s = self.current.as_ref().ok_or(SessionError::InvalidPhase)?;
        if !matches!(s.phase, SessionPhase::Active | SessionPhase::Seeking)
            || s.token.checkpoint().is_err()
        {
            return Err(SessionError::InvalidPhase);
        }
        let epoch = self
            .last_media_epoch
            .ok_or(SessionError::InvalidPhase)?
            .checked_next()
            .ok_or(SessionError::EpochExhausted)?;
        let mut player = self.player.clone();
        player.session_seek(target)?;
        let mut presentation = self.presentation.clone();
        if presentation.mode() == crate::PresentationMode::Advancing {
            presentation.freeze(s.media_epoch, now)?;
        } else {
            presentation.position_at(now)?;
        }
        let identity = SeekIdentity {
            generation: s.generation,
            request: player.pending_seek().ok_or(SessionError::InvalidPhase)?,
            epoch,
        };
        self.player = player;
        self.presentation = presentation;
        self.last_media_epoch = Some(epoch);
        let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
        s.media_epoch = epoch;
        s.phase = SessionPhase::Seeking;
        s.native_epoch = None;
        s.terminal = None;
        Ok(identity)
    }
    pub fn seek_is_current(&self, id: SeekIdentity) -> bool {
        self.accepts(id.generation)
            && self.player.pending_seek() == Some(id.request)
            && self
                .current
                .as_ref()
                .is_some_and(|s| s.phase == SessionPhase::Seeking && s.media_epoch == id.epoch)
    }
    pub fn seek_transport(&mut self, paused: bool) -> Result<(), SessionError> {
        if self
            .current
            .as_ref()
            .is_none_or(|s| s.phase != SessionPhase::Seeking)
        {
            return Err(SessionError::InvalidPhase);
        }
        self.player.seek_transport(paused)?;
        Ok(())
    }
    /// Caller proves old output/listeners/consumer closed before binding a fresh
    /// output. No callback can overlap this serialized lifecycle operation.
    pub fn bind_seek_output(
        &mut self,
        id: SeekIdentity,
        native: std::num::NonZeroU64,
    ) -> Result<bool, SessionError> {
        if !self.seek_is_current(id) {
            self.stale();
            return Ok(false);
        }
        let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
        if s.native_epoch.is_some() {
            return Err(SessionError::InvalidPhase);
        }
        s.native_epoch = Some(native);
        Ok(true)
    }
    /// Actual source landing, fresh path primed and requested output mode already
    /// established. No requested target or native demux timestamp is substituted.
    pub fn complete_seek(
        &mut self,
        id: SeekIdentity,
        actual: MediaPosition,
        duration: DurationKnowledge,
        now: MonotonicTime,
    ) -> Result<bool, SessionError> {
        if !self.seek_is_current(id) {
            self.stale();
            return Ok(false);
        }
        if self
            .current
            .as_ref()
            .is_none_or(|s| s.native_epoch.is_none())
        {
            return Err(SessionError::InvalidPhase);
        }
        let mut presentation = self.presentation.clone();
        presentation.anchor_new_epoch(id.epoch, actual, now, duration)?;
        self.player.observe(BackendEvent::SeekSucceeded {
            generation: id.generation,
            request: id.request,
            position: actual,
        })?;
        self.presentation = presentation;
        self.current
            .as_mut()
            .ok_or(SessionError::InvalidPhase)?
            .phase = SessionPhase::Active;
        Ok(true)
    }
    pub fn fail_seek(
        &mut self,
        id: SeekIdentity,
        now: MonotonicTime,
    ) -> Result<bool, SessionError> {
        if !self.seek_is_current(id) {
            self.stale();
            return Ok(false);
        }
        self.observe(
            BackendEvent::SeekFailed {
                generation: id.generation,
                request: id.request,
                reason: BackendFailure::OperationFailed,
            },
            now,
        )?;
        Ok(true)
    }
    pub fn new() -> Self {
        Self {
            player: Player::new(),
            current: None,
            retired: None,
            last_media_epoch: None,
            presentation: PresentationClock::new(),
            stale_facts: 0,
        }
    }
    pub fn player(&self) -> &Player {
        &self.player
    }
    pub fn current(&self) -> Option<&PlaybackSession<R>> {
        self.current.as_ref()
    }
    pub fn retired(&self) -> Option<&PlaybackSession<R>> {
        self.retired.as_ref()
    }
    pub fn stale_facts(&self) -> u64 {
        self.stale_facts
    }
    fn accepts(&self, generation: PlaybackGeneration) -> bool {
        self.current
            .as_ref()
            .is_some_and(|s| s.generation == generation && s.token.checkpoint().is_ok())
    }
    fn stale(&mut self) {
        self.stale_facts = self.stale_facts.saturating_add(1);
    }
    fn retire(&mut self, reason: CancellationReason) {
        if let Some(mut s) = self.current.take() {
            s.cancel(reason);
            // A resource-bearing current cannot coexist with a retired bundle:
            // construct() enforces the barrier. Prospective openings have no resources.
            if s.resources.is_some() {
                self.retired = Some(s);
            }
        }
    }
    pub fn apply(
        &mut self,
        command: PlaybackCommand,
        now: MonotonicTime,
    ) -> Result<Transition, SessionError> {
        if let PlaybackCommand::Seek { position } = command {
            let id = self.begin_seek(position, now)?;
            return Ok(Transition {
                state: PlaybackState::Seeking,
                event: Some(crate::PlaybackEvent::SeekStarted {
                    generation: id.generation,
                    request: id.request,
                    position,
                }),
            });
        }
        if command == PlaybackCommand::Pause {
            self.check_pause()?;
        }
        if matches!(
            self.player.state(),
            PlaybackState::ShuttingDown | PlaybackState::Shutdown
        ) && !matches!(command, PlaybackCommand::Shutdown)
        {
            return Err(SessionError::Playback(PlaybackError::Shutdown));
        }
        let reason = match command {
            PlaybackCommand::Open { .. } => Some(CancellationReason::ReplacedByOpen),
            PlaybackCommand::Stop => Some(CancellationReason::Stop),
            PlaybackCommand::Shutdown => Some(CancellationReason::Shutdown),
            _ => None,
        };
        let epoch = if matches!(command, PlaybackCommand::Open { .. }) {
            Some(match self.last_media_epoch {
                Some(e) => e.checked_next().ok_or(SessionError::EpochExhausted)?,
                None => MediaTimelineEpoch::FIRST,
            })
        } else {
            None
        };
        // Validate injected time before Player mutates. Errors leave both models intact.
        let mut presentation = self.presentation.clone();
        if reason.is_some() {
            presentation.clear(now)?;
        }
        if command == PlaybackCommand::Pause
            && presentation.mode() != crate::PresentationMode::Unanchored
        {
            let epoch = self
                .current
                .as_ref()
                .ok_or(SessionError::InvalidPhase)?
                .media_epoch;
            presentation.freeze(epoch, now)?;
        }
        let transition = self.player.apply(command)?;
        if command == PlaybackCommand::Pause {
            self.presentation = presentation.clone();
        }
        if let Some(reason) = reason {
            self.retire(reason);
            self.presentation = presentation;
        }
        if let (PlaybackCommand::Open { source }, Some(epoch)) = (command, epoch) {
            let generation = self.player.generation().ok_or(SessionError::InvalidPhase)?;
            self.last_media_epoch = Some(epoch);
            self.current = Some(PlaybackSession {
                generation,
                source,
                media_epoch: epoch,
                token: CancellationToken::new(),
                phase: SessionPhase::Constructing,
                resources: None,
                terminal: None,
                native_epoch: None,
            });
        }
        Ok(transition)
    }
    /// The only resource factory entry point; it is not called while old resources
    /// are retained. Factory owns partial resources locally until success (RAII).
    /// Check token around every native operation and before each publication.
    pub fn construct(
        &mut self,
        factory: impl FnOnce(&CancellationToken) -> Result<R, BackendFailure>,
        now: MonotonicTime,
    ) -> Result<Option<Transition>, SessionError> {
        if self.retired.is_some() {
            return Err(SessionError::ReplacementBarrier);
        }
        let s = self.current.as_ref().ok_or(SessionError::InvalidPhase)?;
        if s.phase != SessionPhase::Constructing || s.resources.is_some() {
            return Err(SessionError::InvalidPhase);
        }
        let generation = s.generation;
        let token = s.token();
        if token.checkpoint().is_err() {
            return Ok(None);
        }
        let result = factory(&token);
        if token.checkpoint().is_err() {
            // Never install a cancelled factory result. Retain any cleanup failure
            // behind the same barrier; do not convert it into a playback error.
            if let Ok(resources) = result {
                let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
                s.resources = Some(resources);
                let reason = token.reason().ok_or(SessionError::InvalidPhase)?;
                self.retire(reason);
                self.quiesce_retired()?;
            }
            return Ok(None);
        }
        match result {
            Ok(resources) => {
                let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
                s.resources = Some(resources);
                s.phase = SessionPhase::Active;
                self.observe(BackendEvent::OpenSucceeded { generation }, now)
            }
            Err(reason) => self.observe(BackendEvent::OpenFailed { generation, reason }, now),
        }
    }
    /// Stale playback facts are silently dropped before calling Player. Its public
    /// direct observe API and existing StaleGeneration errors remain unchanged.
    pub fn observe(
        &mut self,
        event: BackendEvent,
        now: MonotonicTime,
    ) -> Result<Option<Transition>, SessionError> {
        let Some(generation) = event.generation() else {
            return Err(SessionError::InvalidPhase);
        };
        if !self.accepts(generation) {
            self.stale();
            return Ok(None);
        }
        let s = self.current.as_ref().ok_or(SessionError::InvalidPhase)?;
        // Opening cannot become Ready before successful resource construction;
        // terminal completion requires explicit natural EOF identity below.
        if matches!(event, BackendEvent::OpenSucceeded { .. }) && s.phase != SessionPhase::Active
            || matches!(event, BackendEvent::EndReached { .. })
            || (matches!(event, BackendEvent::SeekSucceeded { .. })
                && s.phase == SessionPhase::Seeking)
        {
            return Err(SessionError::InvalidPhase);
        }
        let fatal = matches!(
            event,
            BackendEvent::OpenFailed { .. }
                | BackendEvent::SeekFailed { .. }
                | BackendEvent::BackendError { .. }
        );
        let mut presentation = self.presentation.clone();
        if fatal {
            presentation.clear(now)?;
        }
        let transition = self.player.observe(event)?;
        if fatal {
            self.retire(CancellationReason::FatalFailure);
            self.presentation = presentation;
        }
        Ok(Some(transition))
    }
    pub fn quiesce_retired(&mut self) -> Result<(), SessionError> {
        if let Some(s) = self.retired.as_mut() {
            if let Some(resources) = s.resources.as_mut() {
                resources.quiesce().map_err(|_| SessionError::Quiescence)?;
            }
            s.resources = None;
            s.phase = SessionPhase::Quiescent;
            self.retired = None;
        }
        Ok(())
    }
    /// Bind the real output creation fact once. Output recreation within the same
    /// source epoch is a separate future lifecycle operation, not a new Open.
    pub fn bind_output(
        &mut self,
        generation: PlaybackGeneration,
        epoch: std::num::NonZeroU64,
    ) -> Result<bool, SessionError> {
        if !self.accepts(generation) {
            self.stale();
            return Ok(false);
        }
        let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
        if s.phase != SessionPhase::Active || s.native_epoch.is_some() {
            return Err(SessionError::InvalidPhase);
        }
        s.native_epoch = Some(epoch);
        Ok(true)
    }
    pub fn native_failure(
        &mut self,
        generation: PlaybackGeneration,
        epoch: std::num::NonZeroU64,
        reason: BackendFailure,
        now: MonotonicTime,
    ) -> Result<Option<Transition>, SessionError> {
        if !self.accepts(generation)
            || self
                .current
                .as_ref()
                .is_none_or(|s| s.native_epoch != Some(epoch))
        {
            self.stale();
            return Ok(None);
        }
        self.observe(BackendEvent::BackendError { generation, reason }, now)
    }
    /// Read-only semantic guard, before any gate/native/presentation mutation.
    pub fn check_pause(&self) -> Result<(), SessionError> {
        if self
            .current
            .as_ref()
            .is_some_and(|s| s.phase == SessionPhase::Draining && s.terminal.is_some())
        {
            return Err(SessionError::TerminalCompletionCommitted);
        }
        Ok(())
    }
    /// Preflight immediately before owner flush; enqueue time grants no priority.
    /// No native dispatch/command application may interleave with commit recording.
    pub fn terminal_commit_allowed(
        &mut self,
        identity: TerminalIdentity,
    ) -> Result<bool, SessionError> {
        if !self.accepts(identity.generation) {
            self.stale();
            return Ok(false);
        }
        let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
        if s.phase != SessionPhase::Active || self.player.state() != PlaybackState::Playing {
            return Err(SessionError::InvalidPhase);
        }
        if s.native_epoch != Some(identity.native_epoch) {
            self.stale();
            return Ok(false);
        }
        Ok(true)
    }
    /// Record successful native terminal flush, NOT demux/decoder EOF, seal or
    /// empty ring. Caller preflights then flushes and records on the same owner
    /// turn. A failed flush must never call this method.
    pub fn await_terminal(&mut self, identity: TerminalIdentity) -> Result<bool, SessionError> {
        if !self.terminal_commit_allowed(identity)? {
            return Ok(false);
        }
        let s = self.current.as_mut().ok_or(SessionError::InvalidPhase)?;
        s.terminal = Some(identity);
        s.phase = SessionPhase::Draining;
        Ok(true)
    }
    pub fn terminal(
        &mut self,
        identity: TerminalIdentity,
        endpoint: MediaPosition,
        now: MonotonicTime,
    ) -> Result<Option<Transition>, SessionError> {
        if !self.accepts(identity.generation)
            || self
                .current
                .as_ref()
                .is_none_or(|s| s.terminal != Some(identity))
        {
            self.stale();
            return Ok(None);
        }
        let s = self.current.as_ref().ok_or(SessionError::InvalidPhase)?;
        let mut presentation = self.presentation.clone();
        // A session need not have a presentation anchor yet. If it does, validate
        // the explicit logical endpoint rather than interpreting native frame counts.
        if presentation.mode() != crate::PresentationMode::Unanchored {
            presentation.end(s.media_epoch, endpoint, now)?;
        }
        let transition = self.player.observe(BackendEvent::EndReached {
            generation: identity.generation,
        })?;
        self.presentation = presentation;
        if let Some(mut s) = self.current.take() {
            s.phase = SessionPhase::Completing;
            s.terminal = None;
            self.retired = Some(s);
        }
        Ok(Some(transition))
    }
    /// Retired cleanup is internal. Final runtime close must succeed before the
    /// engine-wide ShutdownComplete fact; never call while resources are retained.
    pub fn finish_shutdown(
        &mut self,
        close_runtime: impl FnOnce() -> Result<(), QuiescenceError>,
    ) -> Result<Transition, SessionError> {
        if self.player.state() != PlaybackState::ShuttingDown || self.current.is_some() {
            return Err(SessionError::InvalidPhase);
        }
        if self.retired.is_some() {
            return Err(SessionError::ReplacementBarrier);
        }
        close_runtime().map_err(|_| SessionError::Quiescence)?;
        Ok(self.player.observe(BackendEvent::ShutdownComplete)?)
    }
    pub fn anchor_presentation(
        &mut self,
        generation: PlaybackGeneration,
        position: MediaPosition,
        now: MonotonicTime,
        duration: DurationKnowledge,
    ) -> Result<bool, SessionError> {
        if !self.accepts(generation) {
            self.stale();
            return Ok(false);
        }
        let epoch = self
            .current
            .as_ref()
            .ok_or(SessionError::InvalidPhase)?
            .media_epoch;
        self.presentation
            .anchor_new_epoch(epoch, position, now, duration)?;
        Ok(true)
    }
    /// Owner has deactivated output for starvation. Freeze only the clock;
    /// user intent, generation, media epoch and session phase do not change.
    pub fn freeze_presentation(
        &mut self,
        generation: PlaybackGeneration,
        now: MonotonicTime,
    ) -> Result<bool, SessionError> {
        if !self.accepts(generation) {
            self.stale();
            return Ok(false);
        }
        self.check_pause()?;
        let epoch = self
            .current
            .as_ref()
            .ok_or(SessionError::InvalidPhase)?
            .media_epoch;
        if self.presentation.mode() != crate::PresentationMode::Unanchored {
            self.presentation.freeze(epoch, now)?;
        }
        Ok(true)
    }
    pub fn start_presentation(
        &mut self,
        generation: PlaybackGeneration,
        now: MonotonicTime,
        horizon: MediaPosition,
    ) -> Result<bool, SessionError> {
        if !self.accepts(generation) {
            self.stale();
            return Ok(false);
        }
        let epoch = self
            .current
            .as_ref()
            .ok_or(SessionError::InvalidPhase)?
            .media_epoch;
        self.presentation.start(epoch, now, horizon)?;
        Ok(true)
    }
    /// Confirm the logical endpoint from the current Native producer seal;
    /// metadata duration cannot reject valid terminal PCM after publication.
    pub fn confirm_terminal_endpoint(
        &mut self,
        generation: PlaybackGeneration,
        epoch: MediaTimelineEpoch,
        endpoint: MediaPosition,
        now: MonotonicTime,
    ) -> Result<bool, SessionError> {
        if !self.accepts(generation) || self.current.as_ref().is_none_or(|s| s.media_epoch != epoch)
        {
            self.stale();
            return Ok(false);
        }
        if self.presentation.mode() == crate::PresentationMode::Unanchored {
            return Ok(false);
        }
        self.presentation
            .confirm_terminal_endpoint(epoch, endpoint, now)?;
        Ok(true)
    }
    pub fn media_fact(
        &mut self,
        generation: PlaybackGeneration,
        epoch: MediaTimelineEpoch,
    ) -> bool {
        if !self.accepts(generation)
            || self
                .current
                .as_ref()
                .is_none_or(|s| s.media_epoch != epoch || s.phase != SessionPhase::Active)
        {
            self.stale();
            false
        } else {
            true
        }
    }
    /// Renew the current contiguous eligible-media grant. Evaluate expiry first
    /// so recovery can never accumulate elapsed starvation time.
    pub fn grant_presentation(
        &mut self,
        generation: PlaybackGeneration,
        epoch: MediaTimelineEpoch,
        now: MonotonicTime,
        horizon: MediaPosition,
    ) -> Result<bool, SessionError> {
        if !self.accepts(generation) || self.current.as_ref().is_none_or(|s| s.media_epoch != epoch)
        {
            self.stale();
            return Ok(false);
        }
        let mut presentation = self.presentation.clone();
        let Some(position) = presentation.position_at(now)? else {
            self.presentation = presentation;
            return Ok(false);
        };
        if horizon <= position.media || self.player.state() != PlaybackState::Playing {
            self.presentation = presentation;
            return Ok(false);
        }
        match position.mode {
            crate::PresentationMode::Frozen => presentation.start(epoch, now, horizon)?,
            crate::PresentationMode::Advancing => {
                presentation.extend_horizon(epoch, now, horizon)?
            }
            _ => return Ok(false),
        }
        self.presentation = presentation;
        Ok(true)
    }
    pub fn presentation_at(
        &mut self,
        now: MonotonicTime,
    ) -> Result<Option<PresentationPosition>, SessionError> {
        // Also revoke a token cancelled directly by a cooperative worker.
        if self
            .current
            .as_ref()
            .is_some_and(|s| s.token.checkpoint().is_err())
        {
            self.presentation.clear(now)?;
        }
        Ok(self.presentation.position_at(now)?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Empty;
    impl SessionResources for Empty {
        fn quiesce(&mut self) -> Result<(), QuiescenceError> {
            Ok(())
        }
    }
    #[test]
    fn committed_handoff_preserves_or_replaces_authority_without_presentation_jump() {
        for successor in [false, true] {
            for paused in [false, true] {
                let mut c: SessionController<Empty> = SessionController::new();
                let at = MonotonicTime::from_nanos;
                c.apply(
                    PlaybackCommand::Open {
                        source: SourceId::new(1),
                    },
                    at(0),
                )
                .unwrap();
                c.construct(|_| Ok(Empty), at(0)).unwrap();
                let generation = c.current().unwrap().generation();
                let epoch = c.current().unwrap().media_epoch();
                let native = std::num::NonZeroU64::new(7).unwrap();
                c.bind_output(generation, native).unwrap();
                c.apply(PlaybackCommand::Play, at(0)).unwrap();
                c.anchor_presentation(
                    generation,
                    MediaPosition::ZERO,
                    at(0),
                    DurationKnowledge::Unknown,
                )
                .unwrap();
                c.start_presentation(generation, at(0), MediaPosition::from_millis(2000))
                    .unwrap();
                if paused {
                    c.apply(PlaybackCommand::Pause, at(100_000_000)).unwrap();
                    c.freeze_presentation(generation, at(100_000_000)).unwrap();
                }
                let before = c.presentation_at(at(200_000_000)).unwrap().unwrap().media;
                let token = c.current().unwrap().token();
                let preview = c.preview_handoff(successor).unwrap();
                assert_eq!(c.current().unwrap().media_epoch(), epoch);
                let mut retired = c
                    .commit_handoff(
                        CommittedSourceHandoff {
                            expected_generation: generation,
                            expected_epoch: epoch,
                            successor,
                            source: SourceId::new(2),
                            token: CancellationToken::new(),
                            resources: Empty,
                            native_epoch: native,
                            duration: DurationKnowledge::Unknown,
                            horizon: MediaPosition::from_millis(2000),
                            paused,
                        },
                        at(200_000_000),
                    )
                    .unwrap();
                let current = c.current().unwrap();
                assert_eq!((current.generation(), current.media_epoch()), preview);
                assert_eq!(current.native_epoch, Some(native));
                assert_eq!(current.source(), SourceId::new(2));
                assert_eq!(
                    c.player().state(),
                    if paused {
                        PlaybackState::Paused
                    } else {
                        PlaybackState::Playing
                    }
                );
                assert_eq!(
                    c.presentation_at(at(200_000_000)).unwrap().unwrap().media,
                    if successor {
                        MediaPosition::ZERO
                    } else {
                        before
                    }
                );
                assert!(token.checkpoint().is_err());
                assert!(c.current().unwrap().token().checkpoint().is_ok());
                assert!(c.retired.is_none());
                retired.quiesce_handoff().unwrap();
                retired.quiesce_handoff().unwrap();
            }
        }
    }
    #[test]
    fn stale_handoff_proof_cannot_cancel_the_current_source() {
        let mut c: SessionController<Empty> = SessionController::new();
        let now = MonotonicTime::from_nanos(0);
        c.apply(
            PlaybackCommand::Open {
                source: SourceId::new(1),
            },
            now,
        )
        .unwrap();
        c.construct(|_| Ok(Empty), now).unwrap();
        c.apply(PlaybackCommand::Play, now).unwrap();
        let token = c.current().unwrap().token();
        let native = std::num::NonZeroU64::new(7).unwrap();
        c.bind_output(PlaybackGeneration::FIRST, native).unwrap();
        assert!(
            c.commit_handoff(
                CommittedSourceHandoff {
                    expected_generation: PlaybackGeneration::FIRST,
                    expected_epoch: MediaTimelineEpoch::FIRST.checked_next().unwrap(),
                    successor: false,
                    source: SourceId::new(2),
                    token: CancellationToken::new(),
                    resources: Empty,
                    native_epoch: native,
                    duration: DurationKnowledge::Unknown,
                    horizon: MediaPosition::ZERO,
                    paused: false,
                },
                now
            )
            .is_err()
        );
        assert!(token.checkpoint().is_ok());
        assert_eq!(c.current().unwrap().source(), SourceId::new(1));
    }
    #[test]
    fn starvation_freezes_only_presentation_and_reanchors_without_catchup() {
        let mut c: SessionController<Empty> = SessionController::new();
        let at = |n| MonotonicTime::from_nanos(n);
        c.apply(
            PlaybackCommand::Open {
                source: SourceId::new(1),
            },
            at(0),
        )
        .unwrap();
        let generation = c.current().unwrap().generation();
        let epoch = c.current().unwrap().media_epoch();
        c.construct(|_| Ok(Empty), at(1)).unwrap();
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
        let frozen = c.presentation_at(at(100_000_004)).unwrap().unwrap().media;
        assert_eq!(
            c.presentation_at(at(5_100_000_004)).unwrap().unwrap().media,
            frozen
        );
        assert_eq!(c.player().state(), PlaybackState::Playing);
        assert_eq!(c.current().unwrap().generation(), generation);
        assert_eq!(c.current().unwrap().media_epoch(), epoch);
        c.grant_presentation(
            generation,
            epoch,
            at(5_100_000_004),
            MediaPosition::from_millis(2000),
        )
        .unwrap();
        assert_eq!(
            c.presentation_at(at(5_100_000_004)).unwrap().unwrap().media,
            frozen
        );
        assert_eq!(
            c.presentation_at(at(5_200_000_004))
                .unwrap()
                .unwrap()
                .media
                .as_nanos(),
            frozen.as_nanos() + 100_000_000
        );
    }
    #[test]
    fn generation_and_media_epoch_exhaustion_leave_old_session_active() {
        for media in [false, true] {
            let mut c: SessionController<Empty> = SessionController::new();
            let now = MonotonicTime::from_nanos(0);
            c.apply(
                PlaybackCommand::Open {
                    source: SourceId::new(1),
                },
                now,
            )
            .unwrap();
            let token = c.current().unwrap().token();
            let generation = c.player.generation();
            if media {
                c.last_media_epoch = MediaTimelineEpoch::new(u64::MAX);
            } else {
                c.player.last_generation = PlaybackGeneration::new(u64::MAX);
            }
            assert!(
                c.apply(
                    PlaybackCommand::Open {
                        source: SourceId::new(2)
                    },
                    now
                )
                .is_err()
            );
            assert_eq!(c.player.generation(), generation);
            assert!(token.checkpoint().is_ok());
        }
    }
    #[test]
    fn stale_diagnostics_saturate() {
        let mut c: SessionController<Empty> = SessionController::new();
        c.stale_facts = u64::MAX;
        assert!(!c.media_fact(PlaybackGeneration::FIRST, MediaTimelineEpoch::FIRST));
        assert_eq!(c.stale_facts, u64::MAX);
    }
    #[test]
    fn seek_identity_exhaustion_leaves_old_timeline_and_native_binding_intact() {
        for media in [false, true] {
            let mut c: SessionController<Empty> = SessionController::new();
            let now = MonotonicTime::from_nanos(0);
            c.apply(
                PlaybackCommand::Open {
                    source: SourceId::new(1),
                },
                now,
            )
            .unwrap();
            c.construct(|_| Ok(Empty), now).unwrap();
            c.bind_output(
                PlaybackGeneration::FIRST,
                std::num::NonZeroU64::new(1).unwrap(),
            )
            .unwrap();
            c.apply(PlaybackCommand::Play, now).unwrap();
            let token = c.current().unwrap().token();
            let epoch = c.current().unwrap().media_epoch();
            let native = c.current().unwrap().native_epoch;
            if media {
                c.last_media_epoch = MediaTimelineEpoch::new(u64::MAX);
            } else {
                c.player.last_seek = crate::SeekRequestId::new(u64::MAX);
            }
            let before = c.player.clone();
            assert!(c.begin_seek(MediaPosition::ZERO, now).is_err());
            assert_eq!(c.player, before);
            assert_eq!(c.current().unwrap().media_epoch(), epoch);
            assert_eq!(c.current().unwrap().native_epoch, native);
            assert!(token.checkpoint().is_ok());
        }
    }
    #[test]
    fn ended_seek_is_rejected_without_reviving_generation() {
        let mut c: SessionController<Empty> = SessionController::new();
        let now = MonotonicTime::from_nanos(0);
        c.apply(
            PlaybackCommand::Open {
                source: SourceId::new(1),
            },
            now,
        )
        .unwrap();
        c.construct(|_| Ok(Empty), now).unwrap();
        let id = TerminalIdentity {
            generation: PlaybackGeneration::FIRST,
            native_epoch: std::num::NonZeroU64::new(1).unwrap(),
            batch: std::num::NonZeroU64::new(1).unwrap(),
        };
        c.bind_output(id.generation, id.native_epoch).unwrap();
        c.apply(PlaybackCommand::Play, now).unwrap();
        c.await_terminal(id).unwrap();
        c.terminal(id, MediaPosition::ZERO, now).unwrap();
        assert_eq!(
            c.begin_seek(MediaPosition::ZERO, now),
            Err(SessionError::InvalidPhase)
        );
        assert_eq!(c.player().state(), PlaybackState::Ended);
        assert!(c.current().is_none());
    }
}
