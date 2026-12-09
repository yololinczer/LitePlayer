#![forbid(unsafe_code)]
use liteplayer_audio::{
    ConsumptionDelta, OutputConsumptionModel, OutputFill, OutputModelError, OutputSubmission,
};

/// Test-only backend. Acceptance and NEW confirmed-consumption deltas are separate.
#[derive(Default)]
pub struct FakeAudioOutput {
    accepted: u64,
    confirmed: u64,
}
impl FakeAudioOutput {
    pub fn accept(
        &mut self,
        model: &mut OutputConsumptionModel,
        fill: OutputFill,
        frames: u64,
    ) -> Result<(), OutputModelError> {
        let sub = OutputSubmission::from_accepted_fill(fill, frames)?;
        // A single-owner adapter checks bookkeeping headroom before acceptance.
        let state = model.snapshot();
        if frames != 0 && state.pending_submissions == state.ledger_capacity {
            return Err(OutputModelError::PendingLedgerFull);
        }
        state
            .submitted_frames_total
            .checked_add(frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        self.accepted = self
            .accepted
            .checked_add(frames)
            .ok_or(OutputModelError::CounterOverflow)?;
        // The fake backend has now accepted this prefix; recording is distinct
        // from acceptance and still establishes no consumption evidence.
        model
            .record_submission(sub)
            .expect("single-owner preflight completed");
        Ok(())
    }
    pub fn delay(&self, model: &OutputConsumptionModel) {
        let snapshot = model.snapshot();
        assert_eq!(snapshot.submitted_frames_total, self.accepted);
        assert_eq!(snapshot.consumed_frames_total, self.confirmed);
    }
    pub fn confirm(&mut self, model: &mut OutputConsumptionModel, frames: u64) -> ConsumptionDelta {
        // Explicit test fact exists before the model receives its NEW delta.
        self.confirmed = self.confirmed.checked_add(frames).unwrap();
        assert!(self.confirmed <= self.accepted);
        let delta = model.confirm_consumed(frames).unwrap();
        self.delay(model);
        delta
    }
}
