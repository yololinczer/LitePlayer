//! All FFmpeg owners are constructed, used and dropped inside produce_local().
use crate::{PRIME_FRAMES, RuntimeError, SourceSpec, wake::Wake};
use liteplayer_audio::PcmProducer;
use liteplayer_core::{MediaTimelineEpoch, PcmBlock, PlaybackGeneration};
use liteplayer_engine::{CancellationReason, CancellationToken};
use liteplayer_ffmpeg::*;
use std::{
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
        mpsc::{self, SyncSender},
    },
    thread::{self, JoinHandle},
    time::Instant,
};
mod refresh;
mod seek;
pub(crate) use seek::{EpochJob, SeekSignals};
#[derive(Clone, Copy, Debug, Default)]
pub struct MediaReport {
    pub produced_frames: u64,
    pub decoded_frames: u64,
    pub waits: u64,
    pub min_ring: usize,
    pub max_ring: usize,
    pub elapsed_ns: u64,
    pub sealed: bool,
    pub cancelled: bool,
    pub thread: Option<thread::ThreadId>,
    #[cfg(feature = "diagnostics")]
    pub cpu_ns: u64,
}
/// Fixed live facts, published outside callbacks. Counts include native calls
/// initiated, so a stable pause proves no further work was initiated.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct WorkerFacts {
    pub produced: u64,
    pub reads: u64,
    pub decodes: u64,
    pub converts: u64,
    pub input_opens: u64,
    pub decoder_constructions: u64,
    pub converter_constructions: u64,
    pub pcm_hash: u64,
}
const HASH_OFFSET: u64 = 14695981039346656037;
#[cfg(feature = "diagnostics")]
fn hash_samples(mut hash: u64, samples: &[f32]) -> u64 {
    for sample in samples {
        for byte in sample.to_bits().to_le_bytes() {
            hash = (hash ^ u64::from(byte)).wrapping_mul(1099511628211);
        }
    }
    hash
}
/// Exactly one terminal slot per job. Worker never waits for control delivery.
/// Mutex used only once after every PCM/FFmpeg owner has been dropped.
/// done Release is the quiescence publication, not merely EOF or ring empty.
pub(crate) struct Signals {
    pub remote_seek: Mutex<Option<crate::remote_session::RemoteSeekLimits>>,
    pub local_io: liteplayer_ffmpeg::LocalIoBudget,
    pub local: Mutex<Option<liteplayer_ffmpeg::LocalByteMonitor>>,
    pub alignment_enabled: AtomicBool,
    pub alignment_analysis: AtomicBool,
    pub alignment: Mutex<Option<Arc<crate::alignment::AlignmentJob>>>,
    pub prepare_deadline: Option<Instant>,
    pub prepared_ready: AtomicBool,
    pub refresh: crate::refresh::RefreshSignals,
    pub finite: crate::finite::FiniteFacts,
    pub timeline: Mutex<Option<LocalTimelineDescriptor>>,
    pub http: Mutex<Option<liteplayer_http::HttpObserver>>,
    pub prime_threshold: std::sync::atomic::AtomicUsize,
    pub seek: SeekSignals,
    pub gate: crate::gate::RunGate,
    pub need_prime: AtomicBool,
    pub facts: [AtomicU64; 8],
    pub constructed: AtomicBool,
    pub primed: AtomicBool,
    pub done: AtomicBool,
    pub terminal: Mutex<Option<Result<MediaReport, RuntimeError>>>,
    pub generation: PlaybackGeneration,
    pub epoch: MediaTimelineEpoch,
    pub wake: Wake,
    #[cfg(feature = "diagnostics")]
    pub terminal_trace: [AtomicU64; 8],
    #[cfg(feature = "diagnostics")]
    trace_origin: Instant,
    #[cfg(test)]
    pub fail_decode_after: AtomicU64,
    #[cfg(test)]
    pub fail_convert_after: AtomicU64,
    #[cfg(test)]
    pub panic: AtomicBool,
    #[cfg(test)]
    pub stall: AtomicBool,
    #[cfg(test)]
    pub full: AtomicBool,
    #[cfg(test)]
    pub exit_before_publish: AtomicBool,
    #[cfg(test)]
    pub hold_terminal: AtomicBool,
    #[cfg(test)]
    pub hold_checkpoint: AtomicBool,
    #[cfg(test)]
    pub checkpoint_entered: AtomicBool,
    #[cfg(test)]
    pub hold_pause_ack: AtomicBool,
}
impl Signals {
    pub fn new(generation: PlaybackGeneration, epoch: MediaTimelineEpoch, wake: Wake) -> Self {
        Self {
            remote_seek: Mutex::new(None),
            local_io: Default::default(),
            local: Mutex::new(None),
            alignment_enabled: AtomicBool::new(false),
            alignment_analysis: AtomicBool::new(false),
            alignment: Mutex::new(None),
            prepare_deadline: None,
            prepared_ready: AtomicBool::new(false),
            refresh: Default::default(),
            finite: crate::finite::FiniteFacts::new(),
            timeline: Mutex::new(None),
            http: Mutex::new(None),
            prime_threshold: std::sync::atomic::AtomicUsize::new(PRIME_FRAMES),
            seek: SeekSignals::new(epoch),
            gate: crate::gate::RunGate::default(),
            need_prime: AtomicBool::new(false),
            facts: std::array::from_fn(|i| AtomicU64::new(if i == 7 { HASH_OFFSET } else { 0 })),
            constructed: AtomicBool::new(false),
            primed: AtomicBool::new(false),
            done: AtomicBool::new(false),
            terminal: Mutex::new(None),
            generation,
            epoch,
            wake,
            #[cfg(feature = "diagnostics")]
            terminal_trace: std::array::from_fn(|_| AtomicU64::new(0)),
            #[cfg(feature = "diagnostics")]
            trace_origin: Instant::now(),
            #[cfg(test)]
            fail_decode_after: AtomicU64::new(0),
            #[cfg(test)]
            fail_convert_after: AtomicU64::new(0),
            #[cfg(test)]
            panic: AtomicBool::new(false),
            #[cfg(test)]
            stall: AtomicBool::new(false),
            #[cfg(test)]
            full: AtomicBool::new(false),
            #[cfg(test)]
            exit_before_publish: AtomicBool::new(false),
            #[cfg(test)]
            hold_terminal: AtomicBool::new(false),
            #[cfg(test)]
            hold_checkpoint: AtomicBool::new(false),
            #[cfg(test)]
            checkpoint_entered: AtomicBool::new(false),
            #[cfg(test)]
            hold_pause_ack: AtomicBool::new(false),
        }
    }
    pub fn new_prepared(
        generation: PlaybackGeneration,
        epoch: MediaTimelineEpoch,
        wake: Wake,
    ) -> Self {
        let mut s = Self::new(generation, epoch, wake);
        s.prepare_deadline = Some(Instant::now() + std::time::Duration::from_secs(15));
        s
    }
    pub fn preparation_expired(&self) -> bool {
        !self.prepared_ready.load(Ordering::Acquire)
            && self.prepare_deadline.is_some_and(|d| Instant::now() >= d)
    }
    #[cfg(feature = "diagnostics")]
    fn terminal_event(&self, index: usize) {
        // Four fixed facts, not a retained event history. Only media writes them.
        self.terminal_trace[index * 2].store((index + 1) as u64, Ordering::Release);
        self.terminal_trace[index * 2 + 1].store(
            self.trace_origin.elapsed().as_nanos().min(u64::MAX as u128) as u64,
            Ordering::Release,
        );
    }
    #[cfg(all(test, feature = "diagnostics"))]
    pub fn terminal_trace_time(&self) -> u64 {
        self.trace_origin.elapsed().as_nanos().min(u64::MAX as u128) as u64
    }
    pub fn facts(&self) -> WorkerFacts {
        let f = self.facts.each_ref().map(|f| f.load(Ordering::Acquire));
        WorkerFacts {
            produced: f[0],
            reads: f[1],
            decodes: f[2],
            converts: f[3],
            input_opens: f[4],
            decoder_constructions: f[5],
            converter_constructions: f[6],
            pcm_hash: f[7],
        }
    }
    fn constructed(&self) {
        #[cfg(all(test, feature = "diagnostics"))]
        crate::qualification::latency::note("decoder_constructed", 0, self.generation.get());
        self.finite.startup[0].store(self.finite.elapsed(), Ordering::Release);
        self.constructed.store(true, Ordering::Release);
        self.wake.notify();
    }
    fn primed(&self) {
        if !self.primed.swap(true, Ordering::AcqRel) {
            #[cfg(all(test, feature = "diagnostics"))]
            crate::qualification::latency::note(
                "T9_primed",
                self.seek.epoch.load(Ordering::Acquire),
                self.generation.get(),
            );
            self.finite.startup[2].store(self.finite.elapsed(), Ordering::Release);
            self.wake.notify();
        }
    }
}
pub(crate) struct Job {
    pub prepared: bool,
    pub source: SourceSpec,
    pub producer: PcmProducer,
    pub token: CancellationToken,
    pub signals: Arc<Signals>,
}
pub(crate) struct Worker {
    tx: Option<SyncSender<Job>>,
    join: Option<JoinHandle<()>>,
    token: Option<CancellationToken>,
    pub id: thread::ThreadId,
    pub exited: Arc<AtomicBool>,
}
impl Worker {
    pub fn new(wake: Wake) -> Result<Self, RuntimeError> {
        Self::new_inner(
            wake,
            None,
            #[cfg(all(test, feature = "diagnostics"))]
            None,
        )
    }
    pub fn inspecting(
        wake: Wake,
        source: SourceSpec,
        authority: liteplayer_engine::prepared::PreparationAuthority,
        token: CancellationToken,
        revision: u64,
        budget: liteplayer_ffmpeg::LocalIoBudget,
        #[cfg(all(test, feature = "diagnostics"))] qualification: Option<
            crate::qualification::ExperimentPermit,
        >,
    ) -> Result<(Self, Arc<crate::cre::Inspection>), RuntimeError> {
        let observer = match &source {
            SourceSpec::Http(r) | SourceSpec::RefreshableHttp { request: r, .. } => {
                Some(r.observer())
            }
            _ => None,
        };
        let state = Arc::new(crate::cre::Inspection {
            completed: std::sync::OnceLock::new(),
            result: Mutex::new(None),
            permit: std::sync::atomic::AtomicU8::new(0),
            authority,
            revision,
            token: token.clone(),
            observer,
        });
        let mut worker = Self::new_inner(
            wake,
            Some((source, state.clone(), budget)),
            #[cfg(all(test, feature = "diagnostics"))]
            qualification,
        )?;
        worker.token = Some(token);
        Ok((worker, state))
    }
    fn new_inner(
        wake: Wake,
        inspection: Option<(
            SourceSpec,
            Arc<crate::cre::Inspection>,
            liteplayer_ffmpeg::LocalIoBudget,
        )>,
        #[cfg(all(test, feature = "diagnostics"))] mut qualification: Option<
            crate::qualification::ExperimentPermit,
        >,
    ) -> Result<Self, RuntimeError> {
        let (tx, rx) = mpsc::sync_channel::<Job>(1);
        let exited = Arc::new(AtomicBool::new(false));
        let exit = exited.clone();
        let join = thread::Builder::new()
            .name("liteplayer-media".into())
            .spawn(move || {
                struct Exit(Arc<AtomicBool>, Wake);
                impl Drop for Exit {
                    fn drop(&mut self) {
                        self.0.store(true, Ordering::Release);
                        self.1.notify();
                    }
                }
                let _exit = Exit(exit, wake.clone());
                let mut retained = None;
                let mut admission = None;
                if let Some((source, state, budget)) = inspection {
                    let deadline = Instant::now() + std::time::Duration::from_secs(15);
                    let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        #[cfg(all(test, feature = "diagnostics"))]
                        let policy = if let Some(permit) = qualification.as_mut() {
                            permit.checkpoint(0)?
                        } else {
                            crate::cre::require_certified_admission()?
                        };
                        #[cfg(not(all(test, feature = "diagnostics")))]
                        let policy = crate::cre::require_certified_admission()?;
                        let mut owner = crate::cre::Owner::inspect(
                            source,
                            state.authority,
                            state.revision,
                            deadline,
                            state.token.clone(),
                            budget,
                        )?;
                        owner.verify(state.authority, state.revision, deadline)?;
                        Ok::<_, crate::PreparationError>((owner, policy))
                    }));
                    match outcome {
                        Ok(Ok((owner, policy))) => {
                            let _ = state.completed.set(owner.certificate());
                            *state.result.lock().unwrap_or_else(|p| p.into_inner()) =
                                Some(Ok((owner.certificate(), policy)));
                            retained = Some(owner);
                            admission = Some(state);
                            wake.notify();
                        }
                        other => {
                            let why = match other {
                                Ok(Err(e)) => e,
                                _ => crate::PreparationError::PreparedInspectionFailed,
                            };
                            *state.result.lock().unwrap_or_else(|p| p.into_inner()) =
                                Some(Err(why));
                            wake.notify();
                            return;
                        }
                    }
                }
                loop {
                    let job = if let Some(state) = admission.as_ref() {
                        if state.token.checkpoint().is_err() {
                            break;
                        }
                        match rx.recv_timeout(std::time::Duration::from_millis(20)) {
                            Ok(job) => job,
                            Err(mpsc::RecvTimeoutError::Timeout) => continue,
                            Err(_) => break,
                        }
                    } else {
                        match rx.recv() {
                            Ok(job) => job,
                            Err(_) => break,
                        }
                    };
                    let signals = job.signals.clone();
                    let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        if job.prepared {
                            let state = admission.take().ok_or(RuntimeError::Protocol)?;
                            let mut owner = retained.take().ok_or(RuntimeError::Protocol)?;
                            if state.completed.get() != Some(&owner.certificate()) {
                                return Err(RuntimeError::Preparation(
                                    crate::PreparationError::StalePreparation,
                                ));
                            }
                            #[cfg(all(test, feature = "diagnostics"))]
                            if let Some(permit) = qualification.as_ref() {
                                permit.before_open_verification();
                            }
                            owner
                                .verify(
                                    state.authority,
                                    state.revision,
                                    Instant::now() + std::time::Duration::from_secs(15),
                                )
                                .map_err(RuntimeError::Preparation)?;
                            #[cfg(all(test, feature = "diagnostics"))]
                            let policy = if let Some(permit) = qualification.as_mut() {
                                permit.checkpoint(1)
                            } else {
                                crate::cre::require_certified_admission()
                            }
                            .map_err(RuntimeError::Preparation)?;
                            #[cfg(not(all(test, feature = "diagnostics")))]
                            let policy = crate::cre::require_certified_admission()
                                .map_err(RuntimeError::Preparation)?;
                            if policy.revision != state.revision {
                                return Err(RuntimeError::Preparation(
                                    crate::PreparationError::PreparedRuntimeProfileUncertified,
                                ));
                            }
                            let remote = matches!(&owner, crate::cre::Owner::Remote(..));
                            let charge = policy
                                .charge(owner.certificate(), remote)
                                .map_err(RuntimeError::Preparation)?;
                            if charge.predicted > charge.budget {
                                return Err(RuntimeError::Preparation(
                                    crate::PreparationError::PreparedResourceBudgetExceeded,
                                ));
                            }
                            state.opening().map_err(RuntimeError::Preparation)?;
                            produce_prepared(job, owner)
                        } else {
                            produce(job)
                        }
                    }));
                    #[cfg(all(test, feature = "diagnostics"))]
                    crate::qualification::latency::note(
                        "T3_source_resources_dropped",
                        0,
                        signals.generation.get(),
                    );
                    let panic = outcome.is_err();
                    let result = outcome.unwrap_or(Err(RuntimeError::MediaPanic));
                    #[cfg(all(test, feature = "diagnostics"))]
                    if let Some(permit) = qualification.as_ref() {
                        permit.worker_finished(&result, signals.facts());
                    }
                    #[cfg(feature = "diagnostics")]
                    if result.as_ref().is_ok_and(|r| r.sealed) {
                        signals.terminal_event(3);
                    }
                    #[cfg(test)]
                    while signals.hold_terminal.load(Ordering::Acquire) {
                        thread::park_timeout(std::time::Duration::from_millis(5));
                    }
                    #[cfg(test)]
                    assert!(
                        !signals.exit_before_publish.load(Ordering::Acquire),
                        "injected unexpected exit before terminal slot"
                    );
                    *signals.terminal.lock().unwrap_or_else(|p| p.into_inner()) = Some(result);
                    signals.done.store(true, Ordering::Release);
                    signals.wake.notify();
                    if panic {
                        break;
                    }
                }
            })
            .map_err(|_| RuntimeError::Spawn)?;
        let id = join.thread().id();
        Ok(Self {
            tx: Some(tx),
            join: Some(join),
            token: None,
            id,
            exited,
        })
    }
    pub fn start(&mut self, job: Job) -> Result<(), RuntimeError> {
        self.token = Some(job.token.clone());
        self.tx
            .as_ref()
            .ok_or(RuntimeError::Closed)?
            .try_send(job)
            .map_err(|_| RuntimeError::Protocol)
    }
    pub fn wake(&self) {
        if let Some(j) = &self.join {
            j.thread().unpark();
        }
    }
    pub fn close(&mut self) -> Result<(), RuntimeError> {
        if let Some(t) = &self.token {
            t.cancel(CancellationReason::Shutdown);
        }
        self.wake();
        self.tx.take();
        if let Some(j) = self.join.take() {
            j.join().map_err(|_| RuntimeError::MediaPanic)?;
        }
        Ok(())
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.close();
    }
}
struct Transfer {
    epoch: MediaTimelineEpoch,
    started: Instant,
    producer: PcmProducer,
    token: CancellationToken,
    signals: Arc<Signals>,
    report: MediaReport,
}
impl Transfer {
    fn alignment_record(&self, candidate: bool, samples: &[f32]) {
        if !self.signals.alignment_enabled.load(Ordering::Acquire) {
            return;
        }
        let job = self
            .signals
            .alignment
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clone();
        if let (Some(job), Some(origin)) = (job, self.signals.seek.landed_position(self.epoch)) {
            let first = (origin.as_nanos() * 48000).div_ceil(1_000_000_000) as u64
                + self.report.produced_frames;
            job.record(candidate, first, samples);
        }
    }
    fn cancelled(&self) -> bool {
        self.token.checkpoint().is_err() || self.signals.preparation_expired()
    }
    /// Park only after all previously initiated work/publication returned. The
    /// stack retains the one packet, decoded frame and canonical block, including
    /// a partially transferred offset. No decoded data is discarded for pause.
    fn checkpoint(&self) -> bool {
        #[cfg(test)]
        while self.signals.hold_checkpoint.load(Ordering::Acquire) && !self.cancelled() {
            self.signals
                .checkpoint_entered
                .store(true, Ordering::Release);
            self.signals.wake.notify();
            thread::park();
        }
        loop {
            if self.cancelled() {
                return false;
            }
            if self.signals.refresh.interrupt.load(Ordering::Acquire)
                || self.signals.seek.epoch.load(Ordering::Acquire) != self.epoch.get()
            {
                return false;
            }
            let word = self.signals.gate.word();
            if word & 1 == 0 {
                return true;
            }
            #[cfg(test)]
            if self.signals.hold_pause_ack.load(Ordering::Acquire) {
                self.signals
                    .checkpoint_entered
                    .store(true, Ordering::Release);
                self.signals.wake.notify();
                thread::park();
                continue;
            }
            if self.signals.gate.acknowledge(word) {
                self.signals.wake.notify();
            }
            // State is always re-read after an unpark permit (including spurious
            // returns). Intent publication precedes unpark; cancellation first.
            thread::park();
        }
    }
    fn write(&mut self, block: &PcmBlock) -> Result<bool, RuntimeError> {
        if self.signals.alignment_analysis.load(Ordering::Acquire) {
            if !self.checkpoint() {
                return Ok(false);
            }
            self.alignment_record(true, block.samples());
            self.report.produced_frames += block.frames() as u64;
            if self.report.produced_frames >= PRIME_FRAMES as u64 {
                self.signals.primed();
            }
            let job = self
                .signals
                .alignment
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .clone();
            if let Some(job) = job {
                while job.candidate_done() && self.checkpoint() {
                    job.analyse();
                    if job.result.get().is_some() {
                        self.signals.wake.notify();
                    }
                    thread::park();
                }
            }
            return Ok(self.checkpoint());
        }
        let mut offset = 0;
        while offset < block.frames() {
            if !self.checkpoint() {
                return Ok(false);
            }
            #[cfg(test)]
            if self.signals.stall.load(Ordering::Acquire) {
                thread::park_timeout(std::time::Duration::from_millis(5));
                continue;
            }
            #[cfg(test)]
            if self.signals.panic.load(Ordering::Acquire) {
                panic!("injected media panic");
            }
            let result = self
                .producer
                .write_block_from(block, offset)
                .map_err(|_| RuntimeError::WorkerFailed)?;
            #[cfg(feature = "diagnostics")]
            {
                let hash = self.signals.facts[7].load(Ordering::Relaxed);
                self.signals.facts[7].store(
                    hash_samples(hash, &block.samples()[offset * 2..result.next_frame * 2]),
                    Ordering::Release,
                );
            }
            self.alignment_record(false, &block.samples()[offset * 2..result.next_frame * 2]);
            offset = result.next_frame;
            self.report.produced_frames += result.written_frames as u64;
            self.signals.facts[0].fetch_add(result.written_frames as u64, Ordering::Release);
            let queued = self.producer.queued_frames();
            if queued >= self.signals.prime_threshold.load(Ordering::Acquire)
                && self.signals.need_prime.swap(false, Ordering::AcqRel)
            {
                self.signals.wake.notify();
            }
            self.report.min_ring = self.report.min_ring.min(queued);
            self.report.max_ring = self.report.max_ring.max(queued);
            if self.report.produced_frames >= PRIME_FRAMES as u64 {
                self.signals.seek.prime(
                    self.epoch,
                    self.started.elapsed().as_nanos().min(u64::MAX as u128) as u64,
                );
                self.signals.primed();
            }
            if result.remaining_frames != 0 {
                #[cfg(test)]
                self.signals.full.store(true, Ordering::Release);
                self.report.waits += 1;
                // Control unparks after native dispatch returns, outside callback.
                // The single park permit closes the consume-before-park race.
                // Cancellation independently unparks; no timer or callback syscall.
                thread::park();
            }
        }
        Ok(true)
    }
}
fn produce_prepared(job: Job, owner: crate::cre::Owner) -> Result<MediaReport, RuntimeError> {
    let (source, mapping, refresh) = owner.open().map_err(RuntimeError::Preparation)?;
    *job.signals.local.lock().unwrap_or_else(|p| p.into_inner()) = source.local_monitor();
    let t = Transfer {
        started: Instant::now(),
        epoch: job.signals.epoch,
        producer: job.producer,
        token: job.token,
        signals: job.signals,
        report: MediaReport {
            min_ring: crate::RING_FRAMES,
            thread: Some(thread::current().id()),
            ..Default::default()
        },
    };
    if refresh {
        refresh::produce_prepared(source, t)
    } else {
        seek::produce_prepared(source, mapping, t)
    }
}
fn produce(job: Job) -> Result<MediaReport, RuntimeError> {
    debug_assert_eq!(thread::current().name(), Some("liteplayer-media"));
    let start = Instant::now();
    #[cfg(feature = "diagnostics")]
    let cpu = liteplayer_pipewire::diagnostics::thread_cpu_ns();
    let mut t = Transfer {
        started: start,
        epoch: job.signals.epoch,
        producer: job.producer,
        token: job.token,
        signals: job.signals,
        report: MediaReport {
            min_ring: crate::RING_FRAMES,
            thread: Some(thread::current().id()),
            ..MediaReport::default()
        },
    };
    match job.source {
        SourceSpec::Http(request) => return seek::produce_http(*request, t),
        SourceSpec::RefreshableHttp { request, .. } => return refresh::produce(*request, t),
        SourceSpec::SeekableLocal { path, mapping } => {
            return seek::produce(&path, Some(mapping), t, false);
        }
        SourceSpec::Synthetic { frames } => produce_synthetic(frames, false, &mut t)?,
        #[cfg(feature = "diagnostics")]
        SourceSpec::Sequence { frames } => produce_synthetic(frames, true, &mut t)?,
        #[cfg(feature = "diagnostics")]
        SourceSpec::FiniteSequence { frames } => {
            if frames == 0 {
                return Err(RuntimeError::NoPlayableAudio);
            }
            t.signals
                .finite
                .epoch
                .store(t.epoch.get(), Ordering::Release);
            t.signals
                .finite
                .position_available
                .store(true, Ordering::Release);
            t.signals
                .seek
                .landed(t.epoch, liteplayer_core::MediaPosition::ZERO, 0);
            t.signals.finite.sample_rate.store(48000, Ordering::Release);
            t.signals
                .finite
                .playable_samples
                .store(frames, Ordering::Release);
            produce_synthetic(frames, true, &mut t)?;
            if !t.cancelled() {
                for stage in [
                    crate::EofStage::DemuxEof,
                    crate::EofStage::DecoderDraining,
                    crate::EofStage::DecoderDrained,
                    crate::EofStage::ConverterDraining,
                    crate::EofStage::ConverterDrained,
                ] {
                    t.signals.finite.stage(stage, 0);
                }
                t.signals.finite.publish(crate::FiniteSummary {
                    epoch: Some(t.epoch),
                    origin_pts: Some(0),
                    sample_rate: 48000,
                    decoded_samples: frames,
                    playable_samples: frames,
                    endpoint: liteplayer_core::MediaPosition::from_nanos(
                        u128::from(frames) * 1_000_000_000 / 48000,
                    )
                    .map_err(|_| RuntimeError::Protocol)?,
                    media: MediaReport {
                        sealed: true,
                        ..t.report
                    },
                    ..Default::default()
                });
                t.signals.finite.stage(crate::EofStage::ProducerSealed, 0);
                t.signals
                    .seek
                    .sealed_epoch
                    .store(t.epoch.get(), Ordering::Release);
                t.signals.seek.prime(t.epoch, 0);
            }
        }
        SourceSpec::PinnedLocal(file) => return seek::produce_pinned(file, t),
        SourceSpec::AutomaticLocal(path) => return seek::produce(&path, None, t, true),
        SourceSpec::Local(path) => {
            return seek::produce(&path, None, t, false);
        }
    }
    // EOF does not bypass a pending pause checkpoint. Natural RAII destruction
    // and terminal publication happen only after Resume or cancellation.
    t.checkpoint();
    t.report.cancelled = t.cancelled();
    t.report.sealed = !t.report.cancelled;
    if !t.report.cancelled {
        t.signals.primed();
    }
    t.report.elapsed_ns = start.elapsed().as_nanos().min(u64::MAX as u128) as u64;
    #[cfg(feature = "diagnostics")]
    {
        t.report.cpu_ns = liteplayer_pipewire::diagnostics::thread_cpu_ns().saturating_sub(cpu);
    }
    Ok(t.report)
}
fn produce_synthetic(frames: u64, sequence: bool, t: &mut Transfer) -> Result<(), RuntimeError> {
    {
        t.signals.constructed();
        let mut block = PcmBlock::with_capacity(t.producer.format(), 1024)
            .map_err(|_| RuntimeError::WorkerFailed)?;
        let mut left = frames;
        while left > 0 && t.checkpoint() {
            block
                .resize_frames(left.min(1024) as usize)
                .map_err(|_| RuntimeError::WorkerFailed)?;
            // Unique asymmetric generation pattern, deliberately quiet.
            let value = t.signals.generation.get() as f32 * 1.0e-10;
            for (i, pair) in block
                .samples_mut()
                .as_chunks_mut::<2>()
                .0
                .iter_mut()
                .enumerate()
            {
                let value = if sequence {
                    f32::from_bits(0x20000000 + ((frames - left + i as u64) % 16_777_216) as u32)
                } else {
                    value
                };
                pair[0] = value;
                pair[1] = -2.0 * value;
            }
            if !t.write(&block)? {
                break;
            }
            left -= block.frames() as u64;
        }
    }
    Ok(())
}
