//! Feature-gated measurement. Fixed TLS counters, no histories in measured process.
use std::{
    cell::Cell,
    sync::atomic::{AtomicUsize, Ordering},
};
thread_local! {
    static LIVE:Cell<[i64;7]>=const {Cell::new([0;7])};
    static TOTAL:Cell<[[u64;7];2]>=const {Cell::new([[0;7];2])};
    static PATTERN:Cell<Option<f32>>=const {Cell::new(None)};
    static SEQUENCE:Cell<bool>=const {Cell::new(false)};
    static SEQUENCE_NEXT:Cell<u64>=const {Cell::new(0)};
    static PCM_HASH:Cell<u64>=const {Cell::new(14695981039346656037)};
    static SEQUENCE_ERRORS:Cell<u64>=const {Cell::new(0)};
    static SCANNED:Cell<[u64;2]>=const {Cell::new([0;2])};
}
static CALLBACK_ACTIVE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
pub fn callback_active() -> bool {
    CALLBACK_ACTIVE.load(Ordering::Acquire)
}
pub(super) fn active(value: bool) {
    CALLBACK_ACTIVE.store(value, Ordering::Release);
}
static RUST_BYTES: AtomicUsize = AtomicUsize::new(0);
pub(super) fn allocate(n: usize) {
    RUST_BYTES.fetch_add(n, Ordering::Relaxed);
}
pub(super) fn release(n: usize) {
    RUST_BYTES.fetch_sub(n, Ordering::Relaxed);
}
pub(super) fn count(i: usize, d: i64) {
    LIVE.with(|c| {
        let mut v = c.get();
        v[i] += d;
        c.set(v);
    });
    TOTAL.with(|c| {
        let mut v = c.get();
        v[usize::from(d < 0)][i] += 1;
        c.set(v);
    });
}
pub fn expect_sequence(sequence: bool) {
    SEQUENCE.with(|c| c.set(sequence));
    SEQUENCE_NEXT.with(|c| c.set(0));
    PCM_HASH.with(|c| c.set(14695981039346656037));
    SEQUENCE_ERRORS.with(|c| c.set(0));
}
pub fn expect_pattern(generation: Option<u64>) {
    PATTERN.with(|c| c.set(generation.map(|g| g as f32 * 1.0e-10)));
}
pub(super) fn observe(samples: &[f32], fill: liteplayer_audio::OutputFill) {
    let observer = OBSERVER.load(std::sync::atomic::Ordering::Acquire);
    if observer == 0 {
        return;
    }
    // Diagnostic-only constant-space sequence/digest audit, no allocations.
    if observer >= 2 {
        PCM_HASH.with(|h| {
            let mut hash = h.get();
            for sample in &samples[..fill.media_frames * 2] {
                for byte in sample.to_bits().to_le_bytes() {
                    hash = (hash ^ u64::from(byte)).wrapping_mul(1099511628211);
                }
            }
            h.set(hash);
        });
        if SEQUENCE.with(Cell::get) {
            SEQUENCE_NEXT.with(|n| {
                let mut next = n.get();
                let mut errors = 0;
                for pair in samples[..fill.media_frames * 2].as_chunks::<2>().0 {
                    let value = f32::from_bits(0x20000000 + (next % 16_777_216) as u32);
                    errors += u64::from(
                        pair[0].to_bits() != value.to_bits()
                            || pair[1].to_bits() != (-2.0 * value).to_bits(),
                    );
                    next += 1;
                }
                n.set(next);
                SEQUENCE_ERRORS.with(|e| e.set(e.get() + errors));
            });
        }
    }
    if let Some(value) = PATTERN.with(Cell::get) {
        SCANNED.with(|c| {
            let mut counts = c.get();
            for pair in samples[..fill.media_frames * 2].as_chunks::<2>().0 {
                counts[0] += 1;
                counts[1] += u64::from(
                    pair[0].to_bits() != value.to_bits()
                        || pair[1].to_bits() != (-2.0 * value).to_bits(),
                );
            }
            for &v in &samples[fill.media_frames * 2..] {
                counts[1] += u64::from(v.to_bits() != 0);
            }
            c.set(counts);
        });
    }
}
#[derive(Clone, Copy, Debug)]
pub struct Snapshot {
    pub owners: [i64; 7],
    pub sources: [u64; 4],
    pub sequence_frames: u64,
    pub sequence_errors: u64,
    pub pcm_hash: u64,
    pub totals: [[u64; 7]; 2],
    pub callback: [u64; 4],
    pub callback_reclaims: u64,
    pub checked_frames: u64,
    pub wrong_frames: u64,
    pub rust_live_bytes: usize,
    pub allocator_in_use: usize,
    pub cpu_ns: u64,
}
unsafe extern "C" {
    fn lp_pw_allocator_in_use() -> usize;
    fn lp_pw_thread_cpu_ns() -> u64;
}
pub fn thread_cpu_ns() -> u64 {
    // SAFETY: scalar thread CPU clock, no pointers or callback interaction.
    unsafe { lp_pw_thread_cpu_ns() }
}
pub fn snapshot() -> Snapshot {
    let scanned = SCANNED.with(Cell::get);
    Snapshot {
        owners: LIVE.with(Cell::get),
        sources: source_counts(),
        sequence_frames: SEQUENCE_NEXT.with(Cell::get),
        sequence_errors: SEQUENCE_ERRORS.with(Cell::get),
        pcm_hash: PCM_HASH.with(Cell::get),
        totals: TOTAL.with(Cell::get),
        callback: super::audit::snapshot(),
        callback_reclaims: super::audit::reclaims(),
        checked_frames: scanned[0],
        wrong_frames: scanned[1],
        rust_live_bytes: RUST_BYTES.load(Ordering::Relaxed),
        // SAFETY: scalar glibc allocator diagnostic outside process callback.
        allocator_in_use: unsafe { lp_pw_allocator_in_use() },
        cpu_ns: thread_cpu_ns(),
    }
}

