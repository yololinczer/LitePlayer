//! Pure injected-time presentation policy, integrated by the session owner.
#![forbid(unsafe_code)]
use liteplayer_core::{
    DurationKnowledge, MediaDuration, MediaPosition, MediaTimeError, MediaTimelineEpoch,
};

/// Duration since one chosen process-monotonic origin. No calendar, Instant::now,
/// graph ticks or sample counters. The future owner supplies a single clock domain.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct MonotonicTime(u128);
impl MonotonicTime {
    pub const fn from_nanos(value: u128) -> Self {
        Self(value)
    }
    pub const fn as_nanos(self) -> u128 {
        self.0
    }
    pub fn checked_add(self, duration: MediaDuration) -> Result<Self, PresentationError> {
        Ok(Self(
            self.0
                .checked_add(duration.as_nanos())
                .ok_or(PresentationError::Overflow)?,
        ))
    }
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PresentationMode {
    Unanchored,
    Frozen,
    Advancing,
    Ended,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PresentationError {
    Unanchored,
    StaleEpoch,
    TimeBackwards,
    PositionBackwards,
    BeyondDuration,
    InvalidMode,
    InvalidHorizon,
    PermissionExpired,
    Overflow,
}
impl From<MediaTimeError> for PresentationError {
    fn from(_: MediaTimeError) -> Self {
        Self::Overflow
    }
}
/// Logical source/media presentation, never output/device frame completion.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PresentationPosition {
    pub epoch: MediaTimelineEpoch,
    pub media: MediaPosition,
    pub mode: PresentationMode,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Anchor {
    epoch: MediaTimelineEpoch,
    position: MediaPosition,
    at: MonotonicTime,
    horizon: Option<MediaPosition>,
}

/// Rate1 logical interpolation bounded by an explicit eligible MEDIA span grant.
/// No runtime/source/output integration, timer, worker or native telemetry input.
/// Queries/events must arrive in nondecreasing injected monotonic order. Errors
/// leave the owner unchanged; backward source changes require a fresh media epoch.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PresentationClock {
    anchor: Option<Anchor>,
    last_epoch: Option<MediaTimelineEpoch>,
    last_time: Option<MonotonicTime>,
    duration: DurationKnowledge,
    mode: PresentationMode,
}
impl Default for PresentationClock {
    fn default() -> Self {
        Self::new()
    }
}
impl PresentationClock {
    pub const fn new() -> Self {
        Self {
            anchor: None,
            last_epoch: None,
            last_time: None,
            duration: DurationKnowledge::Unknown,
            mode: PresentationMode::Unanchored,
        }
    }
    pub const fn mode(&self) -> PresentationMode {
        self.mode
    }
    pub fn duration(&self) -> DurationKnowledge {
        self.duration
    }
    fn check_time(&self, now: MonotonicTime) -> Result<(), PresentationError> {
        if self.last_time.is_some_and(|last| now < last) {
            Err(PresentationError::TimeBackwards)
        } else {
            Ok(())
        }
    }
    fn check_epoch(&self, epoch: MediaTimelineEpoch) -> Result<Anchor, PresentationError> {
        let a = self.anchor.ok_or(PresentationError::Unanchored)?;
        if a.epoch != epoch {
            Err(PresentationError::StaleEpoch)
        } else {
            Ok(a)
        }
    }
    fn check_duration(
        duration: DurationKnowledge,
        position: MediaPosition,
    ) -> Result<(), PresentationError> {
        if let DurationKnowledge::Exact(end) = duration
            && position.as_nanos() > end.as_nanos()
        {
            return Err(PresentationError::BeyondDuration);
        }
        Ok(())
    }
    fn evaluated(&self, now: MonotonicTime) -> Result<(MediaPosition, bool), PresentationError> {
        self.check_time(now)?;
        let a = self.anchor.ok_or(PresentationError::Unanchored)?;
        if self.mode != PresentationMode::Advancing {
            return Ok((a.position, false));
        }
        let horizon = a.horizon.ok_or(PresentationError::InvalidHorizon)?;
        let elapsed = now
            .0
            .checked_sub(a.at.0)
            .ok_or(PresentationError::TimeBackwards)?;
        let remaining = horizon
            .as_nanos()
            .checked_sub(a.position.as_nanos())
            .ok_or(PresentationError::InvalidHorizon)?;
        if elapsed >= remaining {
            return Ok((horizon, true));
        }
        Ok((
            MediaPosition::from_nanos(
                a.position
                    .as_nanos()
                    .checked_add(elapsed)
                    .ok_or(PresentationError::Overflow)?,
            )?,
            false,
        ))
    }
    /// New source/actual seek/hard discontinuity: fresh strictly increasing identity.
    /// Opens anchored but frozen; source-open/seek intent never starts interpolation.
    pub fn anchor_new_epoch(
        &mut self,
        epoch: MediaTimelineEpoch,
        position: MediaPosition,
        now: MonotonicTime,
        duration: DurationKnowledge,
    ) -> Result<(), PresentationError> {
        self.check_time(now)?;
        if self.last_epoch.is_some_and(|last| epoch <= last) {
            return Err(PresentationError::StaleEpoch);
        }
        Self::check_duration(duration, position)?;
        self.anchor = Some(Anchor {
            epoch,
            position,
            at: now,
            horizon: None,
        });
        self.last_epoch = Some(epoch);
        self.last_time = Some(now);
        self.duration = duration;
        self.mode = PresentationMode::Frozen;
        Ok(())
    }
    /// Future engine's PresentationStarted/Resumed commitment, not a Play button
    /// or first process callback. Horizon must describe contiguous verified eligible
    /// playable MEDIA from current position, not all decoded/output/silence frames.
    pub fn start(
        &mut self,
        epoch: MediaTimelineEpoch,
        now: MonotonicTime,
        horizon: MediaPosition,
    ) -> Result<(), PresentationError> {
        self.check_time(now)?;
        let a = self.check_epoch(epoch)?;
        if self.mode != PresentationMode::Frozen {
            return Err(PresentationError::InvalidMode);
        }
        if horizon <= a.position {
            return Err(PresentationError::InvalidHorizon);
        }
        Self::check_duration(self.duration, horizon)?;
        self.anchor = Some(Anchor {
            at: now,
            horizon: Some(horizon),
            ..a
        });
        self.last_time = Some(now);
        self.mode = PresentationMode::Advancing;
        Ok(())
    }
    /// Extend an unexpired contiguous media grant without accumulating deltas.
    /// Expired grants require freeze + explicit fresh start; no catch-up through starvation.
    pub fn extend_horizon(
        &mut self,
        epoch: MediaTimelineEpoch,
        now: MonotonicTime,
        horizon: MediaPosition,
    ) -> Result<(), PresentationError> {
        let a = self.check_epoch(epoch)?;
        let (_, expired) = self.evaluated(now)?;
        if self.mode != PresentationMode::Advancing {
            return Err(PresentationError::InvalidMode);
        }
        if expired {
            return Err(PresentationError::PermissionExpired);
        }
        if horizon < a.horizon.ok_or(PresentationError::InvalidHorizon)? {
            return Err(PresentationError::InvalidHorizon);
        }
        Self::check_duration(self.duration, horizon)?;
        self.anchor = Some(Anchor {
            horizon: Some(horizon),
            ..a
        });
        self.last_time = Some(now);
        Ok(())
    }
    /// Query logical software position. At media horizon the clock freezes;
    /// it never declares TrackEnded or catches up when a new grant later arrives.
    pub fn position_at(
        &mut self,
        now: MonotonicTime,
    ) -> Result<Option<PresentationPosition>, PresentationError> {
        self.check_time(now)?;
        let Some(a) = self.anchor else {
            self.last_time = Some(now);
            return Ok(None);
        };
        let (position, expired) = self.evaluated(now)?;
        if expired {
            self.anchor = Some(Anchor {
                position,
                at: now,
                horizon: None,
                ..a
            });
            self.mode = PresentationMode::Frozen;
        }
        self.last_time = Some(now);
        Ok(Some(PresentationPosition {
            epoch: a.epoch,
            media: position,
            mode: self.mode,
        }))
    }
    /// Pause/starvation/seeking/failure/suspend all revoke the interpolation grant.
    pub fn freeze(
        &mut self,
        epoch: MediaTimelineEpoch,
        now: MonotonicTime,
    ) -> Result<(), PresentationError> {
        let a = self.check_epoch(epoch)?;
        let (position, _) = self.evaluated(now)?;
        if self.mode == PresentationMode::Ended {
            return Err(PresentationError::InvalidMode);
        }
        self.anchor = Some(Anchor {
            position,
            at: now,
            horizon: None,
            ..a
        });
        self.last_time = Some(now);
        self.mode = PresentationMode::Frozen;
        Ok(())
    }
    /// Verified forward source correction/recovery, same media identity; frozen
    /// until another eligible grant. Backward correction needs a new epoch.
    pub fn reanchor_forward(
        &mut self,
        epoch: MediaTimelineEpoch,
        position: MediaPosition,
        now: MonotonicTime,
    ) -> Result<(), PresentationError> {
        let a = self.check_epoch(epoch)?;
        let (current, _) = self.evaluated(now)?;
        if self.mode == PresentationMode::Ended {
            return Err(PresentationError::InvalidMode);
        }
        if position < current {
            return Err(PresentationError::PositionBackwards);
        }
        Self::check_duration(self.duration, position)?;
        self.anchor = Some(Anchor {
            position,
            at: now,
            horizon: None,
            ..a
        });
        self.last_time = Some(now);
        self.mode = PresentationMode::Frozen;
        Ok(())
    }
    /// Explicit logical end fact with source endpoint; neither duration cap,
    /// demux EOF nor output drain automatically calls this method.
    pub fn end(
        &mut self,
        epoch: MediaTimelineEpoch,
        endpoint: MediaPosition,
        now: MonotonicTime,
    ) -> Result<(), PresentationError> {
        let a = self.check_epoch(epoch)?;
        let (current, _) = self.evaluated(now)?;
        if self.mode == PresentationMode::Ended {
            return Err(PresentationError::InvalidMode);
        }
        if endpoint < current {
            return Err(PresentationError::PositionBackwards);
        }
        Self::check_duration(self.duration, endpoint)?;
        self.anchor = Some(Anchor {
            position: endpoint,
            at: now,
            horizon: None,
            ..a
        });
        self.last_time = Some(now);
        self.mode = PresentationMode::Ended;
        Ok(())
    }
    /// Owner-supplied decoded terminal sample authority supersedes a container
    /// duration estimate. This changes neither position nor completion state.
    /// Only a current-epoch finite seal may supply this fact.
    pub fn confirm_terminal_endpoint(
        &mut self,
        epoch: MediaTimelineEpoch,
        endpoint: MediaPosition,
        now: MonotonicTime,
    ) -> Result<(), PresentationError> {
        let a = self.check_epoch(epoch)?;
        let (current, _) = self.evaluated(now)?;
        if self.mode == PresentationMode::Ended {
            return Err(PresentationError::InvalidMode);
        }
        if endpoint < current {
            return Err(PresentationError::PositionBackwards);
        }
        let duration = MediaDuration::from_nanos(endpoint.as_nanos())?;
        self.anchor = Some(Anchor {
            horizon: a.horizon.map(|h| h.min(endpoint)),
            ..a
        });
        self.duration = DurationKnowledge::Exact(duration);
        self.last_time = Some(now);
        Ok(())
    }
    pub fn clear(&mut self, now: MonotonicTime) -> Result<(), PresentationError> {
        self.check_time(now)?;
        self.anchor = None;
        self.mode = PresentationMode::Unanchored;
        self.last_time = Some(now);
        self.duration = DurationKnowledge::Unknown;
        Ok(())
    }
}

#[cfg(test)]
mod terminal_duration_tests {
    use super::*;

