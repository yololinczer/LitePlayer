//! Non-RT successor grant. The product owns traversal; this ledger owns revocation.
#![forbid(unsafe_code)]
use crate::prepared::{HandoffPlan, PreparationAuthority, PreparationError, PreparationTarget};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SuccessorState {
    Granted,
    Revoking,
    Revoked,
    Committed,
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::prepared::*;
    use liteplayer_core::{MediaTimelineEpoch, PlaybackGeneration};

    fn plan(lifecycle: &mut PreparedLifecycle) -> HandoffPlan {
        let identity = SourceIdentity {
            canonical: [1; 16],
            queue_entry: [2; 16],
            selected: [3; 32],
            representation: [4; 32],
        };
        let spec = PreparationSpec {
            expected: ActiveAuthority {
                generation: PlaybackGeneration::FIRST,
                media_epoch: MediaTimelineEpoch::FIRST,
                source_revision: 1,
                identity,
            },
            target: SourceIdentity {
                queue_entry: [5; 16],
                ..identity
            },
            semantics: PreparationTarget::Successor,
            alignment: AlignmentConfidence::ExactTimeline,
            prefill_frames: 2048,
        };
        let a = lifecycle.begin(spec).unwrap();
        lifecycle.ready(a, spec.expected, 0, 2048, false).unwrap();
        lifecycle
            .arm(a, spec.expected, HandoffBoundary::ActiveTerminal)
            .unwrap()
    }
    #[test]
    fn revoke_is_effective_only_after_owner_selector_barrier_and_never_reusable() {
        let p = plan(&mut PreparedLifecycle::default());
        let mut ledger = SuccessorLedger::default();
        assert!(ledger.validate(p).is_err());
        ledger.grant(1, p.prepared).unwrap();
        ledger.arm(p).unwrap();
        assert_eq!(ledger.revoke(1), Ok(SuccessorState::Revoking));
        assert!(ledger.validate(p).is_err());
        ledger.revoked();
        for _ in 0..10000 {
            assert!(
                ledger
                    .committed(p, PlaybackGeneration::FIRST.checked_next().unwrap())
                    .is_err()
            );
            assert!(ledger.grant(1, p.prepared).is_err());
        }
        assert_eq!(ledger.fact().unwrap().state, SuccessorState::Revoked);
    }
    #[test]
    fn commit_wins_is_immutable_and_revoke_cannot_resurrect_the_old_source() {
        let p = plan(&mut PreparedLifecycle::default());
        let mut ledger = SuccessorLedger::default();
        ledger.grant(7, p.prepared).unwrap();
        ledger.arm(p).unwrap();
        ledger
            .committed(p, PlaybackGeneration::FIRST.checked_next().unwrap())
            .unwrap();
        let fact = ledger.fact().unwrap();
        assert_eq!(ledger.revoke(7), Ok(SuccessorState::Committed));
        ledger.revoked();
        assert_eq!(ledger.fact(), Some(fact));
    }
    #[test]
    fn three_thousand_supersessions_reject_old_grants_plans_and_revoke_tokens() {
        let mut lifecycle = PreparedLifecycle::default();
        let mut ledger = SuccessorLedger::default();
        for cycle in 1..=3000 {
            let id = cycle * 2;
            let p = plan(&mut lifecycle);
            ledger.grant(id, p.prepared).unwrap();
            ledger.arm(p).unwrap();
            ledger.revoke(id).unwrap();
            ledger.revoked();
            let new = plan(&mut lifecycle);
            ledger.grant(id + 1, new.prepared).unwrap();
            assert!(ledger.validate(p).is_err());
            assert!(ledger.revoke(id).is_err());
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SuccessorFact {
    pub authority_id: u64,
    pub prepared: PreparationAuthority,
    pub plan_id: Option<u64>,
    pub state: SuccessorState,
    pub new_generation: Option<liteplayer_core::PlaybackGeneration>,
}

#[derive(Default)]
pub struct SuccessorLedger {
    high_watermark: u64,
    fact: Option<SuccessorFact>,
}

impl SuccessorLedger {
    pub fn fact(&self) -> Option<SuccessorFact> {
        self.fact
    }
    pub fn check_new(&self, id: u64) -> Result<(), PreparationError> {
        if id == 0 || id <= self.high_watermark {
            return Err(PreparationError::StalePreparation);
        }
        Ok(())
    }
    pub fn grant(
        &mut self,
        id: u64,
        prepared: PreparationAuthority,
    ) -> Result<(), PreparationError> {
        self.check_new(id)?;
        if prepared.spec.semantics != PreparationTarget::Successor {
            return Err(PreparationError::BoundaryMismatch);
        }
        self.high_watermark = id;
        self.fact = Some(SuccessorFact {
            authority_id: id,
            prepared,
            plan_id: None,
            state: SuccessorState::Granted,
            new_generation: None,
        });
        Ok(())
    }
    pub fn arm(&mut self, plan: HandoffPlan) -> Result<(), PreparationError> {
        self.validate(plan)?;
        if let Some(f) = &mut self.fact {
            f.plan_id = Some(plan.id.get());
        }
        Ok(())
    }
    pub fn validate(&self, plan: HandoffPlan) -> Result<(), PreparationError> {
        if plan.prepared.spec.semantics == PreparationTarget::Successor
            && self.fact.is_none_or(|f| f.prepared != plan.prepared)
        {
            return Err(PreparationError::StalePreparation);
        }
        if let Some(f) = self.fact {
            // A completed old grant does not govern a later explicit continuation.
            if f.prepared != plan.prepared {
                if matches!(f.state, SuccessorState::Granted | SuccessorState::Revoking) {
                    return Err(PreparationError::StalePreparation);
                }
                return Ok(());
            }
            if f.state != SuccessorState::Granted || f.plan_id.is_some_and(|id| id != plan.id.get())
            {
                return Err(PreparationError::StalePlan);
            }
        }
        Ok(())
    }
    pub fn revoke(&mut self, id: u64) -> Result<SuccessorState, PreparationError> {
        let f = self
            .fact
            .as_mut()
            .filter(|f| f.authority_id == id)
            .ok_or(PreparationError::StalePreparation)?;
        if f.state == SuccessorState::Granted {
            f.state = SuccessorState::Revoking;
        }
        Ok(f.state)
    }
    pub fn cancel(&mut self) {
        if let Some(f) = &mut self.fact
            && f.state == SuccessorState::Granted
        {
            f.state = SuccessorState::Revoking;
        }
    }
    /// Owner must first remove the selector's candidate, or close the output.
    pub fn revoked(&mut self) {
        if let Some(f) = &mut self.fact
            && f.state == SuccessorState::Revoking
        {
            f.state = SuccessorState::Revoked;
        }
    }
    pub fn committed(
        &mut self,
        plan: HandoffPlan,
        generation: liteplayer_core::PlaybackGeneration,
    ) -> Result<(), PreparationError> {
        self.validate(plan)?;
        if let Some(f) = &mut self.fact
            && f.prepared == plan.prepared
        {
            f.plan_id = Some(plan.id.get());
            f.new_generation = Some(generation);
            f.state = SuccessorState::Committed;
        }
        Ok(())
    }
}
