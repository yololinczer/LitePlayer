#![forbid(unsafe_code)]
use liteplayer_ffmpeg::*;
use std::{
    cell::Cell,
    path::PathBuf,
    rc::Rc,
    sync::atomic::{AtomicU64, Ordering},
};

struct Temp(PathBuf);
impl Temp {
    fn new(bytes: &[u8]) -> Self {
        static ID: AtomicU64 = AtomicU64::new(0);
        let p = std::env::temp_dir().join(format!(
            "ae216-{}-{}",
            std::process::id(),
            ID.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::write(&p, bytes).unwrap();
        Self(p)
    }
    fn source(&self) -> FileByteSource {
        FileByteSource::open(&self.0).unwrap()
    }
}
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
fn fixture() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/audio.m4a")
}

#[test]
fn read_short_eof_and_empty_are_distinct() {
    let p = Temp::new(b"abc");
    let mut s = p.source();
    let mut b = [0; 16];
    assert_eq!(
        s.read(&mut []),
        SourceRead::Failure(SourceError::new(
            SourceOperation::Read,
            SourceErrorKind::EmptyBuffer
        ))
    );
    assert_eq!(s.read(&mut b), SourceRead::Data(3));
    assert_eq!(&b[..3], b"abc");
    assert_eq!(s.position(), 3);
    assert_eq!(s.read(&mut b), SourceRead::Eof);
    assert_eq!(s.read(&mut b), SourceRead::Eof);
}
#[test]
fn seek_start_current_end_size_and_rejected_offsets_do_not_mutate() {
    let p = Temp::new(b"abcdef");
    let mut s = p.source();
    assert_eq!(
        s.capabilities(),
        SourceCapabilities {
            seekable: true,
            known_length: true
        }
    );
    assert_eq!(s.seek(SourceSeek::Start(3)), Ok(3));
    assert_eq!(s.length(), Ok(Some(6)));
    assert_eq!(s.position(), 3);
    assert_eq!(s.seek(SourceSeek::Current(-2)), Ok(1));
    assert_eq!(s.seek(SourceSeek::End(-1)), Ok(5));
    for (q, k) in [
        (SourceSeek::Current(-6), SourceErrorKind::InvalidSeek),
        (SourceSeek::Start(u64::MAX), SourceErrorKind::Overflow),
        (SourceSeek::End(i64::MAX), SourceErrorKind::Overflow),
    ] {
        assert_eq!(s.seek(q).unwrap_err().kind, k);
        assert_eq!(s.position(), 5);
    }
    assert_eq!(s.seek(SourceSeek::Start(100)), Ok(100));
    assert_eq!(s.read(&mut [0]), SourceRead::Eof);
}
#[test]
fn unlink_after_open_keeps_owned_descriptor() {
    let p = Temp::new(b"abcdef");
    let mut s = p.source();
    std::fs::remove_file(&p.0).unwrap();
    assert_eq!(s.read(&mut [0; 6]), SourceRead::Data(6));
    assert_eq!(s.seek(SourceSeek::Start(0)), Ok(0));
    assert_eq!(s.length(), Ok(Some(6)));
}
#[test]
fn rename_replacement_does_not_change_source_inode() {
    let p = Temp::new(b"original");
    let replacement = Temp::new(b"new");
    let mut s = p.source();
    std::fs::rename(&replacement.0, &p.0).unwrap();
    let mut b = [0; 16];
    assert_eq!(s.read(&mut b), SourceRead::Data(8));
    assert_eq!(&b[..8], b"original");
    assert_eq!(s.length(), Ok(Some(8)));
}
#[test]
fn truncate_changes_fstat_size_and_yields_finite_eof() {
    let p = Temp::new(b"abcdef");
    let mut s = p.source();
    std::fs::OpenOptions::new()
        .write(true)
        .open(&p.0)
        .unwrap()
        .set_len(2)
        .unwrap();
    assert_eq!(s.length(), Ok(Some(2)));
    assert_eq!(s.read(&mut [0; 16]), SourceRead::Data(2));
    assert_eq!(s.read(&mut [0]), SourceRead::Eof);
}
#[test]
fn cancellation_checked_before_and_after_read() {
    let p = Temp::new(b"abc");
    let cancel = Rc::new(Cell::new(false));
    let c = cancel.clone();
    let mut s = FileByteSource::open_cancellable(&p.0, move || c.get()).unwrap();
    cancel.set(true);
    assert_eq!(s.read(&mut [0]), SourceRead::Cancelled);
    assert_eq!(s.position(), 0);
    assert_eq!(s.length().unwrap_err().kind, SourceErrorKind::Cancelled);
    assert_eq!(
        s.seek(SourceSeek::Start(0)).unwrap_err().kind,
        SourceErrorKind::Cancelled
    );
    // Switch cancellation during the post-read check, after open's two checks.
    let calls = Rc::new(Cell::new(0));
    let c = calls.clone();
    let mut s = FileByteSource::open_cancellable(&p.0, move || {
        c.set(c.get() + 1);
        c.get() >= 4
    })
    .unwrap();
    assert_eq!(s.read(&mut [0]), SourceRead::Cancelled);
    assert_eq!(s.position(), 1);
}

struct Wrapped {
    file: FileByteSource,
    drops: Rc<Cell<u32>>,
    fault: u8,
    chunk: usize,
    read_calls: Rc<Cell<u64>>,
}
impl Drop for Wrapped {
    fn drop(&mut self) {
        self.drops.set(self.drops.get() + 1);
    }
}
impl MediaByteSource for Wrapped {
    fn capabilities(&self) -> SourceCapabilities {
        SourceCapabilities {
            seekable: self.fault != 5,
            known_length: self.fault != 5,
        }
    }
    fn position(&self) -> u64 {
        self.file.position()
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        if self.fault == 5 {
            Ok(None)
        } else {
            self.file.length()
        }
    }
    fn seek(&mut self, t: SourceSeek) -> Result<u64, SourceError> {
        self.file.seek(t)
    }
    fn read(&mut self, b: &mut [u8]) -> SourceRead {
        self.read_calls.set(self.read_calls.get() + 1);
        match self.fault {
            1 => panic!("test-only read panic"),
            2 => SourceRead::Cancelled,
            3 => SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::Io(std::io::ErrorKind::PermissionDenied),
            )),
            4 => SourceRead::Data(0),
            6 => SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::Unsupported,
            )),
            _ => {
                let n = b.len().min(self.chunk);
                self.file.read(&mut b[..n])
            }
        }
    }
}
fn wrapped(fault: u8, chunk: usize) -> (Wrapped, Rc<Cell<u32>>, Rc<Cell<u64>>) {
    let drops = Rc::new(Cell::new(0));
    let calls = Rc::new(Cell::new(0));
    (
        Wrapped {
            file: FileByteSource::open(&fixture()).unwrap(),
            drops: drops.clone(),
            fault,
            chunk,
            read_calls: calls.clone(),
        },
        drops,
        calls,
    )
}
#[test]
fn callback_panic_is_terminal_typed_error_and_drops_source_once() {
    let (s, drops, _) = wrapped(1, 32768);
    assert!(matches!(
        InputContext::open_source(s),
        Err(FfmpegError::Source(SourceError {
            kind: SourceErrorKind::Panicked,
            ..
        }))
    ));
    assert_eq!(drops.get(), 1);
}
#[test]
fn cancelled_io_failure_and_invalid_data_are_not_eof() {
    for (fault, expected) in [
        (2, SourceErrorKind::Cancelled),
        (3, SourceErrorKind::Io(std::io::ErrorKind::PermissionDenied)),
        (4, SourceErrorKind::InvalidRead),
        (6, SourceErrorKind::Unsupported),
    ] {
        let (s, drops, _) = wrapped(fault, 32768);
        assert!(
            matches!(InputContext::open_source(s), Err(FfmpegError::Source(e)) if e.kind == expected)
        );
        assert_eq!(drops.get(), 1);
    }
}
#[test]
fn tiny_short_reads_probe_and_drain_without_filename_hint() {
    let (s, drops, calls) = wrapped(0, 7);
    let mut input = InputContext::open_source(s).unwrap();
    assert_eq!(
        input.select_audio().unwrap(),
        InputContext::open_local(&fixture())
            .unwrap()
            .select_audio()
            .unwrap()
    );
    assert_eq!(drops.get(), 0);
    let mut packet = Packet::new().unwrap();
    let mut count = 0;
    while input.read_packet(&mut packet).unwrap() != ReadPacket::Eof {
        count += 1;
    }
    assert!(count > 0 && calls.get() > 10);
    drop(input);
    assert_eq!(drops.get(), 1);
}
#[test]
fn nonseekable_unknown_size_source_does_not_advertise_seek() {
    let (mut s, drops, _) = wrapped(5, 1024);
    s.file =
        FileByteSource::open(&fixture().parent().unwrap().join("ae2.16/faststart.m4a")).unwrap();
    let mut input = InputContext::open_source(s).unwrap();
    assert!(!input.media_info().seekable);
    let mut packet = Packet::new().unwrap();
    let mut count = 0;
    while input.read_packet(&mut packet).unwrap() != ReadPacket::Eof {
        count += 1;
    }
    assert!(count > 0);
    drop(input);
    assert_eq!(drops.get(), 1);
}
#[test]
fn corrupt_open_failure_drops_source_once() {
    for bytes in [b"".as_slice(), b"broken"] {
        let p = Temp::new(bytes);
        let drops = Rc::new(Cell::new(0));
        let s = Wrapped {
            file: p.source(),
            drops: drops.clone(),
            fault: 0,
            chunk: 32768,
            read_calls: Rc::new(Cell::new(0)),
        };
        assert!(InputContext::open_source(s).is_err());
        assert_eq!(drops.get(), 1);
    }
}

