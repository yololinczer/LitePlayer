use super::*;
use crate::{SeekSnapshot, media::EpochJob};
use liteplayer_audio::{PcmConsumer, PcmProducer};
use liteplayer_core::MediaPosition;
use liteplayer_engine::SeekIdentity;
use liteplayer_ffmpeg::{SeekError, SeekMapping, SeekPlan};

type Reply = SyncSender<Result<Snapshot, RuntimeError>>;
struct NextEpoch {
    applied: Instant,
    id: SeekIdentity,
    plan: SeekPlan,
    producer: PcmProducer,
    consumer: PcmConsumer,
}

#[cfg(all(test, feature = "diagnostics"))]
mod tests {
    use super::super::terminal_tests::{bind, drive, job, make_control, wait_worker};
    use super::*;
    use liteplayer_core::{DurationKnowledge, MediaDuration, SourceTimeBase, SourceTimestamp};
    use liteplayer_pipewire::TerminalState;
    fn mapping() -> SeekMapping {
        SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 48000).unwrap()),
            -1024,
            48000,
            2048,
            DurationKnowledge::Exact(MediaDuration::from_millis(45000)),
        )
        .unwrap()
    }
    #[test]
    #[ignore = "live finite terminal Ready/Committed boundary with certified seek"]
    fn native_seek_terminal_boundary() {
        std::thread::Builder::new()
            .name("liteplayer-control".into())
            .spawn(boundary)
            .unwrap()
            .join()
            .unwrap();
    }
    fn boundary() {
        let mut native = PipeWireRuntime::new().unwrap();
        for committed in [false, true] {
            let (mut c, h) = make_control();
            let mapping = mapping();
            c.apply(PlaybackCommand::Open {
                source: SourceId::new(1),
            })
            .unwrap();
            c.seek = Some(SeekControl {
                applied: Instant::now(),
                mapping,
                snapshot: None,
                reply: None,
                next: None,
            });
            let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../liteplayer-ffmpeg/tests/fixtures/ae2.11/seek45.m4a");
            let (consumer, s) = job(
                &mut c,
                SourceSpec::SeekableLocal { path, mapping },
                8192,
                false,
            );
            wait_worker(&c, &s, |s| s.primed.load(Ordering::Acquire));
            s.gate.request(true).unwrap();
            c.worker.wake();
            wait_worker(&c, &s, |s| s.gate.paused());
            let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
            let closed = Rc::new(Cell::new(false));
            let mut output = native
                .output(OutputConfig::new(format).unwrap(), consumer)
                .unwrap();
            bind(&mut c, &output, &s, &closed);
            output.start_batch(BatchSpec::OutputFrames(4096)).unwrap();
            drive(&mut output, &c.reader, |s| {
                matches!(s, TerminalState::Ready(_))
            });
            let TerminalState::Ready(batch) = output.terminal_state() else {
                unreachable!()
            };
            let old_id = liteplayer_engine::TerminalIdentity {
                generation: s.generation,
                native_epoch: batch.native_epoch,
                batch: batch.batch,
            };
            if committed {
                c.commit_ready(&mut output).unwrap();
                assert!(matches!(
                    output.terminal_state(),
                    TerminalState::Committed(_)
                ));
            }
            let before = (
                c.sessions.current().unwrap().media_epoch(),
                output.terminal_state(),
                s.facts(),
                s.seek.native_seeks.load(Ordering::Acquire),
            );
            let r = h
                .try_command(RuntimeCommand::Seek {
                    position: MediaPosition::from_millis(20000),
                })
                .unwrap();
            c.pumping().unwrap();
            if committed {
                assert_eq!(
                    r.wait().unwrap_err(),
                    RuntimeError::TerminalCompletionCommitted
                );
                let after = (
                    c.sessions.current().unwrap().media_epoch(),
                    output.terminal_state(),
                    s.facts(),
                    s.seek.native_seeks.load(Ordering::Acquire),
                );
                assert_eq!(before, after);
                assert_eq!(
                    c.sessions.current().unwrap().terminal_identity(),
                    Some(old_id)
                );
                c.apply(PlaybackCommand::Stop).unwrap();
                output.close();
                drop(output);
                closed.set(true);
                println!(
                    "AE211_TERMINAL {{\"case\":\"postcommit\",\"typed_rejection\":true,\"native_mutations\":0}}"
                );
            } else {
                let id = c.seek.as_ref().unwrap().snapshot.unwrap().identity;
                assert!(id.epoch > before.0);
                assert_eq!(c.sessions.current().unwrap().terminal_identity(), None);
                c.commit_ready(&mut output).unwrap();
                assert_eq!(output.terminal_state(), before.1);
                assert!(
                    c.sessions
                        .terminal(old_id, MediaPosition::ZERO, c.now())
                        .unwrap()
                        .is_none()
                );
                output.close();
                drop(output);
                closed.set(true);
                let next = c.seek.as_mut().unwrap().next.take().unwrap();
                *s.seek.pending.lock().unwrap() = Some(EpochJob {
                    applied: next.applied,
                    id: next.id,
                    plan: next.plan,
                    producer: next.producer,
                });
                c.worker.wake();
                wait_worker(&c, &s, |s| {
                    s.seek.ready_epoch.load(Ordering::Acquire) == id.epoch.get()
                });
                assert!(s.seek.quiesced_epoch.load(Ordering::Acquire) >= before.0.get());
                closed.set(false);
                let mut fresh = native
                    .output(OutputConfig::new(format).unwrap(), next.consumer)
                    .unwrap();
                fresh
                    .prepare_batch(BatchSpec::OutputFrames(u64::MAX))
                    .unwrap();
                assert_ne!(fresh.epoch(), batch.native_epoch);
                c.output_epoch = Some(fresh.epoch());
                c.sessions.bind_seek_output(id, fresh.epoch()).unwrap();
                c.sessions.seek_transport(true).unwrap();
                s.gate.request(true).unwrap();
                c.worker.wake();
                wait_worker(&c, &s, |s| s.gate.paused());
                let actual = s.seek.actual(id.epoch).unwrap();
                assert!(
                    c.sessions
                        .complete_seek(id, actual, mapping.duration(), c.now())
                        .unwrap()
                );
                c.execution = ExecutionState::Paused;
                c.output_active = false;
                c.complete_seek_receipt(actual);
                let done = r.wait().unwrap();
                assert_eq!(done.state, PlaybackState::Paused);
                assert!(done.seek.unwrap().completed);
                assert!(
                    c.sessions
                        .terminal(old_id, MediaPosition::ZERO, c.now())
                        .unwrap()
                        .is_none()
                );
                c.apply(PlaybackCommand::Stop).unwrap();
                fresh.close();
                drop(fresh);
                closed.set(true);
                println!(
                    "AE211_TERMINAL {{\"case\":\"precommit-ready\",\"complete\":true,\"old_flushes\":0,\"stale_drain_mutations\":0}}"
                );
            }
            c.worker.close().unwrap();
            assert!(s.done.load(Ordering::Acquire));
            c.sessions.quiesce_retired().unwrap();
        }
        native.close();
    }
    #[test]
    #[ignore = "live fresh-ring ownership proof with a distinguishable old partial block"]
    fn native_seek_fresh_ring_pcm_isolation() {
        std::thread::Builder::new().name("liteplayer-control".into()).spawn(|| {
            use liteplayer_core::PcmBlock;
            use liteplayer_pipewire::diagnostics as diag;
            let mut native=PipeWireRuntime::new().unwrap();
            let format=PcmFormat::new(48000,PcmChannelLayout::Stereo).unwrap();
            let mut frames=0;
            for _ in 0..100 {
                let (mut old_producer,old_consumer)=PcmRingBuffer::new(format,128).unwrap().split();
                let mut old_block=PcmBlock::with_capacity(format,256).unwrap();old_block.resize_frames(256).unwrap();
                old_block.samples_mut().fill(0.001);
                let partial=old_producer.write_block_from(&old_block,0).unwrap();assert_eq!(partial.remaining_frames,128);
                let mut old=native.output(OutputConfig::new(format).unwrap(),old_consumer).unwrap();
                old.prepare_batch(BatchSpec::OutputFrames(u64::MAX)).unwrap();let old_epoch=old.epoch();
                old.close();drop(old);drop(old_producer);drop(old_block);
                let (mut producer,consumer)=PcmRingBuffer::new(format,256).unwrap().split();
                let mut block=PcmBlock::with_capacity(format,256).unwrap();block.resize_frames(256).unwrap();
                for (i,pair) in block.samples_mut().as_chunks_mut::<2>().0.iter_mut().enumerate(){
                    let value=f32::from_bits(0x20000000+i as u32);pair[0]=value;pair[1]=-2.0*value;
                }
                producer.write_block_from(&block,0).unwrap();drop(producer);drop(block);
                let mut fresh=native.output(OutputConfig::new(format).unwrap(),consumer).unwrap();assert!(fresh.epoch()>old_epoch);
                diag::expect_pattern(None);diag::expect_sequence(true);
                fresh.run_batch(BatchSpec::MediaFrames{media_frames:256,max_output_frames:48000}).unwrap();
                let snapshot=diag::snapshot();assert_eq!(snapshot.sequence_errors,0);assert_eq!(snapshot.sequence_frames,256);
                assert_eq!(snapshot.owners[4],1);frames+=256;fresh.close();
            }
            native.close();assert_eq!(diag::snapshot().owners,[0;7]);
            println!("AE211_ISOLATION {{\"outputs\":200,\"fresh_paths\":100,\"frames_audited\":{frames},\"old_epoch_frames\":0,\"duplicates\":0,\"reordering\":0,\"wrong_epoch\":0,\"max_outputs\":1}}");
        }).unwrap().join().unwrap();
    }
}
pub(super) struct SeekControl {
    applied: Instant,
    pub(super) mapping: SeekMapping,
    pub snapshot: Option<SeekSnapshot>,
    reply: Option<Reply>,
    next: Option<NextEpoch>,
}
impl SeekControl {
    pub(super) fn prepared(mapping: SeekMapping) -> Self {
        Self {
            applied: Instant::now(),
            mapping,
            snapshot: None,
            reply: None,
            next: None,
        }
    }
}
impl Control {
    pub(super) fn cancel_seek_receipt(&mut self, reason: RuntimeError) {
        if let Some(s) = &mut self.seek {
            if let Some(reply) = s.reply.take() {
                let _ = reply.try_send(Err(reason));
                self.ingress.wake.notify();
            }
            s.next = None;
        }
    }
    fn seek_preflight(
        &self,
        position: MediaPosition,
    ) -> Result<(SeekMapping, SeekPlan), RuntimeError> {
        if matches!(
            self.sessions.player().state(),
            PlaybackState::ShuttingDown | PlaybackState::Shutdown
        ) {
            return Err(RuntimeError::Closed);
        }
        self.sessions
            .check_pause()
            .map_err(|_| RuntimeError::TerminalCompletionCommitted)?;
        if !matches!(
            self.sessions.player().state(),
            PlaybackState::Playing | PlaybackState::Paused | PlaybackState::Seeking
        ) || !self.active_valid()
        {
            return Err(RuntimeError::InvalidPlaybackState);
        }
        if let Some(limits) = self
            .active
            .as_ref()
            .and_then(|s| *s.remote_seek.lock().unwrap_or_else(|p| p.into_inner()))
        {
            if !self.capabilities.can_seek {
                return Err(RuntimeError::RemoteSeekUnsupported);
            }
            if limits.replay
                && position.as_nanos() > 0
                && (position.as_nanos() > crate::remote_session::MAX_REMOTE_REPLAY_NS
                    || limits
                        .encoded_bytes
                        .is_none_or(|n| n > crate::remote_session::MAX_REMOTE_REPLAY_BYTES))
            {
                return Err(RuntimeError::RemoteSeekCostExceeded);
            }
        }
        let mapping = self
            .seek
            .as_ref()
            .ok_or({
                if matches!(
                    self.capabilities.origin,
                    crate::TimelineOriginConfidence::AutomaticVerified
                        | crate::TimelineOriginConfidence::CallerCertified
                ) {
                    RuntimeError::SeekOutputUnrealizable
                } else {
                    RuntimeError::SeekMappingUnavailable
                }
            })?
            .mapping;
        let plan = mapping.plan(position).map_err(|e| match e {
            SeekError::TargetOutOfRange => RuntimeError::SeekTargetOutOfRange,
            SeekError::ArithmeticOverflow => RuntimeError::SeekArithmeticOverflow,
            _ => RuntimeError::SeekMappingUnavailable,
        })?;
        Ok((mapping, plan))
    }
    pub(super) fn seek_command(&mut self, position: MediaPosition, reply: Reply) {
        if self.refresh.frozen && !self.refresh.applying {
            let result = self.seek_preflight(position).map(|_| {
                self.refresh.target = Some(position);
            });
            let snapshot = result.map(|()| self.snapshot());
            let _ = reply.try_send(snapshot);
            return;
        }
        let prepared = (|| {
            let (_, plan) = self.seek_preflight(position)?;
            let format = PcmFormat::new(48000, PcmChannelLayout::Stereo)
                .map_err(|_| RuntimeError::Protocol)?;
            let (producer, consumer) = PcmRingBuffer::new(format, RING_FRAMES)
                .map_err(|_| RuntimeError::Protocol)?
                .split();
            // Allocation/state/mapping errors leave the old timeline intact.
            let id = self
                .sessions
                .begin_seek(position, self.now())
                .map_err(|e| match e {
                    liteplayer_engine::SessionError::TerminalCompletionCommitted => {
                        RuntimeError::TerminalCompletionCommitted
                    }
                    _ => RuntimeError::Protocol,
                })?;
            // Logical Playing/Paused can lag an in-flight pause/resume. Preserve
            // the latest applied intent, including Seek during that convergence.
            self.sessions
                .seek_transport(self.desired_pause)
                .map_err(|_| RuntimeError::Protocol)?;
            Ok(NextEpoch {
                applied: Instant::now(),
                id,
                plan,
                producer,
                consumer,
            })
        })();
        match prepared {
            Err(e) => {
                let _ = reply.try_send(Err(e));
            }
            Ok(next) => {
                self.cancel_seek_receipt(RuntimeError::Superseded);
                let s = self.seek.as_mut().expect("preflight certified source");
                self.eof.stage = crate::EofStage::Producing;
                self.eof.summary = None;
                self.eof.identity = None;
                self.eof.terminal_watermark = None;
                self.eof.owner_times_ns = [0; 4];
                self.eof.horizon = None;
                s.snapshot = Some(SeekSnapshot {
                    timings: None,
                    identity: next.id,
                    requested: position,
                    actual: None,
                    completed: false,
                });
                let epoch = next.id.epoch;
                s.applied = next.applied;
                s.next = Some(next);
                s.reply = Some(reply);
                let signals = self.active.as_ref().expect("active session");
                // No native dispatch may interleave commitment and quarantine.
                // The old output is closed as soon as this bounded pump returns.
                // New FFmpeg work is not submitted until that closure completes.
                signals.seek.epoch.store(epoch.get(), Ordering::Release);
                if signals.gate.request(false).is_err() {
                    let _ = self.fail(RuntimeError::Protocol);
                    self.cancel_seek_receipt(RuntimeError::SeekFailed);
                }
                self.rebuffer.finish();
                self.execution = ExecutionState::Seeking;
                self.worker.wake();
            }
        }
    }
    fn complete_seek_receipt(&mut self, actual: MediaPosition) {
        let times = self
            .active
            .as_ref()
            .map(|s| s.seek.times.each_ref().map(|t| t.load(Ordering::Acquire)));
        let reply = if let Some(s) = &mut self.seek {
            if let Some(snapshot) = &mut s.snapshot {
                snapshot.actual = Some(actual);
                snapshot.completed = true;
                if let Some(times) = times {
                    let total = s.applied.elapsed().as_nanos().min(u64::MAX as u128) as u64;
                    snapshot.timings = Some(crate::SeekTimings {
                        apply_to_native_ns: times[0],
                        native_to_landing_ns: times[1].saturating_sub(times[0]),
                        landing_to_primed_ns: times[2].saturating_sub(times[1]),
                        primed_to_mode_ns: total.saturating_sub(times[2]),
                        total_ns: total,
                    });
                }
            }
            s.reply.take()
        } else {
            None
        };
        if let Some(reply) = reply {
            let snapshot = self.snapshot();
            let _ = reply.try_send(Ok(snapshot));
            // SessionOwner consumes this receipt on this same owner thread.
            // A paused output need not emit another event: explicitly wake the
            // next application reconciliation instead of relying on snapshots.
            self.ingress.wake.notify();
        }
    }
    /// One converter-profile verdict per session for both the caller-certified
    /// and the automatic 44.1 kHz bounded-seek decisions.
    fn resampler_profile_certified(&self) -> bool {
        #[cfg(test)]
        if self
            .hook
            .as_ref()
            .is_some_and(|h| h.uncertified_resampler.load(Ordering::Acquire))
        {
            return false;
        }
        liteplayer_ffmpeg::resampler_profile_certified()
    }
    pub(super) fn seekable_session(
        &mut self,
        native: &mut PipeWireRuntime,
        source: SourceSpec,
    ) -> Result<(), RuntimeError> {
        self.refresh = Default::default();
        if let SourceSpec::RefreshableHttp { identity, .. } = &source {
            self.refresh.source = Some(*identity);
            self.refresh.snapshot.revision = 1;
        }
        let automatic = matches!(
            &source,
            SourceSpec::AutomaticLocal(_)
                | SourceSpec::PinnedLocal(_)
                | SourceSpec::Http(_)
                | SourceSpec::RefreshableHttp { .. }
        );
        let mut mapping = match &source {
            SourceSpec::SeekableLocal { mapping, .. } => Some(*mapping),
            _ => None,
        };
        #[cfg(feature = "diagnostics")]
        let sequence = matches!(source, SourceSpec::FiniteSequence { .. });
        let current = self.sessions.current().ok_or(RuntimeError::Protocol)?;
        let mut signals = Arc::new(Signals::new(
            current.generation(),
            current.media_epoch(),
            self.ingress.wake.clone(),
        ));
        Arc::get_mut(&mut signals).expect("new signals").local_io = self.local_io.clone();
        let token = current.token();
        let format =
            PcmFormat::new(48000, PcmChannelLayout::Stereo).map_err(|_| RuntimeError::Protocol)?;
        let (producer, consumer) = PcmRingBuffer::new(format, RING_FRAMES)
            .map_err(|_| RuntimeError::Protocol)?
            .split();
        let resampler = self.resampler_profile_certified();
        self.seek = mapping
            .filter(|m| seek_output_realizable(*m, resampler))
            .map(|mapping| SeekControl {
                applied: Instant::now(),
                mapping,
                snapshot: None,
                reply: None,
                next: None,
            });
        self.active = Some(signals.clone());
        self.facts_generation = Some(signals.generation);
        self.token = Some(token.clone());
        self.report = MediaReport::default();
        self.stats = OutputStats::default();
        self.rebuffer = Default::default();
        self.execution = ExecutionState::Startup;
        self.desired_pause = false;
        self.output_active = false;
        self.ring_frames = 0;
        self.sessions_started += 1;
        self.eof = crate::EofSnapshot {
            ended_count: self.eof.ended_count,
            flush_count: self.eof.flush_count,
            ..Default::default()
        };
        self.capabilities = crate::LocalCapabilities {
            can_play: true,
            can_pause: true,
            can_seek: self.seek.is_some(),
            duration: mapping.map_or(liteplayer_core::DurationKnowledge::Unknown, |m| {
                m.duration()
            }),
            origin: if mapping.is_some() {
                crate::TimelineOriginConfidence::CallerCertified
            } else {
                crate::TimelineOriginConfidence::Unavailable
            },
        };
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
        while self.active_valid() && !signals.constructed.load(Ordering::Acquire) {
            self.pumping()?;
            self.refresh_tick(None)?;
            self.terminal()?;
            if self.active_valid() && !signals.constructed.load(Ordering::Acquire) {
                self.dispatch_native(native)?;
            }
        }
        let mut closed = Rc::new(Cell::new(true));
        let mut consumer = Some(consumer);
        let mut epoch = self
            .sessions
            .current()
            .map_or(signals.epoch, |s| s.media_epoch());
        let mut first = true;
        let mut natural = None;
        while self.active_valid() {
            #[cfg(test)]
            if !first && signals.seek.fail_stage.load(Ordering::Acquire) == 5 {
                self.fail(RuntimeError::SeekFailed)?;
                break;
            }
            #[cfg(test)]
            if self
                .hook
                .as_ref()
                .is_some_and(|h| h.fail_build.swap(false, Ordering::AcqRel))
            {
                self.fail(RuntimeError::Native(
                    liteplayer_pipewire::OutputError::StreamState(-5),
                ))?;
                break;
            }
            let result = native.output(
                OutputConfig::new(format)?,
                consumer.take().ok_or(RuntimeError::Protocol)?,
            );
            match result {
                Ok(mut output) => {
                    #[cfg(feature = "diagnostics")]
                    {
                        liteplayer_pipewire::diagnostics::expect_sequence(sequence);
                        liteplayer_pipewire::diagnostics::expect_pattern(None);
                    }
                    self.applied_levels = None;
                    closed.set(false);
                    self.outputs += 1;
                    self.refresh_output_progress = 0;
                    #[cfg(all(test, feature = "diagnostics"))]
                    crate::qualification::latency::note(
                        "output_bound",
                        output.epoch().get(),
                        signals.generation.get(),
                    );
                    self.output_epoch = Some(output.epoch());
                    if first {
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
                    } else {
                        let id = self
                            .seek
                            .as_ref()
                            .and_then(|s| s.snapshot)
                            .ok_or(RuntimeError::Protocol)?
                            .identity;
                        self.sessions
                            .bind_seek_output(id, output.epoch())
                            .map_err(|_| RuntimeError::Protocol)?;
                    }
                    // A fresh paused path is never activated while it is priming.
                    if let Err(e) = output.prepare_batch(BatchSpec::OutputFrames(u64::MAX)) {
                        self.fail(e.into())?;
                    }
                    let mut started = false;
                    while self.active_valid()
                        && signals.seek.epoch.load(Ordering::Acquire) == epoch.get()
                    {
                        if automatic
                            && mapping.is_none()
                            && let Some(d) =
                                *signals.timeline.lock().unwrap_or_else(|p| p.into_inner())
                        {
                            mapping = Some(d.mapping);
                            // Timeline proof and output realizability are separate.
                            // Bounded fresh-SWR preparation is certified only for
                            // the audited configuration and supported source span.
                            if d.source_sample_rate == 48000
                                || liteplayer_ffmpeg::bounded_seek_certified(d, resampler)
                            {
                                self.seek = Some(SeekControl {
                                    applied: Instant::now(),
                                    mapping: d.mapping,
                                    snapshot: None,
                                    reply: None,
                                    next: None,
                                });
                                self.capabilities.can_seek = true;
                            }
                            self.capabilities.duration = d.mapping.duration();
                            self.capabilities.origin =
                                crate::TimelineOriginConfidence::AutomaticVerified;
                        }
                        self.route_tick(&mut output)?;
                        self.pumping()?;
                        self.route_tick(&mut output)?;
                        self.refresh_tick(Some(&mut output))?;
                        self.terminal()?;
                        self.prepared_tick(Some(&mut output))?;
                        if let Some(p) = self.prepared_accept(&mut output, &mut closed)? {
                            signals = p.signals;
                            epoch = p.epoch;
                            mapping = p.mapping;
                            started = true;
                        }
                        if self.application.is_some() {
                            self.stats = output.source_stats();
                            self.application_tick();
                        }
                        match self.apply_levels(&mut output) {
                            Ok(true) => {}
                            Ok(false) => {
                                if let Err(e) = output.dispatch(self.reader.as_fd()) {
                                    self.fail(e.into())?;
                                    break;
                                }
                                continue;
                            }
                            Err(e) => {
                                self.fail(e)?;
                                break;
                            }
                        }
                        if !self.active_valid()
                            || signals.seek.epoch.load(Ordering::Acquire) != epoch.get()
                        {
                            break;
                        }
                        #[cfg(all(test, feature = "diagnostics"))]
                        let activation_allowed = !self
                            .hook
                            .as_ref()
                            .is_some_and(|h| h.hold_application_activation.load(Ordering::Acquire));
                        #[cfg(not(all(test, feature = "diagnostics")))]
                        let activation_allowed = true;
                        if !started
                            && activation_allowed
                            && let Some(actual) = signals.seek.actual(epoch)
                        {
                            let mut mode_ready = true;
                            if self.desired_pause {
                                signals.gate.request(true)?;
                                self.worker.wake();
                                mode_ready = signals.gate.paused()
                                    || signals.seek.sealed_epoch.load(Ordering::Acquire)
                                        == epoch.get();
                            }
                            if mode_ready {
                                if signals.refresh.preparing_io.load(Ordering::Acquire)
                                    && signals
                                        .refresh
                                        .deadline
                                        .lock()
                                        .unwrap_or_else(|p| p.into_inner())
                                        .is_some_and(|d| Instant::now() >= d)
                                {
                                    self.fail(RuntimeError::Refresh(
                                        crate::RefreshFailure::Timeout,
                                    ))?;
                                    break;
                                }
                                signals.refresh.preparing_io.store(false, Ordering::Release);
                                if !self.desired_pause {
                                    if let Err(e) = output.resume() {
                                        self.fail(RuntimeError::NativeResumeFailed(e))?;
                                        break;
                                    }
                                    self.output_active = true;
                                }
                                self.execution = if self.desired_pause {
                                    ExecutionState::Paused
                                } else {
                                    ExecutionState::Running
                                };
                                if first {
                                    self.apply(PlaybackCommand::Play)?;
                                    if signals.finite.position_available.load(Ordering::Acquire) {
                                        self.capabilities.origin = if automatic && mapping.is_some()
                                        {
                                            crate::TimelineOriginConfidence::AutomaticVerified
                                        } else if mapping.is_some() {
                                            crate::TimelineOriginConfidence::CallerCertified
                                        } else {
                                            crate::TimelineOriginConfidence::ObservedFirstPlayableSample
                                        };
                                        self.sessions
                                            .anchor_presentation(
                                                signals.generation,
                                                actual,
                                                self.now(),
                                                mapping.map_or(
                                                    liteplayer_core::DurationKnowledge::Unknown,
                                                    |m| m.duration(),
                                                ),
                                            )
                                            .map_err(|_| RuntimeError::Protocol)?;
                                    }
                                } else {
                                    let id = self
                                        .seek
                                        .as_ref()
                                        .and_then(|s| s.snapshot)
                                        .ok_or(RuntimeError::Protocol)?
                                        .identity;
                                    self.sessions
                                        .complete_seek(
                                            id,
                                            actual,
                                            mapping.ok_or(RuntimeError::Protocol)?.duration(),
                                            self.now(),
                                        )
                                        .map_err(|_| RuntimeError::Protocol)?;
                                    self.complete_seek_receipt(actual);
                                }
                                if self.refresh.applying {
                                    self.refresh.finish(true);
                                }
                                self.eof.startup_ns[3] = signals.finite.elapsed();
                                started = true;
                            }
                        }
                        if started
                            && !self.refresh.frozen
                            && self.routes.snapshot.lost == 0
                            && self.routes.snapshot.failed == 0
                        {
                            self.natural_progress(&mut output, &signals, epoch)?;
                            self.converge(&mut output, &signals)?;
                            #[cfg(test)]
                            if self.hook.as_ref().is_some_and(|h| {
                                h.fail_finite.swap(false, Ordering::AcqRel)
                                    && (h.fail_generation.load(Ordering::Acquire) == 0
                                        || h.fail_generation.load(Ordering::Acquire)
                                            == signals.generation.get())
                            }) {
                                self.fail(RuntimeError::Native(
                                    liteplayer_pipewire::OutputError::StreamState(-5),
                                ))?;
                                break;
                            }
                            self.commit_ready(&mut output)?;
                            if let liteplayer_pipewire::TerminalState::Completed(drain) =
                                output.terminal_state()
                            {
                                #[cfg(test)]
                                if self
                                    .hook
                                    .as_ref()
                                    .is_some_and(|h| h.hold_end.load(Ordering::Acquire))
                                {
                                    output.dispatch(self.reader.as_fd())?;
                                    continue;
                                }
                                self.eof.owner_times_ns[2] = signals.finite.elapsed();
                                self.eof.stage = crate::EofStage::NativeDrained;
                                natural = Some(liteplayer_engine::TerminalIdentity {
                                    generation: signals.generation,
                                    native_epoch: std::num::NonZeroU64::new(drain.stream_epoch)
                                        .ok_or(RuntimeError::Protocol)?,
                                    batch: std::num::NonZeroU64::new(drain.batch)
                                        .ok_or(RuntimeError::Protocol)?,
                                });
                                self.stats = output.source_stats();
                                break;
                            }
                        }
                        if !self.active_valid() {
                            break;
                        }
                        #[cfg(test)]
                        if let Some(h) = &self.hook {
                            h.output_gate(&signals);
                        }
                        let dispatched = output.dispatch(self.reader.as_fd());
                        #[cfg(all(test, feature = "diagnostics"))]
                        if let Some(run) = self.hook.as_ref().and_then(|h| h.qualification.as_ref())
                        {
                            run.after_dispatch();
                        }
                        if let Some(p) = self.prepared_accept(&mut output, &mut closed)? {
                            signals = p.signals;
                            epoch = p.epoch;
                            mapping = p.mapping;
                            started = true;
                        }
                        if let Err(e) = dispatched {
                            self.fail(e.into())?;
                        }
                        self.stats = output.source_stats();
                        self.ring_frames = output.queued_frames();
                        self.application_tick();
                        self.worker.wake();
                    }
                    output.close();
                    #[cfg(all(test, feature = "diagnostics"))]
                    crate::qualification::latency::note(
                        "output_closed",
                        output.epoch().get(),
                        signals.generation.get(),
                    );
                    self.routes.snapshot = output.route_snapshot();
                    drop(output);
                    closed.set(true);
                    self.output_epoch = None;
                    self.output_active = false;
                    self.ring_frames = 0;
                    self.prepared_tick(None)?;
                }
                Err(e) => {
                    self.fail(e.into())?;
                }
            }
            if natural.is_some() || !self.active_valid() {
                break;
            }
            let next = self
                .seek
                .as_mut()
                .and_then(|s| s.next.take())
                .ok_or(RuntimeError::Protocol)?;
            epoch = next.id.epoch;
            consumer = Some(next.consumer);
            // Rust's exclusive runtime borrow proves old output/listeners and
            // consumer have gone before this next output can be constructed.
            *signals
                .seek
                .pending
                .lock()
                .unwrap_or_else(|p| p.into_inner()) = Some(EpochJob {
                applied: next.applied,
                id: next.id,
                plan: next.plan,
                producer: next.producer,
            });
            self.worker.wake();
            first = false;
        }
        drop(consumer);
        self.cancel_seek_receipt(if self.failure.is_some() {
            RuntimeError::SeekFailed
        } else {
            RuntimeError::Superseded
        });
        self.worker.wake();
        while !signals.done.load(Ordering::Acquire) {
            self.pumping()?;
            if self.worker.exited.load(Ordering::Acquire) {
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
        if let Some(identity) = natural
            && self.active_valid()
        {
            let summary = self.eof.summary.ok_or(RuntimeError::Protocol)?;
            if self.stats.accepted_media_frames != summary.media.produced_frames {
                return Err(RuntimeError::Protocol);
            }
            if self
                .sessions
                .terminal(identity, summary.endpoint, self.now())
                .map_err(|_| RuntimeError::Protocol)?
                .is_some()
            {
                self.eof.ended_count += 1;
                self.eof.stage = crate::EofStage::Ended;
                self.eof.owner_times_ns[3] = signals.finite.elapsed();
            }
        }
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
        self.last_worker = signals.facts();
        self.sessions
            .quiesce_retired()
            .map_err(|_| RuntimeError::Shutdown)?;
        self.rebuffer.finish();
        self.refresh.finish(false);
        self.execution = ExecutionState::Inactive;
        self.active = None;
        self.token = None;
        self.seek = None;
        Ok(())
    }
}

/// Exact source-frame boundary for the certified converter profile. A 44.1 kHz
/// mapping always takes bounded fresh-SWR preparation, so it shares the
/// AutomaticLocal converter-profile fence (`resampler`); 48 kHz identity and
/// other rates are unaffected. Unknown extents are not speculatively classified
/// as tiny. This is capability preflight only; the frozen source
/// mapping/preroll/crop remain unchanged.
fn seek_output_realizable(mapping: SeekMapping, resampler: bool) -> bool {
    if mapping.time_base().denominator == 44100 && !resampler {
        false
    } else if mapping.time_base().denominator == 44100
        && let liteplayer_core::DurationKnowledge::Exact(end) = mapping.duration()
    {
        let Some(scaled) = end.as_nanos().checked_mul(44100) else {
            return true;
        };
        let samples = scaled.div_ceil(1_000_000_000);
        // Same behavioral certificate as supports_bounded_seek:31..256 all
        // source targets plus ordinary final4096, not a millisecond heuristic.
        samples >= 31
    } else {
        true
    }
}
#[cfg(test)]
mod output_capability_tests {
    use super::*;
    use liteplayer_core::{DurationKnowledge, MediaDuration, SourceTimeBase, SourceTimestamp};
    fn mapping(rate: u32, samples: Option<u128>) -> SeekMapping {
        SeekMapping::certified(
            SourceTimestamp::new(87142, SourceTimeBase::new(1, rate).unwrap()),
            87142,
            rate,
            2048,
            samples.map_or(DurationKnowledge::Unknown, |n| {
                DurationKnowledge::Exact(
                    MediaDuration::from_nanos(n * 1_000_000_000 / u128::from(rate)).unwrap(),
                )
            }),
        )
        .unwrap()
    }
    #[test]
    fn certified_tiny_source_seek_capability_boundary_is_in_source_frames() {
        for n in 1..=256 {
            assert_eq!(
                seek_output_realizable(mapping(44100, Some(n)), true),
                n >= 31
            );
        }
    }
    #[test]
    fn identity_conversion_and_unknown_extents_do_not_inherit_tiny_resampling_exclusion() {
        for resampler in [true, false] {
            for n in 1..=256 {
                assert!(seek_output_realizable(mapping(48000, Some(n)), resampler));
            }
            assert!(seek_output_realizable(mapping(48000, None), resampler));
        }
        assert!(seek_output_realizable(mapping(44100, None), true));
    }
    #[test]
    fn uncertified_converter_profile_denies_every_caller_certified_441_mapping() {
        assert!(!seek_output_realizable(mapping(44100, None), false));
        for n in 1..=256 {
            assert!(!seek_output_realizable(mapping(44100, Some(n)), false));
        }
        assert!(!seek_output_realizable(
            mapping(44100, Some(220_500)),
            false
        ));
    }
    #[test]
    fn caller_certified_and_automatic_441_bounded_seek_decisions_agree() {
        use liteplayer_ffmpeg::LocalTimelineDescriptor;
        for resampler in [true, false] {
            for n in (1..=256).chain([4096, 220_500]) {
                let m = mapping(44100, Some(n));
                let automatic = liteplayer_ffmpeg::bounded_seek_certified(
                    LocalTimelineDescriptor {
                        mapping: m,
                        origin_pts: 87142,
                        decode_start: 87142,
                        leading_skip: 0,
                        preroll_samples: 2048,
                        source_sample_rate: 44100,
                        playable_samples: n as u64,
                    },
                    resampler,
                );
                assert_eq!(
                    seek_output_realizable(m, resampler),
                    automatic,
                    "{n} {resampler}"
                );
            }
        }
        // The process verdict is the one both paths consume.
        assert_eq!(
            liteplayer_ffmpeg::resampler_profile_certified(),
            liteplayer_ffmpeg::swresample_profile_certified(
                liteplayer_ffmpeg::linked_versions().swresample,
                liteplayer_ffmpeg::header_versions().swresample,
            )
        );
    }
    #[cfg(feature = "diagnostics")]
    #[test]
    fn output_unrealizable_preflight_rejects_without_native_or_epoch_mutations() {
        use crate::control::terminal_tests::make_control;
        use liteplayer_core::SourceId;
        use std::sync::mpsc;
        for confidence in [
            crate::TimelineOriginConfidence::AutomaticVerified,
            crate::TimelineOriginConfidence::CallerCertified,
        ] {
            let (mut c, _handle) = make_control();
            c.sessions
                .apply(
                    PlaybackCommand::Open {
                        source: SourceId::new(1),
                    },
                    c.now(),
                )
                .unwrap();
            let current = c.sessions.current().unwrap();
            let token = current.token();
            let signals = Arc::new(Signals::new(
                current.generation(),
                current.media_epoch(),
                c.ingress.wake.clone(),
            ));
            c.active = Some(signals.clone());
            c.token = Some(token.clone());
            c.sessions
                .construct(
                    |_| {
                        Ok(Lease {
                            output_closed: Rc::new(Cell::new(true)),
                            signals: signals.clone(),
                        })
                    },
                    c.now(),
                )
                .unwrap();
            c.sessions.apply(PlaybackCommand::Play, c.now()).unwrap();
            c.capabilities.can_play = true;
            c.capabilities.can_seek = false;
            c.capabilities.origin = confidence;
            let before = (
                c.sessions.current().unwrap().media_epoch(),
                c.outputs,
                signals.facts(),
                signals.seek.native_seeks.load(Ordering::Acquire),
            );
            let (tx, rx) = mpsc::sync_channel(1);
            c.seek_command(MediaPosition::from_nanos(476190).unwrap(), tx);
            assert_eq!(
                rx.recv().unwrap().unwrap_err(),
                RuntimeError::SeekOutputUnrealizable
            );
            assert_eq!(
                before,
                (
                    c.sessions.current().unwrap().media_epoch(),
                    c.outputs,
                    signals.facts(),
                    signals.seek.native_seeks.load(Ordering::Acquire)
                )
            );
            assert_eq!(c.sessions.player().state(), PlaybackState::Playing);
            assert!(c.failure.is_none());
            assert!(token.checkpoint().is_ok());
            c.fail(RuntimeError::NoPlayableAudio).unwrap();
            assert!(!c.capabilities.can_play && !c.capabilities.can_seek);
            signals.done.store(true, Ordering::Release);
        }
    }
}
