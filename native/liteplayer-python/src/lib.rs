//! Python owns one join owner and caller-owned receipts. Native threads never hold
//! Python objects. Import is passive; PCM and callbacks are absent from this API.
#![forbid(unsafe_code)]
use liteplayer_core::{
    DurationKnowledge, MediaDuration, MediaPosition, PlaybackState, SourceTimeBase, SourceTimestamp,
};
use liteplayer_ffmpeg::SeekMapping;
use liteplayer_runtime::{
    ExecutionState, PlaybackHandle, PlaybackRuntime, Receipt, RuntimeCommand, RuntimeError,
    Snapshot, SourceSpec,
};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
};
use std::{
    path::PathBuf,
    sync::{
        Mutex,
        atomic::{AtomicBool, AtomicU8, Ordering},
    },
};

mod prepared;
mod remote;
mod route;
mod server_loss;

pub const ENGINE_GENERATION: &str = "audio-engine-v2";

/// Read-only preparation result. It grants no Seek authority and creates no host.
#[pyclass(frozen, get_all)]
pub struct NativeLocalCapability {
    can_play: bool,
    reason: String,
    sample_rate: Option<u32>,
    channels: Option<u32>,
    playable_samples: Option<u64>,
}
fn inspect_source(path: &std::path::Path) -> NativeLocalCapability {
    use liteplayer_ffmpeg::{AudioDecoder, InputContext, TimeBase};
    let mut result = NativeLocalCapability {
        can_play: false,
        reason: "InvalidSource".into(),
        sample_rate: None,
        channels: None,
        playable_samples: None,
    };
    let Ok(input) = InputContext::open_local(path) else {
        return result;
    };
    let Ok(index) = input.select_audio() else {
        return result;
    };
    let stream = &input.media_info().streams[index.as_usize()];
    result.reason = "UnsupportedNativeScope".into();
    if stream.codec_name == "aac" && stream.codec_profile < 0 {
        result.reason = "InvalidSource".into();
        return result;
    }
    if !input
        .media_info()
        .container_name
        .split(',')
        .any(|s| s == "mov")
        || stream.codec_name != "aac"
        || stream.codec_profile != 1
    {
        return result;
    }
    let Ok(decoder) = AudioDecoder::from_stream(&input, index) else {
        result.reason = "InvalidSource".into();
        return result;
    };
    result.sample_rate = decoder.info().sample_rate;
    result.channels = decoder.info().channels;
    let Some(rate @ (44100 | 48000)) = result.sample_rate else {
        return result;
    };
    if result.channels != Some(2) || decoder.info().profile != Some(1) {
        return result;
    }
    result.reason = "UncertifiedTimeline".into();
    if !input.media_info().seekable
        || stream.start_time.is_none()
        || stream.time_base
            != Some(TimeBase {
                numerator: 1,
                denominator: rate as i32,
            })
        || stream.initial_padding < 0
        || stream.trailing_padding != 0
    {
        return result;
    }
    result.playable_samples = stream.duration.and_then(|n| u64::try_from(n).ok());
    let Some(samples) = result.playable_samples.filter(|n| *n > 0) else {
        return result;
    };
    if rate == 44100 && samples <= 21 {
        result.reason = "NoPlayableOutput".into();
        return result;
    }
    result.can_play = true;
    result.reason = "CertifiedLocalAac".into();
    result
}
#[pyfunction]
fn inspect_local(py: Python<'_>, path: PathBuf) -> PyResult<NativeLocalCapability> {
    py.detach(move || std::panic::catch_unwind(|| inspect_source(&path)))
        .map_err(|_| PyRuntimeError::new_err("NativeProbeFailed"))
}
#[pyfunction]
fn headers_match_runtime() -> bool {
    liteplayer_ffmpeg::header_versions() == liteplayer_ffmpeg::linked_versions()
}
// PipeWire's module-rt can unload libdbus without clearing its process-global
// caches. Production may reserve its native host once, never recreate it after
// final shutdown or a failed construction. Tracks/backends reuse the live host.
struct HostLifetime(AtomicU8);
impl HostLifetime {
    const fn new() -> Self {
        Self(AtomicU8::new(0))
    }
    fn acquire(&self) -> Result<HostPermit<'_>, &'static str> {
        match self
            .0
            .compare_exchange(0, 1, Ordering::AcqRel, Ordering::Acquire)
        {
            Ok(_) => Ok(HostPermit(self)),
            Err(1) => Err("NativeRuntimeAlreadyActive"),
            Err(_) => Err("NativeRuntimeRestartUnsupported"),
        }
    }
}
struct HostPermit<'a>(&'a HostLifetime);
impl HostPermit<'_> {
    fn retire(&self) {
        self.0.0.store(2, Ordering::Release);
    }
}
impl Drop for HostPermit<'_> {
    fn drop(&mut self) {
        self.retire();
    }
}
static HOST: HostLifetime = HostLifetime::new();

// One command/owner entry boundary: unexpected native panics become typed
// BackendFailure instead of PyO3 PanicException escaping a Qt worker callback.
fn native_call<T>(f: impl FnOnce() -> Result<T, RuntimeError>) -> Result<T, RuntimeError> {
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(f))
        .unwrap_or(Err(RuntimeError::ControlPanic))
}

