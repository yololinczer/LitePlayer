//! Persistent, thread-confined input/decoder; epoch scopes own all pending PCM.
use super::*;
use liteplayer_core::MediaPosition;
use liteplayer_engine::SeekIdentity;

pub(crate) struct EpochJob {
    pub applied: Instant,
    pub id: SeekIdentity,
    pub plan: SeekPlan,
    pub producer: PcmProducer,
}
/// One replaceable control→worker slot and fixed worker→control facts. No worker
/// ever waits for control to receive a result. These are never touched by RT.
pub(crate) struct SeekSignals {
    pub times: [AtomicU64; 3],
    pub epoch: AtomicU64,
    pub pending: Mutex<Option<EpochJob>>,
    pub ready_epoch: AtomicU64,
    pub landed_epoch: AtomicU64,
    pub sealed_epoch: AtomicU64,
    pub quiesced_epoch: AtomicU64,
    actual: [AtomicU64; 2],
    pub native_seeks: AtomicU64,
    #[cfg(test)]
    pub hold_epoch: AtomicU64,
    #[cfg(test)]
    pub hold_staged_epoch: AtomicU64,
    #[cfg(test)]
    pub staged_epoch: AtomicU64,
    #[cfg(test)]
    pub native_returned: AtomicU64,
    #[cfg(test)]
    pub fail_stage: AtomicU64,
}
impl SeekSignals {
    pub fn new(epoch: MediaTimelineEpoch) -> Self {
        Self {
            times: std::array::from_fn(|_| AtomicU64::new(0)),
            epoch: AtomicU64::new(epoch.get()),
            pending: Mutex::new(None),
            ready_epoch: AtomicU64::new(0),
            landed_epoch: AtomicU64::new(0),
            sealed_epoch: AtomicU64::new(0),
            quiesced_epoch: AtomicU64::new(0),
            actual: std::array::from_fn(|_| AtomicU64::new(0)),
            native_seeks: AtomicU64::new(0),
            #[cfg(test)]
            hold_epoch: AtomicU64::new(0),
            #[cfg(test)]
            hold_staged_epoch: AtomicU64::new(0),
            #[cfg(test)]
            staged_epoch: AtomicU64::new(0),
            #[cfg(test)]
            native_returned: AtomicU64::new(0),
            #[cfg(test)]
            fail_stage: AtomicU64::new(0),
        }
    }
    pub fn actual(&self, epoch: MediaTimelineEpoch) -> Option<MediaPosition> {
        if self.ready_epoch.load(Ordering::Acquire) != epoch.get() {
            return None;
        }
        let lo = self.actual[0].load(Ordering::Relaxed);
        let hi = self.actual[1].load(Ordering::Relaxed);
        // The control writer cannot issue another epoch while reading these
        // facts. Media cannot begin another epoch without that writer's job.
        MediaPosition::from_nanos(u128::from(lo) | (u128::from(hi) << 64)).ok()
    }
    pub fn landed_position(&self, epoch: MediaTimelineEpoch) -> Option<MediaPosition> {
        if self.landed_epoch.load(Ordering::Acquire) != epoch.get() {
            return None;
        }
        MediaPosition::from_nanos(
            u128::from(self.actual[0].load(Ordering::Relaxed))
                | (u128::from(self.actual[1].load(Ordering::Relaxed)) << 64),
        )
        .ok()
    }
    pub(super) fn landed(&self, epoch: MediaTimelineEpoch, actual: MediaPosition, elapsed: u64) {
        self.times[1].store(elapsed, Ordering::Relaxed);
        self.actual[0].store(actual.as_nanos() as u64, Ordering::Relaxed);
        self.actual[1].store((actual.as_nanos() >> 64) as u64, Ordering::Relaxed);
        self.landed_epoch.store(epoch.get(), Ordering::Release);
    }
    pub fn prime(&self, epoch: MediaTimelineEpoch, elapsed: u64) {
        if self.landed_epoch.load(Ordering::Acquire) == epoch.get()
            && epoch.get() == self.epoch.load(Ordering::Acquire)
            && self.ready_epoch.load(Ordering::Acquire) != epoch.get()
        {
            self.times[2].store(elapsed, Ordering::Relaxed);
            self.ready_epoch.store(epoch.get(), Ordering::Release);
        }
    }
}

