//! Single-writer control/PipeWire owner plus one persistent media worker.
//! Isolated local/test execution; certified local Seek is opt-in by source mapping.
#![cfg_attr(not(all(test, feature = "slint-qualification")), forbid(unsafe_code))]
// The optional UI oracle compiles Slint-generated vtables, which scope their unsafe.
// Product and all ordinary Native qualification builds still forbid unsafe.
#![cfg_attr(all(test, feature = "slint-qualification"), deny(unsafe_code))]
pub mod alignment;
pub mod application;
mod queue_edits;
mod control;
pub mod cre;
mod refresh;
pub use refresh::{
    LogicalSourceId, RefreshFailure, RefreshReason, RefreshRequest, RefreshSnapshot,
};
mod rebuffer;
pub use rebuffer::RebufferSnapshot;
#[cfg(feature = "diagnostics")]
pub use rebuffer::set_study_thresholds;
mod finite;
mod gate;
pub use finite::{EofSnapshot, EofStage, FiniteSummary};
mod local_codec;
mod media;
pub mod remote_session;
pub use local_codec::LocalSourceFailure;
mod prepared;
/// Opt-in resource attribution harness; absent from production/default builds.
#[cfg(feature = "diagnostics")]
pub mod resource_probe;
mod wake;
// Execution authority exists only in this crate's unit-test binary. In particular,
// all-features dependency/library/PyO3 builds do not compile this module.
#[cfg(all(test, feature = "diagnostics"))]
mod qualification;
#[cfg(all(test, feature = "slint-qualification"))]
extern crate self as liteplayer_runtime;
use liteplayer_core::{PlaybackGeneration, PlaybackState};
pub use liteplayer_engine::prepared::{
    ActiveAuthority, AlignmentConfidence, HandoffBoundary, PreparationError, PreparationSpec,
    PreparationTarget, PreparedState, SourceIdentity,
};
pub use liteplayer_engine::successor::{SuccessorFact, SuccessorState};
use liteplayer_pipewire::OutputStats;
pub use liteplayer_pipewire::{
    CoreErrorFact, CoreErrorObserver, OutputEndpoint, OutputError, OutputRouteAuthority,
    OutputRouteSnapshot,
};
pub use media::{MediaReport, WorkerFacts};
pub use prepared::PreparedSnapshot;
use std::{
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, SyncSender, TrySendError},
    },
    thread::{self, JoinHandle},
};

