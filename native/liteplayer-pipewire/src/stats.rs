#![forbid(unsafe_code)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum BackendState {
    #[default]
    Created,
    Connecting,
    Ready,
    Running,
    Paused,
    Draining,
    Stopped,
    Failed,
    Closed,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct OutputStats {
    pub process_callbacks: u64,
    pub buffers_dequeued: u64,
    pub buffers_queued: u64,
    pub requested_frames: u64,
    pub media_frames_filled: u64,
    pub silent_frames_filled: u64,
    pub accepted_application_frames: u64,
    pub accepted_media_frames: u64,
    pub accepted_silent_frames: u64,
    pub underrun_events: u64,
    pub underrun_frames: u64,
    pub native_errors: u64,
    pub matched_drains: u64,
    pub state_transitions: u64,
    pub min_requested_frames: u64,
    pub max_requested_frames: u64,
    pub min_capacity_bytes: u64,
    pub max_capacity_bytes: u64,
}
/// Terminal native stream barrier; not physical rendering or continuous time.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TerminalDrain {
    pub stream_epoch: u64,
    pub batch: u64,
    pub sealed_watermark: u64,
    pub terminal_watermark: u64,
    pub terminal_delta: u64,
}
/// Owner-visible finite output lifecycle. Ready is not yet a native drain.
/// Producer EOF/sealing is an upstream fact, independent of this output budget.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TerminalState {
    Open,
    Ready(TerminalBatch),
    Committed(TerminalBatch),
    Completed(TerminalDrain),
    Closed,
}
/// Uses the existing checked per-stream batch counter; no second identity clock.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TerminalBatch {
    pub native_epoch: std::num::NonZeroU64,
    pub batch: std::num::NonZeroU64,
    pub sealed_watermark: u64,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct BatchResult {
    pub stats: OutputStats,
    pub drain: TerminalDrain,
}