#[test]
fn panic_payload_is_owned_until_rust_teardown_and_dropped_after_source() {
    use std::sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    };
    struct Payload(Arc<AtomicUsize>);
    impl Drop for Payload {
        fn drop(&mut self) {
            assert_eq!(self.0.load(Ordering::SeqCst), 2);
            self.0.fetch_add(1, Ordering::SeqCst);
        }
    }
    struct Panicking {
        file: FileByteSource,
        state: Arc<AtomicUsize>,
    }
    impl Drop for Panicking {
        fn drop(&mut self) {
            self.state.fetch_add(2, Ordering::SeqCst);
        }
    }
    impl MediaByteSource for Panicking {
        fn capabilities(&self) -> SourceCapabilities {
            self.file.capabilities()
        }
        fn read(&mut self, _: &mut [u8]) -> SourceRead {
            std::panic::panic_any(Payload(self.state.clone()))
        }
        fn seek(&mut self, t: SourceSeek) -> Result<u64, SourceError> {
            self.file.seek(t)
        }
        fn position(&self) -> u64 {
            self.file.position()
        }
        fn length(&mut self) -> Result<Option<u64>, SourceError> {
            self.file.length()
        }
    }
    let state = Arc::new(AtomicUsize::new(0));
    let source = Panicking {
        file: FileByteSource::open(&fixture()).unwrap(),
        state: state.clone(),
    };
    assert!(matches!(
        InputContext::open_source(source),
        Err(FfmpegError::Source(SourceError {
            kind: SourceErrorKind::Panicked,
            ..
        }))
    ));
    assert_eq!(state.load(Ordering::SeqCst), 3);
}

