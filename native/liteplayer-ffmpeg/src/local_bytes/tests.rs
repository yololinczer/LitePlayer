use super::*;
use std::sync::{
    atomic::{AtomicBool, AtomicU64},
    mpsc,
};

fn byte(offset: u64) -> u8 {
    ((offset.wrapping_mul(137) ^ (offset >> 12)) % 251) as u8
}
struct Pattern;
impl StorageReader for Pattern {
    fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize> {
        for (i, b) in bytes.iter_mut().enumerate() {
            *b = byte(offset + i as u64);
        }
        Ok(bytes.len())
    }
}
fn source(reader: impl StorageReader, length: u64, capacity: usize) -> AsyncLocalByteSource {
    AsyncLocalByteSource::start(
        reader,
        length,
        0,
        Box::new(|| false),
        LocalIoBudget::default(),
        true,
        capacity,
    )
    .unwrap()
}
fn check(source: &mut AsyncLocalByteSource, size: usize) -> usize {
    let start = source.position();
    let mut data = vec![0; size];
    let SourceRead::Data(n) = source.read(&mut data) else {
        panic!("expected data at {start}");
    };
    for (i, b) in data[..n].iter().enumerate() {
        assert_eq!(*b, byte(start + i as u64), "offset {}", start + i as u64);
    }
    n
}

#[test]
fn sequential_wrap_short_reads_eof_and_amplification() {
    struct Short(Pattern);
    impl StorageReader for Short {
        fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize> {
            let n = bytes.len().min(739);
            self.0.read_at(&mut bytes[..n], offset)
        }
    }
    let length = 5 * LOCAL_BYTE_CAPACITY as u64 + 231;
    let mut s = source(Short(Pattern), length, LOCAL_BYTE_CAPACITY);
    while s.position() < length {
        check(&mut s, 997);
    }
    assert_eq!(s.read(&mut [0; 1]), SourceRead::Eof);
    let stats = s.monitor().statistics().unwrap();
    assert_eq!(stats.file_bytes, length);
    assert_eq!(stats.delivered_bytes, length);
    assert!(stats.wraps > 0);
    assert!(matches!(
        s.read(&mut []),
        SourceRead::Failure(SourceError {
            kind: SourceErrorKind::EmptyBuffer,
            ..
        })
    ));
    assert!(s.seek(SourceSeek::End(1)).is_err());
    s.seek(SourceSeek::End(-1)).unwrap();
    check(&mut s, 3);
}

struct Held {
    entered: mpsc::SyncSender<()>,
    release: mpsc::Receiver<()>,
    once: bool,
}
impl StorageReader for Held {
    fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize> {
        if !self.once {
            self.once = true;
            self.entered.send(()).unwrap();
            self.release.recv().unwrap();
        }
        Pattern.read_at(bytes, offset)
    }
}
#[test]
fn ten_thousand_seek_generations_reject_in_flight_completion() {
    let (tx, rx) = mpsc::sync_channel(1);
    let (release, wait) = mpsc::sync_channel(1);
    let mut s = source(
        Held {
            entered: tx,
            release: wait,
            once: false,
        },
        10_000_000,
        LOCAL_BYTE_CAPACITY,
    );
    rx.recv_timeout(Duration::from_secs(2)).unwrap();
    for n in 1..=10_000u64 {
        s.seek(SourceSeek::Start(n * 271)).unwrap();
    }
    release.send(()).unwrap();
    check(&mut s, 15_999);
    let stats = s.monitor().statistics().unwrap();
    assert_eq!(stats.generation, 10_001);
    assert_eq!(stats.stale_discarded_bytes, LOCAL_READ_CHUNK as u64);
    s.seek(SourceSeek::Current(50)).unwrap();
    check(&mut s, 100);
    assert!(s.monitor().statistics().unwrap().local_seeks > 0);
}

#[test]
fn cancelled_and_superseded_byte_waits_are_not_eof() {
    let (tx, rx) = mpsc::sync_channel(1);
    let (release, wait) = mpsc::sync_channel(1);
    let cancelled = Arc::new(AtomicBool::new(false));
    let c = cancelled.clone();
    let mut s = AsyncLocalByteSource::start(
        Held {
            entered: tx,
            release: wait,
            once: false,
        },
        1_000_000,
        0,
        Box::new(move || c.load(Ordering::Acquire)),
        LocalIoBudget::default(),
        true,
        LOCAL_BYTE_CAPACITY,
    )
    .unwrap();
    rx.recv_timeout(Duration::from_secs(2)).unwrap();
    s.set_interrupt(|| true);
    assert!(matches!(
        s.read(&mut [0; 32]),
        SourceRead::Failure(SourceError {
            kind: SourceErrorKind::Superseded,
            ..
        })
    ));
    s.set_interrupt(|| false);
    cancelled.store(true, Ordering::Release);
    assert_eq!(s.read(&mut [0; 32]), SourceRead::Cancelled);
    release.send(()).unwrap();
    let budget = s.shared.budget.clone();
    drop(s);
    assert_eq!(budget.workers(), 0);
}

