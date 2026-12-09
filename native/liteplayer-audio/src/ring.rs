#![forbid(unsafe_code)]
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
use std::time::Duration;

/// At most 8 MiB stereo payload; caller selects capacity, not product latency.
pub const MAX_RING_CAPACITY_FRAMES: usize = 1_048_576;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RingError {
    InvalidCapacity,
    CapacityOverflow,
    FormatMismatch,
    InvalidOffset,
    InvalidOutputBuffer,
    PrimitiveUnavailable,
}
impl std::fmt::Display for RingError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "PCM ring: {self:?}")
    }
}
impl std::error::Error for RingError {}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WriteStatus {
    Complete,
    Partial,
    Full,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct WriteResult {
    pub requested_frames: usize,
    pub written_frames: usize,
    pub remaining_frames: usize,
    /// Explicit continuation offset in the same block; no implicit restart.
    pub next_frame: usize,
    pub status: WriteStatus,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ReadResult {
    pub requested_frames: usize,
    pub read_frames: usize,
    pub remaining_frames: usize,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OutputFill {
    pub requested_frames: usize,
    pub media_frames: usize,
    pub silent_frames: usize,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct UnderrunCounters {
    pub events: u64,
    pub frames: u64,
}
impl UnderrunCounters {
    fn record(&mut self, silent_frames: usize) {
        if silent_frames != 0 {
            self.events = self.events.saturating_add(1);
            self.frames = self
                .frames
                .saturating_add(u64::try_from(silent_frames).unwrap_or(u64::MAX));
        }
    }
}

// One primitive slot is one whole frame, including stereo publication at wrap.
enum ProducerStorage {
    Mono(rtrb::Producer<f32>),
    Stereo(rtrb::Producer<[f32; 2]>),
}
enum ConsumerStorage {
    Mono(rtrb::Consumer<f32>),
    Stereo(rtrb::Consumer<[f32; 2]>),
}

/// Unsplit ownership exposes no data operation; split consumes this value once.
pub struct PcmRingBuffer {
    producer: PcmProducer,
    consumer: PcmConsumer,
}
impl PcmRingBuffer {
    pub fn new(format: PcmFormat, capacity_frames: usize) -> Result<Self, RingError> {
        let payload_bytes = checked_payload_bytes(format, capacity_frames)?;
        let (producer, consumer) = match format.channel_layout() {
            PcmChannelLayout::Mono => {
                let (p, c) = rtrb::RingBuffer::<f32>::new(capacity_frames);
                (ProducerStorage::Mono(p), ConsumerStorage::Mono(c))
            }
            PcmChannelLayout::Stereo => {
                let (p, c) = rtrb::RingBuffer::<[f32; 2]>::new(capacity_frames);
                (ProducerStorage::Stereo(p), ConsumerStorage::Stereo(c))
            }
        };
        Ok(Self {
            producer: PcmProducer {
                storage: producer,
                format,
                capacity_frames,
                payload_bytes,
            },
            consumer: PcmConsumer {
                storage: consumer,
                format,
                capacity_frames,
                payload_bytes,
                underruns: UnderrunCounters::default(),
            },
        })
    }
    pub fn split(self) -> (PcmProducer, PcmConsumer) {
        (self.producer, self.consumer)
    }
    pub fn format(&self) -> PcmFormat {
        self.producer.format()
    }
    pub fn capacity_frames(&self) -> usize {
        self.producer.capacity_frames()
    }
    pub fn payload_bytes(&self) -> usize {
        self.producer.payload_bytes()
    }
    pub fn capacity_duration(&self) -> Duration {
        self.producer.capacity_duration()
    }
}
fn checked_payload_bytes(format: PcmFormat, frames: usize) -> Result<usize, RingError> {
    let samples = frames
        .checked_mul(format.channels())
        .ok_or(RingError::CapacityOverflow)?;
    let bytes = samples
        .checked_mul(std::mem::size_of::<f32>())
        .ok_or(RingError::CapacityOverflow)?;
    if bytes > isize::MAX as usize {
        return Err(RingError::CapacityOverflow);
    }
    if frames == 0 || frames > MAX_RING_CAPACITY_FRAMES {
        return Err(RingError::InvalidCapacity);
    }
    Ok(bytes)
}
fn duration(frames: usize, format: PcmFormat) -> Duration {
    // frames <= MAX_RING_CAPACITY_FRAMES, so the nanosecond product fits u64.
    Duration::from_nanos(frames as u64 * 1_000_000_000 / format.sample_rate().get() as u64)
}

/// Exactly one producer; Send, !Sync and !Clone through the primitive contract.
/// ```
/// fn require_send<T: Send>() {}
/// require_send::<liteplayer_audio::PcmProducer>();
/// require_send::<liteplayer_audio::PcmConsumer>();
/// ```
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_audio::PcmProducer>();
/// ```
/// ```compile_fail
/// fn require_clone<T: Clone>() {}
/// require_clone::<liteplayer_audio::PcmProducer>();
/// ```
pub struct PcmProducer {
    storage: ProducerStorage,
    format: PcmFormat,
    capacity_frames: usize,
    payload_bytes: usize,
}
impl PcmProducer {
    pub const fn format(&self) -> PcmFormat {
        self.format
    }
    pub const fn capacity_frames(&self) -> usize {
        self.capacity_frames
    }
    pub const fn payload_bytes(&self) -> usize {
        self.payload_bytes
    }
    /// Momentary snapshot, not a synchronization primitive or transfer promise.
    pub fn free_frames(&self) -> usize {
        match &self.storage {
            ProducerStorage::Mono(p) => p.slots(),
            ProducerStorage::Stereo(p) => p.slots(),
        }
    }
    pub fn queued_frames(&self) -> usize {
        self.capacity_frames - self.free_frames()
    }
    pub fn capacity_duration(&self) -> Duration {
        duration(self.capacity_frames, self.format)
    }
    pub fn queued_duration(&self) -> Duration {
        duration(self.queued_frames(), self.format)
    }
    /// One bounded attempt, preserving unread PCM; caller retries at next_frame.
    pub fn write_block_from(
        &mut self,
        block: &PcmBlock,
        start_frame: usize,
    ) -> Result<WriteResult, RingError> {
        if block.format() != self.format {
            return Err(RingError::FormatMismatch);
        }
        let requested = block
            .frames()
            .checked_sub(start_frame)
            .ok_or(RingError::InvalidOffset)?;
        let frames = requested.min(self.free_frames());
        if frames != 0 {
            let channels = self.format.channels();
            let start = start_frame * channels;
            let source = &block.samples()[start..start + frames * channels];
            match &mut self.storage {
                ProducerStorage::Mono(p) => {
                    let mut chunk = p
                        .write_chunk(frames)
                        .map_err(|_| RingError::PrimitiveUnavailable)?;
                    let (first, second) = chunk.as_mut_slices();
                    let (a, b) = source.split_at(first.len());
                    first.copy_from_slice(a);
                    second.copy_from_slice(b);
                    chunk.commit_all();
                }
                ProducerStorage::Stereo(p) => {
                    let mut chunk = p
                        .write_chunk(frames)
                        .map_err(|_| RingError::PrimitiveUnavailable)?;
                    let (first, second) = chunk.as_mut_slices();
                    for (destination, source) in first
                        .iter_mut()
                        .chain(second)
                        .zip(source.as_chunks::<2>().0)
                    {
                        destination.copy_from_slice(source);
                    }
                    // A release publication exposes complete [L,R] frames only.
                    chunk.commit_all();
                }
            }
        }
        Ok(WriteResult {
            requested_frames: requested,
            written_frames: frames,
            remaining_frames: requested - frames,
            next_frame: start_frame + frames,
            status: if frames == requested {
                WriteStatus::Complete
            } else if frames == 0 {
                WriteStatus::Full
            } else {
                WriteStatus::Partial
            },
        })
    }
}

/// Exactly one consumer; dequeue is not playback and an empty read is not EOF.
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_audio::PcmConsumer>();
/// ```
/// ```compile_fail
/// fn require_clone<T: Clone>() {}
/// require_clone::<liteplayer_audio::PcmConsumer>();
/// ```
pub struct PcmConsumer {
    storage: ConsumerStorage,
    format: PcmFormat,
    capacity_frames: usize,
    payload_bytes: usize,
    underruns: UnderrunCounters,
}
impl PcmConsumer {
    pub const fn format(&self) -> PcmFormat {
        self.format
    }
    pub const fn capacity_frames(&self) -> usize {
        self.capacity_frames
    }
    pub const fn payload_bytes(&self) -> usize {
        self.payload_bytes
    }
    /// Momentary snapshot; actual read results determine transferred media.
    pub fn queued_frames(&self) -> usize {
        match &self.storage {
            ConsumerStorage::Mono(c) => c.slots(),
            ConsumerStorage::Stereo(c) => c.slots(),
        }
    }
    pub fn free_frames(&self) -> usize {
        self.capacity_frames - self.queued_frames()
    }
    pub fn capacity_duration(&self) -> Duration {
        duration(self.capacity_frames, self.format)
    }
    pub fn queued_duration(&self) -> Duration {
        duration(self.queued_frames(), self.format)
    }
    pub const fn underruns(&self) -> UnderrunCounters {
        self.underruns
    }
    /// Available prefix is copied; unfilled suffix is unchanged. No underrun event.
    pub fn read_into(&mut self, output: &mut [f32]) -> Result<ReadResult, RingError> {
        let channels = self.format.channels();
        if !output.len().is_multiple_of(channels) {
            return Err(RingError::InvalidOutputBuffer);
        }
        let requested = output.len() / channels;
        let frames = requested.min(self.queued_frames());
        if frames != 0 {
            match &mut self.storage {
                ConsumerStorage::Mono(c) => {
                    let chunk = c
                        .read_chunk(frames)
                        .map_err(|_| RingError::PrimitiveUnavailable)?;
                    let (first, second) = chunk.as_slices();
                    output[..first.len()].copy_from_slice(first);
                    output[first.len()..frames].copy_from_slice(second);
                    chunk.commit_all();
                }
                ConsumerStorage::Stereo(c) => {
                    let chunk = c
                        .read_chunk(frames)
                        .map_err(|_| RingError::PrimitiveUnavailable)?;
                    let (first, second) = chunk.as_slices();
                    for (destination, source) in output[..frames * 2]
                        .as_chunks_mut::<2>()
                        .0
                        .iter_mut()
                        .zip(first.iter().chain(second))
                    {
                        destination.copy_from_slice(source);
                    }
                    chunk.commit_all();
                }
            }
        }
        Ok(ReadResult {
            requested_frames: requested,
            read_frames: frames,
            remaining_frames: requested - frames,
        })
    }
    /// Output demand: copy media, zero every missing sample, count only shortages.
    pub fn fill_or_silence(&mut self, output: &mut [f32]) -> Result<OutputFill, RingError> {
        let read = self.read_into(output)?;
        output[read.read_frames * self.format.channels()..].fill(0.0);
        self.underruns.record(read.remaining_frames);
        Ok(OutputFill {
            requested_frames: read.requested_frames,
            media_frames: read.read_frames,
            silent_frames: read.remaining_frames,
        })
    }
}

#[cfg(test)]
mod tests {
    #![forbid(unsafe_code)]
    use super::*;
    #[test]
    fn consumer_local_underrun_counters_saturate_without_wrap() {
        let mut counters = UnderrunCounters {
            events: u64::MAX - 1,
            frames: u64::MAX - 2,
        };
        counters.record(4);
        counters.record(1);
        counters.record(0);
        assert_eq!(
            counters,
            UnderrunCounters {
                events: u64::MAX,
                frames: u64::MAX
            }
        );
    }
}
