//! Fixed-size preparation facts, independent of the active snapshot projection.
use liteplayer_engine::prepared::{
    ActiveAuthority, PreparationCounters, PreparationError, PreparedState,
};
#[derive(Clone, Copy, Debug, Default)]
pub struct PreparedSnapshot {
    pub successor: Option<liteplayer_engine::successor::SuccessorFact>,
    pub alignment_live_jobs: usize,
    pub alignment_peak_jobs: usize,
    pub alignment_jobs: u64,
    pub alignment_budget: u64,
    pub alignment: Option<crate::alignment::AlignmentResult>,
    pub state: PreparedState,
    pub hard_estimate: u64,
    pub opaque_allowance: u64,
    pub predicted_cre: u64,
    pub preparation_budget: u64,
    pub inspection_bytes: u64,
    pub inspection_atoms: usize,
    pub inspectors: usize,
    pub candidate_input_opens: u64,
    pub active: Option<ActiveAuthority>,
    pub source_id: Option<u64>,
    pub request_id: Option<u64>,
    pub plan_id: Option<u64>,
    pub revision: u64,
    pub queued_frames: usize,
    pub capacity_frames: usize,
    pub media_actors: usize,
    pub commit_requested: bool,
    pub failure: Option<PreparationError>,
    pub counters: PreparationCounters,
    /// request→constructed, target→landed, request→ready, commit→accepted.
    pub timings_ns: [u64; 4],
    pub committed_generation: Option<liteplayer_core::PlaybackGeneration>,
    pub committed_epoch: Option<liteplayer_core::MediaTimelineEpoch>,
}
