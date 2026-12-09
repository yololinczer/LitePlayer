//! Fixed, reliable media facts. Written on the media worker, read by control;
//! no callback access and no best-effort event queue.
use crate::MediaReport;
use liteplayer_core::{MediaPosition, MediaTimelineEpoch};
use std::sync::{
    Mutex,
    atomic::{AtomicBool, AtomicU64, Ordering},
};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(u64)]
pub enum EofStage {
    #[default]
    Producing = 0,
    DemuxEof,
    DecoderDraining,
    DecoderDrained,
    ConverterDraining,
    ConverterDrained,
    ProducerSealed,
    TailPending,
    TerminalReady,
    TerminalCommitted,
    NativeDrained,
    Ended,
}
#[derive(Clone, Copy, Debug)]
pub struct FiniteSummary {
    pub epoch: Option<MediaTimelineEpoch>,
    pub origin_pts: Option<i64>,
    pub sample_rate: u32,
    pub decoded_samples: u64,
    pub trimmed_samples: u64,
    pub playable_samples: u64,
    pub converter_tail: u64,
    pub selected_stream: usize,
    pub actual: MediaPosition,
    pub endpoint: MediaPosition,
    pub media: MediaReport,
}
#[derive(Clone, Copy, Debug, Default)]
pub struct EofSnapshot {
    pub stage: EofStage,
    pub summary: Option<FiniteSummary>,
    pub ended_count: u64,
    pub flush_count: u64,
    pub session_flushes: u64,
    pub identity: Option<liteplayer_engine::TerminalIdentity>,
    pub terminal_watermark: Option<u64>,
    pub media_times_ns: [u64; 6],
    pub owner_times_ns: [u64; 4],
    pub startup_ns: [u64; 4],
    pub horizon: Option<MediaPosition>,
}
pub(crate) struct FiniteFacts {
    pub epoch: AtomicU64,
    pub started: std::time::Instant,
    pub startup: [AtomicU64; 3],
    pub stage_value: AtomicU64,
    pub retire: AtomicU64,
    pub position_available: AtomicBool,
    pub playable_samples: AtomicU64,
    pub sample_rate: AtomicU64,
    pub summary: Mutex<Option<FiniteSummary>>,
    pub times: [AtomicU64; 7],
}
impl FiniteFacts {
    pub fn new() -> Self {
        Self {
            epoch: AtomicU64::new(0),
            started: std::time::Instant::now(),
            startup: std::array::from_fn(|_| AtomicU64::new(0)),
            stage_value: AtomicU64::new(0),
            retire: AtomicU64::new(0),
            position_available: AtomicBool::new(false),
            playable_samples: AtomicU64::new(0),
            sample_rate: AtomicU64::new(0),
            summary: Mutex::new(None),
            times: std::array::from_fn(|_| AtomicU64::new(0)),
        }
    }
    pub fn publish(&self, summary: FiniteSummary) {
        *self.summary.lock().unwrap_or_else(|p| p.into_inner()) = Some(summary);
    }
    pub fn get(&self, epoch: MediaTimelineEpoch) -> Option<FiniteSummary> {
        self.summary
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .filter(|s| s.epoch == Some(epoch))
    }
    pub fn elapsed(&self) -> u64 {
        self.started.elapsed().as_nanos().min(u64::MAX as u128) as u64
    }
    pub fn stage(&self, stage: EofStage, _elapsed: u64) {
        let elapsed = self.elapsed();
        self.times[stage as usize - 1].store(elapsed, Ordering::Release);
        self.stage_value.store(stage as u64, Ordering::Release);
    }
}

impl Default for FiniteSummary {
    fn default() -> Self {
        Self {
            epoch: None,
            origin_pts: None,
            sample_rate: 0,
            decoded_samples: 0,
            trimmed_samples: 0,
            playable_samples: 0,
            converter_tail: 0,
            selected_stream: 0,
            actual: MediaPosition::ZERO,
            endpoint: MediaPosition::ZERO,
            media: MediaReport::default(),
        }
    }
}
