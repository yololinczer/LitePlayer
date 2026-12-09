//! Cooperative checkpoints; never an interrupt of a blocking native call.
#![forbid(unsafe_code)]
use std::sync::{
    Arc,
    atomic::{AtomicU8, Ordering},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum CancellationReason {
    Stop = 1,
    ReplacedByOpen = 2,
    Shutdown = 3,
    FatalFailure = 4,
}

/// One allocation at construction, none on clone/cancel/checkpoint. First reason wins.
/// ```
/// fn shared<T: Send + Sync + Clone>() {}
/// shared::<liteplayer_engine::CancellationToken>();
/// ```
#[derive(Clone, Debug)]
pub struct CancellationToken(Arc<AtomicU8>);
impl Default for CancellationToken {
    fn default() -> Self {
        Self::new()
    }
}
impl CancellationToken {
    pub fn new() -> Self {
        Self(Arc::new(AtomicU8::new(0)))
    }
    /// Returns true only for the first request. Release publishes prior owner writes;
    /// this does not make a checkpoint plus publication atomic across threads.
    pub fn cancel(&self, reason: CancellationReason) -> bool {
        self.0
            .compare_exchange(0, reason as u8, Ordering::AcqRel, Ordering::Acquire)
            .is_ok()
    }
    pub fn reason(&self) -> Option<CancellationReason> {
        match self.0.load(Ordering::Acquire) {
            0 => None,
            1 => Some(CancellationReason::Stop),
            2 => Some(CancellationReason::ReplacedByOpen),
            3 => Some(CancellationReason::Shutdown),
            _ => Some(CancellationReason::FatalFailure),
        }
    }
    pub fn checkpoint(&self) -> Result<(), CancellationReason> {
        self.reason().map_or(Ok(()), Err)
    }
}
