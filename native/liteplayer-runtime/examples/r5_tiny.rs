//! Explicit live tiny natural terminal/resource certification under one host.
#![forbid(unsafe_code)]
#[cfg(feature = "diagnostics")]
mod probe {
    use liteplayer_engine::PlaybackState;
    use liteplayer_pipewire::diagnostics as d;
    use liteplayer_runtime::*;
    use std::time::{Duration, Instant};
    fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(20))
            .unwrap()
            .unwrap()
    }
    pub fn run() {
        let n = std::env::args().nth(1).unwrap().parse::<u64>().unwrap();
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../liteplayer-ffmpeg/tests/fixtures/ae2.14-r3/44100-22.m4a");
        let mut host = PlaybackRuntime::new().unwrap();
        let h = host.handle();
        for i in 1..=n {
            command(
                &h,
                RuntimeCommand::Open(SourceSpec::AutomaticLocal(path.clone())),
            );
            let start = Instant::now();
            let s = loop {
                let s = command(&h, RuntimeCommand::Snapshot);
                assert!(s.failure.is_none(), "{s:?}");
                if s.state == PlaybackState::Ended {
                    break s;
                }
                assert!(start.elapsed() < Duration::from_secs(20));
                std::thread::sleep(Duration::from_millis(1));
            };
            assert_eq!(s.eof.ended_count, i);
            assert_eq!(s.media.produced_frames, 19);
            assert_eq!(s.output.accepted_media_frames, 19);
            assert!(s.capabilities.can_play && !s.capabilities.can_seek);
            assert!(s.worker_done);
            assert_eq!(s.diagnostic.owners, [1, 1, 1, 1, 0, 0, 0]);
            assert_eq!(s.diagnostic.totals[0][2], 1);
            assert_eq!(s.diagnostic.totals[0][3], 1);
            assert_eq!(s.diagnostic.totals[0][4], s.diagnostic.totals[1][4]);
            if [1, 10, 100, 500, 1000].contains(&i) || i == n {
                println!(
                    "R5_TINY {{\"cycle\":{i},\"ended\":{},\"rust_live\":{},\"uordblks\":{},\"owners\":{:?},\"created\":{:?},\"dropped\":{:?},\"fd\":{},\"threads\":{}}}",
                    s.eof.ended_count,
                    d::snapshot().rust_live_bytes,
                    d::memory()[7],
                    s.diagnostic.owners,
                    s.diagnostic.totals[0],
                    s.diagnostic.totals[1],
                    std::fs::read_dir("/proc/self/fd").unwrap().count(),
                    std::fs::read_dir("/proc/self/task").unwrap().count()
                );
            }
        }
        let s = host.shutdown().unwrap();
        assert_eq!(s.diagnostic.owners, [0; 7]);
        drop(h);
        drop(host);
        println!(
            "R5_TINY_FINAL {{\"owners\":{:?},\"fd\":{},\"threads\":{}}}",
            s.diagnostic.owners,
            std::fs::read_dir("/proc/self/fd").unwrap().count(),
            std::fs::read_dir("/proc/self/task").unwrap().count()
        );
    }
}
fn main() {
    #[cfg(feature = "diagnostics")]
    probe::run();
    #[cfg(not(feature = "diagnostics"))]
    panic!("diagnostics feature required");
}
