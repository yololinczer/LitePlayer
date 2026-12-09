#[cfg(feature = "diagnostics")]
mod diagnostic {
    use liteplayer_core::PlaybackState;
    use liteplayer_http::HttpSourceRequest;
    use liteplayer_runtime::{
        PlaybackHandle, PlaybackRuntime, RuntimeCommand, Snapshot, SourceSpec,
    };
    use std::time::{Duration, Instant};
    fn command(h: &PlaybackHandle, c: RuntimeCommand) -> Snapshot {
        h.try_command(c)
            .unwrap()
            .wait_timeout(Duration::from_secs(20))
            .unwrap()
            .unwrap()
    }
    pub(super) fn run() {
        let args = std::env::args().collect::<Vec<_>>();
        let capacity = args[2].parse().unwrap();
        if let Some(low) = args.get(5) {
            liteplayer_runtime::set_study_thresholds(
                low.parse().unwrap(),
                args[6].parse().unwrap(),
            );
        }
        let seconds = args[3].parse::<f64>().unwrap();
        let request = HttpSourceRequest::new(&args[1])
            .unwrap()
            .diagnostic_capacity(capacity)
            .unwrap();
        let request = if let Some(bytes) = args.get(4) {
            request
                .diagnostic_prebuffer(bytes.parse().unwrap())
                .unwrap()
        } else {
            request
        };
        let observer = request.observer();
        let mut runtime = PlaybackRuntime::new().unwrap();
        let h = runtime.handle();
        let start = Instant::now();
        command(
            &h,
            RuntimeCommand::Open(SourceSpec::Http(Box::new(request))),
        );
        let mut playing = None;
        let mut rebuffer;
        let mut peak_underruns = 0;
        let mut peak_silence = 0;
        let mut samples = Vec::new();
        let mut max_threads = 0;
        let mut output_callbacks = 0;
        loop {
            let s = command(&h, RuntimeCommand::Snapshot);
            assert_ne!(s.state, PlaybackState::Failed, "{:?}", s.failure);
            assert!(start.elapsed() < Duration::from_secs(60));
            if s.state == PlaybackState::Playing {
                playing.get_or_insert(Instant::now());
            }
            rebuffer = s.rebuffer;
            peak_underruns = peak_underruns.max(s.output.underrun_events);
            peak_silence = peak_silence.max(s.output.silent_frames_filled);
            output_callbacks = output_callbacks.max(s.output.process_callbacks);
            if let Some(stats) = observer.snapshot() {
                samples.push(stats.buffered_bytes);
                println!(
                    "AE217_OCCUPANCY {},{},{}",
                    start.elapsed().as_millis(),
                    stats.buffered_bytes,
                    stats.bytes_received
                );
            }
            max_threads = max_threads.max(std::fs::read_dir("/proc/self/task").unwrap().count());
            if playing.is_some_and(|t| t.elapsed().as_secs_f64() >= seconds) {
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        command(&h, RuntimeCommand::Stop);
        runtime.shutdown().unwrap();
        samples.sort_unstable();
        let stats = observer.snapshot().unwrap();
        println!(
            "AE217_CAPACITY {{\"capacity\":{capacity},\"seconds\":{seconds},\"startup_seconds\":{},\"min\":{},\"median\":{},\"p95\":{},\"max\":{},\"underruns\":{peak_underruns},\"silence\":{peak_silence},\"callbacks\":{output_callbacks},\"max_threads\":{max_threads}}}",
            start.elapsed().as_secs_f64() - seconds,
            samples[0],
            samples[samples.len() / 2],
            samples[samples.len() * 95 / 100],
            samples[samples.len() - 1]
        );
        println!("AE218_REBUFFER {rebuffer:?}");
        println!("AE217_STATS {stats:?}");
        assert_eq!(stats.workers_created, 1);
        assert_eq!(stats.workers_joined, 1);
        assert_eq!(stats.stale_publications, 0);
        assert!(stats.max_occupancy <= capacity);
    }
}
#[cfg(feature = "diagnostics")]
fn main() {
    diagnostic::run()
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