#[test]
fn asynchronous_terminal_failure_is_not_hidden_by_buffered_data_or_demux_eof() {
    struct Health {
        file: FileByteSource,
        failed: Rc<Cell<bool>>,
        reads: Rc<Cell<u64>>,
    }
    impl MediaByteSource for Health {
        fn capabilities(&self) -> SourceCapabilities {
            self.file.capabilities()
        }
        fn read(&mut self, dst: &mut [u8]) -> SourceRead {
            self.reads.set(self.reads.get() + 1);
            self.file.read(dst)
        }
        fn seek(&mut self, t: SourceSeek) -> Result<u64, SourceError> {
            self.file.seek(t)
        }
        fn position(&self) -> u64 {
            self.file.position()
        }
        fn length(&mut self) -> Result<Option<u64>, SourceError> {
            self.file.length()
        }
        fn failure(&self) -> Option<SourceError> {
            self.failed.get().then_some(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::External(17),
            ))
        }
    }
    for already_eof in [false, true] {
        let failed = Rc::new(Cell::new(false));
        let reads = Rc::new(Cell::new(0));
        let mut input = InputContext::open_source(Health {
            file: FileByteSource::open(&fixture()).unwrap(),
            failed: failed.clone(),
            reads: reads.clone(),
        })
        .unwrap();
        let mut packet = Packet::new().unwrap();
        if already_eof {
            while input.read_packet(&mut packet).unwrap() != ReadPacket::Eof {}
        }
        let before = reads.get();
        failed.set(true);
        assert!(matches!(
            input.read_packet(&mut packet),
            Err(FfmpegError::Source(SourceError {
                kind: SourceErrorKind::External(17),
                ..
            }))
        ));
        assert_eq!(
            reads.get(),
            before,
            "failure must surface even with no further source reads"
        );
    }
}