#[test]
fn shutdown_retains_uncancellable_ownership_and_hard_worker_budget() {
    let (tx, rx) = mpsc::sync_channel(1);
    let (release, wait) = mpsc::sync_channel(1);
    let mut s = source(
        Held {
            entered: tx,
            release: wait,
            once: false,
        },
        1_000_000,
        LOCAL_BYTE_CAPACITY,
    );
    rx.recv_timeout(Duration::from_secs(2)).unwrap();
    let budget = s.shared.budget.clone();
    let other = budget.reserve().unwrap();
    assert!(budget.reserve().is_err());
    let monitor = s.monitor();
    let started = Instant::now();
    // Drop may not join an indefinitely blocked kernel read.
    s.set_interrupt(|| false);
    drop(s);
    assert!(started.elapsed() < RETIRE_WAIT + Duration::from_secs(1));
    assert_eq!(budget.workers(), 2);
    assert!(budget.reserve().is_err());
    release.send(()).unwrap();
    let deadline = Instant::now() + Duration::from_secs(2);
    while budget.workers() == 2 && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(1));
    }
    assert_eq!(budget.workers(), 1);
    assert!(monitor.statistics().is_none());
    drop(other);
    assert_eq!(budget.workers(), 0);
}

#[test]
fn permanent_read_error_is_not_eof_or_cached_success() {
    struct Bad;
    impl StorageReader for Bad {
        fn read_at(&mut self, _: &mut [u8], _: u64) -> std::io::Result<usize> {
            Err(std::io::Error::from(std::io::ErrorKind::PermissionDenied))
        }
    }
    let mut s = source(Bad, 1_000_000, LOCAL_BYTE_CAPACITY);
    assert!(matches!(
        s.read(&mut [0; 1]),
        SourceRead::Failure(SourceError {
            kind: SourceErrorKind::Io(std::io::ErrorKind::PermissionDenied),
            ..
        })
    ));
    assert!(s.failure().is_some());
}

#[test]
fn panicked_worker_cannot_release_a_retained_byte_owner_reservation() {
    struct Panics;
    impl StorageReader for Panics {
        fn read_at(&mut self, _: &mut [u8], _: u64) -> std::io::Result<usize> {
            panic!("injected storage-reader panic");
        }
    }
    let mut s = source(Panics, 1_000_000, LOCAL_BYTE_CAPACITY);
    assert!(matches!(
        s.read(&mut [0; 1]),
        SourceRead::Failure(SourceError {
            kind: SourceErrorKind::Panicked,
            ..
        })
    ));
    let budget = s.shared.budget.clone();
    assert_eq!(budget.workers(), 1);
    let other = budget.reserve().unwrap();
    assert!(budget.reserve().is_err());
    drop(s);
    assert_eq!(budget.workers(), 1);
    drop(other);
    assert_eq!(budget.workers(), 0);
}

#[test]
fn scalar_lead_excludes_gaps_overlap_partial_and_tail() {
    let m = EncodedLeadModel {
        payload_start: 100,
        payload_end: 100_000,
        max_packet_bytes: 1000,
        min_packet_samples: 1024,
        sample_rate: 48000,
        total_gap_bytes: 2000,
    };
    assert_eq!(m.lead_ns(100, 10100), 5 * 1024 * 1_000_000_000 / 48000);
    assert_eq!(m.lead_ns(90_000, 90_999), 0);
    assert_eq!(m.lead_ns(100_001, 120_000), 0);
}

// The delayed reader substitutes ONLY the underlying positional read. Neither
// the production window nor its timing/backpressure logic knows about injection.
struct Delayed {
    arm: Arc<AtomicU64>,
    entered: mpsc::SyncSender<()>,
    completed: Arc<AtomicBool>,
}
impl StorageReader for Delayed {
    fn read_at(&mut self, bytes: &mut [u8], offset: u64) -> std::io::Result<usize> {
        let ms = self.arm.swap(0, Ordering::AcqRel);
        if ms != 0 {
            self.entered.send(()).unwrap();
            thread::sleep(Duration::from_millis(ms));
            self.completed.store(true, Ordering::Release);
        }
        Pattern.read_at(bytes, offset)
    }
}