fn error_code(e: RuntimeError) -> &'static str {
    match e {
        RuntimeError::Native(liteplayer_runtime::OutputError::PipeWireServerLost { .. })
        | RuntimeError::NativePauseFailed(liteplayer_runtime::OutputError::PipeWireServerLost {
            ..
        })
        | RuntimeError::NativeResumeFailed(liteplayer_runtime::OutputError::PipeWireServerLost {
            ..
        })
        | RuntimeError::NativeVolumeFailed(liteplayer_runtime::OutputError::PipeWireServerLost {
            ..
        }) => "PipeWireServerLost",
        RuntimeError::RouteBusy => "RouteBusy",
        RuntimeError::RouteRejected => "OutputRouteRejected",
        RuntimeError::StaleOutputRoute => "StaleOutputRoute",
        RuntimeError::OutputLost => "ActiveOutputLost",
        RuntimeError::Preparation(e) => prepared::error_name(e),
        RuntimeError::StaleRefreshResult => "StaleRefreshResult",
        RuntimeError::Refresh(reason) => match reason {
            liteplayer_runtime::RefreshFailure::Authorization => "RefreshAuthorizationFailed",
            liteplayer_runtime::RefreshFailure::ProviderUnavailable => "RefreshProviderUnavailable",
            liteplayer_runtime::RefreshFailure::NoSource => "RefreshNoSource",
            liteplayer_runtime::RefreshFailure::SameSourceUnavailable => {
                "RefreshSameSourceUnavailable"
            }
            liteplayer_runtime::RefreshFailure::MalformedCandidate => "RefreshMalformedCandidate",
            liteplayer_runtime::RefreshFailure::Timeout => "RefreshTimeout",
            liteplayer_runtime::RefreshFailure::Cancelled => "RefreshCancelled",
            liteplayer_runtime::RefreshFailure::SourceMismatch => "RefreshSourceMismatch",
            liteplayer_runtime::RefreshFailure::RepresentationMismatch => {
                "RefreshRepresentationMismatch"
            }
            liteplayer_runtime::RefreshFailure::PreparationFailed => "RefreshPreparationFailed",
            liteplayer_runtime::RefreshFailure::BudgetExhausted => "RefreshBudgetExhausted",
        },
        RuntimeError::QueueFull => "QueueFull",
        RuntimeError::VolumeOutOfRange => "VolumeOutOfRange",
        RuntimeError::NativeVolumeFailed(_) => "NativeVolumeFailed",
        RuntimeError::Closed | RuntimeError::Shutdown => "RuntimeClosed",
        RuntimeError::InvalidSource => "InvalidSource",
        RuntimeError::InvalidPlaybackState => "InvalidPlaybackState",
        RuntimeError::TerminalCompletionCommitted => "TerminalCompletionCommitted",
        RuntimeError::SeekMappingUnavailable => "SeekMappingUnavailable",
        RuntimeError::SeekOutputUnrealizable => "SeekOutputUnrealizable",
        RuntimeError::SeekTargetOutOfRange | RuntimeError::SeekArithmeticOverflow => {
            "SeekTargetOutOfRange"
        }
        RuntimeError::SeekFailed => "NativeSeekFailed",
        RuntimeError::Superseded => "Superseded",
        RuntimeError::NoPlayableAudio => "UnsupportedSource",
        RuntimeError::WorkerFailed
        | RuntimeError::LocalSource(_)
        | RuntimeError::RemoteSource(_)
        | RuntimeError::RemoteSeekUnsupported
        | RuntimeError::RemoteExtentRequired
        | RuntimeError::RemoteSeekCostExceeded
        | RuntimeError::MediaPanic
        | RuntimeError::ControlPanic
        | RuntimeError::Native(_)
        | RuntimeError::Spawn
        | RuntimeError::Protocol
        | RuntimeError::NativePauseFailed(_)
        | RuntimeError::NativeResumeFailed(_) => "BackendFailure",
    }
}
fn state_name(s: PlaybackState) -> &'static str {
    match s {
        PlaybackState::Closed => "Closed",
        PlaybackState::Opening => "Opening",
        PlaybackState::Ready => "Ready",
        PlaybackState::Playing => "Playing",
        PlaybackState::Paused => "Paused",
        PlaybackState::Seeking => "Seeking",
        PlaybackState::Ended => "Ended",
        PlaybackState::Failed => "Failed",
        PlaybackState::ShuttingDown => "ShuttingDown",
        PlaybackState::Shutdown => "Shutdown",
    }
}
fn execution_name(s: ExecutionState) -> &'static str {
    match s {
        ExecutionState::Inactive => "Inactive",
        ExecutionState::Startup => "Startup",
        ExecutionState::Running => "Running",
        ExecutionState::Pausing => "Pausing",
        ExecutionState::Paused => "Paused",
        ExecutionState::Resuming => "Resuming",
        ExecutionState::Seeking => "Seeking",
        ExecutionState::Rebuffering => "Rebuffering",
        ExecutionState::RefreshingSource => "RefreshingSource",
        ExecutionState::OutputLost => "OutputLost",
    }
}
/// Opaque authority carries no transport URL or credentials.
#[pyclass(frozen, module = "liteplayer_native")]
#[derive(Clone)]
pub struct SourceRefreshRequest(liteplayer_runtime::RefreshRequest);
#[pymethods]
impl SourceRefreshRequest {
    #[getter]
    fn request_id(&self) -> u64 {
        self.0.id
    }
    #[getter]
    fn generation(&self) -> u64 {
        self.0.generation.get()
    }
    #[getter]
    fn source_revision(&self) -> u64 {
        self.0.revision
    }
    #[getter]
    fn source_key(&self) -> Vec<u8> {
        self.0.source.0.to_vec()
    }
    #[getter]
    fn resume_position_ns(&self) -> u128 {
        self.0.resume.as_nanos()
    }
    #[getter]
    fn reason(&self) -> &'static str {
        match self.0.reason {
            liteplayer_runtime::RefreshReason::Unauthorized => "Unauthorized",
            liteplayer_runtime::RefreshReason::Forbidden => "Forbidden",
            liteplayer_runtime::RefreshReason::UrlExpired => "UrlExpired",
        }
    }
}
fn source_id(bytes: Vec<u8>) -> PyResult<liteplayer_runtime::LogicalSourceId> {
    Ok(liteplayer_runtime::LogicalSourceId(
        bytes
            .try_into()
            .map_err(|_| PyValueError::new_err("InvalidLogicalSourceId"))?,
    ))
}
fn http_request(
    url: &str,
    headers: Vec<(String, String)>,
    ca_pem: Option<Vec<u8>>,
) -> PyResult<liteplayer_http::HttpSourceRequest> {
    let invalid = |_| PyValueError::new_err("InvalidHttpSourceRequest");
    let mut request = liteplayer_http::HttpSourceRequest::new(url)
        .map_err(invalid)?
        .with_headers(&headers)
        .map_err(invalid)?;
    if let Some(pem) = ca_pem {
        request = request.with_trusted_ca_pem(pem).map_err(invalid)?;
    }
    Ok(request)
}
/// Copy-only immutable observations; source identity is the native generation.
/// Software presentation is not a DAC position. Telemetry is aggregate counters.
#[pyclass(frozen, get_all, module = "liteplayer_native")]
#[derive(Clone)]
pub struct PlaybackSnapshot {
    output_route: route::OutputRouteSnapshot,
    preparation: prepared::PreparationSnapshot,
    facts_generation: Option<u64>,
    facts_current: bool,
    observed_source_revision: u64,
    observed_refresh_requests: u64,
    observed_refresh_successes: u64,
    observed_callbacks: u64,
    process_sessions: u64,
    process_outputs: u64,
    process_ended_count: u64,
    process_volume_applications: u64,
    refresh_current_wait_ns: u64,
    refresh_http_headers_ns: u64,
    refresh_prefix_ns: u64,
    refresh_http_ready_ns: u64,
    refresh_probe_ns: u64,
    seek_native_ns: Option<u64>,
    seek_landing_ns: Option<u64>,
    seek_prime_ns: Option<u64>,
    http_requests: u64,
    http_recovery_attempts: u64,
    http_successful_recoveries: u64,
    http_transport_epoch: u64,
    local_io_workers: u32,
    local_buffered_bytes: usize,
    local_prefetched_media_ns: u64,
    local_file_bytes: u64,
    local_delivered_bytes: u64,
    local_read_calls: u64,
    local_read_ns: u64,
    local_max_read_ns: u64,
    local_byte_wait_ns: u64,
    local_generation: u64,
    prepared_local_buffered_bytes: usize,
    prepared_local_prefetched_media_ns: u64,

