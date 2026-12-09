#![forbid(unsafe_code)]
use std::{num::NonZeroU32, time::Duration};

/// 256 KiB maximum sample storage for stereo, well above typical AAC frames/delay.
pub const MAX_PCM_BLOCK_FRAMES: usize = 32768;
/// Reusable default chunk: 32 KiB stereo, enough for certified AAC conversion.
pub const DEFAULT_PCM_BLOCK_FRAMES: usize = 4096;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PcmChannelLayout {
    Mono,
    Stereo,
}
impl PcmChannelLayout {
    pub const fn channels(self) -> usize {
        match self {
            Self::Mono => 1,
            Self::Stereo => 2,
        }
    }
}

/// Sample representation is always interleaved f32; rate is explicitly variable.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PcmFormat {
    sample_rate: NonZeroU32,
    channel_layout: PcmChannelLayout,
}
impl PcmFormat {
    pub fn new(sample_rate: u32, channel_layout: PcmChannelLayout) -> Result<Self, PcmError> {
        Ok(Self {
            sample_rate: NonZeroU32::new(sample_rate).ok_or(PcmError::InvalidSampleRate)?,
            channel_layout,
        })
    }
    pub const fn sample_rate(self) -> NonZeroU32 {
        self.sample_rate
    }
    pub const fn channel_layout(self) -> PcmChannelLayout {
        self.channel_layout
    }
    pub const fn channels(self) -> usize {
        self.channel_layout.channels()
    }
    pub fn samples_for_frames(self, frames: usize) -> Result<usize, PcmError> {
        let samples = frames
            .checked_mul(self.channels())
            .ok_or(PcmError::CapacityOverflow)?;
        let bytes = samples
            .checked_mul(std::mem::size_of::<f32>())
            .ok_or(PcmError::CapacityOverflow)?;
        if bytes > isize::MAX as usize {
            return Err(PcmError::CapacityOverflow);
        }
        if frames > MAX_PCM_BLOCK_FRAMES {
            return Err(PcmError::BlockTooLarge);
        }
        Ok(samples)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PcmError {
    InvalidSampleRate,
    CapacityOverflow,
    BlockTooLarge,
    CapacityExceeded,
    AllocationFailed,
    InvalidLength,
}
impl std::fmt::Display for PcmError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "PCM contract: {self:?}")
    }
}
impl std::error::Error for PcmError {}

/// Rust-owned f32 interleaved chunk, independent of any backend lifetime.
/// Capacity is fixed at construction (in frames), never grows during use.
/// ```
/// fn require_send_sync<T: Send + Sync>() {}
/// require_send_sync::<liteplayer_core::PcmBlock>();
/// ```
/// ```compile_fail
/// fn require_clone<T: Clone>() {}
/// require_clone::<liteplayer_core::PcmBlock>();
/// ```
pub struct PcmBlock {
    format: PcmFormat,
    storage: Box<[f32]>,
    frames: usize,
}
impl PcmBlock {
    pub fn new(format: PcmFormat) -> Result<Self, PcmError> {
        Self::with_capacity(format, DEFAULT_PCM_BLOCK_FRAMES)
    }
    pub fn with_capacity(format: PcmFormat, capacity_frames: usize) -> Result<Self, PcmError> {
        let count = format.samples_for_frames(capacity_frames)?;
        let mut samples = Vec::new();
        samples
            .try_reserve_exact(count)
            .map_err(|_| PcmError::AllocationFailed)?;
        samples.resize(count, 0.0);
        Ok(Self {
            format,
            storage: samples.into_boxed_slice(),
            frames: 0,
        })
    }
    pub const fn format(&self) -> PcmFormat {
        self.format
    }
    pub const fn frames(&self) -> usize {
        self.frames
    }
    /// Capacity in frames, not total channel samples.
    pub fn capacity(&self) -> usize {
        self.storage.len() / self.format.channels()
    }
    pub fn samples(&self) -> &[f32] {
        &self.storage[..self.frames * self.format.channels()]
    }
    pub fn samples_mut(&mut self) -> &mut [f32] {
        &mut self.storage[..self.frames * self.format.channels()]
    }
    pub fn clear(&mut self) {
        self.frames = 0;
    }
    /// Validates frame/sample/byte bounds before exposing initialized output.
    /// Capacity cannot change; resize zeros the active range for native output.
    pub fn resize_frames(&mut self, frames: usize) -> Result<(), PcmError> {
        let samples = self.format.samples_for_frames(frames)?;
        if frames > self.capacity() {
            return Err(PcmError::CapacityExceeded);
        }
        self.storage[..samples].fill(0.0);
        self.frames = frames;
        Ok(())
    }
    /// May only reduce the active length after a producer writes fewer frames.
    pub fn truncate_frames(&mut self, frames: usize) -> Result<(), PcmError> {
        if frames > self.frames {
            return Err(PcmError::InvalidLength);
        }
        self.frames = frames;
        Ok(())
    }
    /// Chunk duration from frames/rate, rounded down to nanoseconds; no media PTS.
    pub fn duration(&self) -> Duration {
        Duration::from_nanos(
            (self.frames as u64 * 1_000_000_000) / self.format.sample_rate.get() as u64,
        )
    }
}
impl std::fmt::Debug for PcmBlock {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PcmBlock")
            .field("format", &self.format)
            .field("frames", &self.frames)
            .field("capacity_frames", &self.capacity())
            .finish()
    }
}
