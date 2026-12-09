#[cfg(feature = "diagnostics")]
mod diagnostic {
    use liteplayer_ffmpeg::{MediaByteSource, SourceRead, SourceSeek};
    use liteplayer_http::*;
    use std::{
        sync::{
            Arc,
            atomic::{AtomicBool, Ordering},
        },
        time::{Duration, Instant},
    };
    fn resource(cycle: usize) {
        let fd = std::fs::read_dir("/proc/self/fd").unwrap().count();
        let threads = std::fs::read_dir("/proc/self/task").unwrap().count();
        let rss = std::fs::read_to_string("/proc/self/status")
            .unwrap()
            .lines()
            .find_map(|s| {
                s.strip_prefix("VmRSS:")
                    .and_then(|s| s.split_whitespace().next())
                    .and_then(|s| s.parse::<u64>().ok())
            })
            .unwrap();
        println!(
            "AE217_RESOURCE {{\"cycle\":{cycle},\"fd\":{fd},\"threads\":{threads},\"rss_kib\":{rss}}}"
        );
    }
    pub(super) fn run() -> Result<(), Box<dyn std::error::Error>> {
        let args = std::env::args().collect::<Vec<_>>();
        let mode = &args[1];
        let url = &args[2];
        let make = || -> Result<HttpSourceRequest, Box<dyn std::error::Error>> {
            let mut r = HttpSourceRequest::new(url)?;
            if let Some(path) = std::env::var_os("AE217_CA_PEM") {
                r = r.with_trusted_ca_pem(std::fs::read(path)?)?;
            }
            if let Ok(cap) = std::env::var("AE217_CAPACITY") {
                r = r.diagnostic_capacity(cap.parse()?)?;
            }
            if std::env::var_os("AE217_SECRET_HEADERS").is_some() {
                r = r.with_headers(&[
                    ("Authorization".into(), "AE217_SECRET_MARKER".into()),
                    ("Cookie".into(), "AE217_SECRET_MARKER".into()),
                    ("X-Secret".into(), "AE217_SECRET_MARKER".into()),
                ])?;
            }
            if let Ok(policy) = std::env::var("AE218_POLICY") {
                let (a, d) = policy.split_once(',').unwrap();
                r = r.diagnostic_recovery_policy(a.parse()?, d.parse()?);
            }
            Ok(r)
        };
        resource(0);
        if mode == "lifecycle" {
            let count = args.get(3).map_or(Ok(1000), |s| s.parse())?;
            let start = Instant::now();
            for n in 1..=count {
                let mut s = HttpByteSource::open(make()?)?;
                let observer = s.monitor();
                if n % 2 == 0 {
                    assert!(matches!(s.read(&mut [0; 7]), SourceRead::Data(_)));
                }
                drop(s);
                let stats = observer.snapshot();
                assert_eq!(stats.workers_joined, 1);
                assert_eq!(stats.workers_exited, 1);
                assert_eq!(stats.buffer_releases, 1);
                assert_eq!(stats.buffered_bytes, 0);
                if [1, 10, 100, 250, 500, 750, 1000].contains(&n) || n == count {
                    resource(n);
                }
            }
            println!(
                "AE217_LIFECYCLE {{\"cycles\":{count},\"workers_created\":{count},\"workers_joined\":{count},\"buffers_released\":{count},\"seconds\":{}}}",
                start.elapsed().as_secs_f64()
            );
            return Ok(());
        }
        let request = make()?;
        let observer = request.observer();
        let flag = Arc::new(AtomicBool::new(false));
        let cancel = flag.clone();
        let start = Instant::now();
        let trigger = if mode == "cancel" {
            Some(std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(100));
                cancel.store(true, Ordering::Release);
            }))
        } else {
            None
        };
        let result =
            HttpByteSource::open_cancellable(request, move || flag.load(Ordering::Acquire));
        if let Ok(mut source) = result {
            match mode.as_str() {
                "seek" => {
                    let result = source.seek(SourceSeek::Start(10000));
                    println!("AE217_EXPLICIT_SEEK {result:?}");
                }
                "range" => {
                    let count = args.get(3).map_or(Ok(3000), |s| s.parse())?;
                    let mut seed = 17_u64;
                    for n in 1..=count {
                        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
                        let offset = seed % (2 * 1024 * 1024 * 1024 - 4096);
                        assert_eq!(source.seek(SourceSeek::Start(offset)).unwrap(), offset);
                        let mut bytes = [0; 31];
                        let mut pos = 0;
                        while pos < bytes.len() {
                            if let SourceRead::Data(n) = source.read(&mut bytes[pos..]) {
                                pos += n;
                            } else {
                                panic!("missing range data");
                            }
                        }
                        assert!(
                            bytes
                                .iter()
                                .enumerate()
                                .all(|(i, b)| *b == ((offset + i as u64) % 251) as u8)
                        );
                        if [1, 10, 100, 1000, 2000, 3000].contains(&n) || n == count {
                            resource(n);
                        }
                    }
                }
                "backpressure" => {
                    let deadline = Instant::now() + Duration::from_secs(5);
                    while source.monitor().snapshot().producer_waits == 0 {
                        assert!(Instant::now() < deadline);
                        std::thread::sleep(Duration::from_millis(2));
                    }
                    let first = source.monitor().snapshot();
                    resource(1);
                    std::thread::sleep(Duration::from_secs(2));
                    let last = source.monitor().snapshot();
                    resource(2);
                    assert_eq!(first.bytes_received, last.bytes_received);
                    assert_eq!(last.buffered_bytes, last.capacity);
                    assert!(last.bytes_received <= last.capacity as u64 + 1024 * 1024);
                    assert!(!last.eof);
                    println!("AE217_PAUSED {last:?}");
                }
                "open" => {}
                _ => {
                    let mut digest = 14695981039346656037_u64;
                    let mut bytes = 0_u64;
                    loop {
                        let mut chunk = [0; 4096];
                        match source.read(&mut chunk) {
                            SourceRead::Data(n) => {
                                bytes += n as u64;
                                for b in &chunk[..n] {
                                    digest = (digest ^ u64::from(*b)).wrapping_mul(1099511628211);
                                }
                            }
                            SourceRead::Eof => {
                                println!(
                                    "AE217_BYTES {{\"bytes\":{bytes},\"hash\":{digest},\"eof\":true}}"
                                );
                                break;
                            }
                            SourceRead::Cancelled => {
                                println!("AE217_CANCELLED");
                                break;
                            }
                            SourceRead::Failure(e) => {
                                println!("AE217_READ_ERROR {e:?}");
                                break;
                            }
                        }
                    }
                }
            }
            drop(source);
        } else if let Err(error) = result {
            println!(
                "AE217_ERROR {{\"code\":{},\"kind\":\"{:?}\"}}",
                error.code(),
                error.kind
            );
        }
        if let Some(t) = trigger {
            t.join().unwrap();
            println!(
                "AE217_CANCEL_TIME {{\"after_signal_ms\":{}}}",
                (start.elapsed().as_secs_f64() * 1000.0 - 100.0).max(0.0)
            );
        }
        let stats = observer.snapshot().ok_or("missing observer")?;
        assert_eq!(stats.workers_joined, 1);
        assert_eq!(stats.workers_exited, 1);
        assert_eq!(stats.buffer_releases, 1);
        assert_eq!(stats.stale_publications, 0);
        println!("AE217_STATS {stats:?}");
        resource(usize::MAX);
        Ok(())
    }
}
#[cfg(feature = "diagnostics")]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    diagnostic::run()
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
