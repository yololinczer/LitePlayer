//! One off-output candidate actor. All access is serialized by the control owner.
use super::*;
use liteplayer_audio::PcmConsumer;
use liteplayer_core::{MediaPosition, MediaTimelineEpoch, PlaybackGeneration, SeekRequestId};
use liteplayer_engine::prepared::*;
use liteplayer_ffmpeg::SeekMapping;
use std::time::Duration;

const DEADLINE: Duration = Duration::from_secs(15);
struct Pending {
    authority: PreparationAuthority,
    source: SourceSpec,
}
struct Inspecting {
    authority: PreparationAuthority,
    worker: Worker,
    state: Arc<crate::cre::Inspection>,
    remote: Option<crate::LogicalSourceId>,
    is_remote: bool,
    policy: crate::cre::Policy,
    began: Instant,
}
struct Pipeline {
    signal_certified: bool,
    authority: PreparationAuthority,
    worker: Worker,
    signals: Arc<Signals>,
    token: CancellationToken,
    consumer: Option<PcmConsumer>,
    epoch: MediaTimelineEpoch,
    target_done: bool,
    began: Instant,
    target_began: Instant,
    native_armed: bool,
    native_plan: Option<u64>,
    native_at: Option<u64>,
    remote: Option<crate::LogicalSourceId>,
}
struct Retirement {
    worker: Worker,
    signals: Arc<Signals>,
    session: Option<liteplayer_engine::PlaybackSession<Lease>>,
}
pub(super) struct Promotion {
    pub signals: Arc<Signals>,
    pub epoch: MediaTimelineEpoch,
    pub mapping: Option<SeekMapping>,
}
#[derive(Default)]
pub(super) struct Prepared {
    successor: liteplayer_engine::successor::SuccessorLedger,
    alignment_jobs: u64,
    alignment: Option<Arc<crate::alignment::AlignmentJob>>,
    alignment_active: Option<Arc<Signals>>,
    alignment_result: Option<crate::alignment::AlignmentResult>,
    model: PreparedLifecycle,
    binding: Option<SourceIdentity>,
    pending: Option<Pending>,
    inspecting: Option<Inspecting>,
    charge: crate::cre::Charge,
    inspection_bytes: u64,
    inspection_atoms: usize,
    pipeline: Option<Pipeline>,
    retiring: Option<Retirement>,
    commit_requested: bool,
    failure: Option<PreparationError>,
    timings: [u64; 4],
    queued: usize,
    committed_generation: Option<PlaybackGeneration>,
    committed_epoch: Option<MediaTimelineEpoch>,
    commit_started: Option<Instant>,
}
fn error(e: PreparationError) -> RuntimeError {
    RuntimeError::Preparation(e)
}
fn validate_source_identity(
    source: &SourceSpec,
    target: SourceIdentity,
) -> Result<(), RuntimeError> {
    match source {
        SourceSpec::RefreshableHttp { identity, .. } if identity.0 != target.selected => {
            Err(error(PreparationError::InvalidIdentity))
        }
        SourceSpec::PinnedLocal(file) => {
            if file.digest() == target.representation {
                Ok(())
            } else {
                Err(error(PreparationError::InvalidIdentity))
            }
        }
        SourceSpec::AutomaticLocal(_)
        | SourceSpec::SeekableLocal { .. }
        | SourceSpec::Http(_)
        | SourceSpec::RefreshableHttp { .. } => Ok(()),
        _ => Err(error(PreparationError::InvalidSource)),
    }
}
fn frame(position: MediaPosition) -> Result<u64, RuntimeError> {
    u64::try_from(
        position
            .as_nanos()
            .checked_mul(48000)
            .ok_or(RuntimeError::Protocol)?
            .div_ceil(1_000_000_000),
    )
    .map_err(|_| RuntimeError::Protocol)
}
fn position(frame: u64) -> Result<MediaPosition, RuntimeError> {
    MediaPosition::from_nanos(u128::from(frame) * 1_000_000_000 / 48000)
        .map_err(|_| RuntimeError::Protocol)
}
impl Prepared {
    fn authority(&self, c: &Control) -> Option<ActiveAuthority> {
        let identity = self.binding?;
        let current = c.sessions.current()?;
        if !c.active_valid() {
            return None;
        }
        Some(ActiveAuthority {
            generation: current.generation(),
            media_epoch: current.media_epoch(),
            source_revision: c.refresh.snapshot.revision.max(1),
            identity,
        })
    }
    pub(super) fn local_statistics(&self) -> Option<liteplayer_ffmpeg::LocalByteStatistics> {
        self.pipeline
            .as_ref()?
            .signals
            .local
            .lock()
            .ok()?
            .as_ref()?
            .statistics()
    }
    pub(super) fn snapshot(&self, c: &Control) -> crate::PreparedSnapshot {
        let current = self.model.current();
        let alignment_live_jobs = crate::alignment::live_jobs();
        crate::PreparedSnapshot {
            successor: self.successor.fact(),
            alignment_live_jobs,
            alignment_peak_jobs: crate::alignment::peak_jobs(),
            alignment_jobs: self.alignment_jobs,
            alignment_budget: if alignment_live_jobs > 0 {
                crate::alignment::SOURCE_SHIFT_ALIGNMENT_BUDGET as u64
            } else {
                0
            },
            alignment: self.alignment_result,
            state: self.model.state(),
            hard_estimate: self.charge.hard,
            opaque_allowance: self.charge.opaque,
            predicted_cre: self.charge.predicted,
            preparation_budget: self.charge.budget,
            inspection_bytes: self.inspection_bytes,
            inspection_atoms: self.inspection_atoms,
            inspectors: usize::from(self.inspecting.is_some()),
            candidate_input_opens: self
                .pipeline
                .as_ref()
                .map_or(0, |p| p.signals.facts().input_opens),
            active: self.authority(c),
            source_id: current.map(|a| a.id.get()),
            request_id: current.map(|a| a.request.get()),
            plan_id: self.model.plan().map(|p| p.id.get()),
            revision: current.map_or(0, |a| a.revision),
            queued_frames: self.queued,
            capacity_frames: if self.pipeline.is_some() {
                RING_FRAMES
            } else {
                0
            },
            media_actors: usize::from(!c.worker.exited.load(Ordering::Acquire))
                + usize::from(self.pipeline.is_some())
                + usize::from(self.retiring.is_some()),
            commit_requested: self.commit_requested,
            failure: self.failure,
            counters: self.model.counters(),
            timings_ns: self.timings,
            committed_generation: self.committed_generation,
            committed_epoch: self.committed_epoch,
        }
    }
    pub(super) fn cancel(&mut self, clear_binding: bool) {
        self.successor.cancel();
        self.clear_alignment();
        self.pending = None;
        if let Some(i) = &self.inspecting {
            i.state.cancel();
            i.worker.wake();
        }
        self.model.cancel();
        self.commit_requested = false;
        if let Some(p) = &self.pipeline {
            p.token.cancel(liteplayer_engine::CancellationReason::Stop);
            p.worker.wake();
        }
        if clear_binding {
            self.binding = None;
        }
    }
    fn fail(&mut self, why: PreparationError) {
        self.successor.cancel();
        self.clear_alignment();
        if let Some(i) = &self.inspecting {
            i.state.cancel();
            i.worker.wake();
        }
        if let Some(a) = self.model.current() {
            let _ = self.model.failed(a);
        }
        self.failure = Some(why);
        self.commit_requested = false;
        self.pending = None;
        if let Some(p) = &self.pipeline {
            p.token.cancel(liteplayer_engine::CancellationReason::Stop);
            p.worker.wake();
        }
    }
    fn clear_alignment(&mut self) {
        if let Some(job) = self.alignment.take() {
            job.cancelled.store(true, Ordering::Release);
        }
        if let Some(active) = self.alignment_active.take() {
            active.alignment_enabled.store(false, Ordering::Release);
            active
                .alignment
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take();
        }
    }
    fn disarm_cancelled(&mut self, output: Option<&mut liteplayer_pipewire::PipeWireOutput<'_>>) {
        if let Some(p) = self.pipeline.as_mut()
            && p.native_armed
            && p.token.checkpoint().is_err()
        {
            if let (Some(o), Some(plan)) = (output, p.native_plan)
                && o.cancel_handoff(plan).is_err()
            {
                return;
            }
            p.native_armed = false;
            p.native_plan = None;
        }
    }
    pub(super) fn quiescent(&self) -> bool {
        self.pipeline.is_none()
            && self.retiring.is_none()
            && self.pending.is_none()
            && self.inspecting.is_none()
    }
    pub(super) fn rejected(&mut self, e: PreparationError) {
        self.model.rejected(matches!(
            e,
            PreparationError::StalePlan | PreparationError::StalePreparation
        ));
    }
    fn tick(
        &mut self,
        c: &mut Control,
        mut output: Option<&mut liteplayer_pipewire::PipeWireOutput<'_>>,
    ) -> Result<(), RuntimeError> {
        if let Some(r) = &mut self.retiring
            && r.signals.done.load(Ordering::Acquire)
        {
            r.worker.close()?;
            if let Some(s) = r.session.as_mut() {
                s.quiesce_handoff().map_err(|_| RuntimeError::Protocol)?;
            }
            self.retiring = None;
            self.model.retired();
        }
        if let Some(p) = &mut self.pipeline
            && p.token.checkpoint().is_err()
        {
            if p.native_armed {
                if let (Some(o), Some(plan)) = (output.as_mut(), p.native_plan) {
                    o.cancel_handoff(plan)?;
                }
                p.native_armed = false;
                p.native_plan = None;
            }
            if p.signals.done.load(Ordering::Acquire) {
                p.worker.close()?;
                self.pipeline = None;
                self.model.retired();
            }
        }
        if self.inspecting.as_ref().is_some_and(|i| {
            i.state.token.checkpoint().is_err() && i.worker.exited.load(Ordering::Acquire)
        }) {
            let mut old = self.inspecting.take().ok_or(RuntimeError::Protocol)?;
            old.worker.close()?;
        }
        if self.pipeline.is_none()
            && self.retiring.is_none()
            && self.inspecting.is_none()
            && let Some(pending) = self.pending.take()
        {
            if self.model.current() != Some(pending.authority)
                || self.authority(c) != Some(pending.authority.spec.expected)
            {
                self.fail(PreparationError::StalePreparation);
                return Ok(());
            }
            // No filesystem/profile I/O on the control owner: the inspector
            // validates the runtime capability before touching source bytes.
            let policy = crate::cre::Policy::proposed();
            let remote = match &pending.source {
                SourceSpec::RefreshableHttp { identity, .. } => Some(*identity),
                _ => None,
            };
            let is_remote = matches!(
                &pending.source,
                SourceSpec::Http(_) | SourceSpec::RefreshableHttp { .. }
            );
            let token = CancellationToken::new();
            #[cfg(all(test, feature = "diagnostics"))]
            let qualification = c
                .hook
                .as_ref()
                .and_then(|h| h.qualification.as_ref())
                .map(|run| run.grant_local(&pending.source, c.routes.snapshot.server_cookie))
                .transpose()
                .map_err(error)?;
            let (worker, state) = Worker::inspecting(
                c.ingress.wake.clone(),
                pending.source,
                pending.authority,
                token,
                policy.revision,
                c.local_io.clone(),
                #[cfg(all(test, feature = "diagnostics"))]
                qualification,
            )?;
            self.inspecting = Some(Inspecting {
                authority: pending.authority,
                worker,
                state,
                remote,
                is_remote,
                policy,
                began: Instant::now(),
            });
        }
        if let Some(i) = self.inspecting.as_ref() {
            if i.state.token.checkpoint().is_err() {
                return Ok(());
            }
            if self.authority(c) != Some(i.authority.spec.expected)
                || self.model.current() != Some(i.authority)
                || c.refresh.frozen
            {
                self.fail(PreparationError::StalePreparation);
                return Ok(());
            }
            if i.state.token.checkpoint().is_err() {
                return Ok(());
            }
            if i.began.elapsed() > DEADLINE {
                self.fail(PreparationError::Timeout);
                return Ok(());
            }
            if self.model.state() == PreparedState::Inspecting {
                let result = i
                    .state
                    .result
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .take();
                if let Some(result) = result {
                    let (cert, current) = result.map_err(error)?;
                    cert.check_authority(i.authority, i.policy.revision)
                        .map_err(error)?;
                    if current.revision != i.policy.revision
                        || current.budget_revision != i.policy.budget_revision
                    {
                        return Err(error(PreparationError::PreparedRuntimeProfileUncertified));
                    }
                    self.charge = current.charge(cert, i.is_remote).map_err(error)?;
                    if self.charge.predicted > self.charge.budget {
                        return Err(error(PreparationError::PreparedResourceBudgetExceeded));
                    }
                    self.inspection_bytes = cert.bytes_read();
                    self.inspection_atoms = cert.atoms();
                    let authority = i.authority;
                    i.state.admit(cert, authority).map_err(error)?;
                    self.inspecting
                        .as_mut()
                        .ok_or(RuntimeError::Protocol)?
                        .policy = current;
                    self.model
                        .admitted(authority, authority.spec.expected)
                        .map_err(error)?;
                    // Admitted -> Preparing is an immediate owner transition.
                    // A paused stream has no process callbacks to wake its next
                    // turn; progress must not depend on client Snapshot polling.
                    c.ingress.wake.notify();
                }
                return Ok(());
            }
        }
        #[cfg(all(test, feature = "diagnostics"))]
        if self.model.state() == PreparedState::Admitted
            && c.hook
                .as_ref()
                .and_then(|h| h.qualification.as_ref())
                .is_some_and(|r| r.hold_owner_state.load(Ordering::Acquire) == 1)
        {
            return Ok(());
        }
        if self.model.state() == PreparedState::Admitted
            && self.pipeline.is_none()
            && let Some(mut pending) = self.inspecting.take()
        {
            if self.authority(c) != Some(pending.authority.spec.expected)
                || self.model.current() != Some(pending.authority)
            {
                pending.state.cancel();
                pending.worker.close()?;
                self.fail(PreparationError::StalePreparation);
                return Ok(());
            }
            self.model
                .preparing(pending.authority, pending.authority.spec.expected)
                .map_err(error)?;
            let successor = matches!(
                pending.authority.spec.semantics,
                PreparationTarget::Successor
            );
            let (generation, epoch) = c
                .sessions
                .preview_handoff(successor)
                .map_err(|_| error(PreparationError::NotActive))?;
            let target_done = !matches!(pending.authority.spec.semantics,PreparationTarget::Continuation{canonical_frame}if canonical_frame>0);
            let initial = if target_done {
                epoch
            } else {
                MediaTimelineEpoch::FIRST
            };
            let mut signals = Arc::new(Signals::new_prepared(
                generation,
                initial,
                c.ingress.wake.clone(),
            ));
            Arc::get_mut(&mut signals).expect("new signals").local_io = c.local_io.clone();
            if pending.authority.spec.alignment == AlignmentConfidence::HighConfidence {
                let PreparationTarget::Continuation { canonical_frame } =
                    pending.authority.spec.semantics
                else {
                    self.fail(PreparationError::AlignmentNotCertified);
                    return Ok(());
                };
                let job = match crate::alignment::AlignmentJob::new(canonical_frame) {
                    Ok(job) => job,
                    Err(why) => {
                        self.fail(why);
                        return Ok(());
                    }
                };
                let job = Arc::new(job);
                self.alignment_jobs = self.alignment_jobs.saturating_add(1);
                let active = c.active.as_ref().ok_or(RuntimeError::Protocol)?.clone();
                *active.alignment.lock().unwrap_or_else(|p| p.into_inner()) = Some(job.clone());
                active.alignment_enabled.store(true, Ordering::Release);
                *signals.alignment.lock().unwrap_or_else(|p| p.into_inner()) = Some(job.clone());
                signals.alignment_enabled.store(true, Ordering::Release);
                signals.alignment_analysis.store(true, Ordering::Release);
                self.alignment = Some(job);
                self.alignment_active = Some(active);
            }
            let token = pending.state.token.clone();
            if let Some(observer) = pending.state.observer.as_ref() {
                *signals.http.lock().unwrap_or_else(|p| p.into_inner()) = Some(observer.clone());
            }
            let mut worker = pending.worker;
            let format =
                liteplayer_core::PcmFormat::new(48000, liteplayer_core::PcmChannelLayout::Stereo)
                    .map_err(|_| RuntimeError::Protocol)?;
            let (producer, consumer) = PcmRingBuffer::new(format, RING_FRAMES)
                .map_err(|_| RuntimeError::Protocol)?
                .split();
            let remote = pending.remote;
            worker.start(Job {
                prepared: true,
                source: SourceSpec::Synthetic { frames: 0 },
                producer,
                token: token.clone(),
                signals: signals.clone(),
            })?;
            self.pipeline = Some(Pipeline {
                signal_certified: false,
                authority: pending.authority,
                worker,
                signals,
                token,
                consumer: Some(consumer),
                epoch,
                target_done,
                began: Instant::now(),
                target_began: Instant::now(),
                native_armed: false,
                native_plan: None,
                native_at: None,
                remote,
            });
        }
        let Some(p) = &self.pipeline else {
            return Ok(());
        };
        if p.token.checkpoint().is_err() {
            return Ok(());
        }
        if self.authority(c) != Some(p.authority.spec.expected) || c.refresh.frozen {
            self.fail(PreparationError::StalePreparation);
            return Ok(());
        }
        let p = self.pipeline.as_mut().ok_or(RuntimeError::Protocol)?;
        let http = p
            .signals
            .http
            .lock()
            .unwrap_or_else(|v| v.into_inner())
            .as_ref()
            .and_then(|o| o.snapshot());
        if http.is_some_and(|h| {
            h.failure
                .is_some_and(|e| e.kind == liteplayer_http::HttpFailureKind::Authorization)
        }) {
            self.fail(PreparationError::RefreshRequired);
            return Ok(());
        }
        if p.signals.done.load(Ordering::Acquire) {
            let failed = p
                .signals
                .terminal
                .lock()
                .unwrap_or_else(|v| v.into_inner())
                .as_ref()
                .and_then(|result| result.as_ref().err())
                .map(|e| match e {
                    RuntimeError::Preparation(why) => *why,
                    _ => PreparationError::SourceFailed,
                });
            if let Some(why) = failed {
                self.fail(why);
                return Ok(());
            }
        }
        if self.model.state() == PreparedState::Preparing && p.began.elapsed() >= DEADLINE {
            self.fail(PreparationError::Timeout);
            return Ok(());
        }
        if self.timings[0] == 0 && p.signals.constructed.load(Ordering::Acquire) {
            self.timings[0] = p.began.elapsed().as_nanos().min(u64::MAX as u128) as u64;
        }
        if let Some(job) = &self.alignment
            && !p.signal_certified
        {
            p.worker.wake();
            let Some(result) = job.result.get().copied() else {
                return Ok(());
            };
            self.alignment_result = Some(result);
            if !result.certified {
                self.fail(PreparationError::AlignmentNotCertified);
                return Ok(());
            }
            self.model
                .certify_signal_alignment(p.authority, p.authority.spec.expected)
                .map_err(error)?;
            p.signal_certified = true;
            p.signals.alignment_enabled.store(false, Ordering::Release);
            p.signals.alignment_analysis.store(false, Ordering::Release);
        }
        if !p.target_done {
            let timeline = *p.signals.timeline.lock().unwrap_or_else(|v| v.into_inner());
            if let Some(d) = timeline
                && p.signals.primed.load(Ordering::Acquire)
            {
                if d.source_sample_rate != 48000 && !liteplayer_ffmpeg::supports_bounded_seek(d) {
                    self.fail(PreparationError::TimelineMismatch);
                    return Ok(());
                }
                let PreparationTarget::Continuation { canonical_frame } =
                    p.authority.spec.semantics
                else {
                    return Err(RuntimeError::Protocol);
                };
                let plan = d
                    .mapping
                    .plan(position(canonical_frame)?)
                    .map_err(|_| error(PreparationError::TimelineMismatch))?;
                if d.source_sample_rate == 44100 && !plan.target_sample.is_multiple_of(147) {
                    self.fail(PreparationError::AlignmentNotCertified);
                    return Ok(());
                }
                let format = liteplayer_core::PcmFormat::new(
                    48000,
                    liteplayer_core::PcmChannelLayout::Stereo,
                )
                .map_err(|_| RuntimeError::Protocol)?;
                let (producer, consumer) = PcmRingBuffer::new(format, RING_FRAMES)
                    .map_err(|_| RuntimeError::Protocol)?
                    .split();
                drop(p.consumer.take());
                p.consumer = Some(consumer);
                *p.signals
                    .seek
                    .pending
                    .lock()
                    .unwrap_or_else(|v| v.into_inner()) = Some(crate::media::EpochJob {
                    applied: Instant::now(),
                    id: liteplayer_engine::SeekIdentity {
                        generation: p.signals.generation,
                        request: SeekRequestId::new(p.authority.request.get())
                            .ok_or(RuntimeError::Protocol)?,
                        epoch: p.epoch,
                    },
                    plan,
                    producer,
                });
                p.signals.seek.epoch.store(p.epoch.get(), Ordering::Release);
                p.target_began = Instant::now();
                p.target_done = true;
                p.worker.wake();
            }
        }
        self.queued = p
            .consumer
            .as_ref()
            .map_or(self.queued, PcmConsumer::queued_frames);
        #[cfg(all(test, feature = "diagnostics"))]
        if self.model.state() == PreparedState::Preparing
            && c.hook
                .as_ref()
                .and_then(|h| h.qualification.as_ref())
                .is_some_and(|r| r.hold_owner_state.load(Ordering::Acquire) == 2)
        {
            return Ok(());
        }
        if self.model.state() == PreparedState::Preparing
            && p.target_done
            && let Some(actual) = p.signals.seek.actual(p.epoch)
        {
            let tail = p.signals.seek.sealed_epoch.load(Ordering::Acquire) == p.epoch.get();
            // A sealed finite candidate can outlive its byte-reader's Weak
            // monitor. Its verified EOF/decoder/SWR summary and owned PCM are
            // sufficient; requiring a live monitor would strand short tails.
            let finite_ready = tail
                && p.signals
                    .finite
                    .get(p.epoch)
                    .is_some_and(|s| s.media.sealed && s.media.produced_frames > 0);
            let byte_ready = finite_ready
                || p.signals
                    .local
                    .lock()
                    .unwrap_or_else(|v| v.into_inner())
                    .as_ref()
                    .is_none_or(|m| {
                        m.statistics().is_some_and(|s| {
                            s.failure.is_none()
                                && ((s.buffered_bytes >= liteplayer_ffmpeg::LOCAL_LOW_WATERMARK
                                    && s.prefetched_media_ns
                                        >= liteplayer_ffmpeg::LOCAL_REQUIRED_MEDIA_LEAD_NS)
                                    || s.window_end == s.length)
                        })
                    });
            if byte_ready
                && (self.queued >= p.authority.spec.prefill_frames as usize
                    || (tail && self.queued > 0))
            {
                let result = self.model.ready(
                    p.authority,
                    p.authority.spec.expected,
                    frame(actual)?,
                    self.queued as u32,
                    tail,
                );
                if let Err(e) = result {
                    self.fail(e);
                    return Ok(());
                }
                p.signals
                    .refresh
                    .preparing_io
                    .store(false, Ordering::Release);
                p.signals.prepared_ready.store(true, Ordering::Release);
                self.timings[1] = p.target_began.elapsed().as_nanos().min(u64::MAX as u128) as u64;
                self.timings[2] = p.began.elapsed().as_nanos().min(u64::MAX as u128) as u64;
            }
        }
        #[cfg(all(test, feature = "diagnostics"))]
        if c.hook
            .as_ref()
            .and_then(|h| h.qualification.as_ref())
            .is_some_and(|r| r.hold_before_arm.load(Ordering::Acquire))
        {
            return Ok(());
        }
        if self.commit_requested
            && !p.native_armed
            && let Some(o) = output.as_mut()
        {
            let plan = self.model.plan().ok_or(RuntimeError::Protocol)?;
            self.model
                .check_commit(plan, p.authority.spec.expected)
                .map_err(error)?;
            self.successor.validate(plan).map_err(error)?;
            if !matches!(
                c.execution,
                ExecutionState::Running | ExecutionState::Paused
            ) {
                return Ok(());
            }
            let at = match plan.boundary {
                HandoffBoundary::CanonicalFrame(n) => {
                    let active = c.active.as_ref().ok_or(RuntimeError::Protocol)?;
                    let actual = active
                        .seek
                        .actual(plan.prepared.spec.expected.media_epoch)
                        .ok_or(RuntimeError::Protocol)?;
                    Some(
                        n.checked_sub(frame(actual)?)
                            .ok_or(error(PreparationError::TimelineMismatch))?,
                    )
                }
                HandoffBoundary::ActiveTerminal => None,
            };
            let finite = p
                .signals
                .finite
                .get(p.epoch)
                .map(|s| s.media.produced_frames);
            let consumer = p.consumer.take().ok_or(RuntimeError::Protocol)?;
            if o.arm_handoff(consumer, plan.id.get(), at, finite).is_err() {
                self.fail(PreparationError::TimelineMismatch);
                return Ok(());
            }
            p.native_armed = true;
            #[cfg(all(test, feature = "diagnostics"))]
            if let Some(run) = c.hook.as_ref().and_then(|h| h.qualification.as_ref()) {
                run.native_arms.fetch_add(1, Ordering::AcqRel);
                run.note(format!(
                    "native_armed plan={} source={}",
                    plan.id.get(),
                    plan.prepared.id.get()
                ));
            }
            p.native_plan = Some(plan.id.get());
            p.native_at = at;
        }
        // Pause may settle after a plan was armed. The inactive owner can commit
        // only at the exact accepted boundary, without running a process callback.
        if p.native_armed
            && c.execution == ExecutionState::Paused
            && matches!(
                p.authority.spec.semantics,
                PreparationTarget::Continuation { .. }
            )
            && let Some(o) = output.as_mut()
        {
            let at = p.native_at.or_else(|| {
                let active = c.active.as_ref()?;
                active
                    .finite
                    .get(p.authority.spec.expected.media_epoch)
                    .map(|s| s.media.produced_frames)
            });
            if at == Some(o.source_stats().accepted_media_frames) {
                o.commit_paused_handoff(p.native_plan.ok_or(RuntimeError::Protocol)?)?;
            }
        }
        Ok(())
    }
    fn accept(
        &mut self,
        c: &mut Control,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
        closed: &mut Rc<Cell<bool>>,
    ) -> Result<Option<Promotion>, RuntimeError> {
        let Some(notice) = output.take_handoff_commit() else {
            return Ok(None);
        };
        let active = self.authority(c).ok_or(RuntimeError::Protocol)?;
        let plan = self
            .model
            .plan()
            .filter(|p| p.id.get() == notice.plan)
            .ok_or(RuntimeError::Protocol)?;
        self.model.check_commit(plan, active).map_err(error)?;
        self.successor.validate(plan).map_err(error)?;
        let pipeline = self.pipeline.take().ok_or(RuntimeError::Protocol)?;
        if !pipeline.native_armed || pipeline.authority != plan.prepared {
            return Err(RuntimeError::Protocol);
        }
        let successor = matches!(
            pipeline.authority.spec.semantics,
            PreparationTarget::Successor
        );
        let timeline = *pipeline
            .signals
            .timeline
            .lock()
            .unwrap_or_else(|v| v.into_inner());
        let mapping = timeline.map(|d| d.mapping);
        let actual = pipeline
            .signals
            .seek
            .actual(pipeline.epoch)
            .ok_or(RuntimeError::Protocol)?;
        let horizon = MediaPosition::from_nanos(
            actual.as_nanos()
                + u128::from(output.source_stats().accepted_media_frames) * 1_000_000_000 / 48000,
        )
        .map_err(|_| RuntimeError::Protocol)?;
        // Callback has returned. The selector retains no reference to the old
        // consumer after this owner-only retirement, before its source can die.
        output.retire_handoff();
        closed.set(true);
        let fresh_closed = Rc::new(Cell::new(false));
        let old_session = c
            .sessions
            .commit_handoff(
                liteplayer_engine::CommittedSourceHandoff {
                    expected_generation: active.generation,
                    expected_epoch: active.media_epoch,
                    successor,
                    source: SourceId::new(
                        c.sessions_started
                            .checked_add(1)
                            .ok_or(RuntimeError::Protocol)?,
                    ),
                    token: pipeline.token.clone(),
                    resources: Lease {
                        output_closed: fresh_closed.clone(),
                        signals: pipeline.signals.clone(),
                    },
                    native_epoch: output.epoch(),
                    duration: mapping.map_or(liteplayer_core::DurationKnowledge::Unknown, |m| {
                        m.duration()
                    }),
                    horizon,
                    paused: c.desired_pause,
                },
                c.now(),
            )
            .map_err(|_| RuntimeError::Protocol)?;
        self.model.committed(plan, active).map_err(error)?;
        if let Some(local) = pipeline
            .signals
            .local
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
        {
            local.activate();
        }
        let old_signals = c
            .active
            .replace(pipeline.signals.clone())
            .ok_or(RuntimeError::Protocol)?;
        let old_worker = std::mem::replace(&mut c.worker, pipeline.worker);
        old_worker.wake();
        self.retiring = Some(Retirement {
            worker: old_worker,
            signals: old_signals,
            session: Some(old_session),
        });
        c.token = Some(pipeline.token);
        *closed = fresh_closed;
        c.facts_generation = Some(pipeline.signals.generation);
        c.sessions_started += 1;
        let revision = if successor {
            1
        } else {
            active
                .source_revision
                .checked_add(1)
                .ok_or(RuntimeError::Protocol)?
        };
        c.refresh = Default::default();
        c.refresh.source = pipeline.remote;
        c.refresh.snapshot.revision = revision;
        c.refresh_output_progress = 0;
        c.rebuffer = Default::default();
        c.eof = crate::EofSnapshot {
            ended_count: c.eof.ended_count,
            flush_count: c.eof.flush_count,
            ..Default::default()
        };
        let can_seek = timeline.is_some_and(|d| {
            d.source_sample_rate == 48000 || liteplayer_ffmpeg::supports_bounded_seek(d)
        });
        c.seek = mapping
            .filter(|_| can_seek)
            .map(seek::SeekControl::prepared);
        c.capabilities = crate::LocalCapabilities {
            can_play: true,
            can_pause: true,
            can_seek,
            duration: mapping.map_or(liteplayer_core::DurationKnowledge::Unknown, |m| {
                m.duration()
            }),
            origin: crate::TimelineOriginConfidence::AutomaticVerified,
        };
        c.stats = output.source_stats();
        c.report = Default::default();
        c.ring_frames = output.queued_frames();
        if c.desired_pause {
            pipeline.signals.gate.request(true)?;
            c.worker.wake();
        }
        c.execution = if c.desired_pause {
            ExecutionState::Pausing
        } else {
            ExecutionState::Running
        };
        self.binding = Some(plan.prepared.spec.target);
        self.clear_alignment();
        pipeline
            .signals
            .alignment
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take();
        self.commit_requested = false;
        self.queued = 0;
        self.timings[3] = self
            .commit_started
            .map_or(0, |t| t.elapsed().as_nanos().min(u64::MAX as u128) as u64);
        self.committed_generation = Some(pipeline.signals.generation);
        self.committed_epoch = Some(pipeline.epoch);
        self.successor
            .committed(plan, pipeline.signals.generation)
            .map_err(error)?;
        Ok(Some(Promotion {
            signals: pipeline.signals,
            epoch: pipeline.epoch,
            mapping,
        }))
    }
}
impl Drop for Prepared {
    fn drop(&mut self) {
        self.clear_alignment();
        if let Some(i) = self.inspecting.as_mut() {
            i.state.cancel();
            let _ = i.worker.close();
        }
        if let Some(p) = &mut self.pipeline {
            p.token
                .cancel(liteplayer_engine::CancellationReason::Shutdown);
            let _ = p.worker.close();
        }
        if let Some(r) = &mut self.retiring {
            let _ = r.worker.close();
        }
    }
}
impl Control {
    pub(super) fn prepare_successor(
        &mut self,
        id: u64,
        source: SourceSpec,
        spec: PreparationSpec,
    ) -> Result<(), RuntimeError> {
        self.prepared.successor.check_new(id).map_err(error)?;
        if spec.semantics != PreparationTarget::Successor || self.successor_reply.is_some() {
            return Err(error(PreparationError::BoundaryMismatch));
        }
        self.prepare_source(source, spec)?;
        let authority = self
            .prepared
            .model
            .current()
            .ok_or(RuntimeError::Protocol)?;
        self.prepared.successor.grant(id, authority).map_err(error)
    }

