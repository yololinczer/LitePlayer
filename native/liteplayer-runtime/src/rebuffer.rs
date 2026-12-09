//! Owner-only starvation hysteresis. No RT callback access and no timer/thread.
use std::time::Instant;
pub(crate) const LOW_WATER: usize = 2048;
pub(crate) const RESUME_WATER: usize = 4096;
#[derive(Clone, Copy, Debug, Default)]
pub struct RebufferSnapshot {
    pub count: u64,
    pub total_ns: u64,
    pub max_ns: u64,
}
#[derive(Default)]
pub(crate) struct Rebuffer {
    since: Option<Instant>,
    facts: RebufferSnapshot,
}
impl Rebuffer {
    pub fn active(&self) -> bool {
        self.since.is_some()
    }
    pub fn enter(&mut self) {
        if self.since.is_none() {
            self.since = Some(Instant::now());
            self.facts.count += 1;
        }
    }
    pub fn finish(&mut self) {
        if let Some(t) = self.since.take() {
            let ns = t.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
            self.facts.total_ns = self.facts.total_ns.saturating_add(ns);
            self.facts.max_ns = self.facts.max_ns.max(ns);
        }
    }
    pub fn snapshot(&self) -> RebufferSnapshot {
        let mut s = self.facts;
        if let Some(t) = self.since {
            let ns = t.elapsed().as_nanos().min(u128::from(u64::MAX)) as u64;
            s.total_ns = s.total_ns.saturating_add(ns);
            s.max_ns = s.max_ns.max(ns);
        }
        s
    }
}

#[cfg(feature = "diagnostics")]
static STUDY: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
#[cfg(feature = "diagnostics")]
pub fn set_study_thresholds(low: usize, resume: usize) {
    assert!(low > 0 && low < resume && resume <= crate::RING_FRAMES);
    STUDY.store(
        ((low as u64) << 32) | resume as u64,
        std::sync::atomic::Ordering::Release,
    );
}
pub(crate) fn thresholds() -> (usize, usize) {
    #[cfg(feature = "diagnostics")]
    {
        let study = STUDY.load(std::sync::atomic::Ordering::Acquire);
        if study != 0 {
            return ((study >> 32) as usize, (study & 0xffff_ffff) as usize);
        }
    }
    (LOW_WATER, RESUME_WATER)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rebuffer_episode_hysteresis_and_accounting_are_bounded() {
        let mut b = Rebuffer::default();
        assert!(!b.active());
        b.enter();
        b.enter();
        assert_eq!(b.snapshot().count, 1);
        b.finish();
        b.finish();
        assert!(!b.active());
        assert_eq!(b.snapshot().count, 1);
        b.enter();
        assert_eq!(b.snapshot().count, 2);
        const {
            assert!(LOW_WATER < RESUME_WATER);
        }
    }
}
