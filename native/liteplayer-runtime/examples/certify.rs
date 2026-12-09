//! Opt-in live architecture fixture, independent of product/Python.
#![forbid(unsafe_code)]
#[cfg(not(feature = "diagnostics"))]
fn main() {
    eprintln!("enable diagnostics");
}
#[cfg(feature = "diagnostics")]
fn main() {
    fixture::run();
}
#[cfg(feature = "diagnostics")]
mod fixture {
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
            assert!(t.elapsed() < Duration::from_secs(15), "timeout {s:?}");
            thread::sleep(Duration::from_millis(2));
        }
    }
    fn count(path: &str) -> usize {
        std::fs::read_dir(path).unwrap().count()
    }
    fn memory(key: &str) -> u64 {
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
    fn sample(label: &str, cycle: u64, s: &Snapshot, observe: bool) {
        let d = s.diagnostic;
        println!(
            "AE29_SAMPLE {{\"label\":\"{label}\",\"cycle\":{cycle},\"rss\":{},\"pss\":{},\"anonymous\":{},\"allocator_in_use\":{},\"rust_live\":{},\"fd\":{},\"threads\":{},\"owners\":{:?},\"created\":{:?},\"destroyed\":{:?},\"callbacks\":{},\"callback_alloc\":{},\"callback_realloc\":{},\"callback_max_ns\":{},\"checked_frames\":{},\"wrong_frames\":{},\"cpu_ns\":{},\"waits\":{},\"produced\":{},\"decoded\":{},\"media_cpu_ns\":{},\"elapsed_ns\":{},\"sealed\":{},\"cancelled\":{},\"media\":{},\"silence\":{},\"underruns\":{},\"output_callbacks\":{},\"sessions\":{},\"outputs\":{},\"state\":\"{:?}\",\"gen\":\"{:?}\",\"worker_gen\":\"{:?}\",\"output_epoch\":\"{:?}\",\"stale_facts\":{},\"failure\":\"{:?}\"}}",
            memory("Rss:"),
            memory("Pss:"),
            memory("Anonymous:"),
            d.allocator_in_use,
            d.rust_live_bytes,
            count("/proc/self/fd"),
            count("/proc/self/task"),
            d.owners,
            d.totals[0],
            d.totals[1],
            d.callback[2],
            d.callback[0],
            d.callback[1],
            d.callback[3],
            d.checked_frames,
            d.wrong_frames,
            d.cpu_ns,
            s.media.waits,
            s.media.produced_frames,
            s.media.decoded_frames,
            s.media.cpu_ns,
            s.media.elapsed_ns,
            s.media.sealed,
            s.media.cancelled,
            s.output.accepted_media_frames,
            s.output.accepted_silent_frames,
            s.output.underrun_events,
            s.output.process_callbacks,
            s.sessions,
            s.outputs,
            s.state,
            s.generation.map(|g| g.get()),
            s.worker_generation.map(|g| g.get()),
            s.output_epoch.map(|g| g.get()),
            s.stale_facts,
            s.failure
        );
        io::stdout().flush().unwrap();
        if observe {
            let mut line = String::new();
            assert!(io::stdin().read_line(&mut line).unwrap() > 0);
        }
    }
    pub fn run() {
        let args: Vec<_> = std::env::args().collect();
        let mode = args.get(1).map(String::as_str).unwrap_or("synthetic");
        let before_fd = count("/proc/self/fd");
        let before_threads = count("/proc/self/task");
        println!("AE29_BEFORE {{\"fd\":{before_fd},\"threads\":{before_threads}}}");
        let mut rt = PlaybackRuntime::new().unwrap();
        let h = rt.handle();
        let idle = cmd(&h, RuntimeCommand::Snapshot);
        sample("idle", 0, &idle, false);
        match mode {
            "synthetic" => {
                cmd(
                    &h,
                    RuntimeCommand::Open(SourceSpec::Synthetic { frames: u64::MAX }),
                );
                let first = until(&h, |s| s.output.accepted_media_frames >= 8192);
                sample("primed", 0, &first, false);
                thread::sleep(Duration::from_secs(32));
                let active = cmd(&h, RuntimeCommand::Snapshot);
                sample("steady", 1, &active, false);
                // Issue a Stop from a foreign caller while a real process callback is
                // entered; mutation remains serialized after that callback returns.
                let handle = h.clone();
                let stop = thread::spawn(move || {
                    let start = Instant::now();
                    while !liteplayer_pipewire::diagnostics::callback_active() {
                        assert!(start.elapsed() < Duration::from_secs(10));
                        std::hint::spin_loop();
                    }
                    handle
                        .try_command(RuntimeCommand::Stop)
                        .unwrap()
                        .wait()
                        .unwrap()
                });
                let _ = stop.join().unwrap();
                let done = until(&h, |s| s.worker_generation.is_none());
                sample("stopped", 1, &done, false);
                assert_eq!(active.output.accepted_silent_frames, 0);
                assert_eq!(done.diagnostic.wrong_frames, 0);
            }
            "replace" => {
                let count = args.get(2).map(|x| x.parse().unwrap()).unwrap_or(600u64);
                for cycle in 1..=count {
                    cmd(
                        &h,
                        RuntimeCommand::Open(SourceSpec::Synthetic { frames: u64::MAX }),
                    );
                    let ready = until(&h, |s| {
                        s.output.accepted_media_frames >= 1024
                            && s.output_epoch.is_some()
                            && s.worker_generation == s.generation
                    });
                    assert_eq!(ready.control_thread, idle.control_thread);
                    assert_eq!(ready.media_thread, idle.media_thread);
                    if cycle % 2 == 0 {
                        // Direct replacement while old producer waits for space.
                        cmd(
                            &h,
                            RuntimeCommand::Open(SourceSpec::Synthetic { frames: u64::MAX }),
                        );
                        until(&h, |s| {
                            s.output.accepted_media_frames >= 1024
                                && s.output_epoch.is_some()
                                && s.worker_generation == s.generation
                                && s.worker_generation == s.generation
                        });
                    }
                    cmd(&h, RuntimeCommand::Stop);
                    cmd(&h, RuntimeCommand::Stop);
                    let s = until(&h, |s| s.worker_generation.is_none());
                    assert_eq!(s.diagnostic.owners, [1, 1, 1, 1, 0, 0, 0]);
                    assert_eq!(s.diagnostic.wrong_frames, 0);
                    if cycle % 50 == 0 {
                        sample("replacement", cycle, &s, true);
                    }
                }
            }
            "ffmpeg" => {
                let path = std::path::PathBuf::from(args.get(2).expect("AAC fixture"));
                cmd(&h, RuntimeCommand::Open(SourceSpec::Local(path.clone())));
                let eof = until(&h, |s| s.worker_done && s.media.sealed);
                sample("ffmpeg-eof", 0, &eof, false);
                assert!(eof.media.decoded_frames > 0);
                assert!(eof.output.accepted_media_frames > 0);
                // EOF is producer sealing; output stays active until explicit Stop.
                cmd(&h, RuntimeCommand::Stop);
                until(&h, |s| s.worker_generation.is_none());
                let cancel_path = args.get(3).map(std::path::PathBuf::from).unwrap_or(path);
                cmd(&h, RuntimeCommand::Open(SourceSpec::Local(cancel_path)));
                until(&h, |s| s.output.accepted_media_frames > 0);
                cmd(&h, RuntimeCommand::Stop);
                let s = until(&h, |s| s.worker_generation.is_none());
                sample("ffmpeg-cancel", 1, &s, false);
                assert!(s.media.cancelled);
                assert!(!s.media.sealed);
            }
            "idle" => {
                thread::sleep(Duration::from_secs(5));
                sample("idle-end", 0, &cmd(&h, RuntimeCommand::Snapshot), false);
            }
            _ => panic!("unknown fixture mode"),
        }
        let end = rt.shutdown().unwrap();
        sample("shutdown", 0, &end, false);
        assert_eq!(end.state, liteplayer_core::PlaybackState::Shutdown);
        assert_eq!(end.diagnostic.owners, [0; 7]);
        assert_eq!(end.diagnostic.callback[0], 0);
        assert_eq!(end.diagnostic.callback[1], 0);
        drop(h);
        drop(rt);
        let fd = count("/proc/self/fd");
        let threads = count("/proc/self/task");
        println!("AE29_AFTER {{\"fd\":{fd},\"threads\":{threads}}}");
        assert_eq!(before_fd, fd);
        assert_eq!(before_threads, threads);
    }
}