pub(super) fn produce(
    path: &std::path::Path,
    mapping: Option<SeekMapping>,
    t: Transfer,
    automatic: bool,
) -> Result<MediaReport, RuntimeError> {
    produce_input(InputSource::File(path), mapping, t, automatic)
}
pub(super) fn produce_pinned(
    file: liteplayer_ffmpeg::PinnedLocalFile,
    t: Transfer,
) -> Result<MediaReport, RuntimeError> {
    produce_input(InputSource::Pinned(file), None, t, true)
}
pub(super) fn produce_http(
    request: liteplayer_http::HttpSourceRequest,
    t: Transfer,
) -> Result<MediaReport, RuntimeError> {
    produce_input(InputSource::Http(Box::new(request)), None, t, true)
}
pub(super) fn produce_prepared(
    source: crate::cre::Opened,
    mapping: Option<SeekMapping>,
    t: Transfer,
) -> Result<MediaReport, RuntimeError> {
    produce_input(InputSource::Prepared(source), mapping, t, true)
}
#[allow(clippy::large_enum_variant)] // Prepared variant has fixed inline replay descriptors.
enum InputSource<'a> {
    Prepared(crate::cre::Opened),
    Pinned(liteplayer_ffmpeg::PinnedLocalFile),
    File(&'a std::path::Path),
    Http(Box<liteplayer_http::HttpSourceRequest>),
}
fn produce_input(
    source: InputSource<'_>,
    mut mapping: Option<SeekMapping>,
    mut t: Transfer,
    automatic: bool,
) -> Result<MediaReport, RuntimeError> {
    struct PendingCleanup(Arc<Signals>);
    impl Drop for PendingCleanup {
        fn drop(&mut self) {
            // Cancellation/panic cannot leave a queued producer alive at done.
            self.0
                .seek
                .pending
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take();
        }
    }
    let _pending_cleanup = PendingCleanup(t.signals.clone());
    #[cfg(all(test, feature = "diagnostics"))]
    crate::qualification::latency::note("T5_source_open_start", 0, t.signals.generation.get());
    let started = Instant::now();
    #[cfg(feature = "diagnostics")]
    let cpu = liteplayer_pipewire::diagnostics::thread_cpu_ns();
    t.signals.facts[4].fetch_add(1, Ordering::Relaxed);
    let source_token = t.token.clone();
    let preparation = t.signals.clone();
    let read_epoch = Arc::new(AtomicU64::new(t.epoch.get()));
    let ordinary_local =
        matches!(&source, InputSource::File(_) | InputSource::Pinned(_)) && automatic;
    let ordinary_remote = matches!(&source, InputSource::Http(r) if r.is_session_scoped());
    let opening_remote = Arc::new(std::sync::atomic::AtomicBool::new(ordinary_remote));
    let opening_flag = opening_remote.clone();
    let open_deadline = started + crate::refresh::RESPONSE_TIMEOUT;
    let mut input = match source {
        InputSource::Prepared(mut source) => {
            let signals = t.signals.clone();
            let authority = read_epoch.clone();
            source.interrupt(move || {
                signals.seek.epoch.load(Ordering::Acquire) != authority.load(Ordering::Acquire)
            });
            InputContext::open_source(source)
        }
        InputSource::File(path) => {
            let source = FileByteSource::open_cancellable(path, move || {
                source_token.checkpoint().is_err() || preparation.preparation_expired()
            })
            .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
            let metadata = source
                .metadata()
                .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
            let mut source = source
                .into_async(t.signals.local_io.clone(), true)
                .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
            let lead = crate::cre::playback_lead(
                &mut source,
                Instant::now() + std::time::Duration::from_secs(15),
            );
            if let Some(lead) = lead {
                source.set_lead_model(lead);
            }
            *t.signals.local.lock().unwrap_or_else(|p| p.into_inner()) = Some(source.monitor());
            let signals = t.signals.clone();
            let authority = read_epoch.clone();
            source.set_interrupt(move || {
                signals.seek.epoch.load(Ordering::Acquire) != authority.load(Ordering::Acquire)
            });
            if ordinary_local {
                let source =
                    crate::local_codec::StableLocal::new(source, path.to_path_buf(), &metadata)
                        .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
                InputContext::open_source(source)
            } else {
                InputContext::open_source(source)
            }
        }
        InputSource::Pinned(file) => {
            file.check()
                .map_err(|_| RuntimeError::LocalSource(crate::LocalSourceFailure::SourceChanged))?;
            let path = file.path().to_path_buf();
            let descriptor = file
                .descriptor()
                .map_err(|_| RuntimeError::LocalSource(crate::LocalSourceFailure::SourceChanged))?;
            let source = FileByteSource::from_authorized_file(descriptor, move || {
                source_token.checkpoint().is_err() || preparation.preparation_expired()
            })
            .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
            let metadata = source
                .metadata()
                .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
            let mut source = source
                .into_async(t.signals.local_io.clone(), true)
                .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
            let lead = crate::cre::playback_lead(
                &mut source,
                Instant::now() + std::time::Duration::from_secs(15),
            );
            if let Some(lead) = lead {
                source.set_lead_model(lead);
            }
            *t.signals.local.lock().unwrap_or_else(|p| p.into_inner()) = Some(source.monitor());
            let signals = t.signals.clone();
            let authority = read_epoch.clone();
            source.set_interrupt(move || {
                signals.seek.epoch.load(Ordering::Acquire) != authority.load(Ordering::Acquire)
            });
            if ordinary_local {
                let source = crate::local_codec::StableLocal::new(source, path, &metadata)
                    .map_err(|e| crate::local_codec::classify(FfmpegError::Source(e)))?;
                InputContext::open_source(source)
            } else {
                InputContext::open_source(source)
            }
        }
        InputSource::Http(request) => {
            let wake = t.signals.wake.clone();
            let request = request.with_flow_wake(move || wake.notify());
            *t.signals.http.lock().unwrap_or_else(|p| p.into_inner()) = Some(request.observer());
            let signals = t.signals.clone();
            let authority = read_epoch.clone();
            let source = liteplayer_http::HttpByteSource::open_interruptible(
                request,
                move || {
                    source_token.checkpoint().is_err()
                        || preparation.preparation_expired()
                        || (opening_flag.load(Ordering::Acquire) && Instant::now() >= open_deadline)
                },
                move || {
                    signals.seek.epoch.load(Ordering::Acquire) != authority.load(Ordering::Acquire)
                },
            )
            .map_err(|f| {
                RuntimeError::RemoteSource(if ordinary_remote && Instant::now() >= open_deadline {
                    liteplayer_http::HttpFailure {
                        kind: liteplayer_http::HttpFailureKind::Timeout,
                        status: None,
                    }
                } else {
                    f
                })
            })?;
            if ordinary_remote {
                InputContext::open_audio_source(source)
            } else {
                InputContext::open_source(source)
            }
        }
    }
    .map_err(|e| {
        if ordinary_remote && Instant::now() >= open_deadline {
            RuntimeError::RemoteSource(liteplayer_http::HttpFailure {
                kind: liteplayer_http::HttpFailureKind::Timeout,
                status: None,
            })
        } else if ordinary_remote {
            crate::remote_session::classify(e)
        } else {
            crate::local_codec::classify(e)
        }
    })?;
    #[cfg(all(test, feature = "diagnostics"))]
    crate::qualification::latency::note(
        "T6_source_ready_probe_complete",
        0,
        t.signals.generation.get(),
    );
    let index = if ordinary_local || ordinary_remote {
        crate::local_codec::select(input.media_info())?
    } else {
        input.select_audio().map_err(crate::local_codec::classify)?
    };
    let mp3 = input.media_info().container_name == "mp3";
    if mapping.is_some_and(|m| {
        !input.media_info().seekable
            || (!mp3
                && input.media_info().streams[index.as_usize()].time_base != Some(m.time_base()))
    }) {
        return Err(RuntimeError::SeekMappingUnavailable);
    }
    if !mp3
        && let Some(m) = mapping
        && let Some(start) = input.media_info().streams[index.as_usize()].start_time
        && m.plan(MediaPosition::ZERO)
            .map_err(|_| RuntimeError::SeekMappingUnavailable)?
            .source_target
            != start
    {
        return Err(RuntimeError::SeekMappingUnavailable);
    }
    if let Some(m) = mapping {
        let stream = &input.media_info().streams[index.as_usize()];
        if let (Some(base), Some(ticks), liteplayer_core::DurationKnowledge::Exact(end)) =
            (stream.time_base, stream.duration, m.duration())
            && base.numerator == 1
            && base.denominator > 0
            && end.as_nanos() != (ticks as u128) * 1_000_000_000 / (base.denominator as u128)
        {
            return Err(RuntimeError::SeekMappingUnavailable);
        }
    }
    t.signals.facts[5].fetch_add(1, Ordering::Relaxed);
    let mut decoder =
        AudioDecoder::from_stream(&input, index).map_err(crate::local_codec::classify)?;
    #[cfg(all(test, feature = "diagnostics"))]
    crate::qualification::latency::note("T7_decoder_opened", 0, t.signals.generation.get());
    if ordinary_local || ordinary_remote {
        crate::local_codec::validate(decoder.info())?;
    }
    if ordinary_remote {
        let length = t
            .signals
            .http
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
            .and_then(|h| h.snapshot())
            .and_then(|s| s.entity_length);
        // FFmpeg 8.1.3 MP3 demux casts unknown avio_size() to unsigned and
        // can drop Xing frame/padding authority. Refuse before PCM publication,
        // instead of accepting an unexplained extra tail on a lengthless MP3.
        if decoder.info().codec == AudioCodec::Mp3 && length.is_none() {
            return Err(RuntimeError::RemoteExtentRequired);
        }
        *t.signals
            .remote_seek
            .lock()
            .unwrap_or_else(|p| p.into_inner()) = Some(crate::remote_session::RemoteSeekLimits {
            replay: true,
            encoded_bytes: length,
        });
    }
    opening_remote.store(false, Ordering::Release);
    if t.signals.prepare_deadline.is_some() {
        crate::remote_scope(input.media_info(), decoder.info(), index).map_err(|_| {
            RuntimeError::Preparation(liteplayer_engine::prepared::PreparationError::InvalidSource)
        })?;
    }
    let mut packet = Packet::new().map_err(|_| RuntimeError::WorkerFailed)?;
    let mut frame = DecodedAudioFrame::new().map_err(|_| RuntimeError::WorkerFailed)?;
    t.signals.constructed();
    let signals = t.signals.clone();
    let token = t.token.clone();
    let mut plan = mapping
        .map(|m| m.plan(MediaPosition::ZERO))
        .transpose()
        .map_err(|_| RuntimeError::SeekMappingUnavailable)?;
    loop {
        let epoch = t.epoch;
        read_epoch.store(epoch.get(), Ordering::Release);
        let result = run_epoch(
            &mut input,
            &mut decoder,
            &mut packet,
            &mut frame,
            index,
            mapping,
            plan,
            &mut t,
            automatic,
        );
        if automatic && mapping.is_none() {
            mapping = signals
                .timeline
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .map(|d| d.mapping);
        }
        let mut report = t.report;
        drop(t); // partial block/write, converter and old producer are now unreachable
        signals
            .seek
            .quiesced_epoch
            .store(epoch.get(), Ordering::Release);
        signals.wake.notify();
        if token.checkpoint().is_err() {
            report.cancelled = true;
            report.elapsed_ns = started.elapsed().as_nanos().min(u64::MAX as u128) as u64;
            return Ok(report);
        }
        #[cfg(feature = "diagnostics")]
        if let Err(error) = &result {
            eprintln!("AE218_MEDIA_ERROR epoch={} {error:?}", epoch.get());
        }
        if result.is_err() && signals.seek.epoch.load(Ordering::Acquire) == epoch.get() {
            if ordinary_remote {
                if let Some(f) = signals
                    .http
                    .lock()
                    .unwrap_or_else(|p| p.into_inner())
                    .as_ref()
                    .and_then(|h| h.snapshot())
                    .and_then(|s| s.failure)
                {
                    return Err(RuntimeError::RemoteSource(f));
                }
                return Err(crate::remote_session::classify(result.unwrap_err()));
            }
            if ordinary_local && decoder.info().codec != liteplayer_ffmpeg::AudioCodec::Aac {
                return Err(crate::local_codec::classify(result.unwrap_err()));
            }
            if report.produced_frames == 0 && signals.finite.times[0].load(Ordering::Acquire) != 0 {
                return Err(RuntimeError::NoPlayableAudio);
            }
            return Err(if mapping.is_some() {
                RuntimeError::SeekFailed
            } else {
                RuntimeError::WorkerFailed
            });
        }
        if mapping.is_none() && signals.seek.sealed_epoch.load(Ordering::Acquire) == epoch.get() {
            report.sealed = true;
            report.elapsed_ns = started.elapsed().as_nanos().min(u64::MAX as u128) as u64;
            #[cfg(feature = "diagnostics")]
            {
                report.cpu_ns =
                    liteplayer_pipewire::diagnostics::thread_cpu_ns().saturating_sub(cpu);
            }
            return Ok(report);
        }
        // EOF retains input+decoder so a precommit seek after EOF can reset them.
        // Native owners are NOT quiescent merely because this epoch is sealed.
        let next = loop {
            if token.checkpoint().is_err() {
                report.cancelled = true;
                return Ok(report);
            }
            if signals.finite.retire.load(Ordering::Acquire) == epoch.get() {
                report.sealed = true;
                #[cfg(feature = "diagnostics")]
                {
                    report.cpu_ns =
                        liteplayer_pipewire::diagnostics::thread_cpu_ns().saturating_sub(cpu);
                }
                report.elapsed_ns = started.elapsed().as_nanos().min(u64::MAX as u128) as u64;
                return Ok(report);
            }
            // Control always unparks after releasing the slot. A contended slot
            // parks rather than blocking or spinning; cancellation dominates.
            if let Ok(mut slot) = signals.seek.pending.try_lock()
                && let Some(next) = slot.take()
            {
                if next.id.epoch.get() == signals.seek.epoch.load(Ordering::Acquire) {
                    break next;
                }
                continue;
            }
            let word = signals.gate.word();
            if word & 1 != 0 && signals.gate.acknowledge(word) {
                signals.wake.notify();
            }
            thread::park();
        };
        signals.primed.store(false, Ordering::Release);
        plan = Some(next.plan);
        t = Transfer {
            started: next.applied,
            epoch: next.id.epoch,
            producer: next.producer,
            token: token.clone(),
            signals: signals.clone(),
            report: MediaReport {
                min_ring: crate::RING_FRAMES,
                thread: Some(thread::current().id()),
                ..MediaReport::default()
            },
        };
    }
}