    #[test]
    fn decoded_seal_can_correct_short_container_duration_without_ending() {
        let mut p = PresentationClock::new();
        let epoch = MediaTimelineEpoch::FIRST;
        let now = MonotonicTime::from_nanos(0);
        p.anchor_new_epoch(
            epoch,
            MediaPosition::ZERO,
            now,
            DurationKnowledge::Exact(MediaDuration::from_millis(1113)),
        )
        .unwrap();
        p.start(epoch, now, MediaPosition::from_millis(1000))
            .unwrap();
        p.confirm_terminal_endpoint(epoch, MediaPosition::from_millis(1115), now)
            .unwrap();
        assert_eq!(p.mode(), PresentationMode::Advancing);
        assert_eq!(
            p.position_at(now).unwrap().unwrap().media,
            MediaPosition::ZERO
        );
        p.end(epoch, MediaPosition::from_millis(1115), now).unwrap();
    }

    #[test]
    fn decoded_seal_cannot_rewind_current_position_or_replace_stale_epoch() {
        let mut p = PresentationClock::new();
        let epoch = MediaTimelineEpoch::FIRST;
        let now = MonotonicTime::from_nanos(0);
        p.anchor_new_epoch(
            epoch,
            MediaPosition::from_millis(500),
            now,
            DurationKnowledge::Unknown,
        )
        .unwrap();
        let before = p.clone();
        assert_eq!(
            p.confirm_terminal_endpoint(epoch, MediaPosition::from_millis(499), now),
            Err(PresentationError::PositionBackwards)
        );
        assert_eq!(p, before);
        assert_eq!(
            p.confirm_terminal_endpoint(
                epoch.checked_next().unwrap(),
                MediaPosition::from_millis(600),
                now
            ),
            Err(PresentationError::StaleEpoch)
        );
        assert_eq!(p, before);
    }
}
