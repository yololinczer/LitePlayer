//! Phase-local finite lifecycle: actual Control pumping/convergence/commit and
//! media worker, with an explicitly finite fixture budget and manual matched
//! completion publication. This does not enable product EOF or position delivery.
use super::*;
use crate::{COMMAND_CAPACITY, PlaybackHandle};
use liteplayer_core::MediaPosition;
use liteplayer_engine::TerminalIdentity;
use liteplayer_pipewire::{TerminalState, diagnostics as diag};
use std::sync::mpsc;

pub(super) fn make_control() -> (Control, PlaybackHandle) {
    let (wake, reader) = wake::pair().unwrap();
    let (tx, rx) = mpsc::sync_channel(COMMAND_CAPACITY);
    let ingress = Arc::new(Ingress {
        core_errors: Arc::default(),
        commands: tx,
        wake,
        shutdown: std::sync::atomic::AtomicBool::new(false),
        closed: std::sync::atomic::AtomicBool::new(false),
    });
    let handle = PlaybackHandle(ingress.clone());
    let worker = Worker::new(ingress.wake.clone()).unwrap();
    (
        Control {
            application: None,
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
            reconnect_armed: Default::default(),
            hook: None,
        },
        handle,
    )
}
fn command(
    c: &mut Control,
    h: &PlaybackHandle,
    cmd: RuntimeCommand,
) -> Result<Snapshot, RuntimeError> {
    let receipt = h.try_command(cmd).unwrap();
    c.pumping().unwrap();
    receipt.wait()
}
#[test]
fn replacement_snapshot_tags_retiring_facts_without_erasing_diagnostics() {
    std::thread::Builder::new()
        .name("liteplayer-control".into())
        .spawn(|| {
            let (mut c, h) = make_control();
            let first = command(
                &mut c,
                &h,
                RuntimeCommand::Open(SourceSpec::Synthetic { frames: 1 }),
            )
            .unwrap();
            c.facts_generation = first.generation;
            c.refresh.snapshot.requests = 2;
            c.refresh.snapshot.successes = 2;
            c.capabilities.can_play = true;
            c.sessions_started = 5;
            c.outputs = 4;
            let next = command(
                &mut c,
                &h,
                RuntimeCommand::Open(SourceSpec::Synthetic { frames: 2 }),
            )
            .unwrap();
            assert_ne!(next.generation, first.generation);
            assert_eq!(next.facts_generation, first.generation);
            assert!(!next.facts_current);
            assert_eq!(next.refresh.requests, 2);
            assert_eq!(next.sessions, 5);
            assert_eq!(next.outputs, 4);
            c.facts_generation = next.generation;
            assert!(c.snapshot().facts_current);
        })
        .unwrap()
        .join()
        .unwrap();
}

