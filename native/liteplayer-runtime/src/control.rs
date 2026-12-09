use crate::{
    Envelope, ExecutionState, Ingress, RING_FRAMES, RuntimeCommand, RuntimeError, Snapshot,
    SourceSpec,
    media::{Job, MediaReport, Signals, Worker},
    wake,
};
use liteplayer_audio::PcmRingBuffer;
use liteplayer_core::{PcmChannelLayout, PcmFormat, SourceId};
use liteplayer_engine::{
    BackendEvent, BackendFailure, CancellationToken, MonotonicTime, PlaybackCommand, PlaybackState,
    QuiescenceError, SessionController, SessionResources,
};
use liteplayer_pipewire::{BatchSpec, OutputConfig, OutputStats, PipeWireRuntime};
use std::{
    cell::Cell,
    os::{fd::AsFd, unix::net::UnixDatagram},
    rc::Rc,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{Receiver, SyncSender},
    },
    time::Instant,
};
#[path = "application_owner.rs"]
mod application_owner;
mod finite;
mod prepared;
mod rebuffer;
mod refresh;
mod route;
mod seek;
/// Execution lease: it cannot certify quiescence until both owner-thread output
/// scope and worker RAII scope have ended. Native owners stay in those scopes.
struct Lease {
    output_closed: Rc<Cell<bool>>,
    signals: Arc<Signals>,
}
impl SessionResources for Lease {
    fn quiesce(&mut self) -> Result<(), QuiescenceError> {
        let local_retired = self
            .signals
            .local
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .is_none_or(|m| m.statistics().is_none_or(|s| s.worker_exited));
        if self.output_closed.get() && self.signals.done.load(Ordering::Acquire) && local_retired {
            Ok(())
        } else {
            Err(QuiescenceError)
        }
    }
}
struct Control {
    application: Option<Box<application_owner::ApplicationOwner>>,
    routes: route::Routes,
    successor_reply: Option<SyncSender<Result<Snapshot, RuntimeError>>>,
    local_io: liteplayer_ffmpeg::LocalIoBudget,
    prepared: prepared::Prepared,
    facts_generation: Option<liteplayer_core::PlaybackGeneration>,
    refresh: crate::refresh::Refresh,
    next_refresh_id: u64,
    refresh_output_progress: u64,
    rebuffer: crate::rebuffer::Rebuffer,
    volume: f32,
    muted: bool,
    applied_levels: Option<(f32, bool)>,
    volume_applications: u64,
    eof: crate::EofSnapshot,
    capabilities: crate::LocalCapabilities,
    last_worker: crate::WorkerFacts,
    seek: Option<seek::SeekControl>,
    sessions: SessionController<Lease>,
    worker: Worker,
    ingress: Arc<Ingress>,
    reader: UnixDatagram,
    rx: Receiver<Envelope>,
    pending: Option<SourceSpec>,
    start: Instant,
    active: Option<Arc<Signals>>,
    token: Option<CancellationToken>,
    output_epoch: Option<std::num::NonZeroU64>,
    stats: OutputStats,
    execution: ExecutionState,
    desired_pause: bool,
    output_active: bool,
    ring_frames: usize,
    report: MediaReport,
    sessions_started: u64,
    outputs: u64,
    failure: Option<RuntimeError>,
    /// The PipeWire server went away; the owner keeps serving commands and
    /// reconnects once no output exists.
    server_lost: bool,
    /// A delayed reconnect wake is in flight.
    reconnect_armed: Arc<AtomicBool>,
    #[cfg(test)]
    hook: Option<Arc<crate::tests::Hooks>>,
}
impl Control {
    fn apply_levels(
        &mut self,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
    ) -> Result<bool, RuntimeError> {
        if matches!(
            output.terminal_state(),
            liteplayer_pipewire::TerminalState::Committed(_)
                | liteplayer_pipewire::TerminalState::Completed(_)
                | liteplayer_pipewire::TerminalState::Closed
        ) {
            return Ok(true);
        }
        if self.applied_levels != Some((self.volume, self.muted)) {
            match output.set_levels(self.volume, self.muted) {
                Ok(()) => {}
                Err(e) => {
                    if let Some((v, m)) = self.applied_levels {
                        self.volume = v;
                        self.muted = m;
                    }
                    return Err(RuntimeError::NativeVolumeFailed(e));
                }
            }
            self.applied_levels = Some((self.volume, self.muted));
            self.volume_applications += 1;
        }
        Ok(true)
    }
    fn now(&self) -> MonotonicTime {
        MonotonicTime::from_nanos(self.start.elapsed().as_nanos())
    }
    fn snapshot(&mut self) -> Snapshot {
        let presentation = self
            .sessions
            .presentation_at(self.now())
            .expect("owner monotonic time");
        if let Some(signals) = &self.active
            && signals.finite.epoch.load(Ordering::Acquire)
                == signals.seek.epoch.load(Ordering::Acquire)
        {
            for (out, value) in self
                .eof
                .media_times_ns
                .iter_mut()
                .zip(&signals.finite.times)
            {
                *out = value.load(Ordering::Acquire);
            }
            for (out, value) in self.eof.startup_ns.iter_mut().zip(&signals.finite.startup) {
                *out = value.load(Ordering::Acquire);
            }
            if (self.eof.stage as u64) < crate::EofStage::TailPending as u64 {
                self.eof.stage = [
                    crate::EofStage::Producing,
                    crate::EofStage::DemuxEof,
                    crate::EofStage::DecoderDraining,
                    crate::EofStage::DecoderDrained,
                    crate::EofStage::ConverterDraining,
                    crate::EofStage::ConverterDrained,
                    crate::EofStage::ProducerSealed,
                ][signals.finite.stage_value.load(Ordering::Acquire) as usize];
            }
        }
        Snapshot {
            route: self.routes.snapshot,
            prepared: self.prepared.snapshot(self),
            facts_generation: self.facts_generation,
            facts_current: self.facts_generation.is_some()
                && self.facts_generation == self.sessions.player().generation(),
            refresh: crate::RefreshSnapshot {
                current_wait_ns: self
                    .refresh
                    .started
                    .map_or(0, |s| s.elapsed().as_nanos().min(u64::MAX as u128) as u64),
                ..self.refresh.snapshot
            },
            local_io_workers: self.local_io.workers(),
            local: self
                .active
                .as_ref()
                .and_then(|s| s.local.lock().ok()?.as_ref()?.statistics()),
            prepared_local: self.prepared.local_statistics(),
            http: self.active.as_ref().and_then(|s| {
                s.http
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .as_ref()
                    .and_then(|h| h.snapshot())
            }),
            rebuffer: self.rebuffer.snapshot(),
            volume: self.volume,
            muted: self.muted,
            applied_volume: self.output_epoch.and(self.applied_levels.map(|v| v.0)),
            applied_muted: self.output_epoch.and(self.applied_levels.map(|v| v.1)),
            volume_applications: self.volume_applications,
            eof: self.eof,
            capabilities: self.capabilities,
            seek: self.seek.as_ref().and_then(|s| s.snapshot),
            state: self.sessions.player().state(),
            execution: self.execution,
            worker_paused: self.active.as_ref().is_some_and(|s| s.gate.paused()),
            output_active: self.output_active,
            ring_frames: self.ring_frames,
            worker: self.active.as_ref().map_or(self.last_worker, |s| s.facts()),
            presentation,
            generation: self.sessions.player().generation(),
            worker_generation: self.active.as_ref().map(|s| s.generation),
            media_epoch: self
                .sessions
                .current()
                .map(|s| s.media_epoch())
                .or_else(|| self.eof.summary.and_then(|s| s.epoch)),
            output_epoch: self.output_epoch,
            worker_done: self
                .active
                .as_ref()
                .is_none_or(|s| s.done.load(Ordering::Acquire)),
            primed: self
                .active
                .as_ref()
                .is_some_and(|s| s.primed.load(Ordering::Acquire)),
            cancelled: self.token.as_ref().is_some_and(|t| t.checkpoint().is_err()),
            output: self.stats,
            media: self.report,
            sessions: self.sessions_started,
            outputs: self.outputs,
            stale_facts: self.sessions.stale_facts(),
            control_thread: std::thread::current().id(),
            media_thread: self.worker.id,
            failure: self.failure,
            #[cfg(feature = "diagnostics")]
            diagnostic: liteplayer_pipewire::diagnostics::snapshot(),
        }
    }
    fn apply(&mut self, command: PlaybackCommand) -> Result<(), RuntimeError> {
        debug_assert_eq!(std::thread::current().name(), Some("liteplayer-control"));
        self.sessions
            .apply(command, self.now())
            .map_err(|e| match e {
                liteplayer_engine::SessionError::TerminalCompletionCommitted => {
                    RuntimeError::TerminalCompletionCommitted
                }
                _ => RuntimeError::Protocol,
            })?;
        #[cfg(all(test, feature = "diagnostics"))]
        if matches!(
            command,
            PlaybackCommand::Open { .. } | PlaybackCommand::Stop | PlaybackCommand::Shutdown
        ) {
            if let Some(s) = &self.active {
                crate::qualification::latency::note("T2_cancel_requested", 0, s.generation.get());
            }
        }
        if matches!(command, PlaybackCommand::Open { .. } | PlaybackCommand::Stop) {
            // Open has accepted a new generation; Stop has closed the logical
            // source, including a Failed one retained only for inspection. The
            // receipt must not publish the previous session's terminal failure
            // while retirement runs. Shutdown keeps it as the final report.
            self.failure = None;
        }
        if matches!(
            command,
            PlaybackCommand::Open { .. } | PlaybackCommand::Stop | PlaybackCommand::Shutdown
        ) {
            // The successful command has irrevocably cancelled the old generation.
            // Wake its blocked byte reader and HTTP watch now, rather than waiting
            // for the non-notifying engine token's fallback polling deadline.
            if let Some(signals) = &self.active
                && let Some(http) = signals
                    .http
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .as_ref()
            {
                http.retire_transport();
            }
            self.route_retired();
            self.prepared.cancel(true);
            self.cancel_seek_receipt(RuntimeError::Superseded);
            self.refresh.finish(false);
        }
        self.worker.wake();
        Ok(())
    }
    fn shutdown(&mut self) -> Result<(), RuntimeError> {
        self.pending = None;
        self.apply(PlaybackCommand::Shutdown)
    }
    fn pumping(&mut self) -> Result<(), RuntimeError> {
        // Drain hints BEFORE consuming state. Senders publish state then hint.
        // Late hints are harmless; a full hint socket is already readable.
        wake::drain(&self.reader);
        if self.ingress.shutdown.load(Ordering::Acquire)
            && self.sessions.player().state() != PlaybackState::ShuttingDown
            && self.application.is_none()
        {
            self.shutdown()?;
        }
        #[cfg(test)]
        if let Some(h) = &self.hook {
            self.worker.wake();
            h.control_gate();
        }
        // Bounded turn: a command storm cannot starve native work indefinitely.
        for _ in 0..crate::COMMAND_CAPACITY {
            let Ok(envelope) = self.rx.try_recv() else {
                break;
            };
            if matches!(
                envelope.command,
                RuntimeCommand::RequestOutputRoute { .. }
                    | RuntimeCommand::RevokeOutputRoute { .. }
                    | RuntimeCommand::OutputInventory { .. }
            ) {
                if self.active_valid()
                    && self.output_epoch.is_some()
                    && self.routes.queue.len() < crate::COMMAND_CAPACITY
                {
                    self.routes.queue.push_back(envelope);
                } else {
                    if let RuntimeCommand::OutputInventory { reply } = envelope.command {
                        let _ = reply.try_send(Ok(Vec::new()));
                    }
                    let _ = envelope.reply.try_send(Err(RuntimeError::RouteRejected));
                }
                continue;
            }
            if let RuntimeCommand::Seek { position } = &envelope.command {
                self.prepared.cancel(false);
                self.seek_command(*position, envelope.reply);
                continue;
            }
            if let RuntimeCommand::RevokeSuccessor { authority_id } = &envelope.command {
                self.revoke_successor(*authority_id, envelope.reply);
                continue;
            }
            let result = if matches!(
                self.sessions.player().state(),
                PlaybackState::ShuttingDown | PlaybackState::Shutdown
            ) {
                Err(RuntimeError::Closed)
            } else {
                match envelope.command {
                    RuntimeCommand::BindHandoffIdentity {
                        generation,
                        identity,
                    } => self.bind_handoff(generation, identity),
                    RuntimeCommand::PrepareSource { source, spec } => {
                        self.prepare_source(source, *spec)
                    }
                    RuntimeCommand::PrepareSuccessor {
                        authority_id,
                        source,
                        spec,
                    } => self.prepare_successor(authority_id, source, *spec),
                    RuntimeCommand::ArmHandoff {
                        prepared_id,
                        boundary,
                    } => self.arm_handoff(prepared_id, boundary),
                    RuntimeCommand::CommitHandoff { plan_id } => self.commit_handoff(plan_id),
                    RuntimeCommand::CancelPrepared { prepared_id } => {
                        self.cancel_prepared(prepared_id)
                    }
                    RuntimeCommand::ExpirePrepared { prepared_id } => {
                        self.expire_prepared(prepared_id)
                    }
                    RuntimeCommand::ApplyRefreshedSource {
                        authority,
                        identity,
                        request,
                    } => self.apply_refreshed(authority, identity, *request),
                    RuntimeCommand::RejectRefresh { authority, reason } => {
                        self.reject_refresh(authority, reason)
                    }
                    RuntimeCommand::ExpireSource {
                        generation,
                        revision,
                    } => self.expire_source(generation, revision),
                    RuntimeCommand::Open(source) => self
                        .apply(PlaybackCommand::Open {
                            source: SourceId::new(self.sessions_started.saturating_add(1)),
                        })
                        .map(|()| self.pending = Some(source)),
                    RuntimeCommand::Stop => {
                        self.pending = None;
                        self.apply(PlaybackCommand::Stop)
                    }
                    RuntimeCommand::Pause => self.intent(true),
                    RuntimeCommand::Resume => self.intent(false),
                    RuntimeCommand::Snapshot => Ok(()),
                    RuntimeCommand::SetVolume { volume } => {
                        if volume.is_finite() && (0.0..=1.0).contains(&volume) {
                            self.volume = volume;
                            Ok(())
                        } else {
                            Err(RuntimeError::VolumeOutOfRange)
                        }
                    }
                    RuntimeCommand::SetMuted { muted } => {
                        self.muted = muted;
                        Ok(())
                    }
                    RuntimeCommand::Shutdown => self.shutdown(),
                    RuntimeCommand::Seek { .. } => unreachable!(),
                    RuntimeCommand::RevokeSuccessor { .. } => unreachable!(),
                    RuntimeCommand::RequestOutputRoute { .. }
                    | RuntimeCommand::RevokeOutputRoute { .. }
                    | RuntimeCommand::OutputInventory { .. } => unreachable!(),
                }
            };
            if let Err(RuntimeError::Preparation(e)) = &result {
                self.prepared.rejected(*e);
            }
            let snapshot = result.map(|()| self.snapshot());
            // One reply into its empty capacity-one slot, never blocking.
            let _ = envelope.reply.try_send(snapshot);
            #[cfg(feature = "diagnostics")]
            {
                // Attribution collector waits for both receipt endpoints to be
                // dropped, rather than mixing a pre-drop Rust count with a
                // post-drop mallinfo sample. No product state is published here.
                drop(envelope.reply);
                crate::resource_probe::command_completed();
            }
        }
        if self.worker.exited.load(Ordering::Acquire)
            && self.sessions.player().state() != PlaybackState::ShuttingDown
        {
            self.failure.get_or_insert(RuntimeError::MediaPanic);
            self.shutdown()?;
        }
        // No unobserved selector commitment can exist without an output loan.
        // With a live output, application commands run only at post-accept sites.
        if self.output_epoch.is_none() {
            self.application_tick();
        }
        Ok(())
    }
    /// One owner wait. A lost server fails the active session instead of
    /// ending the owner; later waits iterate only the local loop.
    fn dispatch_native(&mut self, native: &mut PipeWireRuntime) -> Result<(), RuntimeError> {
        if self.server_lost {
            return native.wait_local(self.reader.as_fd()).map_err(Into::into);
        }
        match native.dispatch(self.reader.as_fd()) {
            Err(error @ liteplayer_pipewire::OutputError::PipeWireServerLost { .. }) => {
                self.server_lost = true;
                self.fail(RuntimeError::Native(error))
            }
            other => other.map_err(Into::into),
        }
    }
    /// Replace the dead native connection. On failure a delayed wake retries,
    /// so a restarting server is picked up without user action.
    fn reconnect(&mut self, native: &mut PipeWireRuntime) {
        match PipeWireRuntime::new() {
            Ok(fresh) => {
                let mut old = std::mem::replace(native, fresh);
                old.prepare_shutdown();
                old.close();
                drop(old);
                self.ingress.core_errors.set(native.core_errors());
                self.routes.snapshot = Default::default();
                self.server_lost = false;
            }
            Err(_) => {
                if self.reconnect_armed.swap(true, Ordering::AcqRel) {
                    return;
                }
                let armed = self.reconnect_armed.clone();
                let wake = self.ingress.wake.clone();
                let spawned = std::thread::Builder::new()
                    .name("liteplayer-reconnect".into())
                    .spawn(move || {
                        std::thread::sleep(std::time::Duration::from_secs(1));
                        armed.store(false, Ordering::Release);
                        wake.notify();
                    });
                if spawned.is_err() {
                    self.reconnect_armed.store(false, Ordering::Release);
                }
            }
        }
    }
    fn intent(&mut self, paused: bool) -> Result<(), RuntimeError> {
        if !paused && (self.routes.snapshot.lost != 0 || self.routes.snapshot.failed != 0) {
            return Err(RuntimeError::OutputLost);
        }
        if self.refresh.frozen
            && (!self.refresh.applying
                || matches!(
                    self.sessions.player().state(),
                    PlaybackState::Opening | PlaybackState::Ready
                ))
        {
            self.desired_pause = paused;
            if !paused {
                if let Some(signals) = &self.active {
                    signals.gate.request(false)?;
                }
                self.worker.wake();
            }
            return Ok(());
        }
        if paused {
            self.sessions
                .check_pause()
                .map_err(|_| RuntimeError::TerminalCompletionCommitted)?;
        }
        if self.sessions.player().state() == PlaybackState::Seeking && self.active_valid() {
            self.sessions
                .seek_transport(paused)
                .map_err(|_| RuntimeError::Protocol)?;
            self.desired_pause = paused;
            if !paused {
                // A previous desired Paused may already have requested its
                // ready/prime acknowledgement. Resume revokes that gate too.
                self.active
                    .as_ref()
                    .ok_or(RuntimeError::Protocol)?
                    .gate
                    .request(false)?;
            }
            // Landing/preroll/prime must run even when the eventual mode is Paused.
            self.worker.wake();
            return Ok(());
        }
        if !paused
            && self
                .sessions
                .current()
                .is_some_and(|s| s.phase() == liteplayer_engine::SessionPhase::Draining)
        {
            return Err(RuntimeError::InvalidPlaybackState);
        }
        if !matches!(
            self.sessions.player().state(),
            PlaybackState::Playing | PlaybackState::Paused
        ) || !self.active_valid()
        {
            return Err(RuntimeError::InvalidPlaybackState);
        }
        let s = self.active.as_ref().ok_or(RuntimeError::Protocol)?;
        s.gate.request(paused)?;
        if self.rebuffer.active() {
            self.desired_pause = paused;
            self.worker.wake();
            return Ok(());
        }
        self.desired_pause = paused;
        self.execution = if paused {
            if self.execution == ExecutionState::Paused {
                ExecutionState::Paused
            } else {
                ExecutionState::Pausing
            }
        } else if self.output_active {
            ExecutionState::Running
        } else {
            ExecutionState::Resuming
        };
        if !paused {
            s.need_prime.store(true, Ordering::Release);
        }
        self.worker.wake();
        Ok(())
    }
    fn continuation_running(&self) -> bool {
        !self.desired_pause && self.execution == ExecutionState::Running && self.active_valid()
    }
    /// Finite owner budgets may become Ready during native dispatch. Only the
    /// next control turn, AFTER bounded command pumping and convergence, commits.
    /// Natural local playback first supplies a verified producer media seal.
    /// The owner commits only after all current-epoch media has been accepted.
    fn commit_ready(
        &mut self,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
    ) -> Result<(), RuntimeError> {
        if !self.continuation_running() {
            return Ok(());
        }
        #[cfg(test)]
        if self
            .hook
            .as_ref()
            .is_some_and(|h| h.hold_ready.load(Ordering::Acquire))
        {
            return Ok(());
        }
        let liteplayer_pipewire::TerminalState::Ready(batch) = output.terminal_state() else {
            return Ok(());
        };
        let id = liteplayer_engine::TerminalIdentity {
            generation: self
                .sessions
                .player()
                .generation()
                .ok_or(RuntimeError::Protocol)?,
            native_epoch: batch.native_epoch,
            batch: batch.batch,
        };
        if !self
            .sessions
            .terminal_commit_allowed(id)
            .map_err(|_| RuntimeError::Protocol)?
        {
            return Ok(());
        }
        match output.commit_terminal() {
            Ok(committed) => {
                self.eof.flush_count += 1;
                self.eof.session_flushes += 1;
                self.eof.identity = Some(id);
                self.eof.terminal_watermark = Some(committed.sealed_watermark);
                self.eof.stage = crate::EofStage::TerminalCommitted;
                if let Some(signals) = &self.active {
                    self.eof.owner_times_ns[1] = signals.finite.elapsed();
                }
                if let Some(signals) = &self.active {
                    if let Some(http) = signals
                        .http
                        .lock()
                        .unwrap_or_else(|p| p.into_inner())
                        .as_ref()
                    {
                        http.retire_transport();
                    }
                    signals.finite.retire.store(
                        signals.seek.epoch.load(Ordering::Acquire),
                        Ordering::Release,
                    );
                    self.worker.wake();
                }
                debug_assert_eq!(batch, committed);
                if !self
                    .sessions
                    .await_terminal(id)
                    .map_err(|_| RuntimeError::Protocol)?
                {
                    return Err(RuntimeError::Protocol);
                }
            }
            Err(e) => self.fail(RuntimeError::Native(e))?,
        }
        Ok(())
    }
    /// Owner never blocks on worker acknowledgements. Commands and native work
    /// continue between convergence turns; only one fixed gate exists per job.
    fn converge(
        &mut self,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
        signals: &Signals,
    ) -> Result<(), RuntimeError> {
        let previous_execution = self.execution;
        self.ring_frames = output.queued_frames();
        if self.routes.snapshot.lost != 0 || self.routes.snapshot.failed != 0 {
            self.execution = ExecutionState::OutputLost;
            return Ok(());
        }
        if self.refresh.frozen {
            self.execution = ExecutionState::RefreshingSource;
            return Ok(());
        }
        if self.converge_rebuffer(output, signals)? {
            return Ok(());
        }
        if self.desired_pause {
            if self.output_active {
                #[cfg(feature = "diagnostics")]
                liteplayer_pipewire::diagnostics::resource_phase(0);
                let result = {
                    #[cfg(test)]
                    if self
                        .hook
                        .as_ref()
                        .is_some_and(|h| h.fail_pause.swap(false, Ordering::AcqRel))
                    {
                        Err(liteplayer_pipewire::OutputError::StreamState(-5))
                    } else {
                        output.pause()
                    }
                    #[cfg(not(test))]
                    output.pause()
                };
                if let Err(e) = result {
                    self.fail(RuntimeError::NativePauseFailed(e))?;
                    return Ok(());
                }
                self.output_active = false;
                #[cfg(feature = "diagnostics")]
                liteplayer_pipewire::diagnostics::resource_phase(1);
            }
            self.execution = ExecutionState::Pausing;
            if signals.gate.paused() || signals.done.load(Ordering::Acquire) {
                if self.sessions.player().state() == PlaybackState::Playing {
                    self.apply(PlaybackCommand::Pause)?;
                }
                self.execution = ExecutionState::Paused;
                #[cfg(feature = "diagnostics")]
                liteplayer_pipewire::diagnostics::resource_phase(2);
            }
        } else if !self.output_active {
            self.execution = ExecutionState::Resuming;
            // Set by intent BEFORE unpark. Producer notifies only on threshold
            // crossing with this request outstanding; terminal always notifies.
            if self.ring_frames >= crate::PRIME_FRAMES
                || signals.done.load(Ordering::Acquire)
                || signals.seek.sealed_epoch.load(Ordering::Acquire)
                    == signals.seek.epoch.load(Ordering::Acquire)
            {
                #[cfg(feature = "diagnostics")]
                liteplayer_pipewire::diagnostics::resource_phase(5);
                let result = {
                    #[cfg(test)]
                    if self
                        .hook
                        .as_ref()
                        .is_some_and(|h| h.fail_resume.swap(false, Ordering::AcqRel))
                    {
                        Err(liteplayer_pipewire::OutputError::StreamState(-5))
                    } else {
                        output.resume()
                    }
                    #[cfg(not(test))]
                    output.resume()
                };
                if let Err(e) = result {
                    self.fail(RuntimeError::NativeResumeFailed(e))?;
                    return Ok(());
                }
                self.output_active = true;
                #[cfg(feature = "diagnostics")]
                liteplayer_pipewire::diagnostics::resource_phase(3);
                signals.need_prime.store(false, Ordering::Release);
                if self.sessions.player().state() == PlaybackState::Paused {
                    self.apply(PlaybackCommand::Resume)?;
                }
                self.execution = ExecutionState::Running;
            }
        } else {
            self.execution = ExecutionState::Running;
        }
        // Application completion consumes these owner facts. Once an output
        // is paused there may be no further native event; publish a coalesced
        // wake on convergence rather than requiring a caller's Snapshot query.
        if self.execution != previous_execution {
            signals.wake.notify();
        }
        Ok(())
    }
    fn active_valid(&self) -> bool {
        self.token.as_ref().is_some_and(|t| t.checkpoint().is_ok())
            && self.active.as_ref().is_some_and(|s| {
                self.sessions.current().is_some_and(|c| {
                    c.generation() == s.generation
                        && (c.media_epoch() == s.epoch
                            || self.seek.is_some()
                            || (self.refresh.source.is_some()
                                && c.media_epoch().get() == s.seek.epoch.load(Ordering::Acquire)))
                })
            })
    }
    fn fail(&mut self, error: RuntimeError) -> Result<(), RuntimeError> {
        if !self.active_valid() {
            return Ok(());
        }
        self.failure.get_or_insert(error);
        // Failure commitment retires resolver authority in this same owner turn.
        // A snapshot must not start provider work for an already failed source.
        self.refresh.finish(false);
        if error == RuntimeError::NoPlayableAudio {
            self.capabilities.can_play = false;
            self.capabilities.can_seek = false;
        }
        let generation = self
            .active
            .as_ref()
            .ok_or(RuntimeError::Protocol)?
            .generation;
        let event = if self.sessions.player().state() == PlaybackState::Opening {
            BackendEvent::OpenFailed {
                generation,
                reason: BackendFailure::OperationFailed,
            }
        } else {
            BackendEvent::BackendError {
                generation,
                reason: BackendFailure::OperationFailed,
            }
        };
        self.sessions
            .observe(event, self.now())
            .map_err(|_| RuntimeError::Protocol)?;
        self.worker.wake();
        if error == RuntimeError::MediaPanic {
            self.shutdown()?;
        }
        Ok(())
    }
    fn terminal(&mut self) -> Result<(), RuntimeError> {
        let Some(signals) = &self.active else {
            return Ok(());
        };
        if !signals.done.load(Ordering::Acquire) {
            return Ok(());
        }
        let result = signals
            .terminal
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take();
        if let Some(result) = result {
            match result {
                Ok(report) => self.report = report,
                Err(error) => self.fail(error)?,
            }
        }
        Ok(())
    }
    fn session(
        &mut self,
        native: &mut PipeWireRuntime,
        source: SourceSpec,
    ) -> Result<(), RuntimeError> {
        self.failure = None;
        self.capabilities = crate::LocalCapabilities::default();
        match &source {
            SourceSpec::Http(_)
            | SourceSpec::RefreshableHttp { .. }
            | SourceSpec::SeekableLocal { .. }
            | SourceSpec::Local(_)
            | SourceSpec::AutomaticLocal(_)
            | SourceSpec::PinnedLocal(_) => {
                return self.seekable_session(native, source);
            }
            #[cfg(feature = "diagnostics")]
            SourceSpec::FiniteSequence { .. } => return self.seekable_session(native, source),
            _ => {}
        }
        let current = self.sessions.current().ok_or(RuntimeError::Protocol)?;
        let signals = Arc::new(Signals::new(
            current.generation(),
            current.media_epoch(),
            self.ingress.wake.clone(),
        ));
        let token = current.token();
        let format =
            PcmFormat::new(48000, PcmChannelLayout::Stereo).map_err(|_| RuntimeError::Protocol)?;
        let (producer, consumer) = PcmRingBuffer::new(format, RING_FRAMES)
            .map_err(|_| RuntimeError::Protocol)?
            .split();
        self.active = Some(signals.clone());
        self.facts_generation = Some(signals.generation);
        self.token = Some(token.clone());
        self.report = MediaReport::default();
        self.stats = OutputStats::default();
        self.execution = ExecutionState::Startup;
        self.desired_pause = false;
        self.output_active = false;
        self.ring_frames = 0;
        #[cfg(feature = "diagnostics")]
        let synthetic = matches!(source, SourceSpec::Synthetic { .. });
        #[cfg(feature = "diagnostics")]
        let sequence = matches!(source, SourceSpec::Sequence { .. });
        #[cfg(test)]
        if let Some(h) = &self.hook {
            h.job(&signals);
        }
        self.worker.start(Job {
            prepared: false,
            source,
            producer,
            token,
            signals: signals.clone(),
        })?;
        self.sessions_started += 1;
        // No Ready before worker constructs native owners. A prospective session
        // cancelled here is resource-free in the model, but still held by this scope.
        while self.active_valid() && !signals.constructed.load(Ordering::Acquire) {
            self.pumping()?;
            self.terminal()?;
            if self.active_valid() && !signals.constructed.load(Ordering::Acquire) {
                self.dispatch_native(native)?;
            }
        }
        let closed = Rc::new(Cell::new(true));
        if self.active_valid() {
            match native.output(OutputConfig::new(format)?, consumer) {
                Ok(mut output) => {
                    closed.set(false);
                    self.outputs += 1;
                    self.output_epoch = Some(output.epoch());
                    #[cfg(feature = "diagnostics")]
                    {
                        liteplayer_pipewire::diagnostics::expect_sequence(sequence);
                        liteplayer_pipewire::diagnostics::expect_pattern(if synthetic {
                            Some(signals.generation.get())
                        } else {
                            None
                        });
                    }
                    self.sessions
                        .construct(
                            |_| {
                                Ok(Lease {
                                    output_closed: closed.clone(),
                                    signals: signals.clone(),
                                })
                            },
                            self.now(),
                        )
                        .map_err(|_| RuntimeError::Protocol)?;
                    self.sessions
                        .bind_output(signals.generation, output.epoch())
                        .map_err(|_| RuntimeError::Protocol)?;
                    let mut started = false;
                    while self.active_valid() {
                        self.route_tick(&mut output)?;
                        self.pumping()?;
                        self.route_tick(&mut output)?;
                        self.terminal()?;
                        if !self.active_valid() {
                            break;
                        }
                        if !started && signals.primed.load(Ordering::Acquire) {
                            // Execution fixture budget only. No product EOF is
                            // synthesized from producer sealing or ring emptiness.
                            output.start_batch(BatchSpec::OutputFrames(u64::MAX))?;
                            self.apply(PlaybackCommand::Play)?;
                            started = true;
                            self.output_active = true;
                            self.execution = ExecutionState::Running;
                        }
                        if started {
                            self.converge(&mut output, &signals)?;
                            self.commit_ready(&mut output)?;
                        }
                        if !self.active_valid() {
                            break;
                        }
                        #[cfg(test)]
                        if let Some(h) = &self.hook {
                            h.output_gate(&signals);
                        }
                        if let Err(error) = output.dispatch(self.reader.as_fd()) {
                            self.fail(RuntimeError::Native(error))?;
                        }
                        #[cfg(feature = "diagnostics")]
                        if self.execution == ExecutionState::Running {
                            liteplayer_pipewire::diagnostics::resource_phase(4);
                        }
                        self.stats = output.stats();
                        self.ring_frames = output.queued_frames();
                        // Native callbacks have returned and released every lease.
                        // Only this non-RT owner wakes the full-ring producer.
                        self.worker.wake();
                    }
                    output.close();
                    self.routes.snapshot = output.route_snapshot();
                    drop(output);
                    closed.set(true);
                    self.output_epoch = None;
                    self.output_active = false;
                    self.execution = ExecutionState::Inactive;
                }
                Err(e) => {
                    self.fail(e.into())?;
                }
            }
        } else {
            drop(consumer);
        }
        self.worker.wake();
        // This is a logical wait, not join. Continue servicing all bounded commands
        // while the cancelled local call/park returns and native media RAII drops.
        while !signals.done.load(Ordering::Acquire) {
            self.pumping()?;
            if self.worker.exited.load(Ordering::Acquire) {
                // Unexpected exit may precede terminal-slot publication. The
                // output is already closed; join proves all worker RAII scopes
                // ended. Only then may the supervisor certify quiescence.
                native.prepare_shutdown();
                let _ = self.worker.close();
                self.failure.get_or_insert(RuntimeError::MediaPanic);
                signals.done.store(true, Ordering::Release);
                break;
            }
            if !signals.done.load(Ordering::Acquire) {
                self.dispatch_native(native)?;
            }
        }
        self.terminal()?;
        #[cfg(feature = "diagnostics")]
        if self.sessions.player().state() != PlaybackState::ShuttingDown {
            native.settle_for_diagnostics()?;
        }
        self.sessions
            .quiesce_retired()
            .map_err(|_| RuntimeError::Shutdown)?;
        self.active = None;
        self.token = None;
        Ok(())
    }
}
impl Drop for Control {
    fn drop(&mut self) {
        // Output is a nested stack scope, already unwound before this destructor.
        // Native runtime is declared after Control and has already released its
        // loop lock on unwind. No worker join holds a native/control lock.
        if let Some(token) = &self.token {
            token.cancel(liteplayer_engine::CancellationReason::Shutdown);
        }
        let _ = self.worker.close();
    }
}
pub(super) fn run(
    ingress: Arc<Ingress>,
    reader: UnixDatagram,
    rx: Receiver<Envelope>,
    ready: SyncSender<Result<(), RuntimeError>>,
) -> Result<Snapshot, RuntimeError> {
    run_inner(ingress, reader, rx, ready, None)
}
pub(super) fn run_application(
    ingress: Arc<Ingress>,
    reader: UnixDatagram,
    rx: Receiver<Envelope>,
    ready: SyncSender<Result<(), RuntimeError>>,
    wire: crate::application::Wire,
) -> Result<Snapshot, RuntimeError> {
    run_inner(ingress, reader, rx, ready, Some(wire))
}
fn run_inner(
    ingress: Arc<Ingress>,
    reader: UnixDatagram,
    rx: Receiver<Envelope>,
    ready: SyncSender<Result<(), RuntimeError>>,
    wire: Option<crate::application::Wire>,
) -> Result<Snapshot, RuntimeError> {
    let worker = match Worker::new(ingress.wake.clone()) {
        Ok(w) => w,
        Err(e) => {
            let _ = ready.try_send(Err(e));
            return Err(e);
        }
    };
    let mut control = Control {
        application: wire.map(|w| Box::new(application_owner::ApplicationOwner::new(w))),
        routes: Default::default(),
        successor_reply: None,
        local_io: Default::default(),
        prepared: Default::default(),
        facts_generation: None,
        refresh: Default::default(),
        next_refresh_id: 0,
        refresh_output_progress: 0,
        rebuffer: Default::default(),
        volume: 1.0,
        muted: false,
        applied_levels: None,
        volume_applications: 0,
        eof: crate::EofSnapshot::default(),
        capabilities: crate::LocalCapabilities::default(),
        last_worker: crate::WorkerFacts::default(),
        seek: None,
        sessions: SessionController::new(),
        worker,
        ingress,
        reader,
        rx,
        pending: None,
        start: Instant::now(),
        active: None,
        token: None,
        output_epoch: None,
        stats: OutputStats::default(),
        execution: ExecutionState::Inactive,
        desired_pause: false,
        output_active: false,
        ring_frames: 0,
        report: MediaReport::default(),
        sessions_started: 0,
        outputs: 0,
        failure: None,
        server_lost: false,
        reconnect_armed: Arc::default(),
        #[cfg(test)]
        hook: crate::tests::take_hooks(),
    };
    // Declared after Control: unwind drops output first, then native context /
    // loop lock, then Control's cancel/join guard. Media owns no PipeWire data.
    #[cfg(all(test, feature = "diagnostics"))]
    let _qualification_trace =
        if let Some(run) = control.hook.as_ref().and_then(|h| h.qualification.as_ref()) {
            if let Err(e) = run.control_start() {
                let error = RuntimeError::Preparation(e);
                let _ = ready.try_send(Err(error));
                return Err(error);
            }
            Some(crate::qualification::ControlTraceGuard(run.clone()))
        } else {
            None
        };
    let mut native = match PipeWireRuntime::new() {
        Ok(n) => n,
        Err(e) => {
            let _ = ready.try_send(Err(e.into()));
            return Err(e.into());
        }
    };
    control.ingress.core_errors.set(native.core_errors());
    let _ = ready.try_send(Ok(()));
    drop(ready);
    loop {
        control.pumping()?;
        control.prepared_tick(None)?;
        // Retirement can finish during prepared_tick with its last wake already
        // consumed by pumping. Publish application convergence before dispatch
        // can sleep; no client Snapshot command is needed to complete Stop.
        if control.output_epoch.is_none() {
            control.application_tick();
        }
        if control.sessions.player().state() == PlaybackState::ShuttingDown {
            break;
        }
        if control.server_lost {
            control.reconnect(&mut native);
        }
        if let Some(source) = control.pending.take() {
            control.session(&mut native, source)?;
        } else {
            control.dispatch_native(&mut native)?;
        }
    }
    while !control.prepared.quiescent() {
        control.prepared_tick(None)?;
        if !control.prepared.quiescent() {
            control.dispatch_native(&mut native)?;
        }
    }
    // No media job exists here; all replacement scopes have crossed their barrier.
    native.prepare_shutdown();
    control.worker.close()?;
    native.close();
    control
        .sessions
        .finish_shutdown(|| Ok(()))
        .map_err(|_| RuntimeError::Shutdown)?;
    let snapshot = control.snapshot();
    if let Some(mut owner) = control.application.take() {
        owner.finish(&mut control, &snapshot);
        control.application = Some(owner);
    }
    Ok(snapshot)
}
#[cfg(all(test, feature = "diagnostics"))]
mod terminal_tests;
