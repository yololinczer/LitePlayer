//! Explicit, bounded off-RT PCM analysis. No Python, FFmpeg or output ownership.
#![forbid(unsafe_code)]
use std::sync::{
    Mutex, OnceLock,
    atomic::{AtomicBool, AtomicUsize, Ordering},
};

pub const POLICY_REVISION: u32 = 1;
pub const ANALYSIS_RATE: usize = 8000;
pub const WINDOW: usize = ANALYSIS_RATE;
pub const RADIUS: usize = ANALYSIS_RATE / 4;
/// One current pair plus a cancelled active-actor reader's retained pair.
/// One scratch array, allocator rounding and all slot/owner metadata are charged.
/// Separate from the base PreparedSource CRE; never consumes its headroom.
pub const SOURCE_SHIFT_ALIGNMENT_BUDGET: usize = 256 * 1024;
const SCRATCH: usize = 2 * RADIUS + 1;
const _: () = assert!(
    (WINDOW * 4 + RADIUS * 4 + SCRATCH) * 4 + 16384 + 5 * 4239 < SOURCE_SHIFT_ALIGNMENT_BUDGET
);
static LIVE_JOBS: AtomicUsize = AtomicUsize::new(0);
static PEAK_JOBS: AtomicUsize = AtomicUsize::new(0);
pub fn live_jobs() -> usize {
    LIVE_JOBS.load(Ordering::Acquire)
}
pub fn peak_jobs() -> usize {
    PEAK_JOBS.load(Ordering::Acquire)
}
struct Slot;
impl Slot {
    fn acquire() -> Option<Self> {
        let mut old = LIVE_JOBS.load(Ordering::Acquire);
        loop {
            if old >= 2 {
                return None;
            }
            match LIVE_JOBS.compare_exchange_weak(old, old + 1, Ordering::AcqRel, Ordering::Acquire)
            {
                Ok(_) => {
                    PEAK_JOBS.fetch_max(old + 1, Ordering::AcqRel);
                    return Some(Self);
                }
                Err(observed) => old = observed,
            }
        }
    }
}
impl Drop for Slot {
    fn drop(&mut self) {
        LIVE_JOBS.fetch_sub(1, Ordering::AcqRel);
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct AlignmentResult {
    pub offset_samples: i32,
    pub confidence: f64,
    pub ambiguity: f64,
    pub energy: f64,
    pub consistent: bool,
    pub certified: bool,
    pub revision: u32,
}
struct Window {
    start: u64,
    next: u64,
    samples: Box<[f32]>,
    written: usize,
    sum: f64,
    count: u32,
    invalid: bool,
}
fn zeros(len: usize) -> Option<Box<[f32]>> {
    let mut samples = Vec::new();
    samples.try_reserve_exact(len).ok()?;
    samples.resize(len, 0.);
    Some(samples.into_boxed_slice())
}
impl Window {
    fn new(start: u64, len: usize) -> Option<Self> {
        Some(Self {
            start,
            next: start,
            samples: zeros(len)?,
            written: 0,
            sum: 0.,
            count: 0,
            invalid: false,
        })
    }
    fn record(&mut self, first: u64, stereo: &[f32]) {
        for (index, pair) in stereo.as_chunks::<2>().0.iter().enumerate() {
            let n = first.saturating_add(index as u64);
            if n < self.start || self.written == self.samples.len() {
                continue;
            }
            if n != self.next || !pair[0].is_finite() || !pair[1].is_finite() {
                self.invalid = true;
                return;
            }
            self.next += 1;
            self.sum += (f64::from(pair[0]) + f64::from(pair[1])) * 0.5;
            self.count += 1;
            if self.count == 6 {
                self.samples[self.written] = (self.sum / 6.) as f32;
                self.written += 1;
                self.sum = 0.;
                self.count = 0;
            }
        }
    }
    fn complete(&self) -> bool {
        self.invalid || self.written == self.samples.len()
    }
}
/// One job shared by the two existing media actors. No third decoder/thread.
pub(crate) struct AlignmentJob {
    a: Mutex<Window>,
    b: Mutex<Window>,
    a_done: AtomicBool,
    b_done: AtomicBool,
    pub cancelled: AtomicBool,
    pub result: OnceLock<AlignmentResult>,
    // Last field: both PCM boxes must drop BEFORE a new reservation can reuse
    // this slot. Arc reader clones retain the reservation, including on cancel.
    _slot: Slot,
}
impl AlignmentJob {
    pub fn new(commit_frame: u64) -> Result<Self, liteplayer_engine::prepared::PreparationError> {
        use liteplayer_engine::prepared::PreparationError::{
            AlignmentNotCertified, PreparedResourceBudgetExceeded,
        };
        // Capture one second starting two seconds before the future boundary.
        let anchor = commit_frame
            .checked_sub(96000)
            .ok_or(AlignmentNotCertified)?;
        if !anchor.is_multiple_of(6) {
            return Err(AlignmentNotCertified);
        }
        let start = anchor
            .checked_sub((RADIUS * 6) as u64)
            .ok_or(AlignmentNotCertified)?;
        let slot = Slot::acquire().ok_or(PreparedResourceBudgetExceeded)?;
        Ok(Self {
            a: Mutex::new(Window::new(anchor, WINDOW).ok_or(PreparedResourceBudgetExceeded)?),
            b: Mutex::new(
                Window::new(start, WINDOW + 2 * RADIUS).ok_or(PreparedResourceBudgetExceeded)?,
            ),
            a_done: AtomicBool::new(false),
            b_done: AtomicBool::new(false),
            cancelled: AtomicBool::new(false),
            result: OnceLock::new(),
            _slot: slot,
        })
    }
    pub fn record(&self, candidate: bool, first: u64, stereo: &[f32]) {
        let done = if candidate {
            &self.b_done
        } else {
            &self.a_done
        };
        if done.load(Ordering::Acquire) || self.cancelled.load(Ordering::Acquire) {
            return;
        }
        let mut window = (if candidate { &self.b } else { &self.a })
            .lock()
            .unwrap_or_else(|p| p.into_inner());
        window.record(first, stereo);
        if window.complete() {
            done.store(true, Ordering::Release);
        }
    }
    pub fn candidate_done(&self) -> bool {
        self.b_done.load(Ordering::Acquire)
    }
    pub fn analyse(&self) {
        if self.result.get().is_some()
            || self.cancelled.load(Ordering::Acquire)
            || !self.a_done.load(Ordering::Acquire)
            || !self.b_done.load(Ordering::Acquire)
        {
            return;
        }
        let a = self.a.lock().unwrap_or_else(|p| p.into_inner());
        let b = self.b.lock().unwrap_or_else(|p| p.into_inner());
        let mut result = correlate(&a.samples, &b.samples);
        result.certified &= !a.invalid && !b.invalid;
        let _ = self.result.set(result);
    }
}
fn ncc(a: &[f32], b: &[f32]) -> (f64, f64) {
    let n = a.len() as f64;
    let (mut sa, mut sb, mut aa, mut bb, mut ab) = (0., 0., 0., 0., 0.);
    for (&a, &b) in a.iter().zip(b) {
        let (a, b) = (f64::from(a), f64::from(b));
        sa += a;
        sb += b;
        aa += a * a;
        bb += b * b;
        ab += a * b;
    }
    let ea = (aa - sa * sa / n).max(0.);
    let eb = (bb - sb * sb / n).max(0.);
    let denominator = (ea * eb).sqrt();
    (
        if denominator > 1e-20 {
            (ab - sa * sb / n) / denominator
        } else {
            0.
        },
        ea.min(eb) / n,
    )
}
/// Two disjoint subwindows must agree; alternative peaks outside a 2ms lobe
/// are rejected. Result is an observation, not a publicly mintable handoff proof.
pub fn correlate(a: &[f32], b: &[f32]) -> AlignmentResult {
    if a.len() != WINDOW || b.len() != WINDOW + 2 * RADIUS {
        return rejected();
    }
    study_correlation(a, b, ANALYSIS_RATE)
}
fn rejected() -> AlignmentResult {
    AlignmentResult {
        offset_samples: 0,
        confidence: 0.,
        ambiguity: 1.,
        energy: 0.,
        consistent: false,
        certified: false,
        revision: POLICY_REVISION,
    }
}
/// Bounded parameter-study entry. It cannot grant a PreparedLifecycle proof.
pub fn study_correlation(a: &[f32], b: &[f32], rate: usize) -> AlignmentResult {
    let mut out = rejected();
    if b.len() > 36000
        || ![4000, 8000, 12000].contains(&rate)
        || ![rate / 2, rate, rate * 2].contains(&a.len())
        || b.len() <= a.len()
        || !(b.len() - a.len()).is_multiple_of(2)
        || a.iter().chain(b).any(|v| !v.is_finite())
    {
        return out;
    }
    let radius = (b.len() - a.len()) / 2;
    if ![rate / 10, rate / 4, rate / 2].contains(&radius) {
        return out;
    }
    let scratch = 2 * radius + 1;
    let window = a.len();
    let Some(mut scores) = zeros(scratch) else {
        return out;
    };
    let mut peaks = [0usize; 2];
    let (mut confidence, mut ambiguity, mut energy) = (1f64, 0f64, f64::MAX);
    for (part, peak) in peaks.iter_mut().enumerate() {
        let start = part * (window / 2);
        let a = &a[start..start + window / 2];
        let mut best = -1.;
        for (lag, score) in scores.iter_mut().enumerate() {
            let (c, _) = ncc(a, &b[start + lag..start + lag + a.len()]);
            *score = c as f32;
            if c > best {
                best = c;
                *peak = lag;
            }
        }
        let second = scores
            .iter()
            .enumerate()
            .filter(|(i, _)| i.abs_diff(*peak) > rate / 500)
            .map(|(_, s)| f64::from(*s))
            .fold(-1f64, f64::max);
        let (_, e) = ncc(a, &b[start + *peak..start + *peak + a.len()]);
        confidence = confidence.min(best);
        ambiguity = ambiguity.max(second / best.max(1e-12));
        energy = energy.min(e);
    }
    out.offset_samples = peaks[0] as i32 - radius as i32;
    out.confidence = confidence;
    out.ambiguity = ambiguity;
    out.energy = energy;
    out.consistent = peaks[0] == peaks[1];
    // Nonzero lag needs a separate canonical↔representation timeline mapping.
    // Until that exists it is measured, never applied as a timestamp guess.
    out.certified = out.consistent
        && out.offset_samples == 0
        && confidence >= 0.98
        && ambiguity < 0.95
        && energy >= 1e-6
        && peaks[0] > 0
        && peaks[0] < scratch - 1;
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    static JOB_TEST_LOCK: Mutex<()> = Mutex::new(());
    fn noise(n: usize) -> Vec<f32> {
        let mut x = 123456789u64;
        (0..n)
            .map(|_| {
                x ^= x << 13;
                x ^= x >> 7;
                x ^= x << 17;
                (x as i64 as f64 / i64::MAX as f64 * 0.2) as f32
            })
            .collect()
    }
    #[test]
    fn signal_gain_is_not_pcm_identity() {
        let b = noise(WINDOW + 2 * RADIUS);
        let a: Vec<_> = b[RADIUS..RADIUS + WINDOW].iter().map(|x| x * 0.7).collect();
        let r = correlate(&a, &b);
        assert!(r.certified, "{r:?}");
    }
    #[test]
    fn silence_periodic_wrong_and_offset_are_not_certificates() {
        for b in [
            vec![0.; WINDOW + 2 * RADIUS],
            (0..WINDOW + 2 * RADIUS)
                .map(|i| ((i as f32) * 0.2).sin() * 0.2)
                .collect(),
        ] {
            assert!(!correlate(&b[RADIUS..RADIUS + WINDOW], &b).certified);
        }
        let b = noise(WINDOW + 2 * RADIUS + 50);
        assert!(
            !correlate(
                &b[RADIUS + 50..RADIUS + 50 + WINDOW],
                &b[..WINDOW + 2 * RADIUS]
            )
            .certified
        );
        assert!(!correlate(&b[..WINDOW], &vec![0.01; WINDOW + 2 * RADIUS]).certified);
    }
    #[test]
    fn bounded_tap_rejects_missing_frames() {
        let _guard = JOB_TEST_LOCK.lock().unwrap();
        let j = AlignmentJob::new(192000).unwrap();
        j.record(false, 96001, &[0.1; 12]);
        assert!(j.a_done.load(Ordering::Acquire));
        assert!(j.a.lock().unwrap().invalid);
    }
    #[test]
    fn cancelled_reader_retains_slot_and_third_pair_cannot_allocate() {
        use std::sync::Arc;
        let _guard = JOB_TEST_LOCK.lock().unwrap();
        let old = Arc::new(AlignmentJob::new(192000).unwrap());
        let reader = old.clone();
        old.cancelled.store(true, Ordering::Release);
        drop(old);
        let next = AlignmentJob::new(192000).unwrap();
        assert_eq!(live_jobs(), 2);
        assert!(matches!(
            AlignmentJob::new(192000),
            Err(liteplayer_engine::prepared::PreparationError::PreparedResourceBudgetExceeded)
        ));
        drop(reader);
        assert_eq!(live_jobs(), 1);
        let replacement = AlignmentJob::new(192000).unwrap();
        drop(next);
        drop(replacement);
        assert_eq!(live_jobs(), 0);
    }
}