#[test]
fn superseded_read_is_typed_and_only_explicit_seek_clears_handoff() {
    use liteplayer_core::{DurationKnowledge, MediaPosition, SourceTimeBase, SourceTimestamp};
    struct Interrupt {
        file: FileByteSource,
        flag: Rc<Cell<bool>>,
    }
    impl MediaByteSource for Interrupt {
        fn capabilities(&self) -> SourceCapabilities {
            self.file.capabilities()
        }
        fn read(&mut self, dst: &mut [u8]) -> SourceRead {
            if self.flag.get() {
                SourceRead::Failure(SourceError::new(
                    SourceOperation::Read,
                    SourceErrorKind::Superseded,
                ))
            } else {
                self.file.read(dst)
            }
        }
        fn seek(&mut self, p: SourceSeek) -> Result<u64, SourceError> {
            self.file.seek(p)
        }
        fn position(&self) -> u64 {
            self.file.position()
        }
        fn length(&mut self) -> Result<Option<u64>, SourceError> {
            self.file.length()
        }
    }
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ae2.11/seek45.m4a");
    let flag = Rc::new(Cell::new(false));
    let source = Interrupt {
        file: FileByteSource::open(&path).unwrap(),
        flag: flag.clone(),
    };
    let mut input = InputContext::open_source(source).unwrap();
    let index = input.select_audio().unwrap();
    let mut packet = Packet::new().unwrap();
    flag.set(true);
    let mut interrupted = false;
    for _ in 0..10000 {
        match input.read_packet(&mut packet) {
            Err(FfmpegError::Source(e)) if e.kind == SourceErrorKind::Superseded => {
                interrupted = true;
                break;
            }
            Ok(ReadPacket::Available) => {}
            other => panic!("unexpected {other:?}"),
        }
    }
    assert!(interrupted);
    flag.set(false);
    assert!(
        matches!(input.read_packet(&mut packet),Err(FfmpegError::Source(e)) if e.kind==SourceErrorKind::Superseded)
    );
    let map = SeekMapping::certified(
        SourceTimestamp::new(0, SourceTimeBase::new(1, 48000).unwrap()),
        -1024,
        48000,
        2048,
        DurationKnowledge::Unknown,
    )
    .unwrap();
    input
        .seek(
            index,
            map,
            map.plan(MediaPosition::from_millis(10000)).unwrap(),
        )
        .unwrap();
    let mut packets = 0;
    while let ReadPacket::Available = input.read_packet(&mut packet).unwrap() {
        packets += 1;
    }
    assert!(packets > 100);
}
