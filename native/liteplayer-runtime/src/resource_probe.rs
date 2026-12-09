//! One runtime-selectable, constant-space diagnostic harness. No product policy.
#![forbid(unsafe_code)]
use crate::*;
use liteplayer_audio::PcmRingBuffer;
use liteplayer_core::{
    DurationKnowledge, MediaPosition, MediaTimelineEpoch, PcmChannelLayout, PcmFormat,
};
use liteplayer_engine::{CancellationReason, CancellationToken, MonotonicTime, PresentationClock};
use liteplayer_pipewire::{BatchSpec, OutputConfig, PipeWireRuntime, diagnostics as diag};
use std::{
    io::{self, Read, Write},
    os::fd::AsFd,
    time::{Duration, Instant},
};
fn pace(start: Instant) {
    let period = Duration::from_millis(1);
    if let Some(left) = period.checked_sub(start.elapsed()) {
        thread::sleep(left);
    }
}
const SCHEDULE: [u64; 11] = [
    0, 100, 500, 1000, 2000, 5000, 10000, 20000, 30000, 40000, 50000,
];
static COMMAND_BARRIER: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
static COMMANDS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
pub(crate) fn command_completed() {
    if COMMAND_BARRIER.load(Ordering::Acquire) {
        COMMANDS.fetch_add(1, Ordering::Release);
    }
}
fn cmd(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
    let before = COMMANDS.load(Ordering::Acquire);
    let snapshot = h
        .try_command(c)
        .unwrap()
        .wait_timeout(Duration::from_secs(15))
        .unwrap()
        .unwrap();
    let start = Instant::now();
    while COMMANDS.load(Ordering::Acquire) <= before {
        thread::yield_now();
        assert!(start.elapsed() < Duration::from_secs(15));
    }
    snapshot
}
fn until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
    let t = Instant::now();
    loop {
        let s = cmd(h, RuntimeCommand::Snapshot);
        if p(&s) {
            return s;
        }
        assert!(t.elapsed() < Duration::from_secs(15), "watchdog {s:?}");
    }
}
fn ack() {
    let mut b = [0];
    io::stdin().read_exact(&mut b).unwrap();
}
fn warm_io() {
    println!("RESOURCE_READY {{\"pid\":{}}}", std::process::id());
    io::stdout().flush().unwrap();
    ack();
}
fn legacy_observer() {
    // Exact suspect shape from AE2.10: String/Vec parsing of each task's stat,
    // followed by main process smaps reads. Only this branch allocates samples.
    for e in std::fs::read_dir("/proc/self/task").unwrap() {
        let p = e.unwrap().path();
        let stat = std::fs::read_to_string(p.join("stat")).unwrap();
        let fields: Vec<_> = stat
            .rsplit_once(") ")
            .unwrap()
            .1
            .split_whitespace()
            .collect();
        std::hint::black_box(fields);
        std::hint::black_box(std::fs::read_to_string(p.join("comm")).unwrap());
    }
    for _ in 0..3 {
        std::hint::black_box(std::fs::read_to_string("/proc/self/smaps_rollup").unwrap());
    }
}
fn sample_with(
    mode: &str,
    cycle: u64,
    stage: &str,
    d: Option<diag::Snapshot>,
    legacy: bool,
    mut wait: impl FnMut(),
) {
    let mem = diag::memory();
    let d = d.unwrap_or_else(diag::snapshot);
    let actual_live = diag::snapshot().rust_live_bytes;
    println!(
        "RESOURCE {{\"mode\":\"{mode}\",\"cycle\":{cycle},\"stage\":\"{stage}\",\"pid\":{},\"mallinfo2\":{:?},\"rust_live\":{},\"owners\":{:?},\"created\":{:?},\"destroyed\":{:?},\"sources\":{:?},\"callback_alloc\":{},\"callback_realloc\":{}}}",
        std::process::id(),
        mem,
        actual_live,
        d.owners,
        d.totals[0],
        d.totals[1],
        d.sources,
        d.callback[0],
        d.callback[1]
    );
    io::stdout().flush().unwrap();
    wait();
    if legacy {
        legacy_observer();
        let after = diag::memory();
        println!(
            "RESOURCE {{\"mode\":\"{mode}\",\"cycle\":{cycle},\"stage\":\"after-legacy-observer\",\"pid\":{},\"mallinfo2\":{:?},\"rust_live\":{}}}",
            std::process::id(),
            after,
            diag::snapshot().rust_live_bytes
        );
        io::stdout().flush().unwrap();
        wait();
    }
}
fn sample(mode: &str, cycle: u64, stage: &str, d: Option<diag::Snapshot>, legacy: bool) {
    sample_with(mode, cycle, stage, d, legacy, ack);
}
fn native_checkpoint(
    mode: &str,
    cycle: u64,
    max: u64,
    legacy: bool,
    out: &mut liteplayer_pipewire::PipeWireOutput<'_>,
) {
    if SCHEDULE.contains(&cycle) || cycle == max {
        sample_with(mode, cycle, "checkpoint", None, legacy, || {
            let input = std::io::stdin();
            while !diag::input_ready() {
                out.dispatch(input.as_fd()).unwrap();
            }
            ack();
        });
    }
}
fn checkpoint(mode: &str, cycle: u64, max: u64, d: Option<diag::Snapshot>, legacy: bool) {
    if SCHEDULE.contains(&cycle) || cycle == max || [100_000, 500_000, 1_000_000].contains(&cycle) {
        sample(mode, cycle, "checkpoint", d, legacy);
    }
}
fn phase(mode: &str, cycle: u64, index: usize, mem: [u64; 10]) {
    println!(
        "RESOURCE_PHASE {{\"mode\":\"{mode}\",\"cycle\":{cycle},\"phase\":{index},\"mallinfo2\":{mem:?}}}"
    );
}
fn pure(mode: &str, max: u64, legacy: bool) {
    let mut clock = PresentationClock::new();
    let epoch = MediaTimelineEpoch::FIRST;
    let pos = |n| MediaPosition::from_nanos(n).unwrap();
    let now = |n| MonotonicTime::from_nanos(n);
    clock
        .anchor_new_epoch(epoch, pos(0), now(0), DurationKnowledge::Unknown)
        .unwrap();
    clock.start(epoch, now(0), pos(100_000_000_000)).unwrap();
    let gate = crate::gate::RunGate::default();
    checkpoint(mode, 0, max, None, legacy);
    for i in 1..=max {
        if mode == "F" {
            gate.request(true).unwrap();
            gate.acknowledge(gate.word());
            assert!(gate.paused());
        }
        clock.freeze(epoch, now(i as u128)).unwrap();
        clock
            .start(epoch, now(i as u128), pos(100_000_000_000))
            .unwrap();
        if mode == "F" {
            gate.request(false).unwrap();
        }
        checkpoint(mode, i, max, None, legacy);
    }
    sample(mode, max, "released", None, legacy);
}
fn native_only(mode: &str, max: u64, legacy: bool) {
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let (_p, c) = PcmRingBuffer::new(format, RING_FRAMES).unwrap().split();
    let mut rt = PipeWireRuntime::new().unwrap();
    let mut out = rt.output(OutputConfig::new(format).unwrap(), c).unwrap();
    out.start_batch(BatchSpec::OutputFrames(u64::MAX)).unwrap();
    out.settle_for_diagnostics().unwrap();
    native_checkpoint(mode, 0, max, legacy, &mut out);
    for i in 1..=max {
        let cycle_start = Instant::now();
        let measured = SCHEDULE.contains(&i) || i == max;
        if measured {
            phase(mode, i, 0, diag::memory());
        }
        out.pause().unwrap();
        if measured {
            phase(mode, i, 1, diag::memory());
        }
        out.settle_for_diagnostics().unwrap();
        if measured {
            phase(mode, i, 2, diag::memory());
        }
        out.resume().unwrap();
        if measured {
            phase(mode, i, 3, diag::memory());
        }
        out.settle_for_diagnostics().unwrap();
        if measured {
            phase(mode, i, 4, diag::memory());
        }
        native_checkpoint(mode, i, max, legacy, &mut out);
        pace(cycle_start);
    }
    out.close();
    drop(out);
    rt.close();
    sample(mode, max, "released", None, legacy);
}
fn gate_only(mode: &str, max: u64, legacy: bool) {
    let (wake, reader) = wake::pair().unwrap();
    let mut worker = media::Worker::new(wake.clone()).unwrap();
    let signals = Arc::new(media::Signals::new(
        PlaybackGeneration::FIRST,
        MediaTimelineEpoch::FIRST,
        wake,
    ));
    let weak = Arc::downgrade(&signals);
    let token = CancellationToken::new();
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    let (p, c) = PcmRingBuffer::new(format, RING_FRAMES).unwrap().split();
    worker
        .start(media::Job {
            prepared: false,
            source: SourceSpec::Synthetic { frames: u64::MAX },
            producer: p,
            token: token.clone(),
            signals: signals.clone(),
        })
        .unwrap();
    let mut rt = PipeWireRuntime::new().unwrap();
    let mut out = rt.output(OutputConfig::new(format).unwrap(), c).unwrap();
    out.start_batch(BatchSpec::OutputFrames(u64::MAX)).unwrap();
    out.settle_for_diagnostics().unwrap();
    native_checkpoint(mode, 0, max, legacy, &mut out);
    for i in 1..=max {
        let cycle_start = Instant::now();
        signals.gate.request(true).unwrap();
        worker.wake();
        let start = Instant::now();
        while !signals.gate.paused() {
            wake::drain(&reader);
            if !signals.gate.paused() {
                out.dispatch(reader.as_fd()).unwrap();
                worker.wake();
            }
            assert!(start.elapsed() < Duration::from_secs(15));
        }
        signals.gate.request(false).unwrap();
        worker.wake();
        native_checkpoint(mode, i, max, legacy, &mut out);
        pace(cycle_start);
    }
    token.cancel(CancellationReason::Stop);
    worker.wake();
    out.close();
    drop(out);
    rt.prepare_shutdown();
    worker.close().unwrap();
    rt.close();
    drop(signals);
    assert!(weak.upgrade().is_none());
    sample(mode, max, "released", None, legacy);
}
fn reprime(mode: &str, max: u64, legacy: bool) {
    let (wake, reader) = wake::pair().unwrap();
    let mut worker = media::Worker::new(wake.clone()).unwrap();
    let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
    checkpoint(mode, 0, max, None, legacy);
    for i in 1..=max {
        let signals = Arc::new(media::Signals::new(
            PlaybackGeneration::FIRST,
            MediaTimelineEpoch::FIRST,
            wake.clone(),
        ));
        let weak = Arc::downgrade(&signals);
        let (p, c) = PcmRingBuffer::new(format, RING_FRAMES).unwrap().split();
        worker
            .start(media::Job {
                prepared: false,
                source: SourceSpec::Synthetic {
                    frames: PRIME_FRAMES as u64,
                },
                producer: p,
                token: CancellationToken::new(),
                signals: signals.clone(),
            })
            .unwrap();
        let start = Instant::now();
        while !signals.done.load(Ordering::Acquire) {
            thread::yield_now();
            assert!(start.elapsed() < Duration::from_secs(15));
        }
        assert_eq!(c.queued_frames(), PRIME_FRAMES);
        drop(c);
        drop(signals);
        while weak.upgrade().is_some() {
            thread::yield_now();
            assert!(start.elapsed() < Duration::from_secs(15));
        }
        wake::drain(&reader);
        checkpoint(mode, i, max, None, legacy);
    }
    worker.close().unwrap();
    sample(mode, max, "released", None, legacy);
}
fn full(mode: &str, max: u64, legacy: bool) {
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    cmd(
        &h,
        RuntimeCommand::Open(SourceSpec::Synthetic { frames: u64::MAX }),
    );
    until(&h, |s| {
        s.output.accepted_media_frames > 0 && s.execution == ExecutionState::Running
    });
    diag::resource_trace(mode == "D");
    checkpoint(
        mode,
        0,
        max,
        Some(cmd(&h, RuntimeCommand::Snapshot).diagnostic),
        legacy,
    );
    for i in 1..=max {
        let cycle_start = Instant::now();
        if mode == "D" {
            cmd(&h, RuntimeCommand::Pause);
            until(&h, |s| s.execution == ExecutionState::Paused);
            cmd(&h, RuntimeCommand::Resume);
            until(&h, |s| s.execution == ExecutionState::Running);
        } else {
            for _ in 0..4 {
                cmd(&h, RuntimeCommand::Snapshot);
            }
        }
        if SCHEDULE.contains(&i) || i == max {
            let d = cmd(&h, RuntimeCommand::Snapshot).diagnostic;
            checkpoint(mode, i, max, Some(d), legacy);
            if mode == "D" {
                for (j, m) in diag::resource_phases().into_iter().enumerate() {
                    phase(mode, i, j, m);
                }
            }
        }
        pace(cycle_start);
    }
    diag::resource_trace(false);
    let end = rt.shutdown().unwrap();
    sample(mode, max, "shutdown", Some(end.diagnostic), legacy);
    drop(h);
    drop(rt);
    sample(mode, max, "released", None, legacy);
}
fn receipts(max: u64, retained: bool, legacy: bool) {
    let mode = if retained {
        "RECEIPTS_RETAINED"
    } else {
        "RECEIPTS_DROPPED"
    };
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    let mut receipts = Vec::with_capacity(if retained { max as usize } else { 0 });
    checkpoint(
        mode,
        0,
        max,
        Some(cmd(&h, RuntimeCommand::Snapshot).diagnostic),
        legacy,
    );
    for i in 1..=max {
        let r = h.try_command(RuntimeCommand::Snapshot).unwrap();
        cmd(&h, RuntimeCommand::Snapshot);
        if retained {
            receipts.push(r);
        } else {
            drop(r);
        }
        checkpoint(
            mode,
            i,
            max,
            Some(cmd(&h, RuntimeCommand::Snapshot).diagnostic),
            legacy,
        );
    }
    receipts.clear();
    sample(
        mode,
        max,
        "caller-receipts-cleared",
        Some(cmd(&h, RuntimeCommand::Snapshot).diagnostic),
        legacy,
    );
    drop(receipts);
    let end = rt.shutdown().unwrap();
    sample(mode, max, "shutdown", Some(end.diagnostic), legacy);
    drop(h);
    drop(rt);
    sample(mode, max, "released", None, legacy);
}
fn receipt_only(max: u64, legacy: bool) {
    let mode = "J";
    type Reply = Result<Snapshot, RuntimeError>;
    let (tx, rx) = mpsc::sync_channel::<mpsc::SyncSender<Reply>>(1);
    let completed = Arc::new(std::sync::atomic::AtomicU64::new(0));
    let done = completed.clone();
    let worker = thread::spawn(move || {
        let mut n = 0;
        while let Ok(reply) = rx.recv() {
            reply.try_send(Err(RuntimeError::Protocol)).unwrap();
            drop(reply);
            n += 1;
            done.store(n, Ordering::Release);
        }
    });
    println!(
        "RESOURCE_RECEIPT_LAYOUT {{\"snapshot\":{},\"result\":{}}}",
        std::mem::size_of::<Snapshot>(),
        std::mem::size_of::<Reply>()
    );
    checkpoint(mode, 0, max, None, legacy);
    for i in 1..=max {
        let (reply, receipt) = mpsc::sync_channel::<Reply>(1);
        tx.send(reply).unwrap();
        assert_eq!(receipt.recv().unwrap().unwrap_err(), RuntimeError::Protocol);
        drop(receipt);
        while completed.load(Ordering::Acquire) != i {
            thread::yield_now();
        }
        checkpoint(mode, i, max, None, legacy);
    }
    drop(tx);
    worker.join().unwrap();
    sample(mode, max, "released", None, legacy);
}
/// Execute an explicitly selected diagnostic mode. All retained histories live
/// only in the external collector; target keeps fixed scalars except positive
/// caller-retained receipt control and intentionally heavy legacy observer.
pub fn run() {
    let args: Vec<_> = std::env::args().collect();
    let mode = args.get(1).map(String::as_str).unwrap_or("A");
    let max = args.get(2).map(|s| s.parse().unwrap()).unwrap_or(20000);
    let legacy = args.get(3).is_some_and(|s| s == "legacy");
    let scans = args.get(4).is_none_or(|s| s != "off");
    diag::resource_observer(if scans { 2 } else { 0 });
    COMMAND_BARRIER.store(true, Ordering::Release);
    warm_io();
    match mode {
        "A" | "D" => full(mode, max, legacy),
        "B" => gate_only(mode, max, legacy),
        "C" => native_only(mode, max, legacy),
        "E" | "F" => pure(mode, max, legacy),
        "G" => reprime(mode, max, legacy),
        "J" => receipt_only(max, legacy),
        "RECEIPTS_RETAINED" => receipts(max, true, legacy),
        "RECEIPTS_DROPPED" => receipts(max, false, legacy),
        _ => panic!("unknown mode"),
    };
    if args.get(5).is_some_and(|s| s == "trim") {
        sample(mode, max, "before-trim", None, false);
        diag::trim_diagnostic();
        sample(mode, max, "after-trim", None, false);
    }
    if let Some(path) = args.get(6) {
        let path = std::ffi::CString::new(path.as_bytes()).unwrap();
        assert_eq!(diag::malloc_info_diagnostic(&path), 0);
    }
    println!("RESOURCE_FINAL {{\"success\":true,\"mode\":\"{mode}\",\"cycles\":{max}}}");
}
