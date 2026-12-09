//! Scalar lifetime accounting, never authority or an input injection port.
use std::sync::atomic::{AtomicU64, Ordering};
static COUNTS: [AtomicU64; 4] = [const { AtomicU64::new(0) }; 4];
static LIVE: AtomicU64 = AtomicU64::new(0);
static PEAK: AtomicU64 = AtomicU64::new(0);
pub fn worker_counters() -> [u64; 6] {
    [
        COUNTS[0].load(Ordering::Acquire),
        COUNTS[1].load(Ordering::Acquire),
        COUNTS[2].load(Ordering::Acquire),
        COUNTS[3].load(Ordering::Acquire),
        LIVE.load(Ordering::Acquire),
        PEAK.load(Ordering::Acquire),
    ]
}
pub(crate) fn event(index: usize) {
    COUNTS[index].fetch_add(1, Ordering::AcqRel);
    if index == 0 {
        let n = LIVE.fetch_add(1, Ordering::AcqRel) + 1;
        PEAK.fetch_max(n, Ordering::AcqRel);
    }
    if index == 1 {
        LIVE.fetch_sub(1, Ordering::AcqRel);
    }
}
