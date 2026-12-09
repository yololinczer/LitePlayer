//! Test-only instrumentation of the actual foreign process callback on its owner thread.
use liteplayer_audio::OutputFill;
use std::{
    alloc::{GlobalAlloc, Layout, System},
    cell::{Cell, RefCell},
    time::Instant,
};
thread_local! {
    static ACTIVE:Cell<bool>=const {Cell::new(false)};
    static COUNTS:Cell<[u64;4]>=const {Cell::new([0;4])};
    static RECLAIMS:Cell<u64>=const {Cell::new(0)};
    static EXPECTED:RefCell<Option<Expected>>=const {RefCell::new(None)};
}
struct Expected {
    samples: Box<[f32]>,
    offset: usize,
    mismatches: u64,
}
#[cfg(test)]
pub(super) fn expect(samples: Vec<f32>) {
    EXPECTED.with(|v| {
        *v.borrow_mut() = Some(Expected {
            samples: samples.into_boxed_slice(),
            offset: 0,
            mismatches: 0,
        })
    });
}
#[cfg(test)]
pub(super) fn observed() -> (usize, u64) {
    EXPECTED.with(|v| {
        v.borrow()
            .as_ref()
            .map_or((0, 0), |e| (e.offset, e.mismatches))
    })
}
pub(super) fn observe(samples: &[f32], fill: OutputFill) {
    #[cfg(feature = "diagnostics")]
    super::diagnostics::observe(samples, fill);
    EXPECTED.with(|v| {
        if let Some(e) = v.borrow_mut().as_mut() {
            for &sample in &samples[..fill.media_frames * 2] {
                if e.samples
                    .get(e.offset)
                    .is_none_or(|&s| s.to_bits() != sample.to_bits())
                {
                    e.mismatches += 1;
                }
                e.offset += 1;
            }
            for &sample in &samples[fill.media_frames * 2..] {
                if sample.to_bits() != 0 {
                    e.mismatches += 1;
                }
            }
        }
    });
}
struct Allocator;
fn record(index: usize) {
    if ACTIVE.try_with(Cell::get).unwrap_or(false) {
        let _ = COUNTS.try_with(|c| {
            let mut n = c.get();
            n[index] += 1;
            c.set(n);
        });
    }
}
// SAFETY: all allocation requests are forwarded unchanged to System; accounting is TLS-only
// integer mutation and allocates nothing. This allocator is compiled only into crate unit tests.
unsafe impl GlobalAlloc for Allocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        record(0);
        #[cfg(feature = "diagnostics")]
        super::diagnostics::allocate(layout.size());
        // SAFETY: caller supplied valid layout; identical underlying allocator contract.
        unsafe { System.alloc(layout) }
    }
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        record(0);
        #[cfg(feature = "diagnostics")]
        super::diagnostics::allocate(layout.size());
        // SAFETY: unchanged valid layout; System initializes allocated bytes.
        unsafe { System.alloc_zeroed(layout) }
    }
    unsafe fn realloc(&self, p: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        record(1);
        #[cfg(feature = "diagnostics")]
        {
            super::diagnostics::release(layout.size());
            super::diagnostics::allocate(new_size);
        }
        // SAFETY: pointer/layout/new_size belong to caller's System allocation contract.
        unsafe { System.realloc(p, layout, new_size) }
    }
    unsafe fn dealloc(&self, p: *mut u8, layout: Layout) {
        if ACTIVE.try_with(Cell::get).unwrap_or(false) {
            let _ = RECLAIMS.try_with(|v| v.set(v.get().saturating_add(1)));
        }
        #[cfg(feature = "diagnostics")]
        super::diagnostics::release(layout.size());
        // SAFETY: every allocation above originates in System; pointer/layout unchanged.
        unsafe { System.dealloc(p, layout) }
    }
}
#[global_allocator]
static ALLOCATOR: Allocator = Allocator;
pub(super) struct Scope {
    started: Instant,
    previous: bool,
}
impl Scope {
    pub(super) fn enter() -> Self {
        let started = Instant::now();
        #[cfg(feature = "diagnostics")]
        super::diagnostics::active(true);
        let previous = ACTIVE.with(|a| a.replace(true));
        Self { started, previous }
    }
}
impl Drop for Scope {
    fn drop(&mut self) {
        ACTIVE.with(|a| a.set(self.previous));
        #[cfg(feature = "diagnostics")]
        super::diagnostics::active(false);
        let ns = self.started.elapsed().as_nanos().min(u64::MAX as u128) as u64;
        COUNTS.with(|c| {
            let mut n = c.get();
            n[2] += 1;
            n[3] = n[3].max(ns);
            c.set(n);
        });
    }
}
pub(super) fn snapshot() -> [u64; 4] {
    COUNTS.with(Cell::get)
}
pub(super) fn reclaims() -> u64 {
    RECLAIMS.with(Cell::get)
}
