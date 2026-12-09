//! Explicit diagnostic entry point; no product bridge or automatic playback.
#[cfg(feature = "diagnostics")]
mod probe {
    use liteplayer_core::{MediaPosition, PlaybackState};
    use liteplayer_runtime::*;
    use std::time::{Duration, Instant};
    fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(5))
            .unwrap()
            .unwrap()
    }
    fn counts() -> (usize, usize) {
        (
            std::fs::read_dir("/proc/self/fd").unwrap().count(),
            std::fs::read_dir("/proc/self/task").unwrap().count(),
        )
    }
    pub fn run() {
        let args: Vec<_> = std::env::args().collect();
        let path = std::path::PathBuf::from(&args[1]);
        let cycles = args.get(2).map_or(1, |s| s.parse::<u64>().unwrap());
        let period = args.get(3).map_or(25, |s| s.parse::<u64>().unwrap());
        let cold = counts();
        println!(
            "PROBE_COLD {{\"pid\":{},\"fd\":{},\"threads\":{}}}",
            std::process::id(),
            cold.0,
            cold.1
        );
        let mut rt = PlaybackRuntime::new().unwrap();
        let h = rt.handle();
        let start = Instant::now();
        let mut previous = None;
        let mut max_ring = 0;
        for cycle in 1..=cycles {
            command(&h, RuntimeCommand::Open(SourceSpec::Local(path.clone())));
            let mut last = None;
            loop {
                let s = command(&h, RuntimeCommand::Snapshot);
                if last != Some(s.state) {
                    println!(
                        "STATE {} {:?} {:?}",
                        start.elapsed().as_millis(),
                        s.state,
                        s.execution
                    );
                    last = Some(s.state);
                }
                let pos = s.presentation.map_or(0, |p| p.media.as_nanos());
                println!(
                    "POSITION {},{},{},{},{:?},{},{},{},{},{},{}",
                    start.elapsed().as_nanos(),
                    pos,
                    s.output.accepted_media_frames,
                    s.output.accepted_silent_frames,
                    s.eof.stage,
                    s.eof.horizon.map_or(0, |h| h.as_nanos()),
                    s.ring_frames,
                    s.diagnostic.cpu_ns,
                    s.worker.produced,
                    s.diagnostic.rust_live_bytes,
                    s.diagnostic.allocator_in_use
                );
                assert!(s.failure.is_none(), "failure: {:?}", s.failure);
                max_ring = max_ring.max(s.ring_frames);
                if s.state == PlaybackState::Ended {
                    let f = s.eof.summary.unwrap();
                    assert_eq!(f.media.produced_frames, s.output.accepted_media_frames);
                    assert_eq!(s.output.matched_drains, 1);
                    assert_eq!(s.eof.ended_count, cycle);
                    assert_eq!(s.eof.flush_count, cycle);
                    assert!(!s.output_active && s.worker_done && s.output_epoch.is_none());
                    assert_eq!(s.presentation.unwrap().media, f.endpoint);
                    assert_eq!(s.worker.pcm_hash, s.diagnostic.pcm_hash);
                    assert_eq!(s.diagnostic.owners, [1, 1, 1, 1, 0, 0, 0]);
                    assert!(matches!(
                        h.try_command(RuntimeCommand::Seek {
                            position: MediaPosition::ZERO
                        })
                        .unwrap()
                        .wait(),
                        Err(RuntimeError::InvalidPlaybackState)
                    ));
                    if let Some((g, e, t)) = previous {
                        assert!(s.generation.unwrap() > g);
                        assert!(s.media_epoch.unwrap() > e);
                        assert_eq!(s.media_thread, t);
                    }
                    previous = Some((
                        s.generation.unwrap(),
                        s.media_epoch.unwrap(),
                        s.media_thread,
                    ));
                    let count = counts();
                    println!(
                        "AE212_CYCLE {{\"cycle\":{cycle},\"elapsed_ns\":{},\"produced\":{},\"accepted\":{},\"silence\":{},\"underruns\":{},\"max_ring\":{},\"waits\":{},\"position_ns\":{pos},\"endpoint_ns\":{},\"hash\":{},\"rust_live\":{},\"uordblks\":{},\"fd\":{},\"threads\":{},\"control_cpu_ns\":{},\"media_cpu_ns\":{},\"contexts\":{},\"outputs_created\":{},\"owners\":{:?},\"callback_alloc\":{},\"callback_realloc\":{},\"callback_calls\":{}}}",
                        start.elapsed().as_nanos(),
                        f.media.produced_frames,
                        s.output.accepted_media_frames,
                        s.output.accepted_silent_frames,
                        s.output.underrun_events,
                        f.media.max_ring,
                        f.media.waits,
                        f.endpoint.as_nanos(),
                        s.worker.pcm_hash,
                        s.diagnostic.rust_live_bytes,
                        s.diagnostic.allocator_in_use,
                        count.0,
                        count.1,
                        s.diagnostic.cpu_ns,
                        s.media.cpu_ns,
                        s.diagnostic.totals[0][2],
                        s.outputs,
                        s.diagnostic.owners,
                        s.diagnostic.callback[0],
                        s.diagnostic.callback[1],
                        s.diagnostic.callback[2]
                    );
                    println!("FINAL {s:?}");
                    break;
                }
                assert!(start.elapsed() < Duration::from_secs(500));
                std::thread::sleep(Duration::from_millis(period));
            }
        }
        let idle_start = Instant::now();
        let idle_a = command(&h, RuntimeCommand::Snapshot);
        std::thread::sleep(Duration::from_secs(3));
        let idle_b = command(&h, RuntimeCommand::Snapshot);
        assert_eq!(idle_a.output, idle_b.output);
        assert_eq!(idle_a.presentation, idle_b.presentation);
        println!(
            "AE212_IDLE {{\"elapsed_ns\":{},\"control_cpu_delta_ns\":{},\"callback_delta\":0}}",
            idle_start.elapsed().as_nanos(),
            idle_b.diagnostic.cpu_ns - idle_a.diagnostic.cpu_ns
        );
        let s = rt.shutdown().unwrap();
        assert_eq!(s.diagnostic.owners, [0; 7]);
        println!("SHUTDOWN {s:?}");
        drop(h);
        drop(rt);
        let final_counts = counts();
        assert_eq!(cold, final_counts);
        println!(
            "PROBE_FINAL {{\"fd\":{},\"threads\":{},\"max_sampled_ring\":{max_ring}}}",
            final_counts.0, final_counts.1
        );
    }
}
fn main() {
    #[cfg(feature = "diagnostics")]
    probe::run();
    #[cfg(not(feature = "diagnostics"))]
    eprintln!("enable diagnostics");
}