// Resource attribution is opt-in and absent from non-diagnostic builds.
static OBSERVER: std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(2);
static TRACE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
static PHASE_MEMORY: [std::sync::atomic::AtomicU64; 60] =
    [const { std::sync::atomic::AtomicU64::new(0) }; 60];
/// 0 disables optional sample scans; 1 retains AE2.9 pattern observer only;
/// 2 includes AE2.10 hash/ordinal scans. Global live-byte accounting stays on.
pub fn resource_observer(level: u8) {
    OBSERVER.store(level, std::sync::atomic::Ordering::Release);
}
pub fn resource_trace(enabled: bool) {
    TRACE.store(enabled, std::sync::atomic::Ordering::Release);
}
pub fn memory() -> [u64; 10] {
    unsafe extern "C" {
        fn lp_pw_memory(out: *mut u64);
    }
    let mut out = [0; 10];
    // SAFETY: diagnostic-only synchronous scalar copy into exactly ten u64 slots.
    unsafe {
        lp_pw_memory(out.as_mut_ptr());
    }
    out
}
pub fn source_counts() -> [u64; 4] {
    unsafe extern "C" {
        fn lp_pw_resource_source_counts(out: *mut u64);
    }
    let mut out = [0; 4];
    // SAFETY: diagnostic-only copy into four initialized scalar slots; owner TLS.
    unsafe {
        lp_pw_resource_source_counts(out.as_mut_ptr());
    }
    out
}
pub fn resource_phase(index: usize) {
    if TRACE.load(std::sync::atomic::Ordering::Acquire) && index < 6 {
        for (slot, value) in PHASE_MEMORY[index * 10..index * 10 + 10]
            .iter()
            .zip(memory())
        {
            slot.store(value, std::sync::atomic::Ordering::Release);
        }
    }
}
pub fn resource_phases() -> [[u64; 10]; 6] {
    std::array::from_fn(|i| {
        std::array::from_fn(|j| PHASE_MEMORY[i * 10 + j].load(std::sync::atomic::Ordering::Acquire))
    })
}
pub fn trim_diagnostic() -> i32 {
    unsafe extern "C" {
        fn lp_pw_trim_diagnostic() -> i32;
    }
    // SAFETY: opt-in diagnostic allocator operation, never used by production.
    unsafe { lp_pw_trim_diagnostic() }
}
pub fn malloc_info_diagnostic(path: &std::ffi::CStr) -> i32 {
    unsafe extern "C" {
        fn lp_pw_malloc_info_diagnostic(path: *const std::ffi::c_char) -> i32;
    }
    // SAFETY: nul-terminated borrowed path lives through synchronous file write.
    unsafe { lp_pw_malloc_info_diagnostic(path.as_ptr()) }
}
pub fn input_ready() -> bool {
    unsafe extern "C" {
        fn lp_pw_diagnostic_input_ready() -> i32;
    }
    // SAFETY: diagnostic-only zero-time scalar stdin readiness; no pointer/owner.
    unsafe { lp_pw_diagnostic_input_ready() != 0 }
}