#[allow(clippy::too_many_arguments)]
pub(super) fn run_epoch(
    input: &mut InputContext,
    decoder: &mut AudioDecoder,
    packet: &mut Packet,
    frame: &mut DecodedAudioFrame,
    index: StreamIndex,
    mapping: Option<SeekMapping>,
    plan: Option<SeekPlan>,
    t: &mut Transfer,
    automatic: bool,
) -> Result<(), FfmpegError> {
    t.signals.finite.stage_value.store(0, Ordering::Release);
    for time in &t.signals.finite.times {
        time.store(0, Ordering::Release);
    }
    t.signals
        .finite
        .playable_samples
        .store(0, Ordering::Release);
    t.signals
        .finite
        .position_available
        .store(false, Ordering::Release);
    t.signals
        .finite
        .epoch
        .store(t.epoch.get(), Ordering::Release);
    macro_rules! check {
        () => {
            if !t.checkpoint() {
                return Ok(());
            }
        };
    }
    check!();
    if let (Some(mapping), Some(plan)) = (mapping, plan) {
        t.signals.seek.native_seeks.fetch_add(1, Ordering::Relaxed);
        t.signals.seek.times[0].store(
            t.started.elapsed().as_nanos().min(u64::MAX as u128) as u64,
            Ordering::Relaxed,
        );
        let exact_remote_aac = decoder.info().codec == AudioCodec::Aac
            && t.signals
                .remote_seek
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .is_some();
        // AAC PNS random state is initialized in decoder construction, not reset
        // by avcodec_flush_buffers. The strict remote path restores the same
        // sequential decode origin under its explicit replay budget. Local and
        // Prepared seek contracts keep their existing persistent decoder path.
        let demux_plan = if exact_remote_aac {
            mapping
                .plan(MediaPosition::ZERO)
                .map_err(FfmpegError::Seek)?
        } else {
            plan
        };
        input.seek(index, mapping, demux_plan)?;
        if exact_remote_aac {
            *decoder = AudioDecoder::from_stream(input, index)?;
            t.signals.facts[5].fetch_add(1, Ordering::Relaxed);
        }
        #[cfg(test)]
        {
            t.signals
                .seek
                .native_returned
                .store(t.epoch.get(), Ordering::Release);
            t.signals.wake.notify();
            while t.signals.seek.hold_epoch.load(Ordering::Acquire) == t.epoch.get()
                && !t.cancelled()
                && t.signals.seek.epoch.load(Ordering::Acquire) == t.epoch.get()
            {
                thread::park();
            }
            if t.signals
                .seek
                .fail_stage
                .compare_exchange(1, 0, Ordering::AcqRel, Ordering::Acquire)
                .is_ok()
            {
                return Err(FfmpegError::InvalidDecoderState);
            }
        }
        check!();
        decoder.flush_after_seek();
    }
    #[cfg(test)]
    if t.signals.seek.fail_stage.load(Ordering::Acquire) == 2 {
        return Err(FfmpegError::InvalidDecoderState);
    }
    packet.clear();
    frame.clear();
    check!();
    // Fresh converter and block, never an old residual flush at a discontinuity.
    let mut converter = None;
    let mut view = DecodedAudioFrame::new()?;
    let mut block =
        PcmBlock::new(t.producer.format()).map_err(|_| FfmpegError::OutputCapacityOverflow)?;
    let mut preroll = match (mapping, plan) {
        (Some(m), Some(p)) if m.time_base().denominator == 44100 => {
            let history = if t.signals.prepare_deadline.is_some()
                && !t.signals.prepared_ready.load(Ordering::Acquire)
            {
                liteplayer_ffmpeg::BoundedPreroll::for_exact_continuation(m, p)
            } else {
                liteplayer_ffmpeg::BoundedPreroll::new(m, p)
            };
            Some(history.map_err(FfmpegError::Seek)?)
        }
        _ => None,
    };
    #[cfg(all(test, feature = "diagnostics"))]
    let mut first_decoded = true;
    let mut actual = None;
    let mut summary = crate::FiniteSummary {
        epoch: Some(t.epoch),
        selected_stream: index.as_usize(),
        ..Default::default()
    };
    let mut expected_pts = None;
    let discovery = std::cell::RefCell::new(
        (automatic && mapping.is_none())
            .then(|| LocalTimelineProbe::new(input.media_info(), index)),
    );
    let mut receive = |decoder: &mut AudioDecoder,
                       t: &mut Transfer|
     -> Result<ReceiveFrameResult, FfmpegError> {
        loop {
            if !t.checkpoint() {
                return Ok(ReceiveFrameResult::NeedInput);
            }
            #[cfg(test)]
            {
                let after = t.signals.fail_decode_after.load(Ordering::Acquire);
                if after > 0 && t.report.produced_frames >= after {
                    return Err(FfmpegError::InvalidDecoderState);
                }
            }
            t.signals.facts[2].fetch_add(1, Ordering::Relaxed);
            let outcome = decoder.receive_frame(frame)?;
            #[cfg(all(test, feature = "diagnostics"))]
            if first_decoded && matches!(outcome, ReceiveFrameResult::FrameReady) {
                first_decoded = false;
                crate::qualification::latency::note(
                    "T8_first_decoded_pcm",
                    t.epoch.get(),
                    t.signals.generation.get(),
                );
            }
            if !t.checkpoint() {
                return Ok(ReceiveFrameResult::NeedInput);
            }
            if outcome != ReceiveFrameResult::FrameReady {
                return Ok(outcome);
            }
            t.report.decoded_frames += 1;
            let metadata = frame.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
            if let Some(probe) = discovery.borrow_mut().as_mut()
                && let Some(d) = probe.observe_frame(metadata)
            {
                *t.signals.timeline.lock().unwrap_or_else(|p| p.into_inner()) = Some(d);
                t.signals.wake.notify();
            }
            summary.decoded_samples += metadata.nb_samples as u64;
            summary.sample_rate = metadata.sample_rate;
            let original = metadata.nb_samples;
            // AAC packet duration is the demuxer's playable tail extent in
            // source sample ticks. Decoder already applies leading skip.
            // Estimates from container duration never truncate PCM.
            let packet_keep = if decoder.info().codec == liteplayer_ffmpeg::AudioCodec::Aac
                && metadata.time_base
                    == Some(TimeBase {
                        numerator: 1,
                        denominator: metadata.sample_rate as i32,
                    }) {
                metadata
                    .duration
                    .filter(|d| *d > 0)
                    .map_or(original, |d| original.min(d as usize))
            } else {
                original
            };
            let keep = if let Some(mapping) = mapping {
                mapping
                    .playable_prefix(metadata)
                    .map_err(FfmpegError::Seek)?
                    .min(packet_keep)
            } else {
                packet_keep
            };
            summary.trimmed_samples += (original - keep) as u64;
            if keep == 0 {
                continue;
            }
            if keep < original {
                frame.retain_prefix(keep)?;
            }
            let received_pts = frame.metadata().unwrap().pts;
            let mut frame_start = received_pts;
            if preroll.is_none() && actual.is_none() {
                t.signals.finite.position_available.store(
                    mapping.is_some()
                        || (received_pts.is_some()
                            && frame.metadata().unwrap().time_base
                                == Some(TimeBase {
                                    numerator: 1,
                                    denominator: summary.sample_rate as i32,
                                })),
                    Ordering::Release,
                );
                let position = if let (Some(mapping), Some(plan)) = (mapping, plan) {
                    #[cfg(test)]
                    if t.signals.seek.fail_stage.load(Ordering::Acquire) == 4 {
                        return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
                    }
                    match mapping
                        .landing(plan, frame.metadata().unwrap())
                        .map_err(FfmpegError::Seek)?
                    {
                        SeekLanding::Preroll => {
                            summary.trimmed_samples += keep as u64;
                            continue;
                        }
                        SeekLanding::Playable {
                            discard_samples,
                            actual,
                        } => {
                            frame.discard_prefix(discard_samples)?;
                            summary.trimmed_samples += discard_samples as u64;
                            frame_start = Some(plan.source_target);
                            actual
                        }
                    }
                } else {
                    MediaPosition::ZERO
                };
                summary.origin_pts = frame_start;
                actual = Some(position);
                summary.actual = position;
                #[cfg(all(test, feature = "diagnostics"))]
                crate::qualification::latency::note(
                    "T8_first_eligible_source_frame",
                    t.epoch.get(),
                    t.signals.generation.get(),
                );
                t.signals.finite.startup[1].store(t.signals.finite.elapsed(), Ordering::Release);
                t.signals.seek.landed(
                    t.epoch,
                    position,
                    t.started.elapsed().as_nanos().min(u64::MAX as u128) as u64,
                );
            }
            let mut playable_frames = frame.metadata().unwrap().nb_samples;
            if let Some(history) = preroll.as_mut() {
                let original_metadata = frame.metadata().unwrap().clone();
                let Some(span) = history.prepare(frame)? else {
                    summary.trimmed_samples += keep as u64;
                    continue;
                };
                frame_start = Some(span.source_start);
                playable_frames = span.playable_frames;
                summary.trimmed_samples += (keep - playable_frames) as u64;
                if actual.is_none() && playable_frames > 0 {
                    let m = mapping.ok_or(FfmpegError::Seek(SeekError::MappingUnavailable))?;
                    let p = plan.ok_or(FfmpegError::Seek(SeekError::MappingUnavailable))?;
                    let SeekLanding::Playable {
                        actual: position, ..
                    } = m
                        .landing(p, &original_metadata)
                        .map_err(FfmpegError::Seek)?
                    else {
                        return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
                    };
                    actual = Some(position);
                    summary.actual = position;
                    summary.origin_pts = Some(p.source_target);
                    t.signals
                        .finite
                        .position_available
                        .store(true, Ordering::Release);
                    #[cfg(all(test, feature = "diagnostics"))]
                    crate::qualification::latency::note(
                        "T8_first_eligible_source_frame",
                        t.epoch.get(),
                        t.signals.generation.get(),
                    );
                    t.signals.finite.startup[1]
                        .store(t.signals.finite.elapsed(), Ordering::Release);
                    t.signals.seek.landed(
                        t.epoch,
                        position,
                        t.started.elapsed().as_nanos().min(u64::MAX as u128) as u64,
                    );
                }
            }
            if expected_pts.is_some() && frame_start != expected_pts {
                return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
            }
            expected_pts = frame_start
                .map(|pts| {
                    pts.checked_add(frame.metadata().unwrap().nb_samples as i64)
                        .ok_or(FfmpegError::Seek(SeekError::ArithmeticOverflow))
                })
                .transpose()?;
            summary.playable_samples += playable_frames as u64;
            t.signals
                .finite
                .sample_rate
                .store(u64::from(summary.sample_rate), Ordering::Relaxed);
            t.signals
                .finite
                .playable_samples
                .store(summary.playable_samples, Ordering::Release);
            if converter.is_none() {
                #[cfg(test)]
                if t.signals.seek.fail_stage.load(Ordering::Acquire) == 3 {
                    return Err(FfmpegError::ResamplerAllocation);
                }
                t.signals.facts[6].fetch_add(1, Ordering::Relaxed);
                converter = Some(AudioConverter::for_native_output(frame)?);
            }
            if !t.checkpoint() {
                return Ok(ReceiveFrameResult::NeedInput);
            }
            #[cfg(test)]
            {
                let after = t.signals.fail_convert_after.load(Ordering::Acquire);
                if after > 0 && t.report.produced_frames >= after {
                    return Err(FfmpegError::InvalidConverterState);
                }
            }
            // FLAC blocks may exceed the fixed canonical block. Feed one
            // reusable FFmpeg reference view at a time, without copying a track
            // or growing the ring. AAC-sized frames retain their original path.
            let total = frame.metadata().unwrap().nb_samples;
            let mut offset = 0;
            while offset < total {
                if !t.checkpoint() {
                    return Ok(ReceiveFrameResult::NeedInput);
                }
                let count = (total - offset).min(2048);
                let chunk = if total > 2048 {
                    view.reference_range(frame, offset, count)?;
                    &view
                } else {
                    &*frame
                };
                t.signals.facts[3].fetch_add(1, Ordering::Relaxed);
                converter
                    .as_mut()
                    .unwrap()
                    .convert_into(chunk, &mut block)?;
                if let Some(history) = preroll.as_mut() {
                    history.crop(&mut block)?;
                }
                if actual.is_none() && block.frames() > 0 {
                    return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
                }
                #[cfg(test)]
                hold_staged(t, &block);
                if !t
                    .write(&block)
                    .map_err(|_| FfmpegError::InvalidDecoderState)?
                {
                    return Ok(ReceiveFrameResult::NeedInput);
                }
                offset += count;
            }
            view.clear();
        }
    };
    loop {
        check!();
        t.signals.facts[1].fetch_add(1, Ordering::Relaxed);
        let read = input.read_packet(packet)?;
        check!();
        if read == ReadPacket::Eof {
            #[cfg(feature = "diagnostics")]
            t.signals.terminal_event(0);
            t.signals.finite.stage(
                crate::EofStage::DemuxEof,
                t.started.elapsed().as_nanos() as u64,
            );
            break;
        }
        if packet
            .metadata()
            .ok_or(FfmpegError::InvalidPacket)?
            .stream_index
            != index
        {
            continue;
        }
        if let Some(probe) = discovery.borrow_mut().as_mut() {
            probe.observe_packet(packet.metadata().ok_or(FfmpegError::InvalidPacket)?);
        }
        loop {
            check!();
            t.signals.facts[2].fetch_add(1, Ordering::Relaxed);
            let sent = decoder.send_packet(packet)?;
            check!();
            if sent == SendPacketResult::Accepted {
                packet.clear();
                break;
            }
            receive(decoder, t)?;
        }
        receive(decoder, t)?;
    }
    t.signals.finite.stage(
        crate::EofStage::DecoderDraining,
        t.started.elapsed().as_nanos() as u64,
    );
    loop {
        check!();
        let result = decoder.flush()?;
        check!();
        match result {
            FlushResult::Started => break,
            FlushResult::NeedDrain => {
                receive(decoder, t)?;
            }
            _ => return Err(FfmpegError::InvalidDecoderState),
        }
    }
    let outcome = receive(decoder, t)?;
    check!();
    if outcome != ReceiveFrameResult::Eof {
        return Err(FfmpegError::InvalidDecoderState);
    }
    // End closure borrow before flushing the current epoch's converter.
    drop(receive);
    if let Some(probe) = discovery.borrow_mut().as_mut()
        && let Some(d) = probe.finish()
    {
        *t.signals.timeline.lock().unwrap_or_else(|p| p.into_inner()) = Some(d);
        t.signals.wake.notify();
    }
    #[cfg(feature = "diagnostics")]
    t.signals.terminal_event(1);
    t.signals.finite.stage(
        crate::EofStage::DecoderDrained,
        t.started.elapsed().as_nanos() as u64,
    );
    if actual.is_none() {
        return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
    }
    t.signals.finite.stage(
        crate::EofStage::ConverterDraining,
        t.started.elapsed().as_nanos() as u64,
    );
    if let Some(c) = converter.as_mut() {
        loop {
            check!();
            let result = c.flush_into(&mut block)?;
            check!();
            if result == ConverterFlushResult::Drained {
                break;
            }
            if let Some(history) = preroll.as_mut() {
                history.crop(&mut block)?;
            }
            summary.converter_tail += block.frames() as u64;
            #[cfg(test)]
            hold_staged(t, &block);
            if !t
                .write(&block)
                .map_err(|_| FfmpegError::InvalidDecoderState)?
            {
                return Ok(());
            }
        }
    }
    check!();
    // A fresh resampler may buffer a sub-filter-length tail completely. Never
    // publish a successful Seek/zero-frame seal and let seal_media(0) tear down
    // the control runtime. Surface the existing typed media/Seek failure.
    if t.report.produced_frames == 0 {
        return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
    }
    t.signals.finite.stage(
        crate::EofStage::ConverterDrained,
        t.started.elapsed().as_nanos() as u64,
    );
    #[cfg(feature = "diagnostics")]
    t.signals.terminal_event(2);
    // FLAC STREAMINFO is exact. A finite decode shorter than its sample count
    // must surface as corruption, never a successful early EOF/adoption.
    if decoder.info().codec == AudioCodec::Flac {
        let stream = &input.media_info().streams[index.as_usize()];
        if stream.time_base
            == Some(TimeBase {
                numerator: 1,
                denominator: summary.sample_rate as i32,
            })
            && let Some(total) = stream.duration.and_then(|n| u64::try_from(n).ok())
        {
            let origin = (summary.actual.as_nanos() * u128::from(summary.sample_rate))
                .div_ceil(1_000_000_000);
            if origin + u128::from(summary.playable_samples) != u128::from(total) {
                return Err(FfmpegError::InvalidFrameMetadata);
            }
        }
    }
    if let Some(d) = *t.signals.timeline.lock().unwrap_or_else(|p| p.into_inner()) {
        if decoder.info().codec == liteplayer_ffmpeg::AudioCodec::Flac
            || (decoder.info().codec == liteplayer_ffmpeg::AudioCodec::Mp3
                && d.leading_skip > 0
                && matches!(
                    d.mapping.duration(),
                    liteplayer_core::DurationKnowledge::Exact(_)
                ))
        {
            let origin = (summary.actual.as_nanos() * u128::from(summary.sample_rate))
                .div_ceil(1_000_000_000);
            if origin + u128::from(summary.playable_samples) != u128::from(d.playable_samples) {
                return Err(FfmpegError::InvalidFrameMetadata);
            }
        }
    }
    summary.endpoint = MediaPosition::from_nanos(
        summary.actual.as_nanos()
            + u128::from(summary.playable_samples) * 1_000_000_000
                / u128::from(summary.sample_rate),
    )
    .map_err(|_| FfmpegError::OutputCapacityOverflow)?;
    summary.media = t.report;
    summary.media.sealed = true;
    t.signals.finite.publish(summary);
    t.signals.finite.stage(
        crate::EofStage::ProducerSealed,
        t.started.elapsed().as_nanos() as u64,
    );
    t.signals
        .seek
        .sealed_epoch
        .store(t.epoch.get(), Ordering::Release);
    t.signals.primed();
    t.signals.seek.prime(
        t.epoch,
        t.started.elapsed().as_nanos().min(u64::MAX as u128) as u64,
    );
    t.signals.wake.notify();
    Ok(())
}

