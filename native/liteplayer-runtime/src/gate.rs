//! One per-session execution word. Cancellation remains an independent,
//! irreversible token and is always checked before this cooperative gate.
use std::sync::atomic::{AtomicU64, Ordering};
#[derive(Default)]
pub(crate) struct RunGate {
    request: AtomicU64,
    ack: AtomicU64,
}
impl RunGate {
    /// Owner-only writer. Each changed intent gets a fresh revision; old pause
    /// acknowledgements cannot satisfy Pause→Resume→Pause. No allocation.
    pub fn request(&self, paused: bool) -> Result<(), crate::RuntimeError> {
        let old = self.request.load(Ordering::Acquire);
        if (old & 1 != 0) != paused {
            let next = (old & !1)
                .checked_add(2)
                .ok_or(crate::RuntimeError::Protocol)?;
            self.request
                .store(next | u64::from(paused), Ordering::Release);
        }
        Ok(())
    }
    pub fn word(&self) -> u64 {
        self.request.load(Ordering::Acquire)
    }
    pub fn acknowledge(&self, word: u64) -> bool {
        self.ack.swap(word, Ordering::AcqRel) != word
    }
    pub fn paused(&self) -> bool {
        let w = self.word();
        w & 1 != 0 && self.ack.load(Ordering::Acquire) == w
    }
}
