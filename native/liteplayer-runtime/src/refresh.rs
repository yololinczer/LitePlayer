//! Fixed-size source authority. No URL, provider callback or media owner lives here.
use liteplayer_core::{MediaPosition, PlaybackGeneration};
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LogicalSourceId(pub [u8; 32]);
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RefreshReason {
    Unauthorized,
    Forbidden,
    UrlExpired,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RefreshRequest {
    pub id: u64,
    pub generation: PlaybackGeneration,
    pub revision: u64,
    pub source: LogicalSourceId,
    pub reason: RefreshReason,
    pub resume: MediaPosition,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RefreshFailure {
    Authorization,
    ProviderUnavailable,
    NoSource,
    SameSourceUnavailable,
    MalformedCandidate,
    Timeout,
    Cancelled,
    SourceMismatch,
    RepresentationMismatch,
    PreparationFailed,
    BudgetExhausted,
}
#[derive(Clone, Copy, Debug, Default)]
pub struct RefreshSnapshot {
    pub revision: u64,
    pub request: Option<RefreshRequest>,
    pub requests: u64,
    pub successes: u64,
    pub failures: u64,
    pub stale_replies: u64,
    pub breaker_rejects: u64,
    pub total_wait_ns: u64,
    pub max_wait_ns: u64,
    pub current_wait_ns: u64,
    pub http_headers_ns: u64,
    pub prefix_ns: u64,
    pub http_ready_ns: u64,
    pub probe_ns: u64,
}
pub const RESPONSE_TIMEOUT: Duration = Duration::from_secs(15);
const STABLE_FRAMES: u64 = 96_000;
const ROLLING_FRAMES: u64 = 2_880_000;
#[derive(Default)]
pub(crate) struct Refresh {
    pub snapshot: RefreshSnapshot,
    pub source: Option<LogicalSourceId>,
    pub started: Option<Instant>,
    pub target: Option<MediaPosition>,
    pub explicit_expired_revision: u64,
    pub frozen: bool,
    pub applying: bool,
    pub preparing: bool,
    progress: u64,
    last_failure: u64,
    consecutive: u8,
    positions: [u64; 8],
    position_count: usize,
}
impl Refresh {
    pub fn active(&self) -> bool {
        self.snapshot.request.is_some()
    }
    pub fn begin(
        &mut self,
        id: u64,
        generation: PlaybackGeneration,
        reason: RefreshReason,
        resume: MediaPosition,
    ) -> Result<(), RefreshFailure> {
        if self.active() {
            return Ok(());
        }
        if self.progress.saturating_sub(self.last_failure) >= STABLE_FRAMES {
            self.consecutive = 0;
        }
        self.position_count = {
            let mut n = 0;
            for i in 0..self.position_count {
                if self.progress.saturating_sub(self.positions[i]) < ROLLING_FRAMES {
                    self.positions[n] = self.positions[i];
                    n += 1;
                }
            }
            n
        };
        if self.consecutive >= 3 || self.position_count == self.positions.len() {
            self.snapshot.breaker_rejects += 1;
            return Err(RefreshFailure::BudgetExhausted);
        }
        let source = self.source.ok_or(RefreshFailure::SourceMismatch)?;
        self.consecutive += 1;
        self.last_failure = self.progress;
        self.positions[self.position_count] = self.progress;
        self.position_count += 1;
        self.snapshot.requests += 1;
        self.started = Some(Instant::now());
        self.target = Some(resume);
        self.snapshot.request = Some(RefreshRequest {
            id,
            generation,
            revision: self.snapshot.revision,
            source,
            reason,
            resume,
        });
        self.preparing = false;
        self.frozen = true;
        self.applying = false;
        Ok(())
    }
    pub fn accepts(&mut self, request: RefreshRequest, source: LogicalSourceId) -> bool {
        let valid = self.snapshot.request == Some(request)
            && self.source == Some(source)
            && !self.preparing
            && !self.applying;
        if !valid {
            self.snapshot.stale_replies = self.snapshot.stale_replies.saturating_add(1);
        }
        valid
    }
    pub fn progress(&mut self, frames: u64) {
        self.progress = self.progress.saturating_add(frames);
    }
    pub fn finish(&mut self, success: bool) {
        if let Some(start) = self.started.take() {
            let ns = start.elapsed().as_nanos().min(u64::MAX as u128) as u64;
            self.snapshot.total_wait_ns = self.snapshot.total_wait_ns.saturating_add(ns);
            self.snapshot.max_wait_ns = self.snapshot.max_wait_ns.max(ns);
            if success {
                self.snapshot.successes += 1;
            } else {
                self.snapshot.failures += 1;
            }
        }
        self.frozen = false;
        self.snapshot.request = None;
        self.target = None;
        self.applying = false;
        self.preparing = false;
    }
}

/// Single media/control rendezvous, not an event history. Only media opens input.
#[derive(Default)]
pub(crate) struct RefreshSignals {
    pub preparing_io: std::sync::atomic::AtomicBool,
    pub open_times: [std::sync::atomic::AtomicU64; 4],
    pub interrupt: std::sync::atomic::AtomicBool,
    pub explicit_expiry: std::sync::atomic::AtomicBool,
    pub reason: std::sync::atomic::AtomicU64,
    pub candidate: std::sync::Mutex<Option<liteplayer_http::HttpSourceRequest>>,
    pub prepared: std::sync::atomic::AtomicBool,
    pub deadline: std::sync::Mutex<Option<Instant>>,
}

#[cfg(test)]
mod tests {
    use super::*;
    fn owner() -> Refresh {
        Refresh {
            source: Some(LogicalSourceId([7; 32])),
            snapshot: RefreshSnapshot {
                revision: 1,
                ..Default::default()
            },
            ..Default::default()
        }
    }
    fn start(r: &mut Refresh, id: u64) {
        r.begin(
            id,
            PlaybackGeneration::FIRST,
            RefreshReason::Forbidden,
            MediaPosition::from_millis(1000),
        )
        .unwrap();
    }
    #[test]
    fn requests_are_single_flight_and_frozen_until_commit() {
        let mut r = owner();
        start(&mut r, 1);
        let request = r.snapshot.request;
        start(&mut r, 2);
        assert_eq!(r.snapshot.request, request);
        assert_eq!(r.snapshot.requests, 1);
        assert!(r.frozen);
        r.finish(true);
        assert!(!r.frozen);
        assert_eq!(r.snapshot.successes, 1);
    }
    #[test]
    fn stale_authority_cannot_survive_revision_or_request_replacement() {
        let mut r = owner();
        start(&mut r, 1);
        let old = r.snapshot.request.unwrap();
        r.finish(true);
        r.snapshot.revision += 1;
        start(&mut r, 2);
        assert!(!r.accepts(old, old.source));
        let current = r.snapshot.request.unwrap();
        assert!(r.accepts(current, current.source));
        let mut wrong = current;
        wrong.revision += 1;
        assert!(!r.accepts(wrong, wrong.source));
        wrong = current;
        wrong.generation = wrong.generation.checked_next().unwrap();
        assert!(!r.accepts(wrong, wrong.source));
        wrong = current;
        wrong.source = LogicalSourceId([8; 32]);
        assert!(!r.accepts(wrong, wrong.source));
        r.finish(false);
        assert!(!r.accepts(current, current.source));
    }
    #[test]
    fn duplicate_result_cannot_replace_preparing_or_committed_candidate() {
        let mut r = owner();
        start(&mut r, 1);
        let a = r.snapshot.request.unwrap();
        assert!(r.accepts(a, a.source));
        r.preparing = true;
        assert!(!r.accepts(a, a.source));
        r.preparing = false;
        r.applying = true;
        assert!(!r.accepts(a, a.source));
    }
    #[test]
    fn immediate_expiry_is_bounded_even_after_successful_resolution() {
        let mut r = owner();
        for id in 1..=3 {
            start(&mut r, id);
            r.finish(true);
        }
        assert_eq!(
            r.begin(
                4,
                PlaybackGeneration::FIRST,
                RefreshReason::Forbidden,
                MediaPosition::ZERO
            ),
            Err(RefreshFailure::BudgetExhausted)
        );
        assert_eq!(r.snapshot.breaker_rejects, 1);
    }
    #[test]
    fn only_actual_progress_resets_consecutive_budget() {
        let mut r = owner();
        for id in 1..=3 {
            start(&mut r, id);
            r.finish(false);
        }
        r.progress(STABLE_FRAMES - 1);
        assert!(
            r.begin(
                4,
                PlaybackGeneration::FIRST,
                RefreshReason::Forbidden,
                MediaPosition::ZERO
            )
            .is_err()
        );
        r.progress(1);
        start(&mut r, 5);
    }
    #[test]
    fn sliding_breaker_bounds_repeated_short_stable_intervals() {
        let mut r = owner();
        for id in 1..=8 {
            start(&mut r, id);
            r.finish(true);
            r.progress(STABLE_FRAMES);
        }
        assert_eq!(
            r.begin(
                9,
                PlaybackGeneration::FIRST,
                RefreshReason::Forbidden,
                MediaPosition::ZERO
            ),
            Err(RefreshFailure::BudgetExhausted)
        );
        r.progress(ROLLING_FRAMES);
        start(&mut r, 10);
    }
    #[test]
    fn multi_hour_source_has_no_lifetime_refresh_ceiling_or_history_growth() {
        let mut r = owner();
        for id in 1..=10000 {
            r.progress(ROLLING_FRAMES);
            start(&mut r, id);
            r.finish(true);
        }
        assert_eq!(r.snapshot.successes, 10000);
        assert!(r.position_count <= 8);
    }
    #[test]
    fn seek_targets_coalesce_without_changing_request_authority() {
        let mut r = owner();
        start(&mut r, 1);
        let a = r.snapshot.request;
        for i in 0..3000 {
            r.target = Some(MediaPosition::from_millis(i));
        }
        assert_eq!(r.snapshot.request, a);
        assert_eq!(r.snapshot.requests, 1);
        assert_eq!(r.target, Some(MediaPosition::from_millis(2999)));
    }
}