    pub(super) fn revoke_successor(
        &mut self,
        id: u64,
        reply: SyncSender<Result<Snapshot, RuntimeError>>,
    ) {
        use liteplayer_engine::successor::SuccessorState;
        let result = if self.successor_reply.is_some() {
            Err(error(PreparationError::NotReady))
        } else {
            self.prepared.successor.revoke(id).map_err(error)
        };
        match result {
            Ok(SuccessorState::Committed | SuccessorState::Revoked) => {
                let snapshot = self.snapshot();
                let _ = reply.try_send(Ok(snapshot));
            }
            Ok(_) => {
                self.prepared.cancel(false);
                self.successor_reply = Some(reply);
            }
            Err(e) => {
                let _ = reply.try_send(Err(e));
            }
        }
    }

    pub(super) fn bind_handoff(
        &mut self,
        generation: PlaybackGeneration,
        identity: SourceIdentity,
    ) -> Result<(), RuntimeError> {
        if !identity.valid() {
            return Err(error(PreparationError::InvalidIdentity));
        }
        if !self.active_valid()
            || self.sessions.player().generation() != Some(generation)
            || !matches!(
                self.execution,
                ExecutionState::Running | ExecutionState::Paused
            )
        {
            return Err(error(PreparationError::NotActive));
        }
        if self
            .refresh
            .source
            .is_some_and(|s| s.0 != identity.selected)
        {
            return Err(error(PreparationError::InvalidIdentity));
        }
        self.prepared.cancel(false);
        self.prepared.binding = Some(identity);
        Ok(())
    }
    pub(super) fn prepare_source(
        &mut self,
        source: SourceSpec,
        spec: PreparationSpec,
    ) -> Result<(), RuntimeError> {
        if self.route_busy() {
            return Err(RuntimeError::RouteBusy);
        }
        if self.prepared.authority(self) != Some(spec.expected) || self.refresh.frozen {
            return Err(error(PreparationError::StalePreparation));
        }
        validate_source_identity(&source, spec.target)?;
        if matches!(spec.semantics, PreparationTarget::Continuation { .. })
            && spec.expected.source_revision == u64::MAX
        {
            return Err(error(PreparationError::CounterExhausted));
        }
        let mut next_model = self.prepared.model.clone();
        let authority = next_model.begin_inspection(spec).map_err(error)?;
        self.prepared.cancel(false);
        self.prepared.model = next_model;
        self.prepared.failure = None;
        self.prepared.timings = [0; 4];
        self.prepared.queued = 0;
        self.prepared.charge = Default::default();
        self.prepared.inspection_bytes = 0;
        self.prepared.inspection_atoms = 0;
        self.prepared.alignment_result = None;
        self.prepared.pending = Some(Pending { authority, source });
        Ok(())
    }
    pub(super) fn arm_handoff(
        &mut self,
        id: u64,
        boundary: HandoffBoundary,
    ) -> Result<(), RuntimeError> {
        let active = self
            .prepared
            .authority(self)
            .ok_or(error(PreparationError::NotActive))?;
        let authority = self
            .prepared
            .model
            .current()
            .filter(|a| a.id.get() == id)
            .ok_or(error(PreparationError::StalePreparation))?;
        let plan = self
            .prepared
            .model
            .arm(authority, active, boundary)
            .map_err(error)?;
        self.prepared.successor.arm(plan).map_err(error)?;
        Ok(())
    }
    pub(super) fn commit_handoff(&mut self, id: u64) -> Result<(), RuntimeError> {
        let active = self
            .prepared
            .authority(self)
            .ok_or(error(PreparationError::NotActive))?;
        let plan = self
            .prepared
            .model
            .plan()
            .filter(|p| p.id.get() == id)
            .ok_or(error(PreparationError::StalePlan))?;
        self.prepared
            .model
            .check_commit(plan, active)
            .map_err(error)?;
        self.prepared.successor.validate(plan).map_err(error)?;
        self.prepared.commit_requested = true;
        self.prepared.commit_started = Some(Instant::now());
        Ok(())
    }
    pub(super) fn cancel_prepared(&mut self, id: u64) -> Result<(), RuntimeError> {
        if self
            .prepared
            .model
            .current()
            .is_none_or(|a| a.id.get() != id)
        {
            return Err(error(PreparationError::StalePreparation));
        }
        self.prepared.cancel(false);
        Ok(())
    }
    pub(super) fn expire_prepared(&mut self, id: u64) -> Result<(), RuntimeError> {
        if self
            .prepared
            .model
            .current()
            .is_none_or(|a| a.id.get() != id)
        {
            return Err(error(PreparationError::StalePreparation));
        }
        if self.prepared.model.state() == PreparedState::Committed {
            return Err(error(PreparationError::AlreadyCommitted));
        }
        self.prepared.fail(PreparationError::RefreshRequired);
        Ok(())
    }
    pub(super) fn prepared_tick(
        &mut self,
        mut output: Option<&mut liteplayer_pipewire::PipeWireOutput<'_>>,
    ) -> Result<(), RuntimeError> {
        let mut preparation = std::mem::take(&mut self.prepared);
        let result = preparation.tick(self, output.as_deref_mut());
        if let Err(e) = result {
            preparation.fail(match e {
                RuntimeError::Preparation(e) => e,
                _ => PreparationError::SourceFailed,
            });
        }
        preparation.disarm_cancelled(output);
        if preparation
            .pipeline
            .as_ref()
            .is_none_or(|p| !p.native_armed)
        {
            preparation.successor.revoked();
        }
        self.prepared = preparation;
        if self.prepared.successor.fact().is_some_and(|f| {
            matches!(
                f.state,
                liteplayer_engine::successor::SuccessorState::Revoked
                    | liteplayer_engine::successor::SuccessorState::Committed
            )
        }) && let Some(reply) = self.successor_reply.take()
        {
            let snapshot = self.snapshot();
            let _ = reply.try_send(Ok(snapshot));
        }
        Ok(())
    }
    pub(super) fn prepared_accept(
        &mut self,
        output: &mut liteplayer_pipewire::PipeWireOutput<'_>,
        closed: &mut Rc<Cell<bool>>,
    ) -> Result<Option<Promotion>, RuntimeError> {
        let mut preparation = std::mem::take(&mut self.prepared);
        let result = preparation.accept(self, output, closed);
        self.prepared = preparation;
        result
    }
}

