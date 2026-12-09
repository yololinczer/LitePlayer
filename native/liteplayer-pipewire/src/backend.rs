#![forbid(unsafe_code)]
use crate::{BackendState, BatchResult, BatchSpec, OutputConfig, OutputError, OutputStats, ffi};
use liteplayer_audio::PcmConsumer;
use std::time::Duration;
/// Unique owner, confined to its creation thread; no implicit worker thread.
/// ```compile_fail
/// fn send<T: Send>() {}
/// send::<liteplayer_pipewire::PipeWireOutput>();
/// ```
/// ```compile_fail
/// fn sync<T: Sync>() {}
/// sync::<liteplayer_pipewire::PipeWireOutput>();
/// ```
/// ```compile_fail
/// fn clone<T: Clone>() {}
/// clone::<liteplayer_pipewire::PipeWireOutput>();
/// ```
pub struct PipeWireOutput<'runtime> {
    owner: ffi::Owner<'runtime>,
}
impl<'runtime> PipeWireOutput<'runtime> {
    pub fn new(
        runtime: &'runtime mut crate::PipeWireRuntime,
        config: OutputConfig,
        consumer: PcmConsumer,
    ) -> Result<Self, OutputError> {
        if config.format() != consumer.format() {
            return Err(OutputError::InputFormatMismatch);
        }
        Ok(Self {
            owner: ffi::Owner::new(&runtime.owner, consumer)?,
        })
    }
    /// Begin an owner-managed finite budget. Empty ring still produces silence;
    /// this is not media EOF. Dispatch publishes terminal Ready but cannot flush.
    /// Apply pending commands, then explicitly commit_terminal on this owner.
    /// Direct Native session binding. Python never supplies these coordinates.
    pub fn bind_route_context(&mut self, generation: u64, media: u64, source: u64) {
        self.owner.bind_route(generation, media, source);
    }
    pub fn route_snapshot(&self) -> crate::OutputRouteSnapshot {
        self.owner.route_snapshot()
    }
    pub fn route_endpoints(&self) -> Vec<crate::OutputEndpoint> {
        self.owner.route_endpoints()
    }
    pub fn request_route(&mut self, serial: u64, cookie: u64, request: u64) -> i32 {
        self.owner.request_route(serial, cookie, request)
    }
    pub fn revoke_route(&mut self, authority: crate::OutputRouteAuthority) -> i32 {
        self.owner.revoke_route(authority)
    }
    pub fn start_batch(&mut self, batch: BatchSpec) -> Result<(), OutputError> {
        batch.validate()?;
        self.owner.start_managed(batch)
    }
    /// Prepare a fresh batch without ever activating the stream. Paused Seek
    /// can become ready without a transient audible start; resume is explicit.
    pub fn prepare_batch(&mut self, batch: BatchSpec) -> Result<(), OutputError> {
        batch.validate()?;
        self.owner.prepare_managed(batch)
    }
    /// Owner-thread output gain target. Inactive output applies immediately;
    /// running output ramps for 480 output frames (10ms), including retargets.
    pub fn set_levels(&mut self, volume: f32, muted: bool) -> Result<(), OutputError> {
        self.owner.set_levels(volume, muted)
    }
    pub fn terminal_state(&self) -> crate::TerminalState {
        self.owner.terminal_state()
    }
    /// Owner-only, irreversible producer seal for this batch. The caller has
    /// drained decoder/converter and written every playable frame. Empty ring
    /// alone is never sufficient. May be called repeatedly with the same total.
    pub fn seal_media(&mut self, frames: u64) -> Result<(), OutputError> {
        self.owner.seal_media(frames)
    }
    /// Linearization point: successful identified flush(true), before returning
    /// to command/native dispatch. Paused Ready remains resumable and cannot commit.
    pub fn commit_terminal(&mut self) -> Result<crate::TerminalBatch, OutputError> {
        self.owner.commit_terminal()
    }
    /// Block on native work or the caller's wake FD, then dispatch at most one
    /// native iteration. Control commands are handled by the caller, never by process().
    pub fn dispatch(&mut self, wake: std::os::fd::BorrowedFd<'_>) -> Result<(), OutputError> {
        self.owner.dispatch(wake)
    }
    pub fn epoch(&self) -> std::num::NonZeroU64 {
        std::num::NonZeroU64::new(self.owner.epoch()).expect("native epoch is nonzero")
    }
    /// Owner-thread, non-destructive stream deactivation. No flush/drain/reset.
    /// Committed terminal drain is rejected with TerminalCompletionCommitted.
    pub fn pause(&mut self) -> Result<(), OutputError> {
        self.owner.set_active(false)
    }
    /// Reactivate the same stream, batch and ring, after caller re-priming.
    pub fn resume(&mut self) -> Result<(), OutputError> {
        self.owner.set_active(true)
    }
    pub fn queued_frames(&self) -> usize {
        self.owner.queued_frames()
    }
    /// Diagnostic-only owner/core roundtrip; neither media drain nor pause ack.
    #[cfg(feature = "diagnostics")]
    pub fn settle_for_diagnostics(&mut self) -> Result<(), OutputError> {
        self.owner.settle_for_diagnostics()
    }
    pub fn run_batch(&mut self, batch: BatchSpec) -> Result<BatchResult, OutputError> {
        batch.validate()?;
        self.owner.run(batch, None)
    }
    /// Safety deadline for diagnostics only; expiry is never consumption/stall truth.
    pub fn run_batch_with_test_deadline(
        &mut self,
        batch: BatchSpec,
        deadline: Duration,
    ) -> Result<BatchResult, OutputError> {
        batch.validate()?;
        if deadline.is_zero() || deadline.as_secs() > 3600 {
            return Err(OutputError::InvalidDeadline);
        }
        self.owner.run(batch, Some(deadline))
    }
    pub fn stats(&self) -> OutputStats {
        self.owner.stats()
    }
    /// Accepted frame view for the current source batch; callback counters remain
    /// scoped to the unchanged native output epoch.
    pub fn source_stats(&self) -> OutputStats {
        self.owner.source_stats()
    }
    /// None boundary means the active producer's verified terminal media seal.
    pub fn arm_handoff(
        &mut self,
        consumer: PcmConsumer,
        plan: u64,
        at: Option<u64>,
        finite: Option<u64>,
    ) -> Result<(), OutputError> {
        self.owner.arm_handoff(consumer, plan, at, finite)
    }
    pub fn cancel_handoff(&mut self, plan: u64) -> Result<(), OutputError> {
        self.owner.cancel_handoff(plan)
    }
    pub fn take_handoff_commit(&mut self) -> Option<liteplayer_audio::handoff::HandoffAcceptance> {
        self.owner.take_handoff_commit()
    }
    pub fn retire_handoff(&mut self) {
        self.owner.retire_handoff();
    }
    pub fn commit_paused_handoff(
        &mut self,
        plan: u64,
    ) -> Result<liteplayer_audio::handoff::HandoffAcceptance, OutputError> {
        self.owner.commit_paused_handoff(plan)
    }
    pub fn state(&self) -> BackendState {
        self.owner.state()
    }
    /// Owner-thread diagnostic only, outside process callback. This is NOT
    /// continuous consumption evidence and must never advance OutputFrameClock.
    pub fn diagnostic_timing_snapshot(&self) -> Result<crate::NativeTimingSnapshot, OutputError> {
        self.owner.diagnostic_timing_snapshot()
    }
    pub fn close(&mut self) {
        self.owner.close();
    }
}
