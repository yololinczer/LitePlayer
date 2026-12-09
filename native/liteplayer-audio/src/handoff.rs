//! Owner-confined two-source consumption. No locks, atomics, pointers or allocation.
//! The caller serializes arm/cancel/retire against fill/accept. A fill alone never
//! commits authority: acceptance follows successful native buffer publication.
#![forbid(unsafe_code)]
use crate::{OutputFill, PcmConsumer, RingError};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HandoffError {
    Busy,
    StalePlan,
    PastBoundary,
    FormatMismatch,
    EmptyCandidate,
    InvalidState,
    Overflow,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HandoffAcceptance {
    pub plan: u64,
    pub old_media_frames: u64,
    pub old_prefix_frames: usize,
    pub new_media_frames: usize,
    pub new_output_frames: usize,
    pub new_finite_frames: Option<u64>,
}
struct Candidate {
    consumer: PcmConsumer,
    plan: u64,
    at: Option<u64>,
    terminal: bool,
    finite: Option<u64>,
}
#[derive(Clone, Copy)]
struct Pending {
    fill: OutputFill,
    switch: Option<HandoffAcceptance>,
}
pub struct PcmSourceSelector {
    active: PcmConsumer,
    candidate: Option<Candidate>,
    retired: Option<PcmConsumer>,
    accepted: u64,
    pending: Option<Pending>,
    committed: Option<HandoffAcceptance>,
}
impl PcmSourceSelector {
    pub fn new(active: PcmConsumer) -> Self {
        Self {
            active,
            candidate: None,
            retired: None,
            accepted: 0,
            pending: None,
            committed: None,
        }
    }
    pub fn queued_frames(&self) -> usize {
        self.active.queued_frames()
    }
    pub fn accepted_media_frames(&self) -> u64 {
        self.accepted
    }
    pub fn armed(&self) -> bool {
        self.candidate.is_some()
    }
    pub fn staged_frames(&self) -> usize {
        self.candidate
            .as_ref()
            .map_or(0, |c| c.consumer.queued_frames())
    }
    /// Owner-only, no native dispatch may overlap. On rejection ownership returns
    /// to the caller; destruction must remain outside the process callback.
    pub fn arm(
        &mut self,
        consumer: PcmConsumer,
        plan: u64,
        at: u64,
        finite: Option<u64>,
    ) -> Result<(), (HandoffError, PcmConsumer)> {
        self.arm_at(consumer, plan, Some(at), false, finite)
    }
    pub fn arm_terminal(
        &mut self,
        consumer: PcmConsumer,
        plan: u64,
        finite: Option<u64>,
    ) -> Result<(), (HandoffError, PcmConsumer)> {
        self.arm_at(consumer, plan, None, true, finite)
    }
    fn arm_at(
        &mut self,
        consumer: PcmConsumer,
        plan: u64,
        at: Option<u64>,
        terminal: bool,
        finite: Option<u64>,
    ) -> Result<(), (HandoffError, PcmConsumer)> {
        let error = if self.candidate.is_some()
            || self.retired.is_some()
            || self.pending.is_some()
            || self.committed.is_some()
        {
            Some(HandoffError::Busy)
        } else if plan == 0 {
            Some(HandoffError::StalePlan)
        } else if at.is_some_and(|n| n < self.accepted) {
            Some(HandoffError::PastBoundary)
        } else if consumer.format() != self.active.format() {
            Some(HandoffError::FormatMismatch)
        } else if consumer.queued_frames() == 0 || finite == Some(0) {
            Some(HandoffError::EmptyCandidate)
        } else {
            None
        };
        if let Some(e) = error {
            return Err((e, consumer));
        }
        self.candidate = Some(Candidate {
            consumer,
            plan,
            at,
            terminal,
            finite,
        });
        Ok(())
    }
    pub fn bind_terminal(&mut self, frames: u64) -> Result<(), HandoffError> {
        if let Some(c) = &mut self.candidate
            && c.terminal
        {
            if frames < self.accepted || c.at.is_some_and(|n| n != frames) {
                return Err(HandoffError::PastBoundary);
            }
            c.at = Some(frames);
        }
        Ok(())
    }
    pub fn replaces_terminal(&self, frames: u64) -> bool {
        self.candidate
            .as_ref()
            .is_some_and(|c| c.at == Some(frames))
    }
    /// Bound a buffer that may cross one boundary, including a finite short B.
    pub fn request_limit(&self, ordinary: u64) -> Result<u64, HandoffError> {
        if let Some(c) = &self.candidate
            && let Some(at) = c.at
        {
            let left = at
                .checked_sub(self.accepted)
                .ok_or(HandoffError::PastBoundary)?;
            if left <= ordinary {
                return Ok(left.saturating_add(c.finite.unwrap_or(u64::MAX)));
            }
        }
        Ok(ordinary)
    }
    pub fn fill_or_silence(&mut self, output: &mut [f32]) -> Result<OutputFill, RingError> {
        if self.pending.is_some() {
            return Err(RingError::PrimitiveUnavailable);
        }
        let channels = self.active.format().channels();
        if !output.len().is_multiple_of(channels) {
            return Err(RingError::InvalidOutputBuffer);
        }
        let requested = output.len() / channels;
        let mut switch = None;
        let fill = if let Some(c) = &mut self.candidate {
            let old_left = c.at.unwrap_or(u64::MAX).saturating_sub(self.accepted);
            let old_requested = usize::try_from(old_left)
                .unwrap_or(usize::MAX)
                .min(requested);
            let (a, b) = output.split_at_mut(old_requested * channels);
            let old = self.active.fill_or_silence(a)?;
            if old.media_frames == old_requested && !b.is_empty() {
                let new = c.consumer.fill_or_silence(b)?;
                if new.media_frames > 0 {
                    switch = Some(HandoffAcceptance {
                        plan: c.plan,
                        old_media_frames: c.at.ok_or(RingError::PrimitiveUnavailable)?,
                        old_prefix_frames: old_requested,
                        new_media_frames: new.media_frames,
                        new_output_frames: new.requested_frames,
                        new_finite_frames: c.finite,
                    });
                }
                OutputFill {
                    requested_frames: requested,
                    media_frames: old.media_frames + new.media_frames,
                    silent_frames: old.silent_frames + new.silent_frames,
                }
            } else {
                b.fill(0.0);
                OutputFill {
                    requested_frames: requested,
                    media_frames: old.media_frames,
                    silent_frames: requested - old.media_frames,
                }
            }
        } else {
            self.active.fill_or_silence(output)?
        };
        self.pending = Some(Pending { fill, switch });
        Ok(fill)
    }
    /// Callback-safe: only moves owners into empty fixed storage. Never releases
    /// either consumer/ring allocation, even if its producer has already exited.
    pub fn accept(&mut self) -> Result<Option<HandoffAcceptance>, HandoffError> {
        let pending = self.pending.take().ok_or(HandoffError::InvalidState)?;
        if let Some(notice) = pending.switch {
            self.exchange(notice)?;
            Ok(Some(notice))
        } else {
            self.accepted = self
                .accepted
                .checked_add(pending.fill.media_frames as u64)
                .ok_or(HandoffError::Overflow)?;
            Ok(None)
        }
    }
    fn exchange(&mut self, notice: HandoffAcceptance) -> Result<(), HandoffError> {
        if self.retired.is_some() || self.committed.is_some() {
            return Err(HandoffError::InvalidState);
        }
        let mut candidate = self.candidate.take().ok_or(HandoffError::InvalidState)?;
        std::mem::swap(&mut self.active, &mut candidate.consumer);
        self.retired = Some(candidate.consumer);
        self.accepted = notice.new_media_frames as u64;
        self.committed = Some(notice);
        Ok(())
    }
    /// Owner-only paused commitment. Native output must already be inactive and
    /// every process invocation returned; no read, queue or activation occurs.
    pub fn commit_paused(&mut self, plan: u64) -> Result<HandoffAcceptance, HandoffError> {
        let c = self.candidate.as_ref().ok_or(HandoffError::StalePlan)?;
        if c.plan != plan || c.at != Some(self.accepted) || self.pending.is_some() {
            return Err(HandoffError::PastBoundary);
        }
        let notice = HandoffAcceptance {
            plan,
            old_media_frames: self.accepted,
            old_prefix_frames: 0,
            new_media_frames: 0,
            new_output_frames: 0,
            new_finite_frames: c.finite,
        };
        self.exchange(notice)?;
        Ok(notice)
    }
    /// Owner-only after native dispatch/borrow returns: this is the reclamation
    /// barrier, not a process-side Arc drop or destructor.
    pub fn retire(&mut self) -> Option<PcmConsumer> {
        self.retired.take()
    }
    pub fn take_commit(&mut self) -> Option<HandoffAcceptance> {
        self.committed.take()
    }
    pub fn cancel(&mut self, plan: u64) -> Result<Option<PcmConsumer>, HandoffError> {
        if self.pending.is_some() {
            return Err(HandoffError::InvalidState);
        }
        if self.candidate.as_ref().is_none_or(|c| c.plan != plan) {
            return Err(HandoffError::StalePlan);
        }
        Ok(self.candidate.take().map(|c| c.consumer))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::PcmRingBuffer;
    use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
    fn ring(first: u32, frames: usize) -> PcmConsumer {
        let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let (mut p, c) = PcmRingBuffer::new(f, frames.max(1)).unwrap().split();
        let samples = (first..first + frames as u32)
            .flat_map(|n| [n as f32, n as f32])
            .collect::<Vec<_>>();
        let mut block = PcmBlock::with_capacity(f, frames.max(1)).unwrap();
        block.resize_frames(frames).unwrap();
        block.samples_mut().copy_from_slice(&samples);
        p.write_block_from(&block, 0).unwrap();
        c
    }
    #[test]
    fn source_swap_is_exact_inside_one_buffer_and_retirement_is_owner_only() {
        for boundary in [0, 1, 7, 31, 256, 1023] {
            let mut r = PcmSourceSelector::new(ring(0, boundary));
            assert!(
                r.arm(
                    ring(boundary as u32, 1031 - boundary),
                    1,
                    boundary as u64,
                    Some((1031 - boundary) as u64)
                )
                .is_ok()
            );
            let mut observed = Vec::new();
            while observed.len() / 2 < 1031 {
                let n = (r.request_limit((1031 - observed.len() / 2) as u64).unwrap() as usize)
                    .min(127);
                let mut output = vec![f32::NAN; n * 2];
                let fill = r.fill_or_silence(&mut output).unwrap();
                assert_eq!(fill.silent_frames, 0);
                assert!(r.take_commit().is_none());
                r.accept().unwrap();
                observed.extend(output);
                if let Some(commit) = r.take_commit() {
                    assert_eq!(commit.old_media_frames, boundary as u64);
                    assert!(r.retired.is_some());
                    drop(r.retire());
                }
            }
            assert_eq!(
                observed,
                (0..1031)
                    .flat_map(|n| [n as f32, n as f32])
                    .collect::<Vec<_>>()
            );
        }
    }
    #[test]
    fn dequeue_is_not_commit_and_an_unaccepted_buffer_cannot_publish_authority() {
        let mut r = PcmSourceSelector::new(ring(0, 1));
        assert!(r.arm(ring(1, 5), 42, 1, Some(5)).is_ok());
        let mut out = [0.; 8];
        r.fill_or_silence(&mut out).unwrap();
        assert!(r.take_commit().is_none());
        assert!(r.retire().is_none());
        assert_eq!(r.accepted_media_frames(), 0);
    }
    #[test]
    fn paused_commit_neither_reads_nor_starts_candidate_and_reused_slot_has_new_authority() {
        let mut r = PcmSourceSelector::new(ring(0, 8));
        assert!(r.arm(ring(100, 3), 1, 0, Some(3)).is_ok());
        r.commit_paused(1).unwrap();
        assert_eq!(r.queued_frames(), 3);
        assert_eq!(r.accepted_media_frames(), 0);
        let rejected = r.arm(ring(200, 3), 2, 0, Some(3));
        assert!(matches!(rejected, Err((HandoffError::Busy, _))));
        r.take_commit();
        drop(r.retire());
        assert!(r.arm(ring(200, 3), 2, 0, Some(3)).is_ok());
        assert_eq!(r.commit_paused(1), Err(HandoffError::PastBoundary));
        assert!(r.cancel(1).is_err());
        drop(r.cancel(2).unwrap());
        assert_eq!(r.queued_frames(), 3);
    }
    #[test]
    fn old_starvation_never_exposes_candidate_early() {
        let mut r = PcmSourceSelector::new(ring(0, 2));
        assert!(r.arm(ring(100, 8), 1, 4, None).is_ok());
        let mut out = [0.; 16];
        let f = r.fill_or_silence(&mut out).unwrap();
        assert_eq!(f.media_frames, 2);
        assert!(out.iter().all(|x| *x < 100.));
        assert!(r.accept().unwrap().is_none());
        assert!(!r.armed() || r.staged_frames() == 8);
    }
}
