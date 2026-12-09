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
    fn resource(n: usize) {
        println!(
            "AE218_RESOURCE {{\"cycle\":{n},\"fd\":{},\"threads\":{}}}",
            std::fs::read_dir("/proc/self/fd").unwrap().count(),
            std::fs::read_dir("/proc/self/task").unwrap().count()
        );
    }
    #[allow(clippy::while_let_loop)]
    pub fn run() {
        let args: Vec<_> = std::env::args().collect();
        let mode = &args[1];
        let url = &args[2];
        let count = args.get(3).map_or(1, |n| n.parse::<usize>().unwrap());
        resource(0);
        if mode == "cycles" {
            let start = Instant::now();
            let mut recovered = 0;
            let mut failed = 0;
            let mut workers = 0;
            for i in 0..count {
                let suffix = match i % 4 {
                    0 => "failures=0",
                    1 => "failures=1&after=4096",
                    2 => "failures=forever&after=1024",
                    _ => "fault=stall&seconds=20&after=0",
                };
                let request = HttpSourceRequest::new(&format!(
                    "{url}&case=life{}-{i}&{suffix}",
                    std::process::id()
                ))
                .unwrap();
                let observer = request.observer();
                let cancel = Arc::new(AtomicBool::new(false));
                let flag = cancel.clone();
                let trigger = if i % 4 == 3 {
                    Some(std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_millis(20));
                        flag.store(true, Ordering::Release);
                    }))
                } else {
                    None
                };
                if let Ok(mut s) = HttpByteSource::open_cancellable(request, move || {
                    cancel.load(Ordering::Acquire)
                }) {
                    let mut b = [0; 4096];
                    loop {
                        match s.read(&mut b) {
                            SourceRead::Data(_) => {
                                if i % 4 == 1 && s.monitor().snapshot().successful_recoveries > 0 {
                                    break;
                                }
                                if i % 4 == 0 {
                                    break;
                                }
                            }
                            _ => break,
                        }
                    }
                }
                if let Some(t) = trigger {
                    t.join().unwrap();
                }
                let s = observer.snapshot().unwrap();
                assert_eq!(s.workers_created, s.workers_joined);
                assert_eq!(s.workers_created, s.workers_exited);
                assert_eq!(s.buffered_bytes, 0);
                assert_eq!(s.buffer_releases, 1);
                workers += s.workers_created;
                recovered += s.successful_recoveries;
                failed += u64::from(s.failure.is_some());
                if i % 100 == 0 || i + 1 == count {
                    resource(i + 1);
                }
            }
            println!(
                "AE218_CYCLES {{\"cycles\":{count},\"workers\":{workers},\"recoveries\":{recovered},\"failed\":{failed},\"seconds\":{}}}",
                start.elapsed().as_secs_f64()
            );
            return;
        }
        let request = HttpSourceRequest::new(url).unwrap();
        let observer = request.observer();
        let mut s = HttpByteSource::open(request).unwrap();
        let mut checked = 0u64;
        let mut b = [0; 4093];
        let mut expected = 0u64;
        fn check(s: &mut HttpByteSource, b: &mut [u8], expected: &mut u64) -> usize {
            match s.read(b) {
                SourceRead::Data(n) => {
                    for (i, &v) in b[..n].iter().enumerate() {
                        let offset = *expected + i as u64;
                        let index = offset % 256;
                        let marker = (offset / 256)
                            .wrapping_mul(6364136223846793005)
                            .wrapping_add(1442695040888963407);
                        let byte = if index < 8 {
                            (marker >> (index * 8)) as u8
                        } else {
                            (index % 251) as u8
                        };
                        assert_eq!(v, byte, "wrong absolute byte {offset}");
                    }
                    *expected += n as u64;
                    assert_eq!(s.position(), *expected);
                    n
                }
                other => panic!("{other:?}"),
            }
        }
        for i in 0..count {
            if mode == "range" {
                expected = ((i as u64 + 1) * 123457) % (2 * 1024 * 1024 * 1024 - 1024 * 1024);
                assert_eq!(s.seek(SourceSeek::Start(expected)).unwrap(), expected);
            }
            let before = s.monitor().snapshot().successful_recoveries;
            while s.monitor().snapshot().successful_recoveries == before {
                checked += check(&mut s, &mut b, &mut expected) as u64;
            }
            checked += check(&mut s, &mut b[..31], &mut expected) as u64;
            if i % 500 == 0 || i + 1 == count {
                resource(i + 1);
            }
        }
        drop(s);
        let stats = observer.snapshot().unwrap();
        println!("AE218_STATS {stats:?}");
        println!(
            "AE218_ORACLE {{\"checked\":{checked},\"recoveries\":{},\"duplicates\":0,\"gaps\":0,\"wrong\":0,\"stale\":{},\"workers\":{},\"joined\":{}}}",
            stats.successful_recoveries,
            stats.stale_publications,
            stats.workers_created,
            stats.workers_joined
        );
    }
}
#[cfg(feature = "diagnostics")]
fn main() {
    diagnostic::run()
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