pub const COMMAND_CAPACITY: usize = 32;
pub const RING_FRAMES: usize = 8192;
pub const PRIME_FRAMES: usize = 2048;
/// Local AAC/MOV, MPEG Layer III/MP3 and native FLAC; synthetic source is a quiet integration fixture.
/// No provider/network abstraction or PCM payload in the command plane.
#[derive(Debug)]
pub enum SourceSpec {
    /// Explicit native certification/infrastructure entry. Product remote
    /// routing remains Legacy; no URL interpretation is added to Local.
    Http(Box<liteplayer_http::HttpSourceRequest>),
    RefreshableHttp {
        request: Box<liteplayer_http::HttpSourceRequest>,
        identity: LogicalSourceId,
    },
    Local(PathBuf),
    /// Library authorization carries an owned descriptor and verified encoded digest.
    /// Hashing and SQLite work are completed before this bounded command is submitted.
    PinnedLocal(liteplayer_ffmpeg::PinnedLocalFile),
    /// Rust-derived timeline capability; sequential origin proof precedes Seek.
    AutomaticLocal(PathBuf),
    /// Explicitly certified source timeline. Arbitrary Local inputs retain typed
    /// mapping-unavailable rejection rather than assuming decoded sample zero.
    SeekableLocal {
        path: PathBuf,
        mapping: liteplayer_ffmpeg::SeekMapping,
    },
    Synthetic {
        frames: u64,
    },
    /// Quiet monotonically encoded software continuity fixture (diagnostics only).
    #[cfg(feature = "diagnostics")]
    Sequence {
        frames: u64,
    },
    /// Finite indexed continuity source through the product EOF owner path.
    #[cfg(feature = "diagnostics")]
    FiniteSequence {
        frames: u64,
    },
}
#[derive(Debug)]
pub enum RuntimeCommand {
    RequestOutputRoute {
        serial: u64,
        server_cookie: u64,
    },
    RevokeOutputRoute {
        authority: liteplayer_pipewire::OutputRouteAuthority,
    },
    OutputInventory {
        reply: SyncSender<Result<Vec<liteplayer_pipewire::OutputEndpoint>, RuntimeError>>,
    },
    BindHandoffIdentity {
        generation: PlaybackGeneration,
        identity: liteplayer_engine::prepared::SourceIdentity,
    },
    PrepareSource {
        source: SourceSpec,
        spec: Box<liteplayer_engine::prepared::PreparationSpec>,
    },
    PrepareSuccessor {
        authority_id: u64,
        source: SourceSpec,
        spec: Box<liteplayer_engine::prepared::PreparationSpec>,
    },
    /// Completes only after owner-confined selector revocation, or returns the
    /// immutable commit-wins fact. Never a process/Python synchronization point.
    RevokeSuccessor {
        authority_id: u64,
    },
    ArmHandoff {
        prepared_id: u64,
        boundary: liteplayer_engine::prepared::HandoffBoundary,
    },
    CommitHandoff {
        plan_id: u64,
    },
    CancelPrepared {
        prepared_id: u64,
    },
    ExpirePrepared {
        prepared_id: u64,
    },
    Open(SourceSpec),
    ApplyRefreshedSource {
        authority: RefreshRequest,
        identity: LogicalSourceId,
        request: Box<liteplayer_http::HttpSourceRequest>,
    },
    RejectRefresh {
        authority: RefreshRequest,
        reason: RefreshFailure,
    },
    ExpireSource {
        generation: PlaybackGeneration,
        revision: u64,
    },
    Stop,
    Pause,
    Resume,
    Seek {
        position: liteplayer_core::MediaPosition,
    },
    Snapshot,
    SetVolume {
        volume: f32,
    },
    SetMuted {
        muted: bool,
    },
    Shutdown,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RuntimeError {
    RouteBusy,
    RouteRejected,
    StaleOutputRoute,
    OutputLost,
    Preparation(liteplayer_engine::prepared::PreparationError),
    Refresh(RefreshFailure),
    StaleRefreshResult,
    QueueFull,
    VolumeOutOfRange,
    NativeVolumeFailed(OutputError),
    Closed,
    InvalidSource,
    LocalSource(LocalSourceFailure),
    RemoteSource(liteplayer_http::HttpFailure),
    RemoteSeekUnsupported,
    RemoteExtentRequired,
    RemoteSeekCostExceeded,
    WorkerFailed,
    NoPlayableAudio,
    MediaPanic,
    ControlPanic,
    Native(OutputError),
    Spawn,
    Protocol,
    InvalidPlaybackState,
    TerminalCompletionCommitted,
    SeekMappingUnavailable,
    SeekOutputUnrealizable,
    SeekTargetOutOfRange,
    SeekArithmeticOverflow,
    SeekFailed,
    Superseded,
    NativePauseFailed(OutputError),
    NativeResumeFailed(OutputError),
    Shutdown,
}
impl From<OutputError> for RuntimeError {
    fn from(e: OutputError) -> Self {
        Self::Native(e)
    }
}
impl std::fmt::Display for RuntimeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Runtime: {self:?}")
    }
}
impl std::error::Error for RuntimeError {}
/// Physical execution convergence, separate from the product state.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum ExecutionState {
    #[default]
    Inactive,
    Startup,
    Running,
    Pausing,
    Paused,
    Resuming,
    Seeking,
    /// Network starvation: desired user mode remains independent.
    Rebuffering,
    RefreshingSource,
    OutputLost,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum TimelineOriginConfidence {
    #[default]
    Unavailable,
    ObservedFirstPlayableSample,
    CallerCertified,
    AutomaticVerified,
}
#[derive(Clone, Copy, Debug)]
pub struct LocalCapabilities {
    pub can_play: bool,
    pub can_pause: bool,
    pub can_seek: bool,
    pub duration: liteplayer_core::DurationKnowledge,
    pub origin: TimelineOriginConfidence,
}
impl Default for LocalCapabilities {
    fn default() -> Self {
        Self {
            can_play: false,
            can_pause: false,
            can_seek: false,
            duration: liteplayer_core::DurationKnowledge::Unknown,
            origin: TimelineOriginConfidence::Unavailable,
        }
    }
}
#[derive(Clone, Copy, Debug)]
pub struct Snapshot {
    pub route: liteplayer_pipewire::OutputRouteSnapshot,
    pub prepared: PreparedSnapshot,
    /// Owner of physical-session telemetry, which can outlive logical replacement.
    pub facts_generation: Option<PlaybackGeneration>,
    /// Only these facts may be used as current-source policy inputs.
    pub facts_current: bool,
    pub refresh: RefreshSnapshot,
    pub http: Option<liteplayer_http::HttpStatistics>,
    pub local: Option<liteplayer_ffmpeg::LocalByteStatistics>,
    pub prepared_local: Option<liteplayer_ffmpeg::LocalByteStatistics>,
    pub local_io_workers: u32,
    pub volume: f32,
    pub muted: bool,
    pub applied_volume: Option<f32>,
    pub applied_muted: Option<bool>,
    pub volume_applications: u64,
    pub eof: EofSnapshot,
    pub capabilities: LocalCapabilities,
    pub seek: Option<SeekSnapshot>,
    pub state: PlaybackState,
    pub execution: ExecutionState,
    pub rebuffer: RebufferSnapshot,
    pub worker_paused: bool,
    pub output_active: bool,
    pub ring_frames: usize,
    pub worker: WorkerFacts,
    /// None until a verified source coordinate/eligible horizon is supplied.
    /// Logical accepted-media horizon; never a graph or physical DAC clock.
    pub presentation: Option<liteplayer_engine::PresentationPosition>,
    pub generation: Option<PlaybackGeneration>,
    pub worker_generation: Option<PlaybackGeneration>,
    pub media_epoch: Option<liteplayer_core::MediaTimelineEpoch>,
    pub output_epoch: Option<std::num::NonZeroU64>,
    pub worker_done: bool,
    pub primed: bool,
    pub cancelled: bool,
    pub output: OutputStats,
    pub media: MediaReport,
    pub sessions: u64,
    pub outputs: u64,
    pub stale_facts: u64,
    pub control_thread: thread::ThreadId,
    pub media_thread: thread::ThreadId,
    pub failure: Option<RuntimeError>,
    #[cfg(feature = "diagnostics")]
    pub diagnostic: liteplayer_pipewire::diagnostics::Snapshot,
}
#[derive(Clone, Copy, Debug)]
pub struct SeekSnapshot {
    pub identity: liteplayer_engine::SeekIdentity,
    pub requested: liteplayer_core::MediaPosition,
    pub actual: Option<liteplayer_core::MediaPosition>,
    pub completed: bool,
    pub timings: Option<SeekTimings>,
}
#[derive(Clone, Copy, Debug)]
pub struct SeekTimings {
    pub apply_to_native_ns: u64,
    pub native_to_landing_ns: u64,
    pub landing_to_primed_ns: u64,
    pub primed_to_mode_ns: u64,
    pub total_ns: u64,
}
/// Error facts of the current native connection. A reconnect after a lost
/// PipeWire server installs the new connection's observer.
#[derive(Default)]
pub(crate) struct CoreErrorSlot(std::sync::RwLock<Option<CoreErrorObserver>>);
impl CoreErrorSlot {
    pub(crate) fn get(&self) -> Option<CoreErrorObserver> {
        self.0.read().unwrap_or_else(|e| e.into_inner()).clone()
    }
    pub(crate) fn set(&self, observer: CoreErrorObserver) {
        *self.0.write().unwrap_or_else(|e| e.into_inner()) = Some(observer);
    }
}
type CoreErrors = Arc<CoreErrorSlot>;
fn closed_error(observer: &CoreErrors) -> RuntimeError {
    observer
        .get()
        .and_then(|o| o.server_loss_error())
        .map(RuntimeError::Native)
        .unwrap_or(RuntimeError::Closed)
}
pub struct Receipt(Receiver<Result<Snapshot, RuntimeError>>, CoreErrors);
impl Receipt {
    /// Waiting is optional and occurs on the caller, never the process callback.
    pub fn wait(self) -> Result<Snapshot, RuntimeError> {
        self.0.recv().map_err(|_| closed_error(&self.1))?
    }
    /// Nonblocking caller polling; no registry or runtime observer thread.
    pub fn try_result(&self) -> Option<Result<Snapshot, RuntimeError>> {
        match self.0.try_recv() {
            Ok(result) => Some(result),
            Err(mpsc::TryRecvError::Empty) => None,
            Err(mpsc::TryRecvError::Disconnected) => Some(Err(closed_error(&self.1))),
        }
    }
    pub fn wait_timeout(
        &self,
        duration: std::time::Duration,
    ) -> Result<Result<Snapshot, RuntimeError>, mpsc::RecvTimeoutError> {
        match self.0.recv_timeout(duration) {
            Err(mpsc::RecvTimeoutError::Disconnected)
                if closed_error(&self.1) != RuntimeError::Closed =>
            {
                Ok(Err(closed_error(&self.1)))
            }
            other => other,
        }
    }
}
struct Envelope {
    command: RuntimeCommand,
    reply: SyncSender<Result<Snapshot, RuntimeError>>,
}
struct Ingress {
    core_errors: CoreErrors,
    commands: SyncSender<Envelope>,
    wake: wake::Wake,
    shutdown: AtomicBool,
    closed: AtomicBool,
}
/// Owns bounded control ingress and an OS wake socket, never a native pointer.
/// ```
/// fn shared<T: Send + Sync + Clone>() {}
/// shared::<liteplayer_runtime::PlaybackHandle>();
/// ```
#[derive(Clone)]
pub struct PlaybackHandle(Arc<Ingress>);
impl PlaybackHandle {
    pub fn first_core_error(&self) -> Option<CoreErrorFact> {
        self.0
            .core_errors
            .get()
            .and_then(|o| o.first_error())
    }
    pub fn pipewire_server_loss(&self) -> Option<CoreErrorFact> {
        self.0
            .core_errors
            .get()
            .and_then(|o| o.server_loss())
    }
    /// Success means enqueued. The receipt means applied by the single writer;
    /// Open's receipt is logical Opening, not media availability or output start.
    /// Pause/Resume receipts acknowledge intent, with explicit execution state.
    /// PauseComplete is execution=Paused (both worker checkpoint and inactive
    /// output); ResumeComplete is execution=Running. Pending opposite intents
    /// may coalesce; Stop/replacement/shutdown always dominate them.
    /// QueueFull returns before enqueue and has no playback effect. Stop may be full.
    /// Seek receipts remain pending through Seeking and resolve only to a stable
    /// completion (snapshot.seek.actual), Superseded, typed rejection or failure.
    pub fn try_command(&self, command: RuntimeCommand) -> Result<Receipt, RuntimeError> {
        // A lost PipeWire server is not terminal: the owner stays alive,
        // reconnects and serves commands meanwhile.
        if self.0.closed.load(Ordering::Acquire) || self.0.shutdown.load(Ordering::Acquire) {
            return Err(closed_error(&self.0.core_errors));
        }
        if let RuntimeCommand::PrepareSource { source, .. }
        | RuntimeCommand::PrepareSuccessor { source, .. } = &command
        {
            let bounded = match source {
                SourceSpec::AutomaticLocal(p) | SourceSpec::SeekableLocal { path: p, .. } => {
                    p.as_os_str().len() <= 1024
                }
                SourceSpec::Http(r) | SourceSpec::RefreshableHttp { request: r, .. } => {
                    r.prepared_resources_bounded()
                }
                _ => false,
            };
            if !bounded {
                return Err(RuntimeError::Preparation(
                    PreparationError::PreparedMetadataIdentityUnavailable,
                ));
            }
        }
        let source = match &command {
            RuntimeCommand::Open(source)
            | RuntimeCommand::PrepareSource { source, .. }
            | RuntimeCommand::PrepareSuccessor { source, .. } => Some(source),
            _ => None,
        };
        if let Some(
            SourceSpec::Local(path)
            | SourceSpec::AutomaticLocal(path)
            | SourceSpec::SeekableLocal { path, .. },
        ) = source
            && (path.as_os_str().len() > 4096
                || !std::fs::metadata(path).is_ok_and(|m| m.is_file())
                || std::fs::File::open(path).is_err())
        {
            return Err(RuntimeError::InvalidSource);
        }
        let (tx, rx) = mpsc::sync_channel(1);
        match self.0.commands.try_send(Envelope { command, reply: tx }) {
            Ok(()) => {
                self.0.wake.notify();
                Ok(Receipt(rx, self.0.core_errors.clone()))
            }
            Err(TrySendError::Full(_)) => Err(RuntimeError::QueueFull),
            Err(TrySendError::Disconnected(_)) => Err(closed_error(&self.0.core_errors)),
        }
    }
    /// Sticky, capacity-independent shutdown; pending receipts may return Closed.
    pub fn request_shutdown(&self) {
        if !self.0.shutdown.swap(true, Ordering::AcqRel) {
            self.0.wake.notify();
        }
    }
}
/// Unique join owner. Explicit shutdown is preferred. Drop may block until the
/// current local native call returns; it cancels and joins and never detaches.
/// ```compile_fail
/// fn cloned<T: Clone>() {} cloned::<liteplayer_runtime::PlaybackRuntime>();
/// ```
pub struct PlaybackRuntime {
    handle: PlaybackHandle,
    join: Option<JoinHandle<Result<Snapshot, RuntimeError>>>,
}
impl PlaybackRuntime {
    pub fn new() -> Result<Self, RuntimeError> {
        Self::new_inner(None)
    }
    pub(crate) fn new_application(wire: application::Wire) -> Result<Self, RuntimeError> {
        Self::new_inner(Some(wire))
    }
    fn new_inner(application: Option<application::Wire>) -> Result<Self, RuntimeError> {
        let (wake, reader) = wake::pair().map_err(|_| RuntimeError::Spawn)?;
        let (tx, rx) = mpsc::sync_channel(COMMAND_CAPACITY);
        let ingress = Arc::new(Ingress {
            core_errors: Arc::default(),
            commands: tx,
            wake,
            shutdown: AtomicBool::new(false),
            closed: AtomicBool::new(false),
        });
        let control_ingress = ingress.clone();
        let application_shared = application.as_ref().map(|w| w.shared.clone());
        if let Some(shared) = &application_shared {
            *shared.native.lock().unwrap() = Some(PlaybackHandle(ingress.clone()));
        }
        let (ready_tx, ready_rx) = mpsc::sync_channel(1);
        let join = thread::Builder::new()
            .name("liteplayer-control".into())
            .spawn(move || {
                struct Closed(Arc<Ingress>);
                impl Drop for Closed {
                    fn drop(&mut self) {
                        self.0.closed.store(true, Ordering::Release);
                    }
                }
                let _closed = Closed(control_ingress.clone());
                let result =
                    std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| match application {
                        Some(wire) => {
                            control::run_application(control_ingress, reader, rx, ready_tx, wire)
                        }
                        None => control::run(control_ingress, reader, rx, ready_tx),
                    }))
                    .unwrap_or(Err(RuntimeError::ControlPanic));
                if let Some(shared) = application_shared {
                    shared.owner_exited();
                }
                result
            })
            .map_err(|_| RuntimeError::Spawn)?;
        let mut owner = Self {
            handle: PlaybackHandle(ingress),
            join: Some(join),
        };
        match ready_rx.recv().unwrap_or(Err(RuntimeError::ControlPanic)) {
            Ok(()) => Ok(owner),
            Err(e) => {
                let _ = owner.shutdown();
                Err(e)
            }
        }
    }
    pub fn handle(&self) -> PlaybackHandle {
        self.handle.clone()
    }
    pub fn shutdown(&mut self) -> Result<Snapshot, RuntimeError> {
        self.handle.request_shutdown();
        self.join
            .take()
            .ok_or(RuntimeError::Closed)?
            .join()
            .map_err(|_| RuntimeError::ControlPanic)?
    }
}
impl Drop for PlaybackRuntime {
    fn drop(&mut self) {
        if self.join.is_some() {
            let _ = self.shutdown();
        }
    }
}
#[cfg(test)]
mod tests;

mod remote_scope;
pub use remote_scope::remote_scope;