#[cfg(test)]
fn hold_staged(t: &Transfer, block: &PcmBlock) {
    if block.frames() == 0 {
        return;
    }
    if t.signals.seek.hold_staged_epoch.load(Ordering::Acquire) == t.epoch.get() {
        t.signals
            .seek
            .staged_epoch
            .store(t.epoch.get(), Ordering::Release);
        t.signals.wake.notify();
        while t.signals.seek.hold_staged_epoch.load(Ordering::Acquire) == t.epoch.get()
            && t.signals.seek.epoch.load(Ordering::Acquire) == t.epoch.get()
            && !t.cancelled()
        {
            thread::park();
        }
    }
}

#[cfg(test)]
mod preroll_tests {
    use super::*;
    use liteplayer_audio::PcmRingBuffer;
    use liteplayer_core::{
        DurationKnowledge, MediaDuration, PcmChannelLayout, PcmFormat, SourceTimeBase,
        SourceTimestamp,
    };
    fn mapping() -> SeekMapping {
        SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 44100).unwrap()),
            -1024,
            44100,
            2048,
            DurationKnowledge::Exact(MediaDuration::from_millis(5000)),
        )
        .unwrap()
    }
    fn transfer() -> (
        Transfer,
        liteplayer_audio::PcmConsumer,
        std::os::unix::net::UnixDatagram,
    ) {
        let (wake, reader) = crate::wake::pair().unwrap();
        let epoch = MediaTimelineEpoch::FIRST;
        let signals = Arc::new(Signals::new(PlaybackGeneration::FIRST, epoch, wake));
        let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let (producer, consumer) = PcmRingBuffer::new(format, 8192).unwrap().split();
        (
            Transfer {
                started: Instant::now(),
                epoch,
                producer,
                token: CancellationToken::new(),
                signals,
                report: MediaReport::default(),
            },
            consumer,
            reader,
        )
    }
    #[test]
    fn producer_sealed_follows_cropped_tail_publication_and_complete_drain() {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a");
        let mut input = InputContext::open_local(&path).unwrap();
        let index = input.select_audio().unwrap();
        let mut decoder = AudioDecoder::from_stream(&input, index).unwrap();
        let mut packet = Packet::new().unwrap();
        let mut frame = DecodedAudioFrame::new().unwrap();
        let m = mapping();
        let (mut t, c, _reader) = transfer();
        let mut csv = String::from(
            "tail,requested_ns,actual_source_ns,produced_frames,playable_source_samples,endpoint_ns,producer_sealed\n",
        );
        for n in 1..=4096_u128 {
            let plan = m
                .plan(MediaPosition::from_nanos((220500 - n) * 1_000_000_000 / 44100).unwrap())
                .unwrap();
            // Same actual production run_epoch as product seeks; one input and
            // decoder, new per-epoch producer/converter/scratch, no PipeWire.
            if n > 1 {
                let (next, _, _) = transfer();
                t = next;
            }
            run_epoch(
                &mut input,
                &mut decoder,
                &mut packet,
                &mut frame,
                index,
                Some(m),
                Some(plan),
                &mut t,
                false,
            )
            .unwrap();
            let summary = t.signals.finite.get(t.epoch).unwrap();
            assert!(t.report.produced_frames > 0);
            assert_eq!(summary.playable_samples, n as u64);
            assert_eq!(
                summary.decoded_samples,
                summary.trimmed_samples + summary.playable_samples
            );
            assert_eq!(t.report.produced_frames, t.producer.queued_frames() as u64);
            assert_eq!(
                t.signals.finite.stage_value.load(Ordering::Acquire),
                crate::EofStage::ProducerSealed as u64
            );
            assert_eq!(
                t.signals.seek.sealed_epoch.load(Ordering::Acquire),
                t.epoch.get()
            );
            assert!(t.signals.seek.actual(t.epoch).is_some());
            assert_eq!(
                summary.actual,
                MediaPosition::from_nanos((220500 - n) * 1_000_000_000 / 44100).unwrap()
            );
            assert!(summary.endpoint.as_nanos() <= 5_000_000_000);
            if n == 1 {
                assert_eq!(c.queued_frames(), 1);
            }
            csv.push_str(&format!(
                "{n},{},{},{},{},{},true\n",
                plan.requested.as_nanos(),
                summary.actual.as_nanos(),
                t.report.produced_frames,
                summary.playable_samples,
                summary.endpoint.as_nanos()
            ));
        }
        if let Ok(dir) = std::env::var("AE214_R2_EVIDENCE") {
            std::fs::write(
                std::path::PathBuf::from(dir).join("near-eof-production-epoch-4096.csv"),
                csv,
            )
            .unwrap();
        }
    }
    #[test]
    fn supersession_discards_already_cropped_staging_before_ring_publication() {
        let (mut t, c, _reader) = transfer();
        let mut b = PcmBlock::new(t.producer.format()).unwrap();
        b.resize_frames(71).unwrap();
        b.samples_mut().fill(0.25);
        let m = mapping();
        let p = m
            .plan(MediaPosition::from_nanos(4_999_977_324).unwrap())
            .unwrap();
        let mut crop = BoundedPreroll::new(m, p).unwrap();
        crop.crop(&mut b).unwrap();
        assert_eq!(b.frames(), 1);
        t.signals
            .seek
            .epoch
            .store(t.epoch.checked_next().unwrap().get(), Ordering::Release);
        assert!(!t.write(&b).unwrap());
        assert_eq!(c.queued_frames(), 0);
        assert_eq!(t.report.produced_frames, 0);
        assert_eq!(t.signals.seek.sealed_epoch.load(Ordering::Acquire), 0);
    }
    #[test]
    fn stop_replacement_and_shutdown_dominate_cropped_pending_pcm() {
        for reason in [
            CancellationReason::Stop,
            CancellationReason::ReplacedByOpen,
            CancellationReason::Shutdown,
        ] {
            let (mut t, c, _reader) = transfer();
            let mut b = PcmBlock::new(t.producer.format()).unwrap();
            b.resize_frames(1).unwrap();
            t.token.cancel(reason);
            assert!(!t.write(&b).unwrap());
            assert_eq!(c.queued_frames(), 0);
        }
    }
    #[test]
    fn actual_aac_entire_source_boundaries_have_exact_timeline_and_natural_pcm() {
        let mut csv = String::from(
            "rate,source_frames,decoded_playable_frames,natural_canonical_frames,timeline_authoritative\n",
        );
        for rate in [44100, 48000] {
            for n in [21, 22, 23, 29, 30, 31, 32] {
                let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join(format!(
                    "../liteplayer-ffmpeg/tests/fixtures/ae2.14-r3/{rate}-{n}.m4a"
                ));
                let mut input = InputContext::open_local(&path).unwrap();
                let index = input.select_audio().unwrap();
                let mut decoder = AudioDecoder::from_stream(&input, index).unwrap();
                let mut packet = Packet::new().unwrap();
                let mut frame = DecodedAudioFrame::new().unwrap();
                let (mut t, _consumer, _reader) = transfer();
                let result = run_epoch(
                    &mut input,
                    &mut decoder,
                    &mut packet,
                    &mut frame,
                    index,
                    None,
                    None,
                    &mut t,
                    true,
                );
                let descriptor = t.signals.timeline.lock().unwrap().unwrap();
                assert_eq!(descriptor.playable_samples, n);
                assert_eq!(descriptor.source_sample_rate, rate);
                if rate == 44100 && n == 21 {
                    assert!(result.is_err());
                    assert_eq!(t.report.produced_frames, 0);
                    csv.push_str(&format!("{rate},{n},{n},0,true\n"));
                } else {
                    result.unwrap();
                    let summary = t.signals.finite.get(t.epoch).unwrap();
                    assert_eq!(summary.playable_samples, n);
                    assert!(summary.media.produced_frames > 0);
                    if rate == 48000 {
                        assert_eq!(summary.media.produced_frames, n);
                    }
                    if rate == 44100 && n == 22 {
                        assert_eq!(summary.media.produced_frames, 19);
                    }
                    csv.push_str(&format!(
                        "{rate},{n},{n},{},true\n",
                        summary.media.produced_frames
                    ));
                }
            }
        }
        if let Ok(dir) = std::env::var("AE214_R3_EVIDENCE") {
            std::fs::write(
                std::path::PathBuf::from(dir).join("aac-boundary-natural.csv"),
                csv,
            )
            .unwrap();
        }
    }
}
