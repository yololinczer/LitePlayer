//! Internal prepared-playback bridge: fixed identities and facts, never PCM.
use super::*;
use liteplayer_runtime::{
    ActiveAuthority, AlignmentConfidence, PreparationError, PreparationSpec, PreparationTarget,
    PreparedState, SourceIdentity,
};
#[pyclass(frozen, get_all, module = "liteplayer_native")]
#[derive(Clone)]
pub struct SuccessorSnapshot {
    authority_id: u64,
    state: &'static str,
    prepared_source_id: u64,
    handoff_plan_id: Option<u64>,
    from_queue_entry_id: Vec<u8>,
    to_queue_entry_id: Vec<u8>,
    old_generation: u64,
    old_media_epoch: u64,
    old_source_revision: u64,
    new_generation: Option<u64>,
}
impl From<liteplayer_runtime::SuccessorFact> for SuccessorSnapshot {
    fn from(f: liteplayer_runtime::SuccessorFact) -> Self {
        use liteplayer_runtime::SuccessorState;
        Self {
            authority_id: f.authority_id,
            state: match f.state {
                SuccessorState::Granted => "Granted",
                SuccessorState::Revoking => "Revoking",
                SuccessorState::Revoked => "Revoked",
                SuccessorState::Committed => "Committed",
            },
            prepared_source_id: f.prepared.id.get(),
            handoff_plan_id: f.plan_id,
            from_queue_entry_id: f.prepared.spec.expected.identity.queue_entry.to_vec(),
            to_queue_entry_id: f.prepared.spec.target.queue_entry.to_vec(),
            old_generation: f.prepared.spec.expected.generation.get(),
            old_media_epoch: f.prepared.spec.expected.media_epoch.get(),
            old_source_revision: f.prepared.spec.expected.source_revision,
            new_generation: f.new_generation.map(|g| g.get()),
        }
    }
}
pub(crate) fn error_name(e: PreparationError) -> &'static str {
    match e {
        PreparationError::PreparedResourceBudgetExceeded => "PreparedResourceBudgetExceeded",
        PreparationError::PreparedLayoutUnsupported => "PreparedLayoutUnsupported",
        PreparationError::PreparedRuntimeProfileUncertified => "PreparedRuntimeProfileUncertified",
        PreparationError::PreparedMetadataIdentityUnavailable => {
            "PreparedMetadataIdentityUnavailable"
        }
        PreparationError::PreparedMetadataChanged => "PreparedMetadataChanged",
        PreparationError::PreparedInspectionFailed => "PreparedInspectionFailed",
        PreparationError::PreparedAdmissionCancelled => "PreparedAdmissionCancelled",
        PreparationError::InvalidIdentity => "PreparedInvalidIdentity",
        PreparationError::RecordingMismatch => "PreparedRecordingMismatch",
        PreparationError::RepresentationMismatch => "PreparedRepresentationMismatch",
        PreparationError::QueueEntryMismatch => "PreparedQueueEntryMismatch",
        PreparationError::AlignmentNotCertified => "PreparedAlignmentNotCertified",
        PreparationError::InvalidPrefill => "PreparedInvalidPrefill",
        PreparationError::StalePreparation => "StalePreparedSource",
        PreparationError::NotReady => "PreparedNotReady",
        PreparationError::StalePlan => "StaleHandoffPlan",
        PreparationError::AlreadyCommitted => "HandoffAlreadyCommitted",
        PreparationError::BoundaryMismatch => "HandoffBoundaryMismatch",
        PreparationError::InsufficientPcm => "PreparedInsufficientPcm",
        PreparationError::TimelineMismatch => "PreparedTimelineMismatch",
        PreparationError::CounterExhausted => "PreparedCounterExhausted",
        PreparationError::NotActive => "PreparedNoActiveSource",
        PreparationError::SourceFailed => "PreparationFailed",
        PreparationError::Timeout => "PreparationTimeout",
        PreparationError::RefreshRequired => "PreparedRefreshRequired",
        PreparationError::InvalidSource => "PreparedInvalidSource",
    }
}
pub(crate) fn identity(
    canonical: Vec<u8>,
    queue_entry: Vec<u8>,
    selected: Vec<u8>,
    representation: Vec<u8>,
) -> PyResult<SourceIdentity> {
    let bad = || {
        PyValueError::new_err(
            "Expected16-byte canonical/queue UUIDs and32-byte selected/representation identities",
        )
    };
    let result = SourceIdentity {
        canonical: canonical.try_into().map_err(|_| bad())?,
        queue_entry: queue_entry.try_into().map_err(|_| bad())?,
        selected: selected.try_into().map_err(|_| bad())?,
        representation: representation.try_into().map_err(|_| bad())?,
    };
    if !result.valid() {
        return Err(bad());
    }
    Ok(result)
}
#[pyclass(frozen, module = "liteplayer_native")]
#[derive(Clone)]
pub struct HandoffAuthority {
    pub(crate) value: ActiveAuthority,
}
#[pymethods]
impl HandoffAuthority {
    #[getter]
    fn generation(&self) -> u64 {
        self.value.generation.get()
    }
    #[getter]
    fn media_epoch(&self) -> u64 {
        self.value.media_epoch.get()
    }
    #[getter]
    fn source_revision(&self) -> u64 {
        self.value.source_revision
    }
    #[getter]
    fn canonical_id(&self) -> Vec<u8> {
        self.value.identity.canonical.to_vec()
    }
    #[getter]
    fn queue_entry_id(&self) -> Vec<u8> {
        self.value.identity.queue_entry.to_vec()
    }
    #[getter]
    fn selected_source(&self) -> Vec<u8> {
        self.value.identity.selected.to_vec()
    }
    #[getter]
    fn representation(&self) -> Vec<u8> {
        self.value.identity.representation.to_vec()
    }
}
#[pyclass(frozen, module = "liteplayer_native")]
pub struct PreparationRequest {
    pub(crate) spec: PreparationSpec,
    pub(crate) successor_authority_id: Option<u64>,
}
#[pymethods]
impl PreparationRequest {
    #[new]
    #[pyo3(signature=(expected,canonical_id,queue_entry_id,selected_source,representation,mode,target_frame=0,alignment="exact",prefill_frames=2048,successor_authority_id=None))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        expected: &HandoffAuthority,
        canonical_id: Vec<u8>,
        queue_entry_id: Vec<u8>,
        selected_source: Vec<u8>,
        representation: Vec<u8>,
        mode: &str,
        target_frame: u64,
        alignment: &str,
        prefill_frames: u32,
        successor_authority_id: Option<u64>,
    ) -> PyResult<Self> {
        let target = identity(
            canonical_id,
            queue_entry_id,
            selected_source,
            representation,
        )?;
        let semantics = match mode {
            "continuation" => PreparationTarget::Continuation {
                canonical_frame: target_frame,
            },
            "successor" if target_frame == 0 => PreparationTarget::Successor,
            _ => {
                return Err(PyValueError::new_err(
                    "Explicit continuation/successor mode required; successor origin is zero",
                ));
            }
        };
        let alignment = match alignment {
            "exact" => AlignmentConfidence::ExactTimeline,
            "high" => AlignmentConfidence::HighConfidence,
            "approximate" => AlignmentConfidence::Approximate,
            "unsafe" => AlignmentConfidence::Unsafe,
            _ => return Err(PyValueError::new_err("UnknownSourceAlignment")),
        };
        if successor_authority_id.is_some_and(|id| id == 0)
            || (successor_authority_id.is_some() && semantics != PreparationTarget::Successor)
        {
            return Err(PyValueError::new_err("InvalidSuccessorAuthority"));
        }
        Ok(Self {
            successor_authority_id,
            spec: PreparationSpec {
                expected: expected.value,
                target,
                semantics,
                alignment,
                prefill_frames,
            },
        })
    }
}
#[pyclass(frozen, get_all, module = "liteplayer_native")]
#[derive(Clone)]
pub struct PreparationSnapshot {
    successor: Option<SuccessorSnapshot>,
    alignment_live_jobs: usize,
    alignment_peak_jobs: usize,
    alignment_jobs: u64,
    alignment_budget: u64,
    signal_alignment_certified: bool,
    signal_alignment_offset: Option<i32>,
    signal_alignment_confidence: Option<f64>,
    signal_alignment_ambiguity: Option<f64>,
    signal_alignment_energy: Option<f64>,
    signal_alignment_revision: Option<u32>,
    hard_estimate: u64,
    opaque_allowance: u64,
    predicted_cre: u64,
    preparation_budget: u64,
    inspection_bytes: u64,
    inspection_atoms: usize,
    inspectors: usize,
    candidate_input_opens: u64,
    state: &'static str,
    active: Option<HandoffAuthority>,
    source_id: Option<u64>,
    request_id: Option<u64>,
    plan_id: Option<u64>,
    revision: u64,
    queued_frames: usize,
    capacity_frames: usize,
    media_actors: usize,
    commit_requested: bool,
    failure: Option<&'static str>,
    prepares: u64,
    ready: u64,
    failures: u64,
    cancels: u64,
    armed: u64,
    committed: u64,
    rejected: u64,
    stale: u64,
    retirements: u64,
    constructed_ns: u64,
    alignment_ns: u64,
    ready_ns: u64,
    commit_ns: u64,
    committed_generation: Option<u64>,
    committed_epoch: Option<u64>,
}
impl From<liteplayer_runtime::PreparedSnapshot> for PreparationSnapshot {
    fn from(s: liteplayer_runtime::PreparedSnapshot) -> Self {
        let state = match s.state {
            PreparedState::Empty => "Empty",
            PreparedState::Inspecting => "Inspecting",
            PreparedState::Admitted => "Admitted",
            PreparedState::Rejected => "Rejected",
            PreparedState::Preparing => "Preparing",
            PreparedState::Ready => "Ready",
            PreparedState::Armed => "Armed",
            PreparedState::Committed => "Committed",
            PreparedState::Cancelled => "Cancelled",
            PreparedState::Failed => "Failed",
        };
        Self {
            successor: s.successor.map(SuccessorSnapshot::from),
            alignment_live_jobs: s.alignment_live_jobs,
            alignment_peak_jobs: s.alignment_peak_jobs,
            alignment_jobs: s.alignment_jobs,
            alignment_budget: s.alignment_budget,
            signal_alignment_certified: s.alignment.is_some_and(|r| r.certified),
            signal_alignment_offset: s.alignment.map(|r| r.offset_samples),
            signal_alignment_confidence: s.alignment.map(|r| r.confidence),
            signal_alignment_ambiguity: s.alignment.map(|r| r.ambiguity),
            signal_alignment_energy: s.alignment.map(|r| r.energy),
            signal_alignment_revision: s.alignment.map(|r| r.revision),
            state,
            hard_estimate: s.hard_estimate,
            opaque_allowance: s.opaque_allowance,
            predicted_cre: s.predicted_cre,
            preparation_budget: s.preparation_budget,
            inspection_bytes: s.inspection_bytes,
            inspection_atoms: s.inspection_atoms,
            inspectors: s.inspectors,
            candidate_input_opens: s.candidate_input_opens,
            active: s.active.map(|value| HandoffAuthority { value }),
            source_id: s.source_id,
            request_id: s.request_id,
            plan_id: s.plan_id,
            revision: s.revision,
            queued_frames: s.queued_frames,
            capacity_frames: s.capacity_frames,
            media_actors: s.media_actors,
            commit_requested: s.commit_requested,
            failure: s.failure.map(error_name),
            prepares: s.counters.requests,
            ready: s.counters.ready,
            failures: s.counters.failures,
            cancels: s.counters.cancels,
            armed: s.counters.armed,
            committed: s.counters.committed,
            rejected: s.counters.rejected,
            stale: s.counters.stale,
            retirements: s.counters.retirements,
            constructed_ns: s.timings_ns[0],
            alignment_ns: s.timings_ns[1],
            ready_ns: s.timings_ns[2],
            commit_ns: s.timings_ns[3],
            committed_generation: s.committed_generation.map(|g| g.get()),
            committed_epoch: s.committed_epoch.map(|e| e.get()),
        }
    }
}
