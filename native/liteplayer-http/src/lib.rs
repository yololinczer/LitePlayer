//! Owned HTTP(S) byte input. Exactly one current-thread executor per source;
//! no network task can invoke FFmpeg, Python, Qt or PipeWire.
#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
pub mod diagnostics;
mod discovery;
pub use discovery::{PublicHttp, copy_audio, probe_audio};
mod prepared;
mod session;
pub use session::{AuthorizedRemoteRequest, NetworkPermission, NetworkSlot, RemoteAccessPolicy, RemoteEntityEvidence};
mod recovery;
pub use prepared::PreparedEntityCertificate;
mod request;
mod shared;
mod worker;
use liteplayer_ffmpeg::{
    MediaByteSource, SourceCapabilities, SourceError, SourceErrorKind, SourceOperation, SourceRead,
    SourceSeek,
};
pub use request::{BUFFER_CAPACITY, HttpSourceRequest, STARTUP_BYTES};
use shared::{Command, Metadata, Shared, State};
pub use shared::{HttpMonitor, HttpObserver, HttpStatistics, SourceFlowState};
use std::{
    marker::PhantomData,
    rc::Rc,
    sync::Arc,
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u16)]
pub enum HttpFailureKind {
    InvalidRequest = 1,
    Dns,
    Connect,
    Tls,
    Timeout,
    HttpStatus,
    InvalidRange,
    RangeNotHonored,
    RangeUnsatisfiable,
    ResourceChanged,
    BodyRead,
    Truncated,
    Cancelled,
    Protocol,
    Spawn,
    WorkerPanic,
    Authorization,
    NotFound,
    RateLimited,
    Server,
    RecoveryIdentityUnavailable,
    RecoveryRangeUnavailable,
    RecoveryExhausted,
    RecoveryRateLimited,
    Superseded,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HttpFailure {
    pub kind: HttpFailureKind,
    pub status: Option<u16>,
}
impl HttpFailure {
    pub(crate) const fn new(kind: HttpFailureKind) -> Self {
        Self { kind, status: None }
    }
    pub fn code(self) -> u32 {
        u32::from(self.kind as u16) | (u32::from(self.status.unwrap_or(0)) << 16)
    }
    pub fn from_code(code: u32) -> Option<Self> {
        let kind = match code & 0xffff {
            1 => HttpFailureKind::InvalidRequest,
            2 => HttpFailureKind::Dns,
            3 => HttpFailureKind::Connect,
            4 => HttpFailureKind::Tls,
            5 => HttpFailureKind::Timeout,
            6 => HttpFailureKind::HttpStatus,
            7 => HttpFailureKind::InvalidRange,
            8 => HttpFailureKind::RangeNotHonored,
            9 => HttpFailureKind::RangeUnsatisfiable,
            10 => HttpFailureKind::ResourceChanged,
            11 => HttpFailureKind::BodyRead,
            12 => HttpFailureKind::Truncated,
            13 => HttpFailureKind::Cancelled,
            14 => HttpFailureKind::Protocol,
            15 => HttpFailureKind::Spawn,
            16 => HttpFailureKind::WorkerPanic,
            17 => HttpFailureKind::Authorization,
            18 => HttpFailureKind::NotFound,
            19 => HttpFailureKind::RateLimited,
            20 => HttpFailureKind::Server,
            21 => HttpFailureKind::RecoveryIdentityUnavailable,
            22 => HttpFailureKind::RecoveryRangeUnavailable,
            23 => HttpFailureKind::RecoveryExhausted,
            24 => HttpFailureKind::RecoveryRateLimited,
            25 => HttpFailureKind::Superseded,
            _ => return None,
        };
        let status = (code >> 16) as u16;
        Some(Self {
            kind,
            status: (status != 0).then_some(status),
        })
    }
    fn source(self, operation: SourceOperation) -> SourceError {
        SourceError::new(
            operation,
            if self.kind == HttpFailureKind::Superseded {
                SourceErrorKind::Superseded
            } else if self.kind == HttpFailureKind::Cancelled {
                SourceErrorKind::Cancelled
            } else {
                SourceErrorKind::External(self.code())
            },
        )
    }
}
impl std::fmt::Display for HttpFailure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "HTTP source {:?} (status {:?})", self.kind, self.status)
    }
}
impl std::error::Error for HttpFailure {}

