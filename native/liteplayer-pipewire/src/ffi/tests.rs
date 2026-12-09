#![forbid(unsafe_code)]
use super::*;
use liteplayer_audio::PcmRingBuffer;
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
mod handoff;
thread_local! {
    static LIVE:Cell<[i64;7]>=const {Cell::new([0;7])};
    static TOTAL:Cell<[[u64;7];2]>=const {Cell::new([[0;7];2])};
    static FAULT:Cell<u8>=const {Cell::new(0)};
}
pub(super) fn count(index: usize, delta: i64) {
    TOTAL.with(|c| {
        let mut n = c.get();
        n[if delta > 0 { 0 } else { 1 }][index] += 1;
        c.set(n);
    });
    LIVE.with(|c| {
        let mut v = c.get();
        v[index] += delta;
        c.set(v);
    });
}
pub(super) fn fault(step: u8) -> bool {
    FAULT.with(|v| v.get() == step)
}
fn live() -> [i64; 7] {
    LIVE.with(Cell::get)
}
fn memory_checkpoint(cycle: usize) {
    let s = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
    let f = |key: &str| {
        s.lines()
            .find_map(|l| l.strip_prefix(key))
            .unwrap()
            .split_whitespace()
            .next()
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    println!(
        "AE27R_MEMORY {{\"cycle\":{cycle},\"rss\":{},\"pss\":{},\"private_clean\":{},\"private_dirty\":{},\"anonymous\":{},\"swap\":{}}}",
        f("Rss:"),
        f("Pss:"),
        f("Private_Clean:"),
        f("Private_Dirty:"),
        f("Anonymous:"),
        f("Swap:")
    );
}
fn rss_kib() -> u64 {
    let text = std::fs::read_to_string("/proc/self/status").unwrap();
    text.lines()
        .find_map(|s| s.strip_prefix("VmRSS:"))
        .unwrap()
        .split_whitespace()
        .next()
        .unwrap()
        .parse()
        .unwrap()
}
fn format() -> PcmFormat {
    PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap()
}
fn consumer(media: usize) -> (PcmConsumer, Vec<f32>) {
    let (mut p, c) = PcmRingBuffer::new(format(), 4096).unwrap().split();
    let mut block = PcmBlock::with_capacity(format(), 4096).unwrap();
    block.resize_frames(media).unwrap();
    for (i, lr) in block
        .samples_mut()
        .as_chunks_mut::<2>()
        .0
        .iter_mut()
        .enumerate()
    {
        lr[0] = (i + 1) as f32 / 8192.;
        lr[1] = -lr[0];
    }
    let expected = block.samples().to_vec();
    assert_eq!(p.write_block_from(&block, 0).unwrap().written_frames, media);
    (c, expected)
}
#[test]
fn bounds_reject_bad_capacities_and_handle_variable_demand() {
    for bytes in [0, 1, 7, 9, usize::MAX, usize::MAX - 7] {
        assert!(bounds::region(bytes, 512, 512).is_err());
    }
    for cap in [1, 3, 127, 511, 512, 1024, 4096] {
        for req in [0, 1, 17, 512, u64::MAX] {
            let (f, b) = bounds::region(cap * 8, req, 31).unwrap();
            assert!(f <= cap && f <= 31);
            assert_eq!(b, f * 8);
        }
    }
}
#[test]
fn queue_failure_and_overflow_do_not_change_acceptance() {
    let fill = OutputFill {
        requested_frames: 10,
        media_frames: 3,
        silent_frames: 7,
    };
    let mut stats = OutputStats::default();
    assert_eq!(
        record_accept(&mut stats, fill, Err(OutputError::QueueBuffer(-5))),
        Err(OutputError::QueueBuffer(-5))
    );
    assert_eq!(stats, OutputStats::default());
    stats.accepted_application_frames = u64::MAX;
    let before = stats;
    assert_eq!(
        record_accept(&mut stats, fill, Ok(())),
        Err(OutputError::FrameOverflow)
    );
    assert_eq!(stats, before);
}
#[test]
fn finite_budgets_do_not_infer_eof_from_empty_ring() {
    assert!(BatchSpec::OutputFrames(0).validate().is_err());
    let spec = BatchSpec::MediaFrames {
        media_frames: 10,
        max_output_frames: 20,
    };
    assert_eq!(spec.remaining(5, 0), Ok(10));
    assert_eq!(
        spec.remaining(20, 0),
        Err(OutputError::OutputBudgetExhausted)
    );
    assert_eq!(spec.remaining(20, 10), Ok(0));
}
#[test]
fn unsupported_and_mismatched_formats_are_typed() {
    assert!(
        crate::OutputConfig::new(PcmFormat::new(44100, PcmChannelLayout::Stereo).unwrap()).is_err()
    );
    assert!(
        crate::OutputConfig::new(PcmFormat::new(48000, PcmChannelLayout::Mono).unwrap()).is_err()
    );
}
#[test]
fn checked_queue_success_matches_output_fill_and_whole_frame_bytes() {
    let fill = OutputFill {
        requested_frames: 7,
        media_frames: 3,
        silent_frames: 4,
    };
    let mut stats = OutputStats::default();
    record_accept(&mut stats, fill, Ok(())).unwrap();
    assert_eq!(stats.accepted_application_frames, 7);
    assert_eq!(stats.accepted_media_frames, 3);
    assert_eq!(stats.accepted_silent_frames, 4);
    assert_eq!(bounds::region(4096, 7, 100), Ok((7, 56)));
}
#[test]
#[ignore = "requires the certified live PipeWire desktop session"]
fn native_output_certification() {
    let start_fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let start_threads = std::fs::read_dir("/proc/self/task").unwrap().count();
    let runtime = RuntimeOwner::new().unwrap();
    let baseline = [1, 1, 1, 1, 0, 0, 0];
    let mut peak_fd = start_fd;
    let mut peak_threads = start_threads;
    for (name, media, frames) in [
        ("silence", 0, 512),
        ("media", 1024, 1024),
        ("underrun", 17, 512),
    ] {
        let (c, expected) = consumer(media);
        audit::expect(expected);
        let mut owner = Owner::new(&runtime, c).unwrap();
        peak_fd = peak_fd.max(std::fs::read_dir("/proc/self/fd").unwrap().count());
        peak_threads = peak_threads.max(std::fs::read_dir("/proc/self/task").unwrap().count());
        let r = owner
            .run(
                BatchSpec::OutputFrames(frames),
                Some(Duration::from_secs(5)),
            )
            .unwrap();
        assert_eq!(r.stats.accepted_application_frames, frames);
        assert_eq!(r.stats.accepted_media_frames, media as u64);
        assert_eq!(r.stats.accepted_silent_frames, frames - media as u64);
        assert_eq!(
            r.stats.requested_frames,
            r.stats.media_frames_filled + r.stats.silent_frames_filled
        );
        assert_eq!(r.drain.sealed_watermark, r.drain.terminal_watermark);
        assert_eq!(audit::observed(), (media * 2, 0));
        println!(
            "AE27A_RUN {{\"name\":\"{name}\",\"callbacks\":{},\"requested\":{},\"media\":{},\"silence\":{},\"accepted\":{},\"drained\":true,\"errors\":{}}}",
            r.stats.process_callbacks,
            r.stats.requested_frames,
            r.stats.accepted_media_frames,
            r.stats.accepted_silent_frames,
            r.stats.accepted_application_frames,
            r.stats.native_errors
        );
        // Diagnostic owner path, after the process callbacks have returned.
        match owner.diagnostic_timing_snapshot() {
            Ok(snapshot) => {
                assert_eq!(snapshot.accepted_frames, frames);
                assert_eq!(snapshot.epoch.get(), r.drain.stream_epoch);
                assert_eq!(snapshot.state, crate::NativeTimingState::Streaming);
                println!(
                    "AE27B_DIAGNOSTIC {{\"name\":\"{name}\",\"epoch\":{},\"accepted\":{},\"ticks\":{},\"rate_num\":{},\"rate_denom\":{},\"delay\":{},\"queued\":{},\"buffered\":{},\"clock_connected\":false}}",
                    snapshot.epoch.get(),
                    snapshot.accepted_frames,
                    snapshot.ticks,
                    snapshot.rate_num,
                    snapshot.rate_denom,
                    snapshot.delay,
                    snapshot.queued,
                    snapshot.buffered
                );
            }
            Err(OutputError::NativeTimingUnavailable(code)) => {
                println!(
                    "AE27B_DIAGNOSTIC {{\"name\":\"{name}\",\"api_rc\":{code},\"clock_connected\":false}}"
                );
            }
            other => panic!("unexpected timing result: {other:?}"),
        }
        owner.close();
        assert_eq!(owner.diagnostic_timing_snapshot(), Err(OutputError::Closed));
        drop(owner);
        assert_eq!(live(), baseline);
    }
    let mut rss = Vec::with_capacity(13);
    rss.push(rss_kib());
    // Public API forbids overlapping output loans; verify nested-run guard independently.
    {
        let (c, _) = consumer(0);
        let mut owner = Owner::new(&runtime, c).unwrap();
        runtime.running.set(true);
        assert_eq!(
            owner.run(BatchSpec::OutputFrames(32), None),
            Err(OutputError::InvalidState)
        );
        runtime.running.set(false);
    }
    assert_eq!(live(), baseline);
    let (c, _) = consumer(0);
    let mut repeated = Owner::new(&runtime, c).unwrap();
    for i in 1..=1200 {
        let r = repeated
            .run(BatchSpec::OutputFrames(32), Some(Duration::from_secs(5)))
            .unwrap();
        assert_eq!(r.drain.batch, i);
        assert_eq!(r.drain.terminal_watermark, i * 32);
        assert_eq!(r.drain.terminal_delta, 32);
    }
    let batches = repeated.stats();
    drop(repeated);
    assert_eq!(live(), baseline);
    for cycle in 0..1200 {
        let (c, _) = consumer(0);
        let mut owner = Owner::new(&runtime, c).unwrap();
        owner
            .run(BatchSpec::OutputFrames(32), Some(Duration::from_secs(5)))
            .unwrap();
        owner.close();
        owner.close();
        drop(owner);
        assert_eq!(live(), baseline);
        if cycle % 100 == 99 {
            rss.push(rss_kib());
            memory_checkpoint(cycle + 1);
        }
    }
    for step in 4..=6 {
        FAULT.with(|v| v.set(step));
        let (c, _) = consumer(0);
        assert!(Owner::new(&runtime, c).is_err());
        FAULT.with(|v| v.set(0));
        assert_eq!(live(), baseline);
    }
    let warm = &rss[2..];
    assert!(
        warm.iter().max().unwrap() - warm.iter().min().unwrap() <= 32,
        "post-warm native-session RSS did not plateau"
    );
    drop(runtime);
    memory_checkpoint(1201);
    assert_eq!(live(), [0; 7]);
    for step in 1..=3 {
        FAULT.with(|v| v.set(step));
        assert!(RuntimeOwner::new().is_err());
        FAULT.with(|v| v.set(0));
        assert_eq!(live(), [0; 7]);
    }
    let totals = TOTAL.with(Cell::get);
    assert_eq!(totals[0], totals[1]);
    println!(
        "AE27A_OBJECTS {{\"created\":{:?},\"destroyed\":{:?}}}",
        totals[0], totals[1]
    );
    let a = audit::snapshot();
    assert_eq!(a[0], 0);
    assert_eq!(a[1], 0);
    let fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let threads = std::fs::read_dir("/proc/self/task").unwrap().count();
    assert_eq!(fd, start_fd);
    assert_eq!(threads, start_threads);

    println!(
        "AE27A_RESOURCES {{\"fd_peak\":{peak_fd},\"threads_peak\":{peak_threads},\"rss_warm_samples_kib\":{rss:?}}}"
    );
    println!(
        "AE27A_STRESS {{\"runtime_creations\":1,\"lifecycle_cycles\":1200,\"same_stream_drains\":1200,\"callbacks\":{},\"allocations\":{},\"reallocations\":{},\"max_callback_ns\":{},\"fd_before\":{start_fd},\"fd_after\":{fd},\"threads_before\":{start_threads},\"threads_after\":{threads},\"live_native_owners\":0,\"errors\":{},\"construction_failure_cases\":6}}",
        a[2], a[0], a[1], a[3], batches.native_errors
    );
}

// Deterministic test-owner yield, not a production cancellation polling path.
// Every callback shares the owner main loop. Quitting yields to explicit close,
// which detaches hooks/stream/sources before freeing callback consumer/context.
thread_local! {
    static CANCEL_POINT: Cell<u8> = const { Cell::new(0) };
    static CANCELLED: Cell<bool> = const { Cell::new(false) };
}
pub(super) fn cancelled() -> bool {
    CANCELLED.with(Cell::get)
}
pub(super) fn cancel_checkpoint(ctx: &Callback<'_>, point: u8) -> bool {
    if CANCEL_POINT.with(Cell::get) == point {
        CANCELLED.with(|v| v.set(true));
        ctx.quit();
        true
    } else {
        false
    }
}
#[test]
#[ignore = "requires live PipeWire; deterministic cancellation/drop certification"]
fn native_cancellation_certification() {
    let fd0 = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let th0 = std::fs::read_dir("/proc/self/task").unwrap().count();
    let mut runtime = crate::PipeWireRuntime::new().unwrap();
    let baseline = [1, 1, 1, 1, 0, 0, 0];
    let mut callbacks = 0;
    let mut accepted = 0;
    let mut warm = Vec::new();
    let anon = || {
        let s = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
        s.lines()
            .find_map(|l| l.strip_prefix("Anonymous:"))
            .unwrap()
            .split_whitespace()
            .next()
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    // Source-specific nonzero/asymmetric bit pattern is audited inside real process.
    // 1000 sequential outputs satisfy both native replacement and warm-memory gates.
    for cycle in 0..1000 {
        let point = if cycle < 3 { cycle as u8 + 1 } else { 1 };
        let (mut producer, c) = PcmRingBuffer::new(format(), 4096).unwrap().split();
        let mut block = PcmBlock::with_capacity(format(), 4096).unwrap();
        block.resize_frames(4096).unwrap();
        for (i, lr) in block
            .samples_mut()
            .as_chunks_mut::<2>()
            .0
            .iter_mut()
            .enumerate()
        {
            lr[0] = (cycle + 1) as f32 / 1048576.0 + (i % 17) as f32 / 33554432.0;
            lr[1] = -lr[0] * 0.5;
        }
        producer.write_block_from(&block, 0).unwrap();
        audit::expect(block.samples().to_vec());
        CANCELLED.with(|v| v.set(false));
        CANCEL_POINT.with(|v| v.set(point));
        let mut owner = Owner::new(&runtime.owner, c).unwrap();
        // Point1: partially accepted with residual ring; point2: sealed awaiting
        // drain action; point3: actual successful flush, pending drained callback.
        let spec = BatchSpec::OutputFrames(if point == 1 { 8192 } else { 32 });
        assert_eq!(
            owner.run(spec, Some(Duration::from_secs(5))),
            Err(OutputError::UnmatchedDrain)
        );
        assert!(cancelled());
        let stats = owner.stats();
        assert!(stats.accepted_media_frames > 0);
        assert_eq!(stats.native_errors, 0);
        assert_eq!(stats.matched_drains, 0);
        assert_eq!(
            audit::observed(),
            (stats.accepted_media_frames as usize * 2, 0)
        );
        assert!(producer.queued_frames() > 0);
        let s = owner.callback.state.borrow();
        let b = s.batch.unwrap();
        assert_eq!(b.flush_ok, point == 3);
        assert!(s.result.is_none());
        drop(s);
        callbacks += stats.process_callbacks;
        accepted += stats.accepted_media_frames;
        owner.close();
        owner.close();
        assert_eq!(owner.stats(), stats);
        drop(owner);
        drop(producer);
        drop(block);
        assert_eq!(live(), baseline);
        if cycle % 100 == 99 {
            memory_checkpoint(cycle + 1);
            warm.push(anon());
        }
        CANCEL_POINT.with(|v| v.set(0));
        CANCELLED.with(|v| v.set(false));
    }
    let warm = &warm[1..];
    let span = warm.iter().max().unwrap() - warm.iter().min().unwrap();
    assert!(
        span <= 32,
        "native cancellation memory warm-band regression: {span}KiB"
    );
    // Actual existing safe public output close API, before first media, no drain.
    // Private harness above exercises the pending native call yield with no new unsafe.
    for media in [0, 4096] {
        let (consumer, _) = consumer(media);
        let mut output = runtime
            .output(crate::OutputConfig::new(format()).unwrap(), consumer)
            .unwrap();
        output.close();
        output.close();
        assert_eq!(output.state(), BackendState::Closed);
        assert_eq!(output.stats().process_callbacks, 0);
        drop(output);
        assert_eq!(live(), baseline);
    }
    for step in 4..=6 {
        FAULT.with(|v| v.set(step));
        let (consumer, _) = consumer(0);
        assert!(
            runtime
                .output(crate::OutputConfig::new(format()).unwrap(), consumer)
                .is_err()
        );
        FAULT.with(|v| v.set(0));
        assert_eq!(live(), baseline);
    }
    runtime.close();
    runtime.close();
    drop(runtime);
    assert_eq!(live(), [0; 7]);
    let fd1 = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let th1 = std::fs::read_dir("/proc/self/task").unwrap().count();
    assert_eq!(fd0, fd1);
    assert_eq!(th0, th1);
    let totals = TOTAL.with(Cell::get);
    assert_eq!(totals[0], totals[1]);
    let a = audit::snapshot();
    assert_eq!(a[0], 0);
    assert_eq!(a[1], 0);
    println!(
        "AE28_PW {{\"runtime_contexts\":1,\"outputs\":1002,\"cancelled_active_outputs\":1000,\"before_first_media_closes\":2,\"partial_output_faults\":3,\"callbacks\":{callbacks},\"accepted_frames\":{accepted},\"normal_cancel_flushes\":0,\"cancelled_pending_flushes\":1,\"matched_drains\":0,\"stale_pcm\":0,\"stale_submissions\":0,\"fd_before\":{fd0},\"fd_after\":{fd1},\"threads_before\":{th0},\"threads_after\":{th1},\"anonymous_warm_span_kib\":{span},\"owners_created\":{:?},\"owners_destroyed\":{:?},\"callback_allocations\":{},\"callback_reallocations\":{},\"native_errors\":0}}",
        totals[0], totals[1], a[0], a[1]
    );
}

#[test]
#[ignore = "live SDK owner-lease regression, including dispatch gaps"]
fn native_loop_owner_certification() {
    use std::os::{fd::AsFd, unix::net::UnixDatagram};
    let fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
    let threads = std::fs::read_dir("/proc/self/task").unwrap().count();
    let mut rt = RuntimeOwner::new().unwrap();
    let (sender, reader) = UnixDatagram::pair().unwrap();
    for cycle in 0..64 {
        rt.verify_owner().unwrap();
        sender.send(&[1]).unwrap();
        rt.dispatch(reader.as_fd()).unwrap();
        let mut b = [0];
        reader.recv(&mut b).unwrap();
        rt.verify_owner().unwrap();
        if cycle % 16 == 0 {
            let (consumer, _) = consumer(0);
            let mut output = Owner::new(&rt, consumer).unwrap();
            output
                .run(BatchSpec::OutputFrames(32), Some(Duration::from_secs(5)))
                .unwrap();
            drop(output);
            rt.verify_owner().unwrap();
        }
    }
    drop(sender);
    drop(reader);
    drop(rt);
    assert_eq!(std::fs::read_dir("/proc/self/fd").unwrap().count(), fd);
    assert_eq!(
        std::fs::read_dir("/proc/self/task").unwrap().count(),
        threads
    );
    println!(
        "AE29_LOOP_OWNER foreign_checks=132 foreign_owner_acceptances=0 dispatch_gaps=64 nested_main_loop_runs=4 fd_restored=true threads_restored=true"
    );
}

#[test]
#[ignore = "live terminal drain exclusion for non-destructive pause"]
fn native_pause_pending_drain_is_explicitly_rejected() {
    let mut rt = crate::PipeWireRuntime::new().unwrap();
    let (c, _) = consumer(1024);
    let mut output = rt
        .output(crate::OutputConfig::new(format()).unwrap(), c)
        .unwrap();
    // Stop blocking run immediately after actual flush(true), before owner can
    // deliver terminal drained. No native deactivate is attempted in this phase.
    CANCEL_POINT.with(|v| v.set(3));
    CANCELLED.with(|v| v.set(false));
    assert_eq!(
        output.run_batch_with_test_deadline(
            BatchSpec::MediaFrames {
                media_frames: 1024,
                max_output_frames: 8192
            },
            Duration::from_secs(10)
        ),
        Err(OutputError::UnmatchedDrain)
    );
    let epoch = output.epoch();
    let before = output.stats();
    assert_eq!(output.state(), BackendState::Draining);
    assert_eq!(
        output.pause(),
        Err(OutputError::TerminalCompletionCommitted)
    );
    assert_eq!(output.state(), BackendState::Draining);
    assert_eq!(output.epoch(), epoch);
    assert_eq!(output.stats(), before);
    output.close();
    drop(output);
    CANCEL_POINT.with(|v| v.set(0));
    CANCELLED.with(|v| v.set(false));
    rt.close();
    assert_eq!(live(), [0; 7]);
    println!(
        "AE210_TERMINAL real_flush=true outstanding=true pause_rejected=true drain_state_mutated=false verdict=UNSAFE_UNCERTIFIED"
    );
}

#[cfg(feature = "diagnostics")]
mod resource;
#[cfg(feature = "diagnostics")]
pub(super) mod terminal;

#[test]
#[ignore = "live gain kernel and actual foreign callback allocation/sample oracle"]
fn native_gain_callback_certification() {
    let runtime = RuntimeOwner::new().unwrap();
    for (volume, muted) in [(1_f32, false), (0.5, false), (0., false), (0.7, true)] {
        let (c, mut expected) = consumer(1024);
        for sample in &mut expected {
            *sample *= if muted { 0. } else { volume };
        }
        audit::expect(expected);
        let mut output = Owner::new(&runtime, c).unwrap();
        output.set_levels(volume, muted).unwrap();
        let result = output
            .run(BatchSpec::OutputFrames(1024), Some(Duration::from_secs(5)))
            .unwrap();
        assert_eq!(audit::observed(), (2048, 0));
        assert_eq!(result.stats.accepted_media_frames, 1024);
        assert_eq!(result.stats.accepted_silent_frames, 0);
        assert_eq!(result.stats.native_errors, 0);
        let metrics = audit::snapshot();
        assert_eq!(metrics[0], 0);
        assert_eq!(metrics[1], 0);
        println!(
            "AE214_GAIN {{\"volume\":{volume},\"muted\":{muted},\"callback_alloc\":{},\"callback_realloc\":{},\"callbacks\":{},\"max_callback_ns\":{},\"sample_errors\":0}}",
            metrics[0], metrics[1], metrics[2], metrics[3]
        );
    }
}

#[test]
#[ignore = "live actual callback allocation audit while traversing the ramp branch"]
fn native_gain_ramp_callback_certification() {
    let runtime = RuntimeOwner::new().unwrap();
    let (c, _) = consumer(2048);
    let mut owner = Owner::new(&runtime, c).unwrap();
    // Prime a running-transition envelope without activating the native stream;
    // the actual foreign process callback traverses it once the batch starts.
    owner.callback.state.borrow_mut().gain.set(0.5, false, true);
    let result = owner
        .run(BatchSpec::OutputFrames(2048), Some(Duration::from_secs(5)))
        .unwrap();
    assert_eq!(result.stats.accepted_media_frames, 2048);
    assert_eq!(result.stats.accepted_silent_frames, 0);
    let metrics = audit::snapshot();
    assert_eq!(metrics[0], 0);
    assert_eq!(metrics[1], 0);
    println!(
        "AE214_RAMP callback_alloc=0 callback_realloc=0 frames=2048 max_ns={}",
        metrics[3]
    );
}
