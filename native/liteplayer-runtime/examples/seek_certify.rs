//! Opt-in isolated local Seek probe. No production Python/native bridge.
#![forbid(unsafe_code)]
use liteplayer_core::{
    DurationKnowledge, MediaDuration, MediaPosition, SourceTimeBase, SourceTimestamp,
};
use liteplayer_engine::PlaybackState;
use liteplayer_ffmpeg::SeekMapping;
use liteplayer_runtime::*;
use std::{
    thread,
    time::{Duration, Instant},
};
fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Result<Snapshot, RuntimeError> {
    h.try_command(c)?
        .wait_timeout(Duration::from_secs(20))
        .expect("watchdog only")
}
fn until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
    let start = Instant::now();
    loop {
        let s = command(h, RuntimeCommand::Snapshot).unwrap();
        if p(&s) {
            return s;
        }
        assert!(start.elapsed() < Duration::from_secs(20), "watchdog {s:?}");
        thread::sleep(Duration::from_millis(1));
    }
}
fn sample(label: &str, n: u64, s: &Snapshot) {
    println!(
        "AE211 {{\"label\":\"{label}\",\"cycle\":{n},\"state\":\"{:?}\",\"execution\":\"{:?}\",\"gen\":{},\"epoch\":{},\"native_epoch\":{},\"sessions\":{},\"outputs\":{},\"ring\":{},\"active\":{},\"input_opens\":{},\"decoder_constructions\":{},\"converter_constructions\":{}}}",
        s.state,
        s.execution,
        s.generation.map_or(0, |v| v.get()),
        s.media_epoch.map_or(0, |v| v.get()),
        s.output_epoch.map_or(0, |v| v.get()),
        s.sessions,
        s.outputs,
        s.ring_frames,
        s.output_active,
        s.worker.input_opens,
        s.worker.decoder_constructions,
        s.worker.converter_constructions
    );
    #[cfg(feature = "diagnostics")]
    {
        use std::io::Write;
        let d = s.diagnostic;
        let smaps = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
        let mem = |key: &str| {
            smaps
                .lines()
                .find_map(|l| l.strip_prefix(key))
                .unwrap()
                .split_whitespace()
                .next()
                .unwrap()
                .parse::<u64>()
                .unwrap()
        };
        let count = |path| std::fs::read_dir(path).unwrap().count();
        println!(
            "AE211_RESOURCE {{\"label\":\"{label}\",\"cycle\":{n},\"pid\":{},\"rust_live\":{},\"uordblks\":{},\"rss\":{},\"pss\":{},\"anonymous\":{},\"fd\":{},\"threads\":{},\"owners\":{:?},\"created\":{:?},\"destroyed\":{:?},\"callback_alloc\":{},\"callback_realloc\":{},\"pcm_frames\":{}}}",
            std::process::id(),
            d.rust_live_bytes,
            d.allocator_in_use,
            mem("Rss:"),
            mem("Pss:"),
            mem("Anonymous:"),
            count("/proc/self/fd"),
            count("/proc/self/task"),
            d.owners,
            d.totals[0],
            d.totals[1],
            d.callback[0],
            d.callback[1],
            d.checked_frames
        );
        assert!(d.owners[4] <= 1); // one stream, one long-lived context/core
        if label != "shutdown" {
            assert_eq!((d.owners[1], d.owners[2], d.owners[3]), (1, 1, 1));
        }
        std::io::stdout().flush().unwrap();
        if std::env::var_os("AE211_OBSERVE").is_some() {
            let mut line = String::new();
            assert!(std::io::stdin().read_line(&mut line).unwrap() > 0);
        }
    }
}
fn source(path: &std::path::Path) -> SourceSpec {
    SourceSpec::SeekableLocal {
        path: path.into(),
        mapping: SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 48000).unwrap()),
            -1024,
            48000,
            2048,
            DurationKnowledge::Exact(MediaDuration::from_millis(45000)),
        )
        .unwrap(),
    }
}
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let path = std::path::Path::new(args.get(1).expect("certified fixture path"));
    let count = args.get(2).map_or(100, |s| s.parse::<u64>().unwrap());
    let counts = || {
        (
            std::fs::read_dir("/proc/self/fd").unwrap().count(),
            std::fs::read_dir("/proc/self/task").unwrap().count(),
        )
    };
    let cold = counts();
    let mut rt = PlaybackRuntime::new().unwrap();
    let h = rt.handle();
    command(&h, RuntimeCommand::Open(source(path))).unwrap();
    let first = until(&h, |s| {
        s.execution == ExecutionState::Running && s.output.accepted_media_frames > 0
    });
    sample("initial", 0, &first);
    let generation = first.generation;
    let control = first.control_thread;
    let media = first.media_thread;
    let mut epoch = first.media_epoch.unwrap();
    let mut native = first.output_epoch.unwrap();
    let mut seed = 0x211_u64;
    for n in 0..count {
        if n % 2 == 0 {
            command(&h, RuntimeCommand::Pause).unwrap();
            until(&h, |s| s.execution == ExecutionState::Paused);
        }
        let fixed = [0, 450, 4500, 11250, 22500, 33750, 40500, 42750, 44980];
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        let millis = if n < fixed.len() as u64 {
            fixed[n as usize]
        } else {
            seed % 44970
        };
        let requested = MediaPosition::from_millis(millis);
        let start = Instant::now();
        let done = command(
            &h,
            RuntimeCommand::Seek {
                position: requested,
            },
        )
        .unwrap();
        let seek = done.seek.unwrap();
        assert!(seek.completed);
        assert!(seek.actual.unwrap() >= requested);
        assert!(seek.actual.unwrap().as_nanos() - requested.as_nanos() < 20834);
        assert_eq!(done.generation, generation);
        assert!(done.media_epoch.unwrap() > epoch);
        assert!(done.output_epoch.unwrap() > native);
        assert_eq!((done.control_thread, done.media_thread), (control, media));
        assert_eq!(
            (done.worker.input_opens, done.worker.decoder_constructions),
            (1, 1)
        );
        assert_eq!(done.sessions, 1);
        if n % 2 == 0 {
            assert_eq!(done.state, PlaybackState::Paused);
            assert_eq!(done.execution, ExecutionState::Paused);
            assert!(!done.output_active);
            command(&h, RuntimeCommand::Resume).unwrap();
            until(&h, |s| s.execution == ExecutionState::Running);
        } else {
            assert_eq!(done.state, PlaybackState::Playing);
            assert!(done.output_active);
        }
        let consumed = until(&h, |s| s.output.accepted_media_frames > 0);
        println!(
            "AE211_ACCEPT {{\"cycle\":{},\"requested_ns\":{},\"actual_ns\":{},\"paused_completion\":{},\"epoch\":{},\"native_epoch\":{},\"media_frames\":{},\"callbacks\":{}}}",
            n + 1,
            requested.as_nanos(),
            seek.actual.unwrap().as_nanos(),
            n % 2 == 0,
            consumed.media_epoch.unwrap().get(),
            consumed.output_epoch.unwrap().get(),
            consumed.output.accepted_media_frames,
            consumed.output.process_callbacks
        );
        epoch = done.media_epoch.unwrap();
        native = done.output_epoch.unwrap();
        let timing = done.seek.unwrap().timings.unwrap();
        println!(
            "AE211_LATENCY {{\"cycle\":{n},\"paused\":{},\"apply_to_native_ns\":{},\"native_to_landing_ns\":{},\"landing_to_primed_ns\":{},\"primed_to_mode_ns\":{},\"total_ns\":{},\"caller_total_ns\":{}}}",
            n % 2 == 0,
            timing.apply_to_native_ns,
            timing.native_to_landing_ns,
            timing.landing_to_primed_ns,
            timing.primed_to_mode_ns,
            timing.total_ns,
            start.elapsed().as_nanos()
        );
        if n % 25 == 0 || n + 1 == count {
            command(&h, RuntimeCommand::Pause).unwrap();
            let stable = until(&h, |s| s.execution == ExecutionState::Paused);
            sample("seek", n + 1, &stable);
            command(&h, RuntimeCommand::Resume).unwrap();
            until(&h, |s| s.execution == ExecutionState::Running);
        }
    }
    assert_eq!(
        command(
            &h,
            RuntimeCommand::Seek {
                position: MediaPosition::from_millis(45000)
            }
        )
        .unwrap_err(),
        RuntimeError::SeekTargetOutOfRange
    );
    let unchanged = command(&h, RuntimeCommand::Snapshot).unwrap();
    assert_eq!(unchanged.media_epoch, Some(epoch));
    let mut receipts = Vec::new();
    let mut full = 0;
    for n in 0..10000 {
        match h.try_command(RuntimeCommand::Seek {
            position: MediaPosition::from_millis(n % 44970),
        }) {
            Ok(r) => receipts.push(r),
            Err(RuntimeError::QueueFull) => full += 1,
            Err(e) => panic!("{e:?}"),
        }
    }
    // Ensure the final applied target is known even if the bounded ingress filled.
    let final_target = MediaPosition::from_millis(12345);
    let mut final_retries = 0;
    let final_receipt = loop {
        match h.try_command(RuntimeCommand::Seek {
            position: final_target,
        }) {
            Ok(r) => break r,
            Err(RuntimeError::QueueFull) => {
                final_retries += 1;
                thread::yield_now();
            }
            Err(e) => panic!("{e:?}"),
        }
    };
    let mut superseded = 0;
    let mut completed = 0;
    for receipt in receipts {
        match receipt
            .wait_timeout(Duration::from_secs(20))
            .expect("storm watchdog")
        {
            Ok(_) => completed += 1,
            Err(RuntimeError::Superseded) => superseded += 1,
            Err(e) => panic!("storm {e:?}"),
        }
    }
    let done = final_receipt
        .wait_timeout(Duration::from_secs(20))
        .unwrap()
        .unwrap();
    assert!(done.seek.unwrap().completed);
    assert_eq!(done.seek.unwrap().requested, final_target);
    sample("storm-final", 10001, &done);
    println!(
        "AE211_STORM {{\"attempts\":{},\"initial_attempts\":10000,\"final_target_retries\":{final_retries},\"applied\":{},\"superseded\":{superseded},\"completed\":{},\"queue_full\":{},\"final_target_correct\":true,\"deadlocks\":0}}",
        10001 + final_retries,
        superseded + completed + 1,
        completed + 1,
        full + final_retries
    );
    let stopped = command(&h, RuntimeCommand::Stop).unwrap();
    assert_eq!(stopped.state, PlaybackState::Closed);
    let end = rt.shutdown().unwrap();
    sample("shutdown", count, &end);
    #[cfg(feature = "diagnostics")]
    {
        assert_eq!(end.diagnostic.owners, [0; 7]);
        assert_eq!(end.diagnostic.callback[0], 0);
        assert_eq!(end.diagnostic.callback[1], 0);
    }
    drop(h);
    drop(rt);
    let after = counts();
    assert_eq!(cold, after);
    println!(
        "AE211_FINAL {{\"seeks\":{count},\"success\":true,\"cold_fd\":{},\"final_fd\":{},\"cold_threads\":{},\"final_threads\":{}}}",
        cold.0, after.0, cold.1, after.1
    );
}
