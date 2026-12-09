//! Explicit diagnostic certification of one host and recyclable sessions/streams.
#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
mod probe {
    use liteplayer_audio::PcmRingBuffer;
    use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
    use liteplayer_engine::PlaybackState;
    use liteplayer_pipewire::{BatchSpec, OutputConfig, PipeWireRuntime, diagnostics as d};
    use liteplayer_runtime::*;
    use std::time::{Duration, Instant};

    fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(20))
            .unwrap()
            .unwrap()
    }
    fn until(h: &PlaybackHandle, p: impl Fn(&Snapshot) -> bool) -> Snapshot {
        let start = Instant::now();
        loop {
            let s = command(h, RuntimeCommand::Snapshot);
            assert!(s.failure.is_none(), "{s:?}");
            if p(&s) {
                return s;
            }
            assert!(start.elapsed() < Duration::from_secs(20));
            std::thread::yield_now();
        }
    }
    fn sample(mode: &str, cycle: u64, s: Option<&Snapshot>) {
        let diagnostic = s.map_or_else(d::snapshot, |s| s.diagnostic);
        let smaps = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
        let value = |key: &str| {
            smaps
                .lines()
                .find_map(|l| {
                    l.strip_prefix(key)
                        .and_then(|v| v.split_whitespace().next())
                        .and_then(|v| v.parse::<u64>().ok())
                })
                .unwrap_or(0)
        };
        println!(
            "R4_HOST {{\"mode\":\"{mode}\",\"cycle\":{cycle},\"rust_live\":{},\"uordblks\":{},\"RSS\":{},\"Anonymous\":{},\"fd\":{},\"threads\":{},\"owners\":{:?},\"created\":{:?},\"dropped\":{:?},\"sessions\":{},\"outputs\":{},\"worker_done\":{}}}",
            d::snapshot().rust_live_bytes,
            d::memory()[7],
            value("Rss:"),
            value("Anonymous:"),
            std::fs::read_dir("/proc/self/fd").unwrap().count(),
            std::fs::read_dir("/proc/self/task").unwrap().count(),
            diagnostic.owners,
            diagnostic.totals[0],
            diagnostic.totals[1],
            s.map_or(0, |s| s.sessions),
            s.map_or(0, |s| s.outputs),
            s.is_none_or(|s| s.worker_done)
        );
    }
    fn check_host(s: &Snapshot) {
        assert_eq!(s.diagnostic.owners, [1, 1, 1, 1, 0, 0, 0]);
        assert_eq!(s.diagnostic.totals[0][2], 1);
        assert_eq!(s.diagnostic.totals[0][3], 1);
        assert_eq!(s.diagnostic.totals[0][4], s.diagnostic.totals[1][4]);
        assert!(s.worker_done);
    }
    pub fn run() {
        let args: Vec<_> = std::env::args().collect();
        let mode = &args[1];
        let count = args[2].parse::<u64>().unwrap();
        sample("cold", 0, None);
        if mode == "streams" {
            let mut host = PipeWireRuntime::new().unwrap();
            let format = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
            for n in 1..=count {
                let (mut producer, consumer) = PcmRingBuffer::new(format, 256).unwrap().split();
                let mut block = PcmBlock::with_capacity(format, 256).unwrap();
                block.resize_frames(256).unwrap();
                block.samples_mut().fill(0.00001);
                assert_eq!(
                    producer
                        .write_block_from(&block, 0)
                        .unwrap()
                        .remaining_frames,
                    0
                );
                drop(producer);
                drop(block);
                let mut output = host
                    .output(OutputConfig::new(format).unwrap(), consumer)
                    .unwrap();
                let result = output
                    .run_batch(BatchSpec::MediaFrames {
                        media_frames: 256,
                        max_output_frames: 48000,
                    })
                    .unwrap();
                assert_eq!(result.stats.accepted_media_frames, 256);
                assert_eq!(result.stats.native_errors, 0);
                output.close();
                drop(output);
                assert_eq!(d::snapshot().owners, [1, 1, 1, 1, 0, 0, 0]);
                assert_eq!(d::snapshot().totals[0][2], 1);
                if [1, 10, 100, 500, 1000, 2000, 5000, 10000].contains(&n) || n == count {
                    sample(mode, n, None);
                }
            }
            host.close();
            drop(host);
            assert_eq!(d::snapshot().owners, [0; 7]);
            sample("shutdown", count, None);
            return;
        }
        let mut host = PlaybackRuntime::new().unwrap();
        let handle = host.handle();
        if mode == "idle" {
            let before = command(&handle, RuntimeCommand::Snapshot);
            sample("idle-begin", 0, Some(&before));
            // An idle observation interval, never a teardown/cleanup delay.
            let start = Instant::now();
            std::thread::sleep(Duration::from_secs(count));
            let after = command(&handle, RuntimeCommand::Snapshot);
            sample("idle-end", count, Some(&after));
            assert_eq!(before.diagnostic.owners, [1, 1, 1, 1, 0, 0, 0]);
            assert_eq!(before.diagnostic.owners, after.diagnostic.owners);
            assert_eq!(after.diagnostic.totals[0][2], 1);
            assert_eq!(after.diagnostic.totals[0][3], 1);
            println!(
                "R4_IDLE {{\"seconds\":{},\"control_cpu_ns\":{},\"callbacks\":{},\"worker_done\":{}}}",
                start.elapsed().as_secs_f64(),
                after
                    .diagnostic
                    .cpu_ns
                    .saturating_sub(before.diagnostic.cpu_ns),
                after
                    .output
                    .process_callbacks
                    .saturating_sub(before.output.process_callbacks),
                after.worker_done
            );
            let s = host.shutdown().unwrap();
            assert_eq!(s.diagnostic.owners, [0; 7]);
            drop(handle);
            drop(host);
            sample("shutdown", count, Some(&s));
            return;
        }
        let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full48.m4a");
        for n in 1..=count {
            let source = if mode == "aac" {
                SourceSpec::AutomaticLocal(fixture.clone())
            } else {
                SourceSpec::Synthetic { frames: 48000 * 60 }
            };
            command(&handle, RuntimeCommand::Open(source));
            let ready = until(&handle, |s| s.state == PlaybackState::Playing && s.primed);
            assert_eq!(ready.diagnostic.owners[4], 1);
            if mode == "aac" {
                assert_eq!(ready.worker.input_opens, 1);
                assert_eq!(ready.worker.decoder_constructions, 1);
            }
            command(&handle, RuntimeCommand::Stop);
            let closed = until(&handle, |s| {
                s.state == PlaybackState::Closed && s.worker_done && s.diagnostic.owners[4] == 0
            });
            check_host(&closed);
            assert_eq!(closed.sessions, n);
            if [1, 10, 100, 500, 1000, 2000, 5000, 10000].contains(&n) || n == count {
                sample(mode, n, Some(&closed));
            }
        }
        let final_snapshot = host.shutdown().unwrap();
        assert_eq!(final_snapshot.diagnostic.owners, [0; 7]);
        drop(handle);
        drop(host);
        sample("shutdown", count, Some(&final_snapshot));
    }
}
fn main() {
    #[cfg(feature = "diagnostics")]
    probe::run();
    #[cfg(not(feature = "diagnostics"))]
    panic!("diagnostics feature required");
}
