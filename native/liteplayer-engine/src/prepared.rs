//! Bounded preparation/commit authority. No decoder, output, queue or wall clock.
#![forbid(unsafe_code)]
use liteplayer_core::{MediaTimelineEpoch, PlaybackGeneration};
use std::num::NonZeroU64;

macro_rules! authority_id {
    ($name:ident) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub struct $name(NonZeroU64);
        impl $name {
            pub const fn get(self) -> u64 {
                self.0.get()
            }
        }
    };
}
authority_id!(PreparedSourceId);
authority_id!(PreparationRequestId);
authority_id!(HandoffPlanId);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SourceIdentity {
    pub canonical: [u8; 16],
    pub queue_entry: [u8; 16],
    pub selected: [u8; 32],
    /// Stable representation identity, never a title/artist fingerprint. Exact
    /// timeline authority and a runtime signal grant are independent of this id.
    pub representation: [u8; 32],
}
impl SourceIdentity {
    pub fn valid(self) -> bool {
        self.canonical != [0; 16]
            && self.queue_entry != [0; 16]
            && self.selected != [0; 32]
            && self.representation != [0; 32]
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ActiveAuthority {
    pub generation: PlaybackGeneration,
    pub media_epoch: MediaTimelineEpoch,
    pub source_revision: u64,
    pub identity: SourceIdentity,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AlignmentConfidence {
    ExactTimeline,
    HighConfidence,
    Approximate,
    Unsafe,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PreparationTarget {
    /// Exact normalized48k canonical coordinate; no wall-clock scheduling.
    Continuation {
        canonical_frame: u64,
    },
    Successor,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PreparationSpec {
    pub expected: ActiveAuthority,
    pub target: SourceIdentity,
    pub semantics: PreparationTarget,
    pub alignment: AlignmentConfidence,
    pub prefill_frames: u32,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PreparationAuthority {
    pub id: PreparedSourceId,
    pub request: PreparationRequestId,
    pub revision: u64,
    pub spec: PreparationSpec,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HandoffBoundary {
    CanonicalFrame(u64),
    ActiveTerminal,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HandoffPlan {
    pub id: HandoffPlanId,
    pub prepared: PreparationAuthority,
    pub boundary: HandoffBoundary,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum PreparedState {
    #[default]
    Empty,
    Inspecting,
    Admitted,
    Rejected,
    Preparing,
    Ready,
    Armed,
    Committed,
    Cancelled,
    Failed,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PreparationError {
    PreparedResourceBudgetExceeded,
    PreparedLayoutUnsupported,
    PreparedRuntimeProfileUncertified,
    PreparedMetadataIdentityUnavailable,
    PreparedMetadataChanged,
    PreparedInspectionFailed,
    PreparedAdmissionCancelled,
    InvalidIdentity,
    RecordingMismatch,
    RepresentationMismatch,
    QueueEntryMismatch,
    AlignmentNotCertified,
    InvalidPrefill,
    StalePreparation,
    NotReady,
    StalePlan,
    AlreadyCommitted,
    BoundaryMismatch,
    InsufficientPcm,
    TimelineMismatch,
    CounterExhausted,
    NotActive,
    SourceFailed,
    Timeout,
    RefreshRequired,
    InvalidSource,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct PreparationCounters {
    pub requests: u64,
    pub ready: u64,
    pub failures: u64,
    pub cancels: u64,
    pub armed: u64,
    pub committed: u64,
    pub rejected: u64,
    pub stale: u64,
    pub retirements: u64,
}
/// One fixed authority slot and monotonic opaque ids. Resource retirement is a
/// separate runtime barrier; begin() never constructs resources on its own.
#[derive(Clone, Default)]
pub struct PreparedLifecycle {
    signal_certificate: Option<PreparationAuthority>,
    next_source: u64,
    next_request: u64,
    next_plan: u64,
    current: Option<PreparationAuthority>,
    plan: Option<HandoffPlan>,
    state: PreparedState,
    counters: PreparationCounters,
}
impl PreparedLifecycle {
    pub fn state(&self) -> PreparedState {
        self.state
    }
    pub fn current(&self) -> Option<PreparationAuthority> {
        self.current
    }
    pub fn plan(&self) -> Option<HandoffPlan> {
        self.plan
    }
    pub fn counters(&self) -> PreparationCounters {
        self.counters
    }
    pub fn begin(
        &mut self,
        spec: PreparationSpec,
    ) -> Result<PreparationAuthority, PreparationError> {
        use PreparationError::*;
        if !spec.expected.identity.valid()
            || !spec.target.valid()
            || spec.expected.source_revision == 0
        {
            return Err(InvalidIdentity);
        }
        if !matches!(spec.prefill_frames, 2048 | 4096 | 8192) {
            return Err(InvalidPrefill);
        }
        if let PreparationTarget::Continuation { .. } = spec.semantics {
            if spec.target.canonical != spec.expected.identity.canonical {
                return Err(RecordingMismatch);
            }
            if spec.target.queue_entry != spec.expected.identity.queue_entry {
                return Err(QueueEntryMismatch);
            }
            if spec.target.representation != spec.expected.identity.representation
                && spec.alignment != AlignmentConfidence::HighConfidence
            {
                return Err(RepresentationMismatch);
            }
        }
        // Non-exact confidence is representable, never a source of automatic commit.
        let id = self
            .next_source
            .checked_add(1)
            .and_then(NonZeroU64::new)
            .ok_or(CounterExhausted)?;
        let request = self
            .next_request
            .checked_add(1)
            .and_then(NonZeroU64::new)
            .ok_or(CounterExhausted)?;
        if matches!(
            self.state,
            PreparedState::Inspecting
                | PreparedState::Admitted
                | PreparedState::Preparing
                | PreparedState::Ready
                | PreparedState::Armed
        ) {
            self.counters.cancels = self.counters.cancels.saturating_add(1);
        }
        let authority = PreparationAuthority {
            id: PreparedSourceId(id),
            request: PreparationRequestId(request),
            revision: 1,
            spec,
        };
        self.next_source = id.get();
        self.next_request = request.get();
        self.current = Some(authority);
        self.signal_certificate = None;
        self.plan = None;
        self.state = PreparedState::Preparing;
        self.counters.requests = self.counters.requests.saturating_add(1);
        Ok(authority)
    }
    pub fn begin_inspection(
        &mut self,
        spec: PreparationSpec,
    ) -> Result<PreparationAuthority, PreparationError> {
        let a = self.begin(spec)?;
        self.state = PreparedState::Inspecting;
        Ok(a)
    }
    pub fn admitted(
        &mut self,
        a: PreparationAuthority,
        active: ActiveAuthority,
    ) -> Result<(), PreparationError> {
        self.validate(a, active)?;
        if self.state != PreparedState::Inspecting {
            return Err(PreparationError::StalePreparation);
        }
        self.state = PreparedState::Admitted;
        Ok(())
    }
    pub fn preparing(
        &mut self,
        a: PreparationAuthority,
        active: ActiveAuthority,
    ) -> Result<(), PreparationError> {
        self.validate(a, active)?;
        if self.state != PreparedState::Admitted {
            return Err(PreparationError::StalePreparation);
        }
        self.state = PreparedState::Preparing;
        Ok(())
    }
    fn validate(
        &mut self,
        authority: PreparationAuthority,
        active: ActiveAuthority,
    ) -> Result<(), PreparationError> {
        if self.current != Some(authority) || authority.spec.expected != active {
            self.counters.stale = self.counters.stale.saturating_add(1);
            return Err(PreparationError::StalePreparation);
        }
        Ok(())
    }
    pub fn ready(
        &mut self,
        authority: PreparationAuthority,
        active: ActiveAuthority,
        actual_frame: u64,
        available: u32,
        finite_tail: bool,
    ) -> Result<(), PreparationError> {
        self.validate(authority, active)?;
        if self.state != PreparedState::Preparing {
            return Err(PreparationError::NotReady);
        }
        let target = match authority.spec.semantics {
            PreparationTarget::Continuation { canonical_frame } => canonical_frame,
            PreparationTarget::Successor => 0,
        };
        if actual_frame != target {
            return Err(PreparationError::TimelineMismatch);
        }
        if available == 0
            || available > 8192
            || (available < authority.spec.prefill_frames && !finite_tail)
        {
            return Err(PreparationError::InsufficientPcm);
        }
        self.state = PreparedState::Ready;
        self.counters.ready = self.counters.ready.saturating_add(1);
        Ok(())
    }
    pub fn arm(
        &mut self,
        authority: PreparationAuthority,
        active: ActiveAuthority,
        boundary: HandoffBoundary,
    ) -> Result<HandoffPlan, PreparationError> {
        self.validate(authority, active)?;
        if self.state != PreparedState::Ready {
            return Err(PreparationError::NotReady);
        }
        if authority.spec.alignment != AlignmentConfidence::ExactTimeline
            && !(authority.spec.alignment == AlignmentConfidence::HighConfidence
                && self.signal_certificate == Some(authority))
        {
            return Err(PreparationError::AlignmentNotCertified);
        }
        if !matches!(
            (authority.spec.semantics, boundary),
            (
                PreparationTarget::Successor,
                HandoffBoundary::ActiveTerminal
            )
        ) && !matches!((authority.spec.semantics,boundary),(PreparationTarget::Continuation{canonical_frame:a},HandoffBoundary::CanonicalFrame(b))if a==b)
        {
            return Err(PreparationError::BoundaryMismatch);
        }
        let id = self
            .next_plan
            .checked_add(1)
            .and_then(NonZeroU64::new)
            .ok_or(PreparationError::CounterExhausted)?;
        let plan = HandoffPlan {
            id: HandoffPlanId(id),
            prepared: authority,
            boundary,
        };
        self.next_plan = id.get();
        self.plan = Some(plan);
        self.state = PreparedState::Armed;
        self.counters.armed = self.counters.armed.saturating_add(1);
        Ok(plan)
    }
    pub fn check_commit(
        &mut self,
        plan: HandoffPlan,
        active: ActiveAuthority,
    ) -> Result<(), PreparationError> {
        self.validate(plan.prepared, active)?;
        if self.state == PreparedState::Committed {
            return Err(PreparationError::AlreadyCommitted);
        }
        if self.plan != Some(plan) || self.state != PreparedState::Armed {
            self.counters.stale = self.counters.stale.saturating_add(1);
            return Err(PreparationError::StalePlan);
        }
        Ok(())
    }
    /// Invoke only after the output acceptance/paused-owner commitment proof.
    pub fn committed(
        &mut self,
        plan: HandoffPlan,
        active: ActiveAuthority,
    ) -> Result<(), PreparationError> {
        self.check_commit(plan, active)?;
        self.state = PreparedState::Committed;
        self.counters.committed = self.counters.committed.saturating_add(1);
        Ok(())
    }
    pub fn cancel(&mut self) {
        self.signal_certificate = None;
        if matches!(
            self.state,
            PreparedState::Inspecting
                | PreparedState::Admitted
                | PreparedState::Preparing
                | PreparedState::Ready
                | PreparedState::Armed
        ) {
            self.counters.cancels = self.counters.cancels.saturating_add(1);
            self.state = PreparedState::Cancelled;
            self.plan = None;
        }
    }
    pub fn failed(&mut self, authority: PreparationAuthority) -> Result<(), PreparationError> {
        self.signal_certificate = None;
        if self.current != Some(authority) {
            return Err(PreparationError::StalePreparation);
        }
        if !matches!(
            self.state,
            PreparedState::Inspecting
                | PreparedState::Admitted
                | PreparedState::Preparing
                | PreparedState::Ready
                | PreparedState::Armed
        ) {
            return Err(PreparationError::NotReady);
        }
        self.state = if matches!(
            self.state,
            PreparedState::Inspecting | PreparedState::Admitted
        ) {
            PreparedState::Rejected
        } else {
            PreparedState::Failed
        };
        self.plan = None;
        self.counters.failures = self.counters.failures.saturating_add(1);
        Ok(())
    }
    pub fn retired(&mut self) {
        self.counters.retirements = self.counters.retirements.saturating_add(1);
    }
    /// Runtime-only grant after the two existing media actors finish bounded
    /// analysis. There is deliberately no command/Python entry for this grant.
    pub fn certify_signal_alignment(
        &mut self,
        authority: PreparationAuthority,
        active: ActiveAuthority,
    ) -> Result<(), PreparationError> {
        self.validate(authority, active)?;
        if self.state != PreparedState::Preparing
            || authority.spec.alignment != AlignmentConfidence::HighConfidence
        {
            return Err(PreparationError::AlignmentNotCertified);
        }
        self.signal_certificate = Some(authority);
        Ok(())
    }
    pub fn rejected(&mut self, stale: bool) {
        self.counters.rejected = self.counters.rejected.saturating_add(1);
        if stale {
            self.counters.stale = self.counters.stale.saturating_add(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn signal_grant_is_required_pair_bound_and_cleared_by_supersession() {
        let mut s = spec();
        s.alignment = AlignmentConfidence::HighConfidence;
        s.target.representation = [9; 32];
        let mut l = PreparedLifecycle::default();
        let a = l.begin(s).unwrap();
        l.ready(a, s.expected, 960000, 2048, false).unwrap();
        assert_eq!(
            l.arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000)),
            Err(PreparationError::AlignmentNotCertified)
        );
        let a = l.begin(s).unwrap();
        l.certify_signal_alignment(a, s.expected).unwrap();
        l.ready(a, s.expected, 960000, 2048, false).unwrap();
        let plan = l
            .arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000))
            .unwrap();
        l.begin(s).unwrap();
        for _ in 0..10000 {
            assert_eq!(
                l.certify_signal_alignment(a, s.expected),
                Err(PreparationError::StalePreparation)
            );
            assert_eq!(
                l.check_commit(plan, s.expected),
                Err(PreparationError::StalePreparation)
            );
        }
        assert_eq!(l.counters().committed, 0);
    }
    fn spec() -> PreparationSpec {
        let identity = SourceIdentity {
            canonical: [1; 16],
            queue_entry: [2; 16],
            selected: [3; 32],
            representation: [4; 32],
        };
        PreparationSpec {
            expected: ActiveAuthority {
                generation: PlaybackGeneration::FIRST,
                media_epoch: MediaTimelineEpoch::FIRST,
                source_revision: 1,
                identity,
            },
            target: identity,
            semantics: PreparationTarget::Continuation {
                canonical_frame: 960000,
            },
            alignment: AlignmentConfidence::ExactTimeline,
            prefill_frames: 2048,
        }
    }
    #[test]
    fn exact_two_phase_authority_has_no_automatic_commit_and_duplicate_is_rejected() {
        let mut l = PreparedLifecycle::default();
        let s = spec();
        let a = l.begin(s).unwrap();
        assert!(
            l.arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000))
                .is_err()
        );
        l.ready(a, s.expected, 960000, 2048, false).unwrap();
        assert_eq!(l.state(), PreparedState::Ready);
        let p = l
            .arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000))
            .unwrap();
        assert_eq!(l.counters().committed, 0);
        l.committed(p, s.expected).unwrap();
        assert_eq!(
            l.committed(p, s.expected),
            Err(PreparationError::AlreadyCommitted)
        );
        assert_eq!(l.counters().committed, 1);
    }
    #[test]
    fn ten_thousand_stale_grants_cannot_change_the_latest_pair() {
        let mut l = PreparedLifecycle::default();
        let s = spec();
        let a = l.begin(s).unwrap();
        l.ready(a, s.expected, 960000, 2048, false).unwrap();
        let p = l
            .arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000))
            .unwrap();
        let current = l.begin(s).unwrap();
        for _ in 0..10000 {
            assert_eq!(
                l.check_commit(p, s.expected),
                Err(PreparationError::StalePreparation)
            );
        }
        assert_eq!(l.current(), Some(current));
        assert_eq!(l.counters().committed, 0);
    }
    #[test]
    fn no_fuzzy_continuation_no_incomplete_pcm_and_no_nonexact_commit() {
        let mut l = PreparedLifecycle::default();
        let mut s = spec();
        s.target.canonical = [8; 16];
        assert_eq!(l.begin(s), Err(PreparationError::RecordingMismatch));
        s = spec();
        s.target.representation = [8; 32];
        assert_eq!(l.begin(s), Err(PreparationError::RepresentationMismatch));
        s = spec();
        s.alignment = AlignmentConfidence::Approximate;
        let a = l.begin(s).unwrap();
        assert_eq!(
            l.ready(a, s.expected, 960000, 2047, false),
            Err(PreparationError::InsufficientPcm)
        );
        l.ready(a, s.expected, 960000, 23, true).unwrap();
        assert_eq!(
            l.arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000)),
            Err(PreparationError::AlignmentNotCertified)
        );
    }
    #[test]
    fn active_generation_epoch_revision_queue_and_source_are_independent_guards() {
        let s = spec();
        for field in 0..5 {
            let mut l = PreparedLifecycle::default();
            let a = l.begin(s).unwrap();
            let mut changed = s.expected;
            match field {
                0 => changed.generation = changed.generation.checked_next().unwrap(),
                1 => changed.media_epoch = changed.media_epoch.checked_next().unwrap(),
                2 => changed.source_revision += 1,
                3 => changed.identity.queue_entry = [8; 16],
                _ => changed.identity.selected = [8; 32],
            }
            assert_eq!(
                l.ready(a, changed, 960000, 2048, false),
                Err(PreparationError::StalePreparation)
            );
            assert_eq!(l.state(), PreparedState::Preparing);
        }
    }
    #[test]
    fn successor_is_explicit_and_has_its_own_origin_and_terminal_boundary() {
        let mut l = PreparedLifecycle::default();
        let mut s = spec();
        s.target.canonical = [9; 16];
        s.target.queue_entry = [8; 16];
        s.target.representation = [7; 32];
        s.semantics = PreparationTarget::Successor;
        let a = l.begin(s).unwrap();
        assert_eq!(
            l.ready(a, s.expected, 1, 2048, false),
            Err(PreparationError::TimelineMismatch)
        );
        l.ready(a, s.expected, 0, 1, true).unwrap();
        assert_eq!(
            l.arm(a, s.expected, HandoffBoundary::CanonicalFrame(960000)),
            Err(PreparationError::BoundaryMismatch)
        );
        l.arm(a, s.expected, HandoffBoundary::ActiveTerminal)
            .unwrap();
        l.cancel();
        assert_eq!(l.state(), PreparedState::Cancelled);
    }
}