#[cfg(test)]
mod identity_tests {
    use super::*;
    #[test]
    fn source_spec_cannot_contradict_the_granted_selected_remote_identity() {
        let target = SourceIdentity {
            canonical: [1; 16],
            queue_entry: [2; 16],
            selected: [3; 32],
            representation: [4; 32],
        };
        for selected in [3, 5] {
            let source = SourceSpec::RefreshableHttp {
                identity: crate::LogicalSourceId([selected; 32]),
                request: Box::new(
                    liteplayer_http::HttpSourceRequest::new("https://owned.invalid/a").unwrap(),
                ),
            };
            assert_eq!(
                validate_source_identity(&source, target),
                if selected == 3 {
                    Ok(())
                } else {
                    Err(error(PreparationError::InvalidIdentity))
                }
            );
        }
    }
}

#[cfg(all(test, feature = "diagnostics"))]
mod cre_tests {
    use super::*;

    #[test]
    fn uncertified_requests_never_construct_candidates_or_mutate_active_authority() {
        let (mut c, _handle) = super::super::terminal_tests::make_control();
        c.sessions
            .apply(
                PlaybackCommand::Open {
                    source: SourceId::new(1),
                },
                c.now(),
            )
            .unwrap();
        let current = c.sessions.current().unwrap();
        c.token = Some(current.token());
        let signals = Arc::new(Signals::new(
            current.generation(),
            current.media_epoch(),
            c.ingress.wake.clone(),
        ));
        c.active = Some(signals.clone());
        c.execution = ExecutionState::Running;
        let identity = SourceIdentity {
            canonical: [1; 16],
            queue_entry: [2; 16],
            selected: [3; 32],
            representation: [4; 32],
        };
        c.prepared.binding = Some(identity);
        let active = c.prepared.authority(&c).unwrap();
        let spec = PreparationSpec {
            expected: active,
            target: identity,
            semantics: PreparationTarget::Successor,
            alignment: AlignmentConfidence::ExactTimeline,
            prefill_frames: 2048,
        };
        // A nonexistent path would fail differently if any source open were tried.
        for _ in 0..1000 {
            c.prepare_source(
                SourceSpec::AutomaticLocal("/nonexistent/CRE-must-not-open.m4a".into()),
                spec,
            )
            .unwrap();
            let deadline = Instant::now() + Duration::from_secs(2);
            loop {
                c.prepared_tick(None).unwrap();
                if c.prepared.failure == Some(PreparationError::PreparedRuntimeProfileUncertified)
                    && c.prepared.inspecting.is_none()
                {
                    break;
                }
                assert!(Instant::now() < deadline);
                std::thread::sleep(Duration::from_millis(1));
            }
            assert_eq!(
                c.prepared.failure,
                Some(PreparationError::PreparedRuntimeProfileUncertified)
            );
            assert!(c.prepared.pipeline.is_none());
            assert!(c.prepared.pending.is_none());
            assert_eq!(c.prepared.authority(&c), Some(active));
            assert_eq!(signals.facts().input_opens, 0);
            assert_eq!(c.execution, ExecutionState::Running);
            assert!(!c.desired_pause);
            assert_eq!(c.outputs, 0); // This control-only fixture creates no output.
            assert!(c.failure.is_none());
        }
        let old = c.prepared.model.current().unwrap();
        for _ in 0..10000 {
            c.prepare_source(
                SourceSpec::AutomaticLocal("/nonexistent/supersession.m4a".into()),
                spec,
            )
            .unwrap();
            c.prepared.pending = Some(Pending {
                authority: old,
                source: SourceSpec::AutomaticLocal("/nonexistent/stale.m4a".into()),
            });
            c.prepared_tick(None).unwrap();
            assert_eq!(c.prepared.failure, Some(PreparationError::StalePreparation));
            assert_eq!(c.prepared.authority(&c), Some(active));
            assert!(c.prepared.pipeline.is_none());
        }
        signals.done.store(true, Ordering::Release);
    }
}
