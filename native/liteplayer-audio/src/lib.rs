//! Bounded PCM buffering and confirmed output-consumption accounting, without devices.
//! PCM contracts come from core; no FFmpeg or engine implementation is imported.

#![forbid(unsafe_code)]

mod clock;
pub mod handoff;
mod output_model;
mod ring;
pub use clock::OutputFrameClock;
pub use output_model::{
    ConsumptionDelta, MAX_PENDING_OUTPUT_SUBMISSIONS, OutputClockSnapshot, OutputConsumptionModel,
    OutputModelError, OutputSubmission,
};
pub use ring::{
    MAX_RING_CAPACITY_FRAMES, OutputFill, PcmConsumer, PcmProducer, PcmRingBuffer, ReadResult,
    RingError, UnderrunCounters, WriteResult, WriteStatus,
};

/// Identifies the isolated engine architecture; it does not imply playback support.
pub const ENGINE_GENERATION: &str = "audio-engine-v2";
