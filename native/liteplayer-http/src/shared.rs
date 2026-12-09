use crate::HttpFailure;
use std::{
    sync::{Arc, Condvar, Mutex, MutexGuard},
    time::Instant,
};
use tokio::sync::{Notify, watch};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct HttpStatistics {
    pub entity_length: Option<u64>,
    pub strong_entity: bool,
    pub authorization_refreshes: u64,
    pub consumer_position: u64,
    pub delivered_bytes: u64,
    pub request_attempt: u64,
    pub recovery_episodes: u64,
    pub recovery_started_ns: u64,
    pub recovery_finished_ns: u64,
    pub recovery_total_ns: u64,
    pub recovery_attempts: u64,
    pub successful_recoveries: u64,
    pub last_successful_attempt: u64,
    pub failed_recoveries: u64,
    pub recovery_discarded_bytes: u64,
    pub bytes_redownloaded: u64,
    pub last_recovery_offset: u64,
    pub flow: SourceFlowState,
    pub consumer_waiting: bool,
    pub capacity: usize,
    pub buffered_bytes: usize,
    pub max_occupancy: usize,
    pub max_body_frame: usize,
    pub request_start_ns: u64,
    pub bytes_received: u64,
    pub bytes_discarded: u64,
    pub requests: u64,
    pub range_requests: u64,
    pub redirects: u64,
    pub seeks: u64,
    pub local_seeks: u64,
    pub consumer_waits: u64,
    pub consumer_wait_ns: u64,
    pub producer_waits: u64,
    pub producer_wait_ns: u64,
    pub workers_created: u64,
    pub workers_joined: u64,
    pub workers_exited: u64,
    pub buffer_releases: u64,
    pub transport_epoch: u64,
    pub stale_publications: u64,
    pub stale_rejected: u64,
    pub headers_ns: u64,
    pub first_byte_ns: u64,
    pub eof: bool,
    pub failure: Option<HttpFailure>,
}
/// Bounded playback facts, with no headers, URL or provider identity.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(u8)]
pub enum SourceFlowState {
    #[default]
    WaitingForBytes,
    Flowing,
    Recovering,
    Eof,
    Failed,
    Cancelled,
}
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Metadata {
    pub length: Option<u64>,
    pub seekable: bool,
}
#[derive(Clone, Copy, Debug)]
pub(crate) struct Command {
    pub epoch: u64,
    pub offset: u64,
    pub cancel: bool,
}
pub(crate) struct State {
    pub buffer: Box<[u8]>,
    pub head: usize,
    pub len: usize,
    pub epoch: u64,
    pub ready: u64,
    pub metadata: Metadata,
    pub eof: bool,
    pub cancelled: bool,
    pub recovered_pending: bool,
    pub recovery_active: bool,
    pub recovery_progress_at: u64,
    pub received_end: u64,
    pub overlap_end: u64,
    pub stats: HttpStatistics,
}
pub(crate) struct Shared {
    pub state: Mutex<State>,
    pub data: Condvar,
    pub space: Notify,
    pub command: watch::Sender<Command>,
    pub started: Instant,
    pub wake: Option<Arc<dyn Fn() + Send + Sync>>,
}
impl Shared {
    pub fn notify_flow(&self) {
        if let Some(wake) = &self.wake {
            wake();
        }
    }
    pub fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }
    pub(crate) fn revoke(&self) {
        let mut s = self.lock();
        s.cancelled = true;
        s.stats.failure = Some(HttpFailure::new(crate::HttpFailureKind::Cancelled));
        s.stats.flow = SourceFlowState::Failed;
        s.len = 0;
        self.data.notify_all();
        drop(s);
        self.notify_flow();
    }
    pub fn fail(&self, epoch: u64, failure: HttpFailure) {
        let mut s = self.lock();
        if s.epoch == epoch && s.stats.failure.is_none() {
            if s.stats.recovery_started_ns > s.stats.recovery_finished_ns {
                let now = self.started.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
                s.stats.recovery_total_ns = s
                    .stats
                    .recovery_total_ns
                    .saturating_add(now.saturating_sub(s.stats.recovery_started_ns));
                s.stats.recovery_finished_ns = now;
            }
            s.stats.failure = Some(failure);
            s.stats.flow = SourceFlowState::Failed;
            s.stats.failed_recoveries += u64::from(s.recovery_active);
            s.recovery_active = false;
        }
        self.data.notify_all();
        drop(s);
        self.notify_flow();
    }
}
#[derive(Clone)]
pub struct HttpMonitor(pub(crate) Arc<Shared>);
impl std::fmt::Debug for HttpMonitor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        self.snapshot().fmt(f)
    }
}
impl HttpMonitor {
    pub fn snapshot(&self) -> HttpStatistics {
        let s = self.0.lock();
        let mut stats = s.stats;
        stats.buffered_bytes = s.len;
        stats.transport_epoch = s.epoch;
        stats.eof = s.eof;
        stats
    }
}
/// Aggregate flow facts and irreversible terminal retirement. No request/seek API.
#[derive(Clone, Default, Debug)]
pub struct HttpObserver(pub(crate) Arc<Mutex<Option<HttpMonitor>>>);
impl HttpObserver {
    /// Control calls only after terminal commitment or irrevocable generation
    /// cancellation: no future media byte is required. Cancels the current
    /// request/backoff and wakes blocked readers before session owners join.
    pub fn retire_transport(&self) {
        let owner = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(monitor) = owner.as_ref() {
            let mut s = monitor.0.lock();
            s.cancelled = true;
            s.recovery_active = false;
            s.stats.flow = SourceFlowState::Cancelled;
            monitor.0.command.send_replace(Command {
                epoch: s.epoch,
                offset: s.stats.consumer_position,
                cancel: true,
            });
            monitor.0.space.notify_one();
            monitor.0.data.notify_all();
        }
    }
    pub fn snapshot(&self) -> Option<HttpStatistics> {
        self.0
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .as_ref()
            .map(HttpMonitor::snapshot)
    }
}
