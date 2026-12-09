//! Aggregate diagnostic-build counters. Not present in production builds/wheels.
use std::sync::atomic::{AtomicU64, Ordering};
static COUNTS: [AtomicU64; 12] = [const { AtomicU64::new(0) }; 12];
/// File create/drop, AVIO create/drop, read calls/bytes, seeks/size queries,
/// EOF/errors, format open/close. A single logical AVIO owns its CURRENT buffer.
pub fn source_counters() -> [u64; 12] {
    std::array::from_fn(|i| COUNTS[i].load(Ordering::Relaxed))
}
pub(crate) fn add(index: usize, count: u64) {
    COUNTS[index].fetch_add(count, Ordering::Relaxed);
}
static DECODERS: [AtomicU64; 2] = [const { AtomicU64::new(0) }; 2];
pub fn decoder_context_counters() -> [u64; 2] {
    std::array::from_fn(|i| DECODERS[i].load(Ordering::Acquire))
}
pub(crate) fn decoder_event(index: usize) {
    DECODERS[index].fetch_add(1, Ordering::Release);
}
