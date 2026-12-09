#![forbid(unsafe_code)]
use crate::{OutputFill, OutputFrameClock};
use liteplayer_core::PcmFormat;

/// Bounded metadata only: 64 KiB maximum pending record storage.
pub const MAX_PENDING_OUTPUT_SUBMISSIONS: usize = 4096;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OutputModelError {
    InvalidLedgerCapacity,
    CapacityOverflow,
    AllocationFailed,
    CounterOverflow,
    InvalidOutputFill,
    AcceptanceExceedsPrepared,
    PendingLedgerFull,
    ConsumptionExceedsSubmitted,
    LedgerInvariantViolation,
}
impl std::fmt::Display for OutputModelError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "output accounting: {self:?}")
    }
}
impl std::error::Error for OutputModelError {}

/// Accepted output portion, in order [media prefix][silence suffix].
/// Construction validates u64 arithmetic; fields cannot be changed independently.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OutputSubmission {
    media_frames: u64,
    silent_frames: u64,
}
impl OutputSubmission {
    pub fn new(media_frames: u64, silent_frames: u64) -> Result<Self, OutputModelError> {
        media_frames
            .checked_add(silent_frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        Ok(Self {
            media_frames,
            silent_frames,
        })
    }
    pub const fn media_frames(self) -> u64 {
        self.media_frames
    }
    pub const fn silent_frames(self) -> u64 {
        self.silent_frames
    }
    pub const fn total_frames(self) -> u64 {
        self.media_frames + self.silent_frames
    }
    /// Convenience for a backend which accepted this entire prepared fill.
    /// Preparing/dequeuing alone is not acceptance or consumption evidence.
    pub fn from_fill(fill: OutputFill) -> Result<Self, OutputModelError> {
        let accepted =
            u64::try_from(fill.requested_frames).map_err(|_| OutputModelError::CounterOverflow)?;
        Self::from_accepted_fill(fill, accepted)
    }
    /// Record only the prefix actually accepted by the backend, not its request.
    pub fn from_accepted_fill(fill: OutputFill, accepted: u64) -> Result<Self, OutputModelError> {
        let total = fill
            .media_frames
            .checked_add(fill.silent_frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        if total != fill.requested_frames {
            return Err(OutputModelError::InvalidOutputFill);
        }
        let total = u64::try_from(total).map_err(|_| OutputModelError::CounterOverflow)?;
        let media =
            u64::try_from(fill.media_frames).map_err(|_| OutputModelError::CounterOverflow)?;
        if accepted > total {
            return Err(OutputModelError::AcceptanceExceedsPrepared);
        }
        let media = accepted.min(media);
        Self::new(media, accepted - media)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ConsumptionDelta {
    pub output_frames: u64,
    pub media_frames: u64,
    pub silent_frames: u64,
}
/// One observed owner state, not synchronization for future backend operations.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OutputClockSnapshot {
    pub format: PcmFormat,
    pub submitted_frames_total: u64,
    pub consumed_frames_total: u64,
    pub outstanding_frames: u64,
    pub media_frames_consumed: u64,
    pub silent_frames_consumed: u64,
    pub pending_submissions: usize,
    pub ledger_capacity: usize,
    pub clock: OutputFrameClock,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct PendingRecord {
    media_remaining: u64,
    silent_remaining: u64,
}

/// Single mutable owner, synchronous bookkeeping; auto Send+Sync safely.
/// Shared immutable access cannot perform a submission or confirmation.
/// No reset/seek, generation coupling, wall-time progress or device integration.
pub struct OutputConsumptionModel {
    clock: OutputFrameClock,
    submitted: u64,
    media_consumed: u64,
    silent_consumed: u64,
    ledger: Box<[PendingRecord]>,
    head: usize,
    count: usize,
}
impl OutputConsumptionModel {
    pub fn new(
        format: PcmFormat,
        max_pending_submissions: usize,
    ) -> Result<Self, OutputModelError> {
        let bytes = max_pending_submissions
            .checked_mul(std::mem::size_of::<PendingRecord>())
            .ok_or(OutputModelError::CapacityOverflow)?;
        if bytes > isize::MAX as usize {
            return Err(OutputModelError::CapacityOverflow);
        }
        if max_pending_submissions == 0 || max_pending_submissions > MAX_PENDING_OUTPUT_SUBMISSIONS
        {
            return Err(OutputModelError::InvalidLedgerCapacity);
        }
        let mut ledger = Vec::new();
        ledger
            .try_reserve_exact(max_pending_submissions)
            .map_err(|_| OutputModelError::AllocationFailed)?;
        ledger.resize(max_pending_submissions, PendingRecord::default());
        Ok(Self {
            clock: OutputFrameClock::new(format),
            submitted: 0,
            media_consumed: 0,
            silent_consumed: 0,
            ledger: ledger.into_boxed_slice(),
            head: 0,
            count: 0,
        })
    }
    pub const fn format(&self) -> PcmFormat {
        self.clock.format()
    }
    pub fn ledger_capacity(&self) -> usize {
        self.ledger.len()
    }
    pub fn ledger_storage_bytes(&self) -> usize {
        self.ledger.len() * std::mem::size_of::<PendingRecord>()
    }
    pub fn snapshot(&self) -> OutputClockSnapshot {
        let consumed = self.clock.consumed_frames();
        OutputClockSnapshot {
            format: self.format(),
            submitted_frames_total: self.submitted,
            consumed_frames_total: consumed,
            outstanding_frames: self.submitted - consumed,
            media_frames_consumed: self.media_consumed,
            silent_frames_consumed: self.silent_consumed,
            pending_submissions: self.count,
            ledger_capacity: self.ledger.len(),
            clock: self.clock,
        }
    }
    /// Invoke only after the backend accepted exactly this portion of output.
    /// Zero is a no-op even with a full ledger; all errors precede mutation.
    pub fn record_submission(
        &mut self,
        submission: OutputSubmission,
    ) -> Result<(), OutputModelError> {
        let frames = submission.total_frames();
        if frames == 0 {
            return Ok(());
        }
        if self.count == self.ledger.len() {
            return Err(OutputModelError::PendingLedgerFull);
        }
        let submitted = self
            .submitted
            .checked_add(frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        let tail = (self.head + self.count) % self.ledger.len();
        self.ledger[tail] = PendingRecord {
            media_remaining: submission.media_frames,
            silent_remaining: submission.silent_frames,
        };
        self.count += 1;
        self.submitted = submitted;
        Ok(())
    }
    /// Trust boundary: frames must be a NEW FIFO consumption delta established by
    /// a certified backend. Requests, acceptance, duplicate cumulative reports,
    /// dequeue and wall time do not establish this fact. Zero is a no-op.
    pub fn confirm_consumed(&mut self, frames: u64) -> Result<ConsumptionDelta, OutputModelError> {
        if frames > self.submitted - self.clock.consumed_frames() {
            return Err(OutputModelError::ConsumptionExceedsSubmitted);
        }
        let delta = self.preview_consumption(frames)?;
        let clock = self
            .clock
            .checked_advance(frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        let media = self
            .media_consumed
            .checked_add(delta.media_frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        let silent = self
            .silent_consumed
            .checked_add(delta.silent_frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        // All validation and arithmetic have completed; commit cannot fail.
        let mut remaining = frames;
        while remaining != 0 {
            let record = &mut self.ledger[self.head];
            let n = remaining.min(record.media_remaining);
            record.media_remaining -= n;
            remaining -= n;
            let n = remaining.min(record.silent_remaining);
            record.silent_remaining -= n;
            remaining -= n;
            if record.media_remaining == 0 && record.silent_remaining == 0 {
                self.head = (self.head + 1) % self.ledger.len();
                self.count -= 1;
            }
        }
        self.clock = clock;
        self.media_consumed = media;
        self.silent_consumed = silent;
        Ok(delta)
    }
    fn preview_consumption(&self, frames: u64) -> Result<ConsumptionDelta, OutputModelError> {
        let mut remaining = frames;
        let mut media = 0u64;
        let mut silent = 0u64;
        // At most ledger capacity records; immutable preflight preserves failure atomicity.
        for offset in 0..self.count {
            if remaining == 0 {
                break;
            }
            let record = self.ledger[(self.head + offset) % self.ledger.len()];
            let n = remaining.min(record.media_remaining);
            media = media
                .checked_add(n)
                .ok_or(OutputModelError::CounterOverflow)?;
            remaining -= n;
            let n = remaining.min(record.silent_remaining);
            silent = silent
                .checked_add(n)
                .ok_or(OutputModelError::CounterOverflow)?;
            remaining -= n;
        }
        if remaining != 0 {
            return Err(OutputModelError::LedgerInvariantViolation);
        }
        Ok(ConsumptionDelta {
            output_frames: frames,
            media_frames: media,
            silent_frames: silent,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_core::PcmChannelLayout;
    fn state(m: &OutputConsumptionModel) -> (OutputClockSnapshot, Vec<PendingRecord>, usize) {
        (m.snapshot(), m.ledger.to_vec(), m.head)
    }
    #[test]
    fn failures_preserve_every_record_cursor_counter_and_clock() {
        let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let mut m = OutputConsumptionModel::new(f, 2).unwrap();
        m.record_submission(OutputSubmission::new(u64::MAX - 5, 0).unwrap())
            .unwrap();
        m.confirm_consumed(u64::MAX - 10).unwrap();
        let before = state(&m);
        assert_eq!(
            m.record_submission(OutputSubmission::new(6, 0).unwrap()),
            Err(OutputModelError::CounterOverflow)
        );
        assert_eq!(state(&m), before);
        assert_eq!(
            m.confirm_consumed(6),
            Err(OutputModelError::ConsumptionExceedsSubmitted)
        );
        assert_eq!(state(&m), before);
        m.record_submission(OutputSubmission::new(0, 5).unwrap())
            .unwrap();
        let before = state(&m);
        assert_eq!(
            m.record_submission(OutputSubmission::new(1, 0).unwrap()),
            Err(OutputModelError::PendingLedgerFull)
        );
        assert_eq!(state(&m), before);
        // Exercise an otherwise unreachable corrupted-counter overflow in preflight.
        m.media_consumed = u64::MAX;
        let before = state(&m);
        assert_eq!(
            m.confirm_consumed(1),
            Err(OutputModelError::CounterOverflow)
        );
        assert_eq!(state(&m), before);
    }
    #[test]
    fn physical_ledger_sum_and_empty_slots_survive_thousands_of_wraps() {
        let f = PcmFormat::new(48000, PcmChannelLayout::Mono).unwrap();
        for cap in [1, 2, 3, 5, 7] {
            let mut m = OutputConsumptionModel::new(f, cap).unwrap();
            for _ in 0..10001 {
                for _ in 0..cap {
                    m.record_submission(OutputSubmission::new(3, 2).unwrap())
                        .unwrap();
                }
                for _ in 0..cap * 5 {
                    m.confirm_consumed(1).unwrap();
                    let sum: u128 = m
                        .ledger
                        .iter()
                        .map(|r| u128::from(r.media_remaining) + u128::from(r.silent_remaining))
                        .sum();
                    assert_eq!(sum, u128::from(m.snapshot().outstanding_frames));
                }
                assert_eq!(m.count, 0);
                assert!(m.ledger.iter().all(|r| *r == PendingRecord::default()));
            }
        }
    }
}
