//! Explicit live, diagnostic-only applied seek/resource certification.
#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
mod probe {
    use liteplayer_core::MediaPosition;
    use liteplayer_engine::PlaybackState;
    use liteplayer_pipewire::diagnostics as diag;
    use liteplayer_runtime::*;
    use std::{
        thread,
        time::{Duration, Instant},
    };
    fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(15))
            .expect("watchdog")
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
            assert!(start.elapsed() < Duration::from_secs(15));
            thread::sleep(Duration::from_millis(1));
        }
    }
    fn counts() -> (usize, usize, u64, u64, u64) {
        let fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
        let tasks = std::fs::read_dir("/proc/self/task").unwrap().count();
        let smaps = std::fs::read_to_string("/proc/self/smaps_rollup").unwrap();
        let value = |key: &str| {
            smaps
                .lines()
                .find_map(|l| {
                    l.strip_prefix(key)
                        .and_then(|s| s.split_whitespace().next())
                        .and_then(|v| v.parse().ok())
                })
                .unwrap_or(0)
        };
        (fd, tasks, value("Rss:"), value("Pss:"), value("Anonymous:"))
    }
    fn sample(stage: &str, i: u64, s: Option<&Snapshot>) {
        let (fd, tasks, rss, pss, anonymous) = counts();
        let d = s.map(|s| s.diagnostic).unwrap_or_else(diag::snapshot);
        println!(
            "R2_RESOURCE {{\"stage\":\"{stage}\",\"applied\":{i},\"fd\":{fd},\"threads\":{tasks},\"RSS\":{rss},\"PSS\":{pss},\"Anonymous\":{anonymous},\"rust_live\":{},\"uordblks\":{},\"owners\":{:?},\"created\":{:?},\"dropped\":{:?},\"sources\":{:?},\"input_opens\":{},\"decoders\":{},\"converters\":{}}}",
            diag::snapshot().rust_live_bytes,
            diag::memory()[7],
            d.owners,
            d.totals[0],
            d.totals[1],
            d.sources,
            s.map_or(0, |s| s.worker.input_opens),
            s.map_or(0, |s| s.worker.decoder_constructions),
            s.map_or(0, |s| s.worker.converter_constructions)
        );
    }
    pub fn run() {
        sample("cold", 0, None);
        let cold = counts();
        let mut rt = PlaybackRuntime::new().unwrap();
        let h = rt.handle();
        let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.12/full441.m4a");
        command(
            &h,
            RuntimeCommand::Open(SourceSpec::AutomaticLocal(fixture)),
        );
        until(&h, |s| {
            s.state == PlaybackState::Playing && s.capabilities.can_seek
        });
        command(&h, RuntimeCommand::Pause);
        until(&h, |s| s.execution == ExecutionState::Paused);
        let start = Instant::now();
        for n in 1..=4096_u128 {
            let request = MediaPosition::from_nanos((220500 - n) * 1_000_000_000 / 44100).unwrap();
            let receipt = command(&h, RuntimeCommand::Seek { position: request });
            let epoch = receipt.media_epoch;
            // Receipt is authoritative for Seek completion; ring occupancy is
            // refreshed after the owner dispatch at the end of that iteration.
            let s = until(&h, |s| {
                s.media_epoch == epoch && s.ring_frames > 0 && s.execution == ExecutionState::Paused
            });
            let seek = s.seek.unwrap();
            assert!(seek.completed);
            assert_eq!(seek.actual, Some(request));
            assert_eq!(s.execution, ExecutionState::Paused);
            assert!(!s.output_active);
            assert_eq!(s.worker.input_opens, 1);
            assert_eq!(s.worker.decoder_constructions, 1);
            assert_eq!(s.output.accepted_media_frames, 0);
            assert_eq!(s.diagnostic.owners[4], 1);
            assert_eq!(s.diagnostic.owners[0], 1);
            assert!(s.ring_frames > 0);
            if let Some(f) = s.eof.summary {
                assert!(f.media.produced_frames > 0);
                assert_eq!(f.playable_samples, n as u64);
                assert_eq!(f.decoded_samples, f.trimmed_samples + f.playable_samples);
            }
            let canonical = s
                .eof
                .summary
                .map_or(s.ring_frames as u64, |f| f.media.produced_frames);
            println!(
                "R2_SEEK {{\"tail\":{n},\"actual_ns\":{},\"canonical\":{},\"epoch\":{},\"seek_completed\":true}}",
                request.as_nanos(),
                canonical,
                s.media_epoch.unwrap().get()
            );
            if n == 1 || n % 256 == 0 {
                sample("paused", n as u64, Some(&s));
            }
        }
        // Resume the final real tail: terminal accounting verifies the last fresh ring.
        command(&h, RuntimeCommand::Resume);
        let s = until(&h, |s| s.state == PlaybackState::Ended);
        assert_eq!(s.eof.ended_count, 1);
        assert_eq!(s.eof.session_flushes, 1);
        assert_eq!(s.output.matched_drains, 1);
        assert_eq!(
            s.output.accepted_media_frames,
            s.eof.summary.unwrap().media.produced_frames
        );
        assert_eq!(
            s.presentation.unwrap().media,
            s.eof.summary.unwrap().endpoint
        );
        sample("ended", 4096, Some(&s));
        let final_s = rt.shutdown().unwrap();
        assert_eq!(final_s.diagnostic.owners, [0; 7]);
        drop(rt);
        drop(h);
        thread::sleep(Duration::from_millis(100));
        sample("shutdown", 4096, Some(&final_s));
        let after = counts();
        assert_eq!((cold.0, cold.1), (after.0, after.1));
        for cycle in 1..=20 {
            let mut probe = PlaybackRuntime::new().unwrap();
            let final_probe = probe.shutdown().unwrap();
            drop(probe);
            assert_eq!(final_probe.diagnostic.owners, [0; 7]);
            sample("warm-shutdown", cycle, Some(&final_probe));
        }
        println!(
            "R2_RESOURCE_DONE {{\"applied\":4096,\"seconds\":{},\"completed\":4096,\"zero\":0,\"source_position_failures\":0,\"input_contexts\":1,\"decoders\":1,\"terminal_flushes\":1,\"Ended\":1}}",
            start.elapsed().as_secs_f64()
        );
    }
}
fn main() {
    #[cfg(feature = "diagnostics")]
    probe::run();
    #[cfg(not(feature = "diagnostics"))]
    panic!("diagnostics feature required");
}