/// This owner is thread confined, like FileByteSource. Only the bounded shared
/// producer state crosses threads; FFmpeg and its borrowed slices never do.
pub struct HttpByteSource {
    prepared: Option<prepared::Slot>,
    shared: Arc<Shared>,
    worker: Option<JoinHandle<()>>,
    position: u64,
    cancel: Box<dyn Fn() -> bool>,
    interrupt: Box<dyn Fn() -> bool>,
    _confined: PhantomData<Rc<()>>,
}
impl HttpByteSource {
    /// Creates exactly one retained transport/entity owner for inspection and
    /// replay. No separately reopened worker can inherit this private slot.
    pub fn open_prepared(
        request: HttpSourceRequest,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, HttpFailure> {
        let mut request = request;
        request.prepared = Some(prepared::Slot::default());
        Self::open_cancellable(request, cancel)
    }
    /// Install media-epoch interruption after retained inspection is admitted.
    pub fn prepared_interrupt(&mut self, interrupt: impl Fn() -> bool + 'static) {
        if self.prepared.is_some() {
            self.interrupt = Box::new(interrupt);
        }
    }
    pub fn prepared_entity(&self) -> Option<PreparedEntityCertificate> {
        self.prepared.as_ref().and_then(prepared::Slot::get)
    }
    pub fn open(request: HttpSourceRequest) -> Result<Self, HttpFailure> {
        Self::open_cancellable(request, || false)
    }
    pub fn open_cancellable(
        request: HttpSourceRequest,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, HttpFailure> {
        Self::open_interruptible(request, cancel, || false)
    }
    /// A media Seek interrupts a blocking read without retiring the source.
    pub fn open_interruptible(
        request: HttpSourceRequest,
        cancel: impl Fn() -> bool + 'static,
        interrupt: impl Fn() -> bool + 'static,
    ) -> Result<Self, HttpFailure> {
        if cancel() {
            return Err(HttpFailure::new(HttpFailureKind::Cancelled));
        }
        let prepared = request.prepared.clone();
        let command = Command {
            epoch: 1,
            offset: 0,
            cancel: false,
        };
        let (sender, receiver) = tokio::sync::watch::channel(command);
        let shared = Arc::new(Shared {
            state: std::sync::Mutex::new(State {
                buffer: vec![0; request.capacity].into_boxed_slice(),
                head: 0,
                len: 0,
                epoch: 1,
                ready: 0,
                metadata: Metadata::default(),
                eof: false,
                cancelled: false,
                recovered_pending: false,
                recovery_active: false,
                recovery_progress_at: 0,
                received_end: 0,
                overlap_end: 0,
                stats: HttpStatistics {
                    capacity: request.capacity,
                    workers_created: 1,
                    ..Default::default()
                },
            }),
            data: std::sync::Condvar::new(),
            space: tokio::sync::Notify::new(),
            command: sender,
            started: Instant::now(),
            wake: request.wake.clone(),
        });
        let owner = shared.clone();
        *request.observer.0.lock().unwrap_or_else(|e| e.into_inner()) =
            Some(HttpMonitor(shared.clone()));
        let worker = thread::Builder::new()
            .name("liteplayer-http".into())
            .spawn(move || {
                #[cfg(feature = "diagnostics")]
                diagnostics::event(0);
                let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    worker::run(request, &owner, receiver)
                }));
                if result.is_err() {
                    let epoch = owner.lock().epoch;
                    owner.fail(epoch, HttpFailure::new(HttpFailureKind::WorkerPanic));
                }
                owner.lock().stats.workers_exited += 1;
                #[cfg(feature = "diagnostics")]
                diagnostics::event(1);
                owner.data.notify_all();
            })
            .map_err(|_| {
                let mut s = shared.lock();
                s.buffer = Box::default();
                s.stats.workers_created = 0;
                s.stats.buffer_releases = 1;
                let error = HttpFailure::new(HttpFailureKind::Spawn);
                s.stats.failure = Some(error);
                error
            })?;
        let source = Self {
            prepared,
            shared,
            worker: Some(worker),
            position: 0,
            cancel: Box::new(cancel),
            interrupt: Box::new(interrupt),
            _confined: PhantomData,
        };
        source.wait_ready(1)?;
        Ok(source)
    }
    pub fn monitor(&self) -> HttpMonitor {
        HttpMonitor(self.shared.clone())
    }
    fn cancel_request(&self) {
        let mut s = self.shared.lock();
        s.cancelled = true;
        s.recovery_active = false;
        s.stats.flow = SourceFlowState::Cancelled;
        self.shared.command.send_replace(Command {
            epoch: s.epoch,
            offset: self.position,
            cancel: true,
        });
        self.shared.data.notify_all();
        self.shared.space.notify_one();
    }
    fn wait_ready(&self, epoch: u64) -> Result<(), HttpFailure> {
        // Bounds the whole initial/Range switch, including a dribbling body
        // that never reaches the small startup reserve but defeats idle limits.
        let deadline = Instant::now() + Duration::from_secs(15);
        let mut s = self.shared.lock();
        loop {
            if (self.cancel)() || s.cancelled {
                drop(s);
                self.cancel_request();
                return Err(HttpFailure::new(HttpFailureKind::Cancelled));
            }
            if (self.interrupt)() {
                return Err(HttpFailure::new(HttpFailureKind::Superseded));
            }
            if let Some(error) = s.stats.failure {
                return Err(error);
            }
            if s.ready == epoch {
                return Ok(());
            }
            if Instant::now() >= deadline {
                let error = HttpFailure::new(HttpFailureKind::Timeout);
                s.stats.failure.get_or_insert(error);
                s.stats.failed_recoveries += u64::from(s.recovery_active);
                s.recovery_active = false;
                s.stats.flow = SourceFlowState::Failed;
                self.shared.command.send_replace(Command {
                    epoch,
                    offset: self.position,
                    cancel: true,
                });
                self.shared.space.notify_one();
                return Err(error);
            }
            // Only used to observe an existing non-notifying engine token; the
            // worker is woken immediately by watch changes, not polling sockets.
            s = self
                .shared
                .data
                .wait_timeout(s, Duration::from_millis(20))
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
    }
}
impl MediaByteSource for HttpByteSource {
    fn capabilities(&self) -> SourceCapabilities {
        let s = self.shared.lock();
        SourceCapabilities {
            seekable: s.metadata.seekable,
            known_length: s.metadata.length.is_some(),
        }
    }
    fn cancelled(&self) -> bool {
        (self.cancel)() || self.shared.lock().cancelled
    }
    fn failure(&self) -> Option<SourceError> {
        self.shared
            .lock()
            .stats
            .failure
            .map(|e| e.source(SourceOperation::Read))
    }
    fn position(&self) -> u64 {
        self.position
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        if self.cancelled() {
            self.cancel_request();
            return Err(HttpFailure::new(HttpFailureKind::Cancelled).source(SourceOperation::Size));
        }
        let s = self.shared.lock();
        if let Some(e) = s.stats.failure {
            return Err(e.source(SourceOperation::Size));
        }
        let length = s.metadata.length;
        drop(s);
        if self.cancelled() {
            self.cancel_request();
            return Err(HttpFailure::new(HttpFailureKind::Cancelled).source(SourceOperation::Size));
        }
        Ok(length)
    }
    fn read(&mut self, dst: &mut [u8]) -> SourceRead {
        if dst.is_empty() {
            return SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::EmptyBuffer,
            ));
        }
        let mut s = self.shared.lock();
        loop {
            if (self.cancel)() || s.cancelled {
                drop(s);
                self.cancel_request();
                return SourceRead::Cancelled;
            }
            if (self.interrupt)() {
                s.stats.consumer_waiting = false;
                return SourceRead::Failure(SourceError::new(
                    SourceOperation::Read,
                    SourceErrorKind::Superseded,
                ));
            }
            if let Some(e) = s.stats.failure {
                return SourceRead::Failure(e.source(SourceOperation::Read));
            }
            if s.len > 0 {
                let n = dst.len().min(s.len);
                let cap = s.buffer.len();
                let first = n.min(cap - s.head);
                dst[..first].copy_from_slice(&s.buffer[s.head..s.head + first]);
                dst[first..n].copy_from_slice(&s.buffer[..n - first]);
                s.head = (s.head + n) % cap;
                s.len -= n;
                self.position += n as u64;
                s.stats.consumer_position = self.position;
                s.stats.delivered_bytes += n as u64;
                if s.stats
                    .delivered_bytes
                    .saturating_sub(s.recovery_progress_at)
                    >= recovery::STABLE_BYTES
                {
                    s.recovery_active = false;
                }
                s.stats.consumer_waiting = false;
                if s.recovered_pending && s.stats.last_successful_attempt != s.stats.request_attempt
                {
                    s.stats.last_successful_attempt = s.stats.request_attempt;
                    s.recovered_pending = false;
                    s.stats.successful_recoveries += 1;
                    let now = self
                        .shared
                        .started
                        .elapsed()
                        .as_nanos()
                        .min(u128::from(u64::MAX)) as u64;
                    s.stats.recovery_total_ns = s
                        .stats
                        .recovery_total_ns
                        .saturating_add(now.saturating_sub(s.stats.recovery_started_ns));
                    s.stats.recovery_finished_ns = now;
                }
                self.shared.space.notify_one();
                drop(s);
                if self.cancelled() {
                    self.cancel_request();
                    return SourceRead::Cancelled;
                }
                return SourceRead::Data(n);
            }
            if s.eof {
                return SourceRead::Eof;
            }
            if !s.stats.consumer_waiting {
                s.stats.consumer_waiting = true;
                self.shared.notify_flow();
            }
            let start = Instant::now();
            s.stats.consumer_waits += 1;
            s = self
                .shared
                .data
                .wait_timeout(s, Duration::from_millis(20))
                .unwrap_or_else(|e| e.into_inner())
                .0;
            s.stats.consumer_wait_ns = s
                .stats
                .consumer_wait_ns
                .saturating_add(start.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64);
        }
    }
    fn seek(&mut self, target: SourceSeek) -> Result<u64, SourceError> {
        if self.cancelled() {
            self.cancel_request();
            return Err(HttpFailure::new(HttpFailureKind::Cancelled).source(SourceOperation::Seek));
        }
        let mut s = self.shared.lock();
        if let Some(e) = s.stats.failure {
            return Err(e.source(SourceOperation::Seek));
        }
        let target = match target {
            SourceSeek::Start(n) => i128::from(n),
            SourceSeek::Current(n) => i128::from(self.position) + i128::from(n),
            SourceSeek::End(n) => {
                i128::from(s.metadata.length.ok_or(SourceError::new(
                    SourceOperation::Seek,
                    SourceErrorKind::Unsupported,
                ))?) + i128::from(n)
            }
        };
        let target = u64::try_from(target)
            .ok()
            .filter(|n| *n <= i64::MAX as u64)
            .ok_or(SourceError::new(
                SourceOperation::Seek,
                SourceErrorKind::InvalidSeek,
            ))?;
        s.stats.seeks += 1;
        if target == self.position {
            s.stats.local_seeks += 1;
            return Ok(target);
        }
        if !s.metadata.seekable {
            return Err(SourceError::new(
                SourceOperation::Seek,
                SourceErrorKind::Unsupported,
            ));
        }
        let epoch = s.epoch.checked_add(1).ok_or(SourceError::new(
            SourceOperation::Seek,
            SourceErrorKind::Overflow,
        ))?;
        s.epoch = epoch;
        self.position = target;
        s.stats.consumer_position = target;
        s.stats.consumer_waiting = false;
        s.recovered_pending = false;
        s.recovery_active = false;
        s.received_end = target;
        s.overlap_end = target;
        s.stats.bytes_discarded += s.len as u64;
        s.head = 0;
        s.len = 0;
        s.eof = false;
        self.shared.command.send_replace(Command {
            epoch,
            offset: target,
            cancel: false,
        });
        self.shared.space.notify_one();
        drop(s);
        self.wait_ready(epoch)
            .map_err(|e| e.source(SourceOperation::Seek))?;
        self.position = target;
        if self.cancelled() {
            self.cancel_request();
            return Err(HttpFailure::new(HttpFailureKind::Cancelled).source(SourceOperation::Seek));
        }
        Ok(target)
    }
}
impl Drop for HttpByteSource {
    fn drop(&mut self) {
        self.cancel_request();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
            self.shared.lock().stats.workers_joined += 1;
            #[cfg(feature = "diagnostics")]
            diagnostics::event(2);
        }
        let mut s = self.shared.lock();
        s.buffer = Box::default();
        s.head = 0;
        s.len = 0;
        s.stats.buffer_releases += 1;
        #[cfg(feature = "diagnostics")]
        diagnostics::event(3);
    }
}
