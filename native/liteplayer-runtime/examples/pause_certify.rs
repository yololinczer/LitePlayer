//! Opt-in same-session software pause certificate. No product bridge.
#![forbid(unsafe_code)]
#[cfg(not(feature = "diagnostics"))]
fn main() {
    eprintln!("enable diagnostics");
}
#[cfg(feature = "diagnostics")]
fn main() {
    probe::run();
}
#[cfg(feature = "diagnostics")]
mod probe {
    use liteplayer_runtime::*;
    use std::{
        io::{self, Write},
        thread,
        time::{Duration, Instant},
    };
    fn cmd(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(15))
            .unwrap()
            .unwrap()
    }
    fn until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
        let t = Instant::now();
        loop {
            let s = cmd(h, RuntimeCommand::Snapshot);
            if p(&s) {
                return s;
            }
            assert!(t.elapsed() < Duration::from_secs(15), "watchdog {s:?}");
            thread::sleep(Duration::from_millis(1));
        }
    }
    fn count(path: &str) -> usize {
        std::fs::read_dir(path).unwrap().count()
    }
    fn mem(key: &str) -> u64 {
        std::fs::read_to_string("/proc/self/smaps_rollup")
            .unwrap()
            .lines()
            .find_map(|s| s.strip_prefix(key))
            .unwrap()
            .split_whitespace()
            .next()
            .unwrap()
            .parse()
            .unwrap()
    }
    fn cpu() -> (u64, u64) {
        let mut out = (0, 0);
        for e in std::fs::read_dir("/proc/self/task").unwrap() {
            let p = e.unwrap().path();
            let stat = std::fs::read_to_string(p.join("stat")).unwrap();
            let fields: Vec<_> = stat
                .rsplit_once(") ")
                .unwrap()
                .1
                .split_whitespace()
                .collect();
            let ticks = fields[11].parse::<u64>().unwrap() + fields[12].parse::<u64>().unwrap();
            let name = std::fs::read_to_string(p.join("comm")).unwrap();
            if name.starts_with("liteplayer-cont") {
                out.0 = ticks;
            }
            if name.starts_with("liteplayer-medi") {
                out.1 = ticks;
            }
        }
        out
    }
    fn sample(label: &str, cycle: u64, s: &Snapshot, observe: bool) {
        let d = s.diagnostic;
        let f = s.worker;
        let cpu = cpu();
        println!(
            "AE210 {{\"label\":\"{label}\",\"cycle\":{cycle},\"pid\":{},\"state\":\"{:?}\",\"execution\":\"{:?}\",\"gen\":{},\"media_epoch\":{},\"output_epoch\":{},\"sessions\":{},\"outputs\":{},\"ring\":{},\"worker_paused\":{},\"output_active\":{},\"cancelled\":{},\"done\":{},\"produced\":{},\"reads\":{},\"decodes\":{},\"converts\":{},\"input_opens\":{},\"decoder_constructions\":{},\"converter_constructions\":{},\"producer_hash\":{},\"output_hash\":{},\"accepted\":{},\"media\":{},\"silence\":{},\"callbacks\":{},\"sequence_frames\":{},\"sequence_errors\":{},\"rust_live\":{},\"allocator\":{},\"owners\":{:?},\"created\":{:?},\"destroyed\":{:?},\"callback_alloc\":{},\"callback_realloc\":{},\"callback_max_ns\":{},\"control_cpu_ns\":{},\"control_ticks\":{},\"media_ticks\":{},\"fd\":{},\"threads\":{},\"rss\":{},\"pss\":{},\"anonymous\":{},\"observe\":{observe}}}",
            std::process::id(),
            s.state,
            s.execution,
            s.generation.map_or(0, |g| g.get()),
            s.media_epoch.map_or(0, |e| e.get()),
            s.output_epoch.map_or(0, |e| e.get()),
            s.sessions,
            s.outputs,
            s.ring_frames,
            s.worker_paused,
            s.output_active,
            s.cancelled,
            s.worker_done,
            f.produced,
            f.reads,
            f.decodes,
            f.converts,
            f.input_opens,
            f.decoder_constructions,
            f.converter_constructions,
            f.pcm_hash,
            d.pcm_hash,
            s.output.accepted_application_frames,
            s.output.accepted_media_frames,
            s.output.accepted_silent_frames,
            s.output.process_callbacks,
            d.sequence_frames,
            d.sequence_errors,
            d.rust_live_bytes,
            d.allocator_in_use,
            d.owners,
            d.totals[0],
            d.totals[1],
            d.callback[0],
            d.callback[1],
            d.callback[3],
            d.cpu_ns,
            cpu.0,
            cpu.1,
            count("/proc/self/fd"),
            count("/proc/self/task"),
            mem("Rss:"),
            mem("Pss:"),
            mem("Anonymous:")
        );
        io::stdout().flush().unwrap();
        if observe {
            let mut line = String::new();
            assert!(io::stdin().read_line(&mut line).unwrap() > 0);
        }
    }
    pub fn run() {
        let args: Vec<_> = std::env::args().collect();
        let mode = args.get(1).map(String::as_str).unwrap_or("sequence");
        let cycles = args.get(2).map(|s| s.parse().unwrap()).unwrap_or(1000u64);
        let cold = (count("/proc/self/fd"), count("/proc/self/task"));
        let start = Instant::now();
        let mut rt = PlaybackRuntime::new().unwrap();
        let h = rt.handle();
        sample("idle", 0, &cmd(&h, RuntimeCommand::Snapshot), false);
        let source = if mode == "ffmpeg" {
            SourceSpec::Local(args.get(3).unwrap().into())
        } else {
            SourceSpec::Sequence { frames: 480000 }
        };
        cmd(&h, RuntimeCommand::Open(source));
        let first = until(&h, |s| {
            s.output.accepted_media_frames > 0 && s.execution == ExecutionState::Running
        });
        sample("playing", 0, &first, true);
        for i in 1..=cycles {
            cmd(&h, RuntimeCommand::Pause);
            let paused = until(&h, |s| s.execution == ExecutionState::Paused);
            assert_eq!(
                (paused.generation, paused.media_epoch, paused.output_epoch),
                (first.generation, first.media_epoch, first.output_epoch)
            );
            assert!(!paused.cancelled && !paused.output_active);
            assert_eq!((paused.sessions, paused.outputs), (1, 1));
            if i == 1 || i % 100 == 0 {
                sample("paused", i, &paused, true);
            }
            if i == cycles / 2 && mode == "sequence" {
                let a = cmd(&h, RuntimeCommand::Snapshot);
                sample("hold-before", i, &a, true);
                thread::sleep(Duration::from_secs(30));
                let b = cmd(&h, RuntimeCommand::Snapshot);
                sample("hold-after", i, &b, true);
                assert_eq!(a.worker, b.worker);
                assert_eq!(
                    a.output.accepted_application_frames,
                    b.output.accepted_application_frames
                );
                assert_eq!(a.ring_frames, b.ring_frames);
                assert_eq!(a.presentation, b.presentation);
            }
            let same = cmd(&h, RuntimeCommand::Snapshot);
            assert_eq!(
                same.output.accepted_application_frames,
                paused.output.accepted_application_frames
            );
            assert_eq!(same.worker, paused.worker);
            assert_eq!(same.ring_frames, paused.ring_frames);
            cmd(&h, RuntimeCommand::Resume);
            let resumed = until(&h, |s| s.execution == ExecutionState::Running);
            assert_eq!(resumed.output_epoch, first.output_epoch);
            if i % 10 == 0 && !resumed.worker_done {
                until(&h, |s| {
                    s.output.accepted_media_frames > resumed.output.accepted_media_frames
                });
            }
        }
        let tail = until(&h, |s| {
            s.worker_done && s.output.accepted_media_frames == s.worker.produced
        });
        sample("tail", cycles, &tail, true);
        assert_eq!(tail.worker.pcm_hash, tail.diagnostic.pcm_hash);
        assert_eq!(tail.diagnostic.sequence_errors, 0);
        assert_eq!(tail.diagnostic.callback[0], 0);
        assert_eq!(tail.diagnostic.callback[1], 0);
        if mode == "ffmpeg" {
            assert_eq!(
                (
                    tail.worker.input_opens,
                    tail.worker.decoder_constructions,
                    tail.worker.converter_constructions
                ),
                (1, 1, 1)
            );
        }
        cmd(&h, RuntimeCommand::Pause);
        until(&h, |s| s.execution == ExecutionState::Paused);
        let end = rt.shutdown().unwrap();
        sample("shutdown", cycles, &end, true);
        assert_eq!(end.diagnostic.owners, [0; 7]);
        drop(h);
        drop(rt);
        let after = (count("/proc/self/fd"), count("/proc/self/task"));
        assert_eq!(cold, after);
        println!(
            "AE210_FINAL {{\"seconds\":{},\"cycles\":{cycles},\"cold_fd\":{},\"final_fd\":{},\"cold_threads\":{},\"final_threads\":{},\"success\":true}}",
            start.elapsed().as_secs_f64(),
            cold.0,
            after.0,
            cold.1,
            after.1
        );
    }
}