/// Explicit slow evidence volume; run separately from routine unit gates.
/// Byte-path evidence only: final installed playback/callback certification is
/// separately required and must not be inferred from this test.
#[test]
#[ignore = "LT2 real-time deterministic storage study (~100 s)"]
fn deterministic_delay_matrix_150_real_worker_reads() {
    for ms in [250, 500, 650, 750, 1000] {
        for repetition in 0..30 {
            let arm = Arc::new(AtomicU64::new(0));
            let completed = Arc::new(AtomicBool::new(false));
            let (tx, rx) = mpsc::sync_channel(1);
            let mut s = source(
                Delayed {
                    arm: arm.clone(),
                    entered: tx,
                    completed: completed.clone(),
                },
                10_000_000,
                LOCAL_BYTE_CAPACITY,
            );
            check(&mut s, LOCAL_READ_CHUNK); // Initial full prefill, minus one chunk.
            arm.store(ms, Ordering::Release);
            check(&mut s, LOCAL_READ_CHUNK); // Cross low watermark and begin storage stall.
            rx.recv_timeout(Duration::from_secs(2)).unwrap();
            let began = Instant::now();
            let mut progressed = 0;
            let mut max_wait = Duration::ZERO;
            let mut min_bytes = usize::MAX;
            // Conservative AAC-LC: 1536 encoded bytes/1024 samples, 48 kHz.
            // 72 kB/s consumption. Test does not claim that every MOV fits it.
            while !completed.load(Ordering::Acquire) {
                min_bytes = min_bytes.min(s.monitor().statistics().unwrap().buffered_bytes);
                let started = Instant::now();
                progressed += check(&mut s, 1536);
                max_wait = max_wait.max(started.elapsed());
                thread::sleep(Duration::from_nanos(1024 * 1_000_000_000 / 48000));
            }
            let stats = s.monitor().statistics().unwrap();
            println!(
                "LT2_DELAY ms={ms} repetition={repetition} elapsed_ns={} consumed={} max_byte_read_ns={} worker_read_ns={} lead_bytes={} minimum_bytes={min_bytes}",
                began.elapsed().as_nanos(),
                progressed,
                max_wait.as_nanos(),
                stats.max_read_ns,
                stats.buffered_bytes
            );
            assert!(progressed > 0);
            assert!(
                max_wait < Duration::from_millis(50),
                "{ms} ms repetition {repetition}: decoder byte wait {max_wait:?}"
            );
            let budget = s.shared.budget.clone();
            drop(s);
            assert_eq!(budget.workers(), 0);
        }
    }
}

#[test]
#[ignore = "LT2 real-time capacity study (~20 s)"]
fn capacity_study_all_five_candidates() {
    for capacity in [64, 128, 256, 512, 1024].map(|n| n * 1024) {
        for ms in [250, 500, 650, 750, 1000] {
            let arm = Arc::new(AtomicU64::new(0));
            let completed = Arc::new(AtomicBool::new(false));
            let (tx, rx) = mpsc::sync_channel(1);
            let mut s = source(
                Delayed {
                    arm: arm.clone(),
                    entered: tx,
                    completed: completed.clone(),
                },
                100_000_000,
                capacity,
            );
            check(&mut s, LOCAL_READ_CHUNK);
            arm.store(ms, Ordering::Release);
            check(&mut s, LOCAL_READ_CHUNK);
            rx.recv_timeout(Duration::from_secs(2)).unwrap();
            let mut max_wait = Duration::ZERO;
            let mut min_bytes = usize::MAX;
            while !completed.load(Ordering::Acquire) {
                min_bytes = min_bytes.min(s.monitor().statistics().unwrap().buffered_bytes);
                let start = Instant::now();
                check(&mut s, 1536);
                max_wait = max_wait.max(start.elapsed());
                thread::sleep(Duration::from_nanos(1024 * 1_000_000_000 / 48000));
            }
            println!(
                "LT2_CAPACITY capacity={capacity} ms={ms} max_byte_read_ns={} minimum_bytes={min_bytes}",
                max_wait.as_nanos()
            );
        }
    }
}

#[test]
fn transferred_descriptor_survives_path_replacement_and_short_file_prefill() {
    use std::io::Write;
    let root =
        std::env::temp_dir().join(format!("liteplayer-lt2-authority-{}", std::process::id()));
    std::fs::create_dir_all(&root).unwrap();
    let path = root.join("selected");
    let moved = root.join("retained");
    let mut f = File::create(&path).unwrap();
    f.write_all(b"original descriptor bytes").unwrap();
    drop(f);
    let source = crate::FileByteSource::open(&path).unwrap();
    std::fs::rename(&path, &moved).unwrap();
    std::fs::write(&path, b"replacement wrong bytes").unwrap();
    let budget = LocalIoBudget::default();
    let mut source = source.into_async(budget.clone(), true).unwrap();
    let mut bytes = [0; 100];
    assert_eq!(source.read(&mut bytes), SourceRead::Data(25));
    assert_eq!(&bytes[..25], b"original descriptor bytes");
    assert_eq!(source.read(&mut bytes), SourceRead::Eof);
    drop(source);
    assert_eq!(budget.workers(), 0);
    std::fs::remove_dir_all(root).unwrap();
}