#[test]
fn accepted_open_receipt_cannot_inherit_previous_session_failure() {
    std::thread::Builder::new()
        .name("liteplayer-control".into())
        .spawn(|| {
            let (mut c, h) = make_control();
            let first = command(
                &mut c,
                &h,
                RuntimeCommand::Open(SourceSpec::Synthetic { frames: 1 }),
            )
            .unwrap();
            let current = c.sessions.current().unwrap();
            let signals = Arc::new(Signals::new(
                current.generation(),
                current.media_epoch(),
                c.ingress.wake.clone(),
            ));
            c.token = Some(current.token());
            c.active = Some(signals.clone());
            c.fail(RuntimeError::Refresh(
                crate::refresh::RefreshFailure::ProviderUnavailable,
            ))
            .unwrap();
            assert!(c.snapshot().failure.is_some());
            signals.done.store(true, Ordering::Release);
            // Direct replacement, without waiting for a Stop acknowledgement.
            let opened = command(
                &mut c,
                &h,
                RuntimeCommand::Open(SourceSpec::Synthetic { frames: 1 }),
            )
            .unwrap();
            assert_ne!(opened.generation, first.generation);
            assert_eq!(opened.failure, None);
            // The retiring worker cannot contaminate the new generation.
            c.fail(RuntimeError::MediaPanic).unwrap();
            assert_eq!(c.snapshot().failure, None);
            c.sessions.quiesce_retired().unwrap();
            let current = c.sessions.current().unwrap();
            c.active = Some(Arc::new(Signals::new(
                current.generation(),
                current.media_epoch(),
                c.ingress.wake.clone(),
            )));
            c.token = Some(current.token());
            c.fail(RuntimeError::Protocol).unwrap();
            assert_eq!(c.snapshot().failure, Some(RuntimeError::Protocol));
            c.worker.close().unwrap();
        })
        .unwrap()
        .join()
        .unwrap();
}
pub(super) fn wait_worker(c: &Control, s: &Signals, p: impl Fn(&Signals) -> bool) {
    // Deterministic test barrier. The bounded fixture fits the test ring; media
    // needs no native progress. Blocking wake receive, never a timer/poll oracle.
    c.reader.set_nonblocking(false).unwrap();
    while !p(s) {
        c.reader.recv(&mut [0u8; 64]).unwrap();
    }
    c.reader.set_nonblocking(true).unwrap();
    wake::drain(&c.reader);
}
pub(super) fn drive(
    o: &mut liteplayer_pipewire::PipeWireOutput<'_>,
    reader: &UnixDatagram,
    p: impl Fn(TerminalState) -> bool,
) {
    let watchdog = Instant::now();
    while !p(o.terminal_state()) {
        assert!(watchdog.elapsed().as_secs() < 15, "native watchdog only");
        wake::drain(reader);
        o.dispatch(reader.as_fd()).unwrap();
    }
}
pub(super) fn job(
    c: &mut Control,
    source: SourceSpec,
    capacity: usize,
    paused: bool,
) -> (liteplayer_audio::PcmConsumer, Arc<Signals>) {
    let current = c.sessions.current().unwrap();
    let s = Arc::new(Signals::new(
        current.generation(),
        current.media_epoch(),
        c.ingress.wake.clone(),
    ));
    let token = current.token();
    if paused {
        s.gate.request(true).unwrap();
    }
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let (p, consumer) = PcmRingBuffer::new(format, capacity).unwrap().split();
    c.active = Some(s.clone());
    c.token = Some(token.clone());
    c.execution = ExecutionState::Running;
    c.desired_pause = false;
    c.output_active = true;
    c.worker
        .start(Job {
            prepared: false,
            source,
            producer: p,
            token,
            signals: s.clone(),
        })
        .unwrap();
    c.sessions_started += 1;
    (consumer, s)
}
pub(super) fn bind(
    c: &mut Control,
    o: &liteplayer_pipewire::PipeWireOutput<'_>,
    s: &Arc<Signals>,
    closed: &Rc<Cell<bool>>,
) {
    c.output_epoch = Some(o.epoch());
    c.outputs += 1;
    c.sessions
        .construct(
            |_| {
                Ok(Lease {
                    output_closed: closed.clone(),
                    signals: s.clone(),
                })
            },
            c.now(),
        )
        .unwrap();
    c.sessions.bind_output(s.generation, o.epoch()).unwrap();
    c.apply(PlaybackCommand::Play).unwrap();
}
fn complete(
    c: &mut Control,
    o: &mut liteplayer_pipewire::PipeWireOutput<'_>,
    id: TerminalIdentity,
) {
    drive(o, &c.reader, |s| matches!(s, TerminalState::Completed(_)));
    let TerminalState::Completed(d) = o.terminal_state() else {
        unreachable!()
    };
    assert_eq!(d.stream_epoch, id.native_epoch.get());
    assert_eq!(d.batch, id.batch.get());
    let mut wrong = id;
    wrong.batch = std::num::NonZeroU64::new(id.batch.get() + 1).unwrap();
    assert!(
        c.sessions
            .terminal(wrong, MediaPosition::ZERO, c.now())
            .unwrap()
            .is_none()
    );
    assert!(
        c.sessions
            .terminal(id, MediaPosition::ZERO, c.now())
            .unwrap()
            .is_some()
    );
    assert!(
        c.sessions
            .terminal(id, MediaPosition::ZERO, c.now())
            .unwrap()
            .is_none()
    );
    assert_eq!(o.stats().matched_drains, 1);
}
fn replacement(c: &mut Control, native: &mut PipeWireRuntime, old: TerminalIdentity) {
    assert!(matches!(
        c.pending.take(),
        Some(SourceSpec::Synthetic { frames: 1024 })
    ));
    let (consumer, s) = job(c, SourceSpec::Synthetic { frames: 1024 }, 8192, false);
    wait_worker(c, &s, |s| s.done.load(Ordering::Acquire));
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let mut o = native
        .output(OutputConfig::new(format).unwrap(), consumer)
        .unwrap();
    let closed = Rc::new(Cell::new(false));
    bind(c, &o, &s, &closed);
    o.start_batch(BatchSpec::MediaFrames {
        media_frames: 1024,
        max_output_frames: 8192,
    })
    .unwrap();
    assert_ne!(s.generation, old.generation);
    assert_ne!(o.epoch(), old.native_epoch);
    assert!(
        c.sessions
            .terminal(old, MediaPosition::ZERO, c.now())
            .unwrap()
            .is_none()
    );
    drive(&mut o, &c.reader, |s| matches!(s, TerminalState::Ready(_)));
    c.commit_ready(&mut o).unwrap();
    let id = c.sessions.current().unwrap().terminal_identity().unwrap();
    complete(c, &mut o, id);
    o.close();
    drop(o);
    closed.set(true);
    c.sessions.quiesce_retired().unwrap();
}
fn scenario(
    c: &mut Control,
    h: &PlaybackHandle,
    native: &mut PipeWireRuntime,
    mode: &str,
    aac: bool,
    iteration: u64,
) {
    c.pending = None;
    c.failure = None;
    c.apply(PlaybackCommand::Open {
        source: SourceId::new(iteration + 1),
    })
    .unwrap();
    // AE2.12 honors the AAC final packet duration before resampling: the
    // 3s fixture has144000 playable canonical frames, excluding decoder padding.
    let frames = if aac { 144000 } else { 4096 };
    let source = if aac {
        SourceSpec::Local(
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../tests/artifacts/audio_engine_v2/ae2.10-resource/local44.m4a"),
        )
    } else {
        SourceSpec::Synthetic { frames }
    };
    // Oversized bounded test ring holds the complete existing AAC fixture. This
    // establishes exact seal/tail barriers without sleeps; production8192 unchanged.
    let (consumer, s) = job(
        c,
        source,
        if aac { 262144 } else { 8192 },
        mode == "before_seal",
    );
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let mut o = native
        .output(OutputConfig::new(format).unwrap(), consumer)
        .unwrap();
    let closed = Rc::new(Cell::new(false));
    bind(c, &o, &s, &closed);
    diag::expect_sequence(false);
    diag::expect_pattern(if aac { None } else { Some(s.generation.get()) });
    o.start_batch(BatchSpec::MediaFrames {
        media_frames: frames,
        max_output_frames: frames * 4,
    })
    .unwrap();
    let epoch = o.epoch();
    let media_epoch = s.epoch;
    if mode == "before_seal" {
        command(c, h, RuntimeCommand::Pause).unwrap();
        o.pause().unwrap();
        c.output_active = false;
        wait_worker(c, &s, |s| s.gate.paused());
        c.converge(&mut o, &s).unwrap();
        assert_eq!(c.execution, ExecutionState::Paused);
        assert!(!s.done.load(Ordering::Acquire));
        assert_eq!(s.terminal_trace[6].load(Ordering::Acquire), 0);
        c.commit_ready(&mut o).unwrap();
        assert_eq!(o.terminal_state(), TerminalState::Open);
        command(c, h, RuntimeCommand::Resume).unwrap();
    }
    // Resume media while keeping native callbacks behind the owner barrier.
    wait_worker(c, &s, |s| s.done.load(Ordering::Acquire));
    c.terminal().unwrap();
    assert!(c.report.sealed);
    assert_eq!(c.report.produced_frames, frames);
    assert_eq!(o.queued_frames() as u64, frames);
    let sealed_tail = o.queued_frames();
    if mode == "sealed_tail" {
        command(c, h, RuntimeCommand::Pause).unwrap();
        c.converge(&mut o, &s).unwrap();
        c.commit_ready(&mut o).unwrap();
        assert_eq!(o.terminal_state(), TerminalState::Open);
        o.settle_for_diagnostics().unwrap();
        assert_eq!(o.queued_frames(), sealed_tail);
        assert_eq!(o.stats().matched_drains, 0);
        command(c, h, RuntimeCommand::Resume).unwrap();
    }
    c.converge(&mut o, &s).unwrap();
    drive(&mut o, &c.reader, |s| matches!(s, TerminalState::Ready(_)));
    let ready_ns = s.terminal_trace_time();
    let ready = o.terminal_state();
    assert_eq!(o.queued_frames(), 0);
    assert_eq!(o.stats().accepted_media_frames, frames);
    assert_eq!(
        diag::snapshot().pcm_hash,
        s.facts().pcm_hash,
        "entire tail survives"
    );
    if mode == "pause_first" || mode == "before_seal" || mode == "sealed_tail" {
        for _ in 0..3 {
            command(c, h, RuntimeCommand::Pause).unwrap();
            c.converge(&mut o, &s).unwrap();
        }
        c.commit_ready(&mut o).unwrap();
        o.settle_for_diagnostics().unwrap();
        assert_eq!(o.terminal_state(), ready);
        assert_eq!(c.execution, ExecutionState::Paused);
        assert!(c.sessions.current().unwrap().terminal_identity().is_none());
        command(c, h, RuntimeCommand::Resume).unwrap();
        c.converge(&mut o, &s).unwrap();
    }
    // Simulate enqueue AFTER this turn's pumping but BEFORE commit. Apply time,
    // not caller enqueue time, determines the semantic outcome.
    let queued = if mode == "commit_first" || mode == "drained_first" {
        Some(h.try_command(RuntimeCommand::Pause).unwrap())
    } else {
        None
    };
    c.commit_ready(&mut o).unwrap();
    let commit_ns = s.terminal_trace_time();
    let id = c.sessions.current().unwrap().terminal_identity().unwrap();
    assert_eq!(id.generation, s.generation);
    assert_eq!(id.native_epoch, epoch);
    assert_eq!(s.epoch, media_epoch);
    assert!(matches!(o.terminal_state(), TerminalState::Committed(_)));
    let stats = o.stats();
    let gate = s.gate.word();
    if mode == "drained_first" {
        complete(c, &mut o, id);
        c.pumping().unwrap();
        assert_eq!(
            queued.unwrap().wait().unwrap_err(),
            RuntimeError::InvalidPlaybackState
        );
    } else if mode == "stop" || mode == "replacement" || mode == "shutdown" {
        let cmd = match mode {
            "stop" => RuntimeCommand::Stop,
            "replacement" => RuntimeCommand::Open(SourceSpec::Synthetic { frames: 1024 }),
            _ => RuntimeCommand::Shutdown,
        };
        command(c, h, cmd).unwrap();
        assert_eq!(
            o.stats().matched_drains,
            0,
            "no drain wait before cancellation"
        );
        assert!(s.generation == id.generation && c.token.as_ref().unwrap().checkpoint().is_err());
        assert!(
            c.sessions
                .terminal(id, MediaPosition::ZERO, c.now())
                .unwrap()
                .is_none()
        );
        assert_eq!(
            c.sessions
                .construct(|_| panic!("replacement barrier bypass"), c.now()),
            Err(liteplayer_engine::SessionError::ReplacementBarrier)
        );
    } else {
        if let Some(receipt) = queued {
            c.pumping().unwrap();
            assert_eq!(
                receipt.wait().unwrap_err(),
                RuntimeError::TerminalCompletionCommitted
            );
        }
        for _ in 0..3 {
            assert_eq!(
                command(c, h, RuntimeCommand::Pause).unwrap_err(),
                RuntimeError::TerminalCompletionCommitted
            );
            assert_eq!(
                command(c, h, RuntimeCommand::Resume).unwrap_err(),
                RuntimeError::InvalidPlaybackState
            );
        }
        assert_eq!(o.stats(), stats);
        assert_eq!(s.gate.word(), gate);
        assert!(!c.desired_pause && c.output_active && c.failure.is_none());
        assert_eq!(c.sessions.player().state(), PlaybackState::Playing);
        assert!(matches!(o.terminal_state(), TerminalState::Committed(_)));
        complete(c, &mut o, id);
    }
    let final_ns = s.terminal_trace_time();
    let matched = o.stats().matched_drains;
    let eof = s
        .terminal_trace
        .each_ref()
        .map(|v| v.load(Ordering::Acquire));
    if aac {
        assert_eq!([eof[0], eof[2], eof[4], eof[6]], [1, 2, 3, 4]);
        assert!(eof[1] <= eof[3] && eof[3] <= eof[5] && eof[5] <= eof[7] && eof[7] <= ready_ns);
    }
    assert_eq!(o.epoch(), epoch);
    o.close();
    drop(o);
    closed.set(true);
    c.output_epoch = None;
    c.output_active = false;
    c.sessions.quiesce_retired().unwrap();
    if mode == "replacement" {
        replacement(c, native, id);
    }
    if mode == "shutdown" {
        c.sessions.finish_shutdown(|| Ok(())).unwrap();
    }
    let d = diag::snapshot();
    assert_eq!(d.owners, [1, 1, 1, 1, 0, 0, 0]);
    assert_eq!(d.callback[0], 0);
    assert_eq!(d.callback[1], 0);
    println!(
        "AE210R2_RESOURCE {{\"mode\":\"{mode}\",\"aac\":{aac},\"iteration\":{iteration},\"fd\":{},\"threads\":{},\"rust_live\":{}}}",
        std::fs::read_dir("/proc/self/fd").unwrap().count(),
        std::fs::read_dir("/proc/self/task").unwrap().count(),
        d.rust_live_bytes
    );
    println!(
        "AE210R2_LIFECYCLE {{\"mode\":\"{mode}\",\"aac\":{aac},\"iteration\":{iteration},\"generation\":{},\"media_epoch\":{},\"native_epoch\":{},\"batch\":{},\"frames\":{frames},\"pcm_hash\":{},\"sealed_tail_frames\":{sealed_tail},\"eof_trace_order_ns\":{eof:?},\"tail_ready_ns\":{ready_ns},\"commit_ns\":{commit_ns},\"finish_or_cancel_ns\":{final_ns},\"matched_drains\":{matched},\"postcommit_pause_mutations\":0,\"same_identity\":true,\"native_owners_after_output\":{:?},\"rust_live\":{}}}",
        id.generation.get(),
        media_epoch.get(),
        epoch.get(),
        id.batch.get(),
        s.facts().pcm_hash,
        d.owners,
        d.rust_live_bytes
    );
    c.active = None;
    c.token = None;
    c.pending = None;
    c.execution = ExecutionState::Inactive;
}
#[test]
#[ignore = "live finite lifecycle harness; actual Control and AAC worker; no product EOF"]
fn native_terminal_commitment_lifecycle() {
    std::thread::Builder::new().name("liteplayer-control".into()).spawn(|| {
        let fd0=std::fs::read_dir("/proc/self/fd").unwrap().count();
        let th0=std::fs::read_dir("/proc/self/task").unwrap().count();
        let (mut c,h)=make_control();let mut native=PipeWireRuntime::new().unwrap();
        println!("AE210R2_LIFECYCLE_START pid={}",std::process::id());
        for mode in ["pause_first","commit_first","drained_first","stop","replacement","shutdown"] {
            for i in 0..100 {
                // Shutdown is final for a controller; use a fresh logical owner
                // without creating an additional worker concurrently.
                scenario(&mut c,&h,&mut native,mode,false,i);
                if mode=="shutdown" {c.sessions=SessionController::new();}
            }
        }
        for mode in ["before_seal","sealed_tail","pause_first","commit_first","stop","replacement","shutdown"] {
            scenario(&mut c,&h,&mut native,mode,true,0);
        }
        native.prepare_shutdown();c.worker.close().unwrap();native.close();drop(native);drop(h);drop(c);
        assert_eq!(diag::snapshot().owners,[0;7]);
        assert_eq!(std::fs::read_dir("/proc/self/fd").unwrap().count(),fd0);
        assert_eq!(std::fs::read_dir("/proc/self/task").unwrap().count(),th0);
        println!("AE210R2_LIFECYCLE_FINAL synthetic=600 aac=7 fd_restored=true threads_restored=true owners=0 callback_alloc=0 graph_client_name=LitePlayer-AE27A");
    }).unwrap().join().unwrap();
}
