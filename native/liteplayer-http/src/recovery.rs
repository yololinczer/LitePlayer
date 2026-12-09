//! Fixed-storage recovery accounting. Progress is delivered bytes, never socket
//! traffic or elapsed time: a server dribbling/resetting cannot reset the breaker.
use crate::{HttpFailureKind as Kind, shared::Metadata};
use std::time::{Duration, Instant};

pub(crate) const EPISODE_ATTEMPTS: u8 = 3;
pub(crate) const STABLE_BYTES: u64 = 256 * 1024;
const WINDOW_BYTES: u64 = 1024 * 1024;
const WINDOW_ATTEMPTS: u8 = 8;
const EPISODE_DEADLINE: Duration = Duration::from_secs(30);
#[derive(Clone, Copy)]
pub(crate) struct Policy {
    pub attempts: u8,
    pub step_ms: u64,
}
impl Default for Policy {
    fn default() -> Self {
        Self {
            attempts: EPISODE_ATTEMPTS,
            step_ms: 50,
        }
    }
}
#[derive(Default)]
pub(crate) struct Budget {
    policy: Policy,
    consecutive: u8,
    rolling: u8,
    episode_start: Option<Instant>,
    stable_at: u64,
    window: [u64; WINDOW_ATTEMPTS as usize],
    cursor: usize,
}
impl Budget {
    pub fn new(policy: Policy) -> Self {
        Self {
            policy,
            ..Self::default()
        }
    }
    pub fn begin(&mut self, delivered: u64, now: Instant) -> Result<(bool, Duration), Kind> {
        if delivered.saturating_sub(self.stable_at) >= STABLE_BYTES {
            self.consecutive = 0;
            self.episode_start = None;
        }
        if self.rolling == WINDOW_ATTEMPTS
            && delivered.saturating_sub(self.window[self.cursor]) < WINDOW_BYTES
        {
            return Err(Kind::RecoveryRateLimited);
        }
        if self.consecutive >= self.policy.attempts
            || self
                .episode_start
                .is_some_and(|t| now.duration_since(t) >= EPISODE_DEADLINE)
        {
            return Err(Kind::RecoveryExhausted);
        }
        let new = self.episode_start.is_none();
        self.episode_start.get_or_insert(now);
        let delay = Duration::from_millis(u64::from(self.consecutive) * self.policy.step_ms);
        self.consecutive += 1;
        self.rolling = (self.rolling + 1).min(WINDOW_ATTEMPTS);
        self.window[self.cursor] = delivered;
        self.cursor = (self.cursor + 1) % self.window.len();
        self.stable_at = delivered;
        Ok((new, delay))
    }
    pub fn remaining(&self) -> Duration {
        self.episode_start.map_or(EPISODE_DEADLINE, |t| {
            EPISODE_DEADLINE.saturating_sub(t.elapsed())
        })
    }
    pub fn seek(&mut self) {
        // A user Seek supersedes the episode, never the source-wide breaker.
        self.consecutive = 0;
        self.episode_start = None;
    }
}
pub(crate) fn recoverable(kind: Kind) -> bool {
    matches!(
        kind,
        Kind::Dns | Kind::Connect | Kind::Timeout | Kind::BodyRead | Kind::Truncated
    )
}
pub(crate) fn continuity(
    position: u64,
    delivered: u64,
    metadata: Metadata,
    validator: bool,
) -> Result<(), Kind> {
    if position == 0 && delivered == 0 {
        return Ok(());
    }
    if !metadata.seekable {
        return Err(Kind::RecoveryRangeUnavailable);
    }
    if !validator {
        return Err(Kind::RecoveryIdentityUnavailable);
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_attempt_budget_and_stable_progress_reset() {
        let mut b = Budget::default();
        let now = Instant::now();
        for _ in 0..3 {
            assert!(b.begin(0, now).is_ok());
        }
        assert_eq!(b.begin(0, now), Err(Kind::RecoveryExhausted));
        assert!(b.begin(STABLE_BYTES, now).unwrap().0);
    }
    #[test]
    fn rolling_breaker_survives_seeks_and_time() {
        let mut b = Budget::default();
        let now = Instant::now();
        for i in 0..8 {
            b.seek();
            assert!(b.begin(i, now).is_ok());
        }
        b.seek();
        assert_eq!(b.begin(9, now), Err(Kind::RecoveryRateLimited));
        assert!(b.begin(WINDOW_BYTES, now).is_ok());
    }
    #[test]
    fn seek_back_to_zero_does_not_restore_pristine_identity_exception() {
        let metadata = Metadata {
            length: Some(1000),
            seekable: true,
        };
        assert_eq!(
            continuity(0, 1, metadata, false),
            Err(Kind::RecoveryIdentityUnavailable)
        );
        assert!(continuity(0, 0, metadata, false).is_ok());
        assert!(continuity(0, 1, metadata, true).is_ok());
    }
    #[test]
    fn delivered_byte_identity_policy() {
        let seekable = Metadata {
            length: Some(100),
            seekable: true,
        };
        assert!(continuity(0, 0, Metadata::default(), false).is_ok());
        assert_eq!(
            continuity(1, 1, seekable, false),
            Err(Kind::RecoveryIdentityUnavailable)
        );
        assert!(continuity(1, 1, seekable, true).is_ok());
        assert_eq!(
            continuity(1, 1, Metadata::default(), true),
            Err(Kind::RecoveryRangeUnavailable)
        );
    }
}