    input_opens: u64,
    decoder_constructions: u64,
    converter_constructions: u64,
    source_revision: u64,
    refresh_request: Option<SourceRefreshRequest>,
    refresh_requests: u64,
    refresh_successes: u64,
    refresh_failures: u64,
    refresh_stale_replies: u64,
    refresh_breaker_rejects: u64,
    refresh_total_wait_ns: u64,
    refresh_max_wait_ns: u64,
    volume: f32,
    muted: bool,
    applied_volume: Option<f32>,
    applied_muted: Option<bool>,
    volume_applications: u64,
    timeline_confidence: &'static str,
    state: &'static str,
    execution: &'static str,
    rebuffer_count: u64,
    rebuffer_total_ns: u64,
    rebuffer_max_ns: u64,
    generation: Option<u64>,
    media_epoch: Option<u64>,
    native_epoch: Option<u64>,
    source: Option<u64>,
    position_ns: Option<u128>,
    duration_ns: Option<u128>,
    duration_confidence: &'static str,
    can_play: bool,
    can_pause: bool,
    can_seek: bool,
    seek_requested_ns: Option<u128>,
    seek_actual_ns: Option<u128>,
    seek_completed: bool,
    terminal_committed: bool,
    ended_count: u64,
    failure: Option<&'static str>,
    callbacks: u64,
    underruns: u64,
    silent_frames: u64,
    media_frames: u64,
    native_errors: u64,
    ring_frames: usize,
    worker_done: bool,
    output_active: bool,
    #[cfg(feature = "diagnostics")]
    diagnostic_rust_live_bytes: usize,
    #[cfg(feature = "diagnostics")]
    diagnostic_native_owners: [i64; 7],
    #[cfg(feature = "diagnostics")]
    diagnostic_callback: [u64; 4],
}
impl From<Snapshot> for PlaybackSnapshot {
    fn from(mut s: Snapshot) -> Self {
        let observed = s;
        // Raw Rust diagnostics retain their owner. The Python policy projection
        // must never attach retiring-source facts to a newly accepted Open.
        if s.generation.is_some() && !s.facts_current {
            s.capabilities = Default::default();
            s.refresh = Default::default();
            s.http = None;
            s.rebuffer = Default::default();
            s.seek = None;
            s.presentation = None;
            s.media_epoch = None;
            s.output_epoch = None;
            s.output = Default::default();
            s.worker = Default::default();
            s.eof = Default::default();
        }
        let (duration_confidence, duration_ns) = match s.capabilities.duration {
            DurationKnowledge::Unknown => ("Unknown", None),
            DurationKnowledge::Estimated(v) => ("Estimated", Some(v.as_nanos())),
            DurationKnowledge::Exact(v) => ("Exact", Some(v.as_nanos())),
        };
        Self {
            output_route: s.route.into(),
            facts_generation: observed.facts_generation.map(|g| g.get()),
            preparation: observed.prepared.into(),
            facts_current: observed.facts_current,
            observed_source_revision: observed.refresh.revision,
            observed_refresh_requests: observed.refresh.requests,
            observed_refresh_successes: observed.refresh.successes,
            observed_callbacks: observed.output.process_callbacks,
            process_sessions: observed.sessions,
            process_outputs: observed.outputs,
            process_ended_count: observed.eof.ended_count,
            process_volume_applications: observed.volume_applications,
            refresh_current_wait_ns: s.refresh.current_wait_ns,
            refresh_http_headers_ns: s.refresh.http_headers_ns,
            refresh_prefix_ns: s.refresh.prefix_ns,
            refresh_http_ready_ns: s.refresh.http_ready_ns,
            refresh_probe_ns: s.refresh.probe_ns,
            seek_native_ns: s.seek.and_then(|s| s.timings).map(|t| t.apply_to_native_ns),
            seek_landing_ns: s
                .seek
                .and_then(|s| s.timings)
                .map(|t| t.native_to_landing_ns),
            seek_prime_ns: s
                .seek
                .and_then(|s| s.timings)
                .map(|t| t.landing_to_primed_ns),
            http_requests: s.http.map_or(0, |h| h.requests),
            http_recovery_attempts: s.http.map_or(0, |h| h.recovery_attempts),
            http_successful_recoveries: s.http.map_or(0, |h| h.successful_recoveries),
            http_transport_epoch: s.http.map_or(0, |h| h.transport_epoch),
            local_io_workers: s.local_io_workers,
            local_buffered_bytes: s.local.map_or(0, |v| v.buffered_bytes),
            local_prefetched_media_ns: s.local.map_or(0, |v| v.prefetched_media_ns),
            local_file_bytes: s.local.map_or(0, |v| v.file_bytes),
            local_delivered_bytes: s.local.map_or(0, |v| v.delivered_bytes),
            local_read_calls: s.local.map_or(0, |v| v.read_calls),
            local_read_ns: s.local.map_or(0, |v| v.read_ns),
            local_max_read_ns: s.local.map_or(0, |v| v.max_read_ns),
            local_byte_wait_ns: s.local.map_or(0, |v| v.consumer_wait_ns),
            local_generation: s.local.map_or(0, |v| v.generation),
            prepared_local_buffered_bytes: s.prepared_local.map_or(0, |v| v.buffered_bytes),
            prepared_local_prefetched_media_ns: s
                .prepared_local
                .map_or(0, |v| v.prefetched_media_ns),

            input_opens: s.worker.input_opens,
            decoder_constructions: s.worker.decoder_constructions,
            converter_constructions: s.worker.converter_constructions,
            source_revision: s.refresh.revision,
            refresh_request: s.refresh.request.map(SourceRefreshRequest),
            refresh_requests: s.refresh.requests,
            refresh_successes: s.refresh.successes,
            refresh_failures: s.refresh.failures,
            refresh_stale_replies: s.refresh.stale_replies,
            refresh_breaker_rejects: s.refresh.breaker_rejects,
            refresh_total_wait_ns: s.refresh.total_wait_ns,
            refresh_max_wait_ns: s.refresh.max_wait_ns,
            volume: s.volume,
            muted: s.muted,
            applied_volume: s.applied_volume,
            applied_muted: s.applied_muted,
            volume_applications: s.volume_applications,
            timeline_confidence: match s.capabilities.origin {
                liteplayer_runtime::TimelineOriginConfidence::Unavailable => "Unavailable",
                liteplayer_runtime::TimelineOriginConfidence::ObservedFirstPlayableSample => {
                    "Observed"
                }
                liteplayer_runtime::TimelineOriginConfidence::CallerCertified => "CallerCertified",
                liteplayer_runtime::TimelineOriginConfidence::AutomaticVerified => {
                    "AutomaticVerified"
                }
            },
            state: if s.route.lost != 0 || s.route.failed != 0 {
                "OutputLost"
            } else {
                state_name(s.state)
            },
            execution: execution_name(s.execution),
            rebuffer_count: s.rebuffer.count,
            rebuffer_total_ns: s.rebuffer.total_ns,
            rebuffer_max_ns: s.rebuffer.max_ns,
            generation: s.generation.map(|v| v.get()),
            media_epoch: s.media_epoch.map(|v| v.get()),
            native_epoch: s.output_epoch.map(|v| v.get()),
            source: s.generation.map(|v| v.get()),
            position_ns: s.presentation.map(|v| v.media.as_nanos()),
            duration_ns,
            duration_confidence,
            can_play: s.capabilities.can_play,
            can_pause: s.capabilities.can_pause,
            can_seek: s.capabilities.can_seek,
            seek_requested_ns: s.seek.map(|v| v.requested.as_nanos()),
            seek_actual_ns: s.seek.and_then(|v| v.actual).map(|v| v.as_nanos()),
            seek_completed: s.seek.is_some_and(|v| v.completed),
            terminal_committed: s.eof.identity.is_some(),
            ended_count: observed.eof.ended_count,
            failure: s.failure.map(error_code),
            callbacks: s.output.process_callbacks,
            underruns: s.output.underrun_events,
            silent_frames: s.output.silent_frames_filled,
            media_frames: s.output.accepted_media_frames,
            native_errors: s.output.native_errors,
            ring_frames: s.ring_frames,
            worker_done: s.worker_done,
            output_active: s.output_active,
            #[cfg(feature = "diagnostics")]
            diagnostic_rust_live_bytes: s.diagnostic.rust_live_bytes,
            #[cfg(feature = "diagnostics")]
            diagnostic_native_owners: s.diagnostic.owners,
            #[cfg(feature = "diagnostics")]
            diagnostic_callback: s.diagnostic.callback,
        }
    }
}
#[pyclass(frozen, get_all, module = "liteplayer_native")]
#[derive(Clone)]
pub struct CommandResult {
    status: &'static str,
    error_code: Option<&'static str>,
    detail: Option<String>,
    snapshot: Option<PlaybackSnapshot>,
}
impl CommandResult {
    fn from_result(r: Result<Snapshot, RuntimeError>) -> Self {
        match r {
            Ok(s) => Self {
                status: "Applied",
                error_code: None,
                detail: None,
                snapshot: Some(s.into()),
            },
            Err(e) => Self {
                status: "Rejected",
                error_code: Some(error_code(e)),
                detail: Some(e.to_string()),
                snapshot: None,
            },
        }
    }
}
struct Pending {
    receipt: Option<Receipt>,
    result: Option<CommandResult>,
}
/// One receipt owned by its caller. Dropping it never cancels an accepted command.
#[pyclass(frozen, module = "liteplayer_native")]
pub struct CommandReceipt(Mutex<Pending>);
impl CommandReceipt {
    fn new(r: Result<Receipt, RuntimeError>) -> Self {
        let (receipt, result) = match r {
            Ok(r) => (Some(r), None),
            Err(e) => (None, Some(CommandResult::from_result(Err(e)))),
        };
        Self(Mutex::new(Pending { receipt, result }))
    }
}
#[pymethods]
impl CommandReceipt {
    /// None means pending; repeated polls retain the same immutable completion.
    fn poll(&self) -> PyResult<Option<CommandResult>> {
        let mut p = self
            .0
            .lock()
            .map_err(|_| PyRuntimeError::new_err("ReceiptPoisoned"))?;
        if p.result.is_none()
            && let Some(r) = p.receipt.as_ref().and_then(Receipt::try_result)
        {
            p.result = Some(CommandResult::from_result(r));
            p.receipt = None;
        }
        Ok(p.result.clone())
    }
}
/// Explicit caller certification, never inferred from file duration/tags.
/// The caller must prove edit-list/skip-sample/preroll/sample-grid semantics.
#[pyclass(frozen, module = "liteplayer_native")]
pub struct CertifiedTimeline(SeekMapping);
#[pymethods]
impl CertifiedTimeline {
    #[new]
    #[pyo3(signature=(origin_pts, decode_start, sample_rate, preroll_samples, duration_ns=None))]
    fn new(
        origin_pts: i64,
        decode_start: i64,
        sample_rate: u32,
        preroll_samples: u32,
        duration_ns: Option<u128>,
    ) -> PyResult<Self> {
        let invalid = || PyValueError::new_err("InvalidCertifiedTimeline");
        let base = SourceTimeBase::new(1, sample_rate).map_err(|_| invalid())?;
        let origin = SourceTimestamp::new(origin_pts, base);
        let duration = match duration_ns {
            None => DurationKnowledge::Unknown,
            Some(n) => {
                DurationKnowledge::Exact(MediaDuration::from_nanos(n).map_err(|_| invalid())?)
            }
        };
        Ok(Self(
            SeekMapping::certified(origin, decode_start, sample_rate, preroll_samples, duration)
                .map_err(|_| invalid())?,
        ))
    }
}
/// Safe Send/Sync via Mutex of the unique join owner, no unsafe trait assertions.
/// Only constructor/shutdown touch the owner. Commands use the shared safe handle.
#[pyclass(frozen, module = "liteplayer_native")]
pub struct NativePlayer {
    retirement_complete: AtomicBool,
    owner: Mutex<Option<PlaybackRuntime>>,
    handle: PlaybackHandle,
    host: HostPermit<'static>,
    http_observer: Mutex<Option<liteplayer_http::HttpObserver>>,
}
#[pymethods]
impl NativePlayer {
    /// True only after the unique join owner and its native resources retired.
    #[getter]
    fn retirement_complete(&self) -> bool {
        self.retirement_complete.load(Ordering::Acquire)
    }
    #[getter]
    fn first_core_error(&self) -> Option<server_loss::PipeWireCoreError> {
        self.handle.first_core_error().map(Into::into)
    }
    #[getter]
    fn pipewire_server_loss(&self) -> Option<server_loss::PipeWireCoreError> {
        self.handle.pipewire_server_loss().map(Into::into)
    }
    #[new]
    fn new(py: Python<'_>) -> PyResult<Self> {
        let host = HOST.acquire().map_err(PyRuntimeError::new_err)?;
        match py.detach(|| native_call(PlaybackRuntime::new)) {
            Ok(owner) => Ok(Self {
                retirement_complete: AtomicBool::new(false),
                handle: owner.handle(),
                owner: Mutex::new(Some(owner)),
                host,
                http_observer: Mutex::new(None),
            }),
            Err(e) => Err(PyRuntimeError::new_err(format!("{}: {e}", error_code(e)))),
        }
    }
    #[pyo3(signature=(path, timeline=None))]
    fn try_open_local(
        &self,
        py: Python<'_>,
        path: PathBuf,
        timeline: Option<&CertifiedTimeline>,
    ) -> CommandReceipt {
        let source = match timeline {
            Some(t) => SourceSpec::SeekableLocal { path, mapping: t.0 },
            None => SourceSpec::AutomaticLocal(path),
        };
        CommandReceipt::new(
            py.detach(|| native_call(|| self.handle.try_command(RuntimeCommand::Open(source)))),
        )
    }
    fn try_output_routes(&self) -> PyResult<route::OutputInventoryReceipt> {
        self.output_routes()
    }
    fn try_request_output_route(&self, endpoint: &route::OutputEndpoint) -> CommandReceipt {
        self.request_output_route(endpoint)
    }
    fn try_revoke_output_route(&self, authority: &route::OutputRouteAuthority) -> CommandReceipt {
        self.revoke_output_route(authority)
    }
    fn try_set_volume(&self, volume: f32) -> CommandReceipt {
        self.submit(RuntimeCommand::SetVolume { volume })
    }
    #[allow(clippy::too_many_arguments)]
    fn try_bind_handoff_identity(
        &self,
        generation: u64,
        canonical_id: Vec<u8>,
        queue_entry_id: Vec<u8>,
        selected_source: Vec<u8>,
        representation: Vec<u8>,
    ) -> PyResult<CommandReceipt> {
        let generation = liteplayer_core::PlaybackGeneration::new(generation)
            .ok_or_else(|| PyValueError::new_err("InvalidGeneration"))?;
        let identity = prepared::identity(
            canonical_id,
            queue_entry_id,
            selected_source,
            representation,
        )?;
        Ok(self.submit(RuntimeCommand::BindHandoffIdentity {
            generation,
            identity,
        }))
    }
    fn try_prepare_local(
        &self,
        py: Python<'_>,
        path: PathBuf,
        request: &prepared::PreparationRequest,
    ) -> CommandReceipt {
        let spec = request.spec;
        let authority_id = request.successor_authority_id;
        CommandReceipt::new(py.detach(|| {
            native_call(|| {
                let source = SourceSpec::AutomaticLocal(path);
                self.handle.try_command(match authority_id {
                    Some(authority_id) => RuntimeCommand::PrepareSuccessor {
                        authority_id,
                        source,
                        spec: Box::new(spec),
                    },
                    None => RuntimeCommand::PrepareSource {
                        source,
                        spec: Box::new(spec),
                    },
                })
            })
        }))
    }
    #[pyo3(signature=(url,request,headers=Vec::new(),ca_pem=None))]
    fn try_prepare_remote(
        &self,
        url: &str,
        request: &prepared::PreparationRequest,
        headers: Vec<(String, String)>,
        ca_pem: Option<Vec<u8>>,
    ) -> PyResult<CommandReceipt> {
        let source = SourceSpec::RefreshableHttp {
            request: Box::new(http_request(url, headers, ca_pem)?),
            identity: liteplayer_runtime::LogicalSourceId(request.spec.target.selected),
        };
        Ok(self.submit(match request.successor_authority_id {
            Some(authority_id) => RuntimeCommand::PrepareSuccessor {
                authority_id,
                source,
                spec: Box::new(request.spec),
            },
            None => RuntimeCommand::PrepareSource {
                source,
                spec: Box::new(request.spec),
            },
        }))
    }
    #[pyo3(signature=(prepared_id,canonical_frame=None))]
    fn try_arm_handoff(&self, prepared_id: u64, canonical_frame: Option<u64>) -> CommandReceipt {
        let boundary = canonical_frame.map_or(
            liteplayer_runtime::HandoffBoundary::ActiveTerminal,
            liteplayer_runtime::HandoffBoundary::CanonicalFrame,
        );
        self.submit(RuntimeCommand::ArmHandoff {
            prepared_id,
            boundary,
        })
    }
    fn try_commit_handoff(&self, plan_id: u64) -> CommandReceipt {
        self.submit(RuntimeCommand::CommitHandoff { plan_id })
    }
    fn try_cancel_prepared(&self, prepared_id: u64) -> CommandReceipt {
        self.submit(RuntimeCommand::CancelPrepared { prepared_id })
    }
    fn try_revoke_successor(&self, authority_id: u64) -> CommandReceipt {
        self.submit(RuntimeCommand::RevokeSuccessor { authority_id })
    }
    fn try_expire_prepared(&self, prepared_id: u64) -> CommandReceipt {
        self.submit(RuntimeCommand::ExpirePrepared { prepared_id })
    }
    /// Narrow native certification entry; production backend policy never calls
    /// this method. No network or media bytes are read on the Python caller.
    #[pyo3(signature=(url, ca_pem=None))]
    fn _try_open_http_for_certification(
        &self,
        py: Python<'_>,
        url: &str,
        ca_pem: Option<Vec<u8>>,
    ) -> PyResult<CommandReceipt> {
        let mut request = liteplayer_http::HttpSourceRequest::new(url)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        if let Some(pem) = ca_pem {
            request = request
                .with_trusted_ca_pem(pem)
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
        }
        *self
            .http_observer
            .lock()
            .map_err(|_| PyRuntimeError::new_err("OwnerPoisoned"))? = Some(request.observer());
        Ok(CommandReceipt::new(py.detach(|| {
            native_call(|| {
                self.handle
                    .try_command(RuntimeCommand::Open(SourceSpec::Http(Box::new(request))))
            })
        })))
    }
    /// Product entry after bounded remote inspection; media rechecks certified scope.
    #[pyo3(signature=(identity, url, headers=Vec::new(), ca_pem=None))]
    fn try_open_remote(
        &self,
        identity: Vec<u8>,
        url: &str,
        headers: Vec<(String, String)>,
        ca_pem: Option<Vec<u8>>,
    ) -> PyResult<CommandReceipt> {
        let identity = source_id(identity)?;
        let request = http_request(url, headers, ca_pem)?;
        *self
            .http_observer
            .lock()
            .map_err(|_| PyRuntimeError::new_err("OwnerPoisoned"))? = Some(request.observer());
        Ok(
            self.submit(RuntimeCommand::Open(SourceSpec::RefreshableHttp {
                identity,
                request: Box::new(request),
            })),
        )
    }
    #[pyo3(signature=(identity, url, headers=Vec::new(), ca_pem=None))]
    fn _try_open_refreshable_for_certification(
        &self,
        identity: Vec<u8>,
        url: &str,
        headers: Vec<(String, String)>,
        ca_pem: Option<Vec<u8>>,
    ) -> PyResult<CommandReceipt> {
        self.try_open_remote(identity, url, headers, ca_pem)
    }
    #[pyo3(signature=(authority, identity, url, headers=Vec::new(), ca_pem=None))]
    fn try_apply_refreshed_source(
        &self,
        authority: &SourceRefreshRequest,
        identity: Vec<u8>,
        url: &str,
        headers: Vec<(String, String)>,
        ca_pem: Option<Vec<u8>>,
    ) -> PyResult<CommandReceipt> {
        let identity = source_id(identity)?;
        let request = http_request(url, headers, ca_pem)?;
        Ok(self.submit(RuntimeCommand::ApplyRefreshedSource {
            authority: authority.0,
            identity,
            request: Box::new(request),
        }))
    }
    fn try_reject_source_refresh(
        &self,
        authority: &SourceRefreshRequest,
        reason: &str,
    ) -> PyResult<CommandReceipt> {
        use liteplayer_runtime::RefreshFailure as F;
        let reason = match reason {
            "Authorization" => F::Authorization,
            "ProviderUnavailable" => F::ProviderUnavailable,
            "NoSource" => F::NoSource,
            "SameSourceUnavailable" => F::SameSourceUnavailable,
            "MalformedCandidate" => F::MalformedCandidate,
            "Timeout" => F::Timeout,
            "Cancelled" => F::Cancelled,
            "SourceMismatch" => F::SourceMismatch,
            "RepresentationMismatch" => F::RepresentationMismatch,
            _ => return Err(PyValueError::new_err("InvalidRefreshFailure")),
        };
        Ok(self.submit(RuntimeCommand::RejectRefresh {
            authority: authority.0,
            reason,
        }))
    }
    fn try_expire_source(&self, generation: u64, revision: u64) -> PyResult<CommandReceipt> {
        let generation = liteplayer_core::PlaybackGeneration::new(generation)
            .ok_or_else(|| PyValueError::new_err("InvalidGeneration"))?;
        Ok(self.submit(RuntimeCommand::ExpireSource {
            generation,
            revision,
        }))
    }
    fn _http_statistics(&self) -> Option<std::collections::BTreeMap<&'static str, u64>> {
        let s = self.http_observer.lock().ok()?.as_ref()?.snapshot()?;
        Some(std::collections::BTreeMap::from([
            ("consumer_position", s.consumer_position),
            ("delivered_bytes", s.delivered_bytes),
            ("request_attempt", s.request_attempt),
            ("recovery_episodes", s.recovery_episodes),
            ("recovery_attempts", s.recovery_attempts),
            ("successful_recoveries", s.successful_recoveries),
            ("failed_recoveries", s.failed_recoveries),
            ("recovery_discarded_bytes", s.recovery_discarded_bytes),
            ("bytes_redownloaded", s.bytes_redownloaded),
            ("last_recovery_offset", s.last_recovery_offset),
            ("flow", s.flow as u64),
            ("consumer_waiting", u64::from(s.consumer_waiting)),
            ("capacity", s.capacity as u64),
            ("buffered_bytes", s.buffered_bytes as u64),
            ("max_occupancy", s.max_occupancy as u64),
            ("max_body_frame", s.max_body_frame as u64),
            ("request_start_ns", s.request_start_ns),
            ("bytes_received", s.bytes_received),
            ("bytes_discarded", s.bytes_discarded),
            ("requests", s.requests),
            ("range_requests", s.range_requests),
            ("redirects", s.redirects),
            ("seeks", s.seeks),
            ("local_seeks", s.local_seeks),
            ("consumer_waits", s.consumer_waits),
            ("consumer_wait_ns", s.consumer_wait_ns),
            ("producer_waits", s.producer_waits),
            ("producer_wait_ns", s.producer_wait_ns),
            ("workers_created", s.workers_created),
            ("workers_joined", s.workers_joined),
            ("workers_exited", s.workers_exited),
            ("buffer_releases", s.buffer_releases),
            ("transport_epoch", s.transport_epoch),
            ("stale_publications", s.stale_publications),
            ("stale_rejected", s.stale_rejected),
            ("headers_ns", s.headers_ns),
            ("first_byte_ns", s.first_byte_ns),
            ("eof", u64::from(s.eof)),
            ("failure_code", s.failure.map_or(0, |e| u64::from(e.code()))),
        ]))
    }
    fn try_set_muted(&self, muted: bool) -> CommandReceipt {
        self.submit(RuntimeCommand::SetMuted { muted })
    }
    fn try_pause(&self) -> CommandReceipt {
        self.submit(RuntimeCommand::Pause)
    }
    fn try_resume(&self) -> CommandReceipt {
        self.submit(RuntimeCommand::Resume)
    }
    fn try_stop(&self) -> CommandReceipt {
        self.submit(RuntimeCommand::Stop)
    }
    fn try_snapshot(&self) -> CommandReceipt {
        self.submit(RuntimeCommand::Snapshot)
    }
    fn try_seek_ns(&self, position_ns: u128) -> CommandReceipt {
        match MediaPosition::from_nanos(position_ns) {
            Ok(position) => self.submit(RuntimeCommand::Seek { position }),
            Err(_) => CommandReceipt::new(Err(RuntimeError::SeekTargetOutOfRange)),
        }
    }
    /// Explicit application exit. Idempotent; all joins release the GIL.
    fn shutdown(&self, py: Python<'_>) -> PyResult<Option<PlaybackSnapshot>> {
        py.detach(|| {
            let mut guard = self
                .owner
                .lock()
                .map_err(|_| PyRuntimeError::new_err("OwnerPoisoned"))?;
            if let Some(mut owner) = guard.take() {
                let result = native_call(|| owner.shutdown());
                drop(owner);
                self.host.retire();
                self.retirement_complete.store(true, Ordering::Release);
                result
                    .map(|s| Some(s.into()))
                    .map_err(|e| PyRuntimeError::new_err(format!("{}: {e}", error_code(e))))
            } else {
                Ok(None)
            }
        })
    }
}
impl NativePlayer {
    fn submit(&self, c: RuntimeCommand) -> CommandReceipt {
        CommandReceipt::new(native_call(|| self.handle.try_command(c)))
    }
}
impl Drop for NativePlayer {
    fn drop(&mut self) {
        // Safety fallback only: production explicitly shuts down at app exit.
        if let Ok(owner) = self.owner.get_mut()
            && owner.is_some()
        {
            drop(owner.take());
        }
    }
}
#[cfg(feature = "diagnostics")]
#[pyfunction]
fn _diagnostic_live_bytes() -> usize {
    liteplayer_pipewire::diagnostics::snapshot().rust_live_bytes
}
#[pyfunction]
fn prepared_build_fingerprint() -> &'static str {
    liteplayer_runtime::cre::build_fingerprint()
}
#[pymodule]
fn liteplayer_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(prepared_build_fingerprint, m)?)?;
    #[cfg(feature = "diagnostics")]
    m.add_function(wrap_pyfunction!(_diagnostic_live_bytes, m)?)?;
    m.add("ENGINE_GENERATION", ENGINE_GENERATION)?;
    m.add_class::<NativeLocalCapability>()?;
    m.add_function(wrap_pyfunction!(inspect_local, m)?)?;
    m.add_function(wrap_pyfunction!(remote::inspect_remote, m)?)?;
    m.add_class::<remote::ProbeCancellation>()?;
    m.add_class::<remote::NativeRemoteCapability>()?;
    m.add_function(wrap_pyfunction!(headers_match_runtime, m)?)?;
    m.add_class::<route::OutputRouteAuthority>()?;
    m.add_class::<route::OutputRouteSnapshot>()?;
    m.add_class::<route::OutputEndpoint>()?;
    m.add_class::<route::OutputInventoryReceipt>()?;
    m.add_class::<server_loss::PipeWireCoreError>()?;
    m.add_class::<NativePlayer>()?;
    m.add_class::<CommandReceipt>()?;
    m.add_class::<CommandResult>()?;
    m.add_class::<PlaybackSnapshot>()?;
    m.add_class::<SourceRefreshRequest>()?;
    m.add_class::<CertifiedTimeline>()?;
    m.add_class::<prepared::HandoffAuthority>()?;
    m.add_class::<prepared::PreparationRequest>()?;
    m.add_class::<prepared::PreparationSnapshot>()?;
    m.add_class::<prepared::SuccessorSnapshot>()?;
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_native_server_loss_fact_gets_the_server_loss_error_code() {
        let loss = liteplayer_runtime::OutputError::PipeWireServerLost {
            server_cookie: 42,
            connection_generation: 7,
        };
        for error in [
            RuntimeError::Native(loss),
            RuntimeError::NativePauseFailed(loss),
            RuntimeError::NativeResumeFailed(loss),
            RuntimeError::NativeVolumeFailed(loss),
        ] {
            assert_eq!(error_code(error), "PipeWireServerLost");
        }
        assert_eq!(
            error_code(RuntimeError::Native(
                liteplayer_runtime::OutputError::CoreError(-32)
            )),
            "BackendFailure"
        );
        assert_eq!(error_code(RuntimeError::Closed), "RuntimeClosed");
    }
    #[test]
    fn opening_projection_does_not_attribute_retiring_session_facts_to_new_source() {
        let old = liteplayer_core::PlaybackGeneration::new(1).unwrap();
        let new = liteplayer_core::PlaybackGeneration::new(2).unwrap();
        let mut raw = Snapshot {
            route: Default::default(),
            prepared: Default::default(),
            facts_generation: Some(old),
            facts_current: false,
            refresh: liteplayer_runtime::RefreshSnapshot {
                revision: 1,
                requests: 2,
                successes: 2,
                ..Default::default()
            },
            http: None,
            local: None,
            prepared_local: None,
            local_io_workers: 0,
            volume: 0.8,
            muted: false,
            applied_volume: None,
            applied_muted: None,
            volume_applications: 3,
            eof: Default::default(),
            capabilities: liteplayer_runtime::LocalCapabilities {
                can_play: true,
                can_seek: true,
                ..Default::default()
            },
            seek: None,
            state: PlaybackState::Opening,
            execution: ExecutionState::Startup,
            rebuffer: Default::default(),
            worker_paused: false,
            output_active: false,
            ring_frames: 0,
            worker: Default::default(),
            presentation: None,
            generation: Some(new),
            worker_generation: Some(old),
            media_epoch: None,
            output_epoch: None,
            worker_done: false,
            primed: false,
            cancelled: true,
            output: Default::default(),
            media: Default::default(),
            sessions: 5,
            outputs: 4,
            stale_facts: 0,
            control_thread: std::thread::current().id(),
            media_thread: std::thread::current().id(),
            failure: None,
            #[cfg(feature = "diagnostics")]
            diagnostic: liteplayer_pipewire::diagnostics::snapshot(),
        };
        let opening = PlaybackSnapshot::from(raw);
        assert_eq!(opening.generation, Some(2));
        assert_eq!(opening.facts_generation, Some(1));
        assert!(!opening.facts_current);
        assert!(!opening.can_play && !opening.can_seek);
        assert_eq!(opening.source_revision, 0);
        assert_eq!(opening.refresh_requests, 0);
        assert_eq!(opening.observed_refresh_requests, 2);
        assert_eq!(opening.observed_source_revision, 1);
        assert_eq!(opening.process_sessions, 5);
        assert_eq!(opening.process_outputs, 4);
        raw.facts_generation = Some(new);
        raw.facts_current = true;
        let current = PlaybackSnapshot::from(raw);
        assert!(current.can_play && current.can_seek && current.facts_current);
        assert_eq!(current.refresh_requests, 2);
    }
    #[test]
    fn passive_local_probe_uses_playable_extent_without_reserving_host() {
        let before = HOST.0.load(Ordering::Acquire);
        let fixtures = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.14-r3");
        for (frames, expected) in [(21, false), (22, true), (30, true), (31, true)] {
            let probe = inspect_source(&fixtures.join(format!("44100-{frames}.m4a")));
            assert_eq!(probe.can_play, expected);
            assert_eq!(probe.playable_samples, Some(frames));
            assert_eq!(probe.sample_rate, Some(44100));
        }
        assert_eq!(HOST.0.load(Ordering::Acquire), before);
    }
    #[test]
    fn passive_local_probe_rejects_invalid_source() {
        let probe = inspect_source(std::path::Path::new("/nonexistent/ae215.m4a"));
        assert!(!probe.can_play);
        assert_eq!(probe.reason, "InvalidSource");
    }
    #[test]
    fn host_rejects_concurrent_owner_and_restart_after_final_shutdown() {
        let lifetime = HostLifetime::new();
        let permit = lifetime.acquire().unwrap();
        assert_eq!(lifetime.acquire().err(), Some("NativeRuntimeAlreadyActive"));
        permit.retire();
        assert_eq!(
            lifetime.acquire().err(),
            Some("NativeRuntimeRestartUnsupported")
        );
        permit.retire();
        drop(permit);
        assert_eq!(
            lifetime.acquire().err(),
            Some("NativeRuntimeRestartUnsupported")
        );
    }
    #[test]
    fn failed_host_construction_cannot_reopen_the_process_reservation() {
        let lifetime = HostLifetime::new();
        {
            let _failed_construction = lifetime.acquire().unwrap();
        }
        assert_eq!(
            lifetime.acquire().err(),
            Some("NativeRuntimeRestartUnsupported")
        );
    }
    #[test]
    fn racing_host_creations_have_one_lifetime_winner() {
        let lifetime = std::sync::Arc::new(HostLifetime::new());
        let threads: Vec<_> = (0..64)
            .map(|_| {
                let lifetime = lifetime.clone();
                std::thread::spawn(move || lifetime.acquire().is_ok())
            })
            .collect();
        assert_eq!(
            threads
                .into_iter()
                .map(|t| usize::from(t.join().unwrap()))
                .sum::<usize>(),
            1
        );
    }
    #[test]
    fn panic_is_typed_at_bridge_boundary() {
        let result: Result<(), RuntimeError> = native_call(|| panic!("bridge fault probe"));
        assert_eq!(error_code(result.unwrap_err()), "BackendFailure");
    }
    #[test]
    fn stable_errors() {
        assert_eq!(error_code(RuntimeError::QueueFull), "QueueFull");
        assert_eq!(error_code(RuntimeError::ControlPanic), "BackendFailure");
        assert_eq!(error_code(RuntimeError::SeekFailed), "NativeSeekFailed");
        assert_eq!(
            error_code(RuntimeError::SeekOutputUnrealizable),
            "SeekOutputUnrealizable"
        );
    }
    #[test]
    fn rejection_is_repeatable() {
        let r = CommandReceipt::new(Err(RuntimeError::Closed));
        assert_eq!(r.poll().unwrap().unwrap().error_code, Some("RuntimeClosed"));
        assert_eq!(r.poll().unwrap().unwrap().status, "Rejected");
    }
    #[test]
    fn owner_and_handle_are_safe() {
        fn traits<T: Send + Sync>() {}
        traits::<NativePlayer>();
        traits::<CommandReceipt>();
    }
    #[test]
    fn state_names() {
        assert_eq!(state_name(PlaybackState::Seeking), "Seeking");
        assert_eq!(state_name(PlaybackState::Ended), "Ended");
        assert_eq!(execution_name(ExecutionState::Paused), "Paused");
    }
}
