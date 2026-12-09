use liteplayer_ffmpeg::{MediaByteSource, SourceRead, SourceSeek};
use liteplayer_http::*;
use std::{
    io::{Read, Write},
    net::TcpListener,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::Duration,
};
struct Server {
    url: String,
    stop: Arc<AtomicBool>,
    join: Option<thread::JoinHandle<()>>,
    records: Arc<Mutex<Vec<(u64, bool)>>>,
}
impl Server {
    fn new(failures: usize, validator: &'static str, changed: bool) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://{}/test", listener.local_addr().unwrap());
        let stop = Arc::new(AtomicBool::new(false));
        let quit = stop.clone();
        let records = Arc::new(Mutex::new(Vec::new()));
        let rec = records.clone();
        let join = thread::spawn(move || {
            let mut attempt = 0;
            while !quit.load(Ordering::Acquire) {
                match listener.accept() {
                    Ok((mut s, _)) => {
                        s.set_read_timeout(Some(Duration::from_millis(500)))
                            .unwrap();
                        let mut h = Vec::new();
                        let mut byte = [0];
                        while h.len() < 16384 && !h.ends_with(b"\r\n\r\n") {
                            if s.read(&mut byte).unwrap_or(0) != 1 {
                                break;
                            }
                            h.push(byte[0]);
                        }
                        let h = String::from_utf8_lossy(&h).to_ascii_lowercase();
                        let offset = h
                            .lines()
                            .find_map(|l| {
                                l.strip_prefix("range: bytes=")
                                    .and_then(|s| s.split('-').next())
                                    .and_then(|s| s.parse::<u64>().ok())
                            })
                            .unwrap_or(0);
                        rec.lock().unwrap().push((offset, h.contains("if-range:")));
                        attempt += 1;
                        let v = if changed && attempt > 1 {
                            "ETag: \"changed\"\r\n"
                        } else {
                            validator
                        };
                        let total = 1024 * 1024u64;
                        let _ = write!(
                            s,
                            "HTTP/1.1 206 Partial Content\r\nContent-Length: {}\r\nContent-Range: bytes {}-{}/{}\r\n{}Connection: close\r\n\r\n",
                            total - offset,
                            offset,
                            total - 1,
                            total,
                            v
                        );
                        let end = if attempt <= failures {
                            (offset + 32768).min(total)
                        } else {
                            total
                        };
                        let mut pos = offset;
                        while pos < end {
                            let n = (end - pos).min(4096) as usize;
                            let data: Vec<_> =
                                (pos..pos + n as u64).map(|i| (i % 251) as u8).collect();
                            if s.write_all(&data).is_err() {
                                break;
                            }
                            pos += n as u64;
                        }
                    }
                    Err(_) => thread::sleep(Duration::from_millis(1)),
                }
            }
        });
        Self {
            url,
            stop,
            join: Some(join),
            records,
        }
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        self.join.take().unwrap().join().unwrap();
    }
}
fn drain(s: &mut HttpByteSource) -> Result<u64, ()> {
    let mut b = [0; 997];
    let mut checked = 0;
    loop {
        match s.read(&mut b) {
            SourceRead::Data(n) => {
                let start = s.position() - n as u64;
                for (i, &v) in b[..n].iter().enumerate() {
                    assert_eq!(v, ((start + i as u64) % 251) as u8);
                }
                checked += n as u64;
            }
            SourceRead::Eof => return Ok(checked),
            _ => return Err(()),
        }
    }
}
#[test]
fn strong_entity_reconnects_at_undelivered_offset_same_epoch_and_worker() {
    let server = Server::new(2, "ETag: \"fixed\"\r\n", false);
    let mut s = HttpByteSource::open(HttpSourceRequest::new(&server.url).unwrap()).unwrap();
    assert_eq!(drain(&mut s), Ok(1024 * 1024));
    let m = s.monitor();
    let facts = m.snapshot();
    assert_eq!(facts.recovery_attempts, 2);
    assert_eq!(facts.transport_epoch, 1);
    assert_eq!(facts.request_attempt, 3);
    assert_eq!(facts.stale_publications, 0);
    assert_eq!(facts.workers_created, 1);
    assert!(facts.successful_recoveries >= 1);
    assert_eq!(server.records.lock().unwrap().len(), 3);
    assert!(
        server.records.lock().unwrap()[1..]
            .iter()
            .all(|r| r.0 == 0 || r.1)
    );
    drop(s);
    assert_eq!(m.snapshot().workers_joined, 1);
}
#[test]
fn date_validator_recovers() {
    let server = Server::new(1, "Last-Modified: Wed, 21 Oct 2015 07:28:00 GMT\r\n", false);
    let mut s = HttpByteSource::open(HttpSourceRequest::new(&server.url).unwrap()).unwrap();
    assert!(drain(&mut s).is_ok());
    assert!(
        server.records.lock().unwrap()[1..]
            .iter()
            .all(|r| r.0 == 0 || r.1)
    );
}
#[test]
fn no_validator_and_weak_only_refuse_recovery_after_delivery() {
    for validator in ["", "ETag: W/\"weak\"\r\n"] {
        let server = Server::new(10, validator, false);
        let request = HttpSourceRequest::new(&server.url).unwrap();
        let observer = request.observer();
        if let Ok(mut s) = HttpByteSource::open(request) {
            assert!(drain(&mut s).is_err());
        }
        let f = observer.snapshot().unwrap();
        assert!(matches!(
            f.failure.unwrap().kind,
            HttpFailureKind::RecoveryIdentityUnavailable | HttpFailureKind::RecoveryExhausted
        ));
    }
}
#[test]
fn changed_entity_never_delivers_recovered_bytes() {
    let server = Server::new(1, "ETag: \"fixed\"\r\n", true);
    let request = HttpSourceRequest::new(&server.url).unwrap();
    let o = request.observer();
    if let Ok(mut s) = HttpByteSource::open(request) {
        assert!(drain(&mut s).is_err());
    }
    assert_eq!(
        o.snapshot().unwrap().failure.unwrap().kind,
        HttpFailureKind::ResourceChanged
    );
    assert_eq!(o.snapshot().unwrap().successful_recoveries, 0);
}
#[test]
fn exhausted_recovery_is_one_terminal_and_stays_bounded() {
    let server = Server::new(100, "ETag: \"fixed\"\r\n", false);
    let r = HttpSourceRequest::new(&server.url).unwrap();
    let o = r.observer();
    if let Ok(mut s) = HttpByteSource::open(r) {
        assert!(drain(&mut s).is_err());
        assert!(matches!(s.read(&mut [0; 1]), SourceRead::Failure(_)));
    }
    let f = o.snapshot().unwrap();
    assert_eq!(f.failure.unwrap().kind, HttpFailureKind::RecoveryExhausted);
    assert_eq!(f.recovery_attempts, 3);
    assert_eq!(f.failed_recoveries, 1);
    assert_eq!(f.requests, 4);
    assert_eq!(f.workers_joined, 1);
}
#[test]
fn cooperative_media_seek_interrupt_is_nonterminal() {
    let server = Server::new(0, "ETag: \"fixed\"\r\n", false);
    let flag = Arc::new(AtomicBool::new(false));
    let f = flag.clone();
    let mut s = HttpByteSource::open_interruptible(
        HttpSourceRequest::new(&server.url).unwrap(),
        || false,
        move || f.load(Ordering::Acquire),
    )
    .unwrap();
    flag.store(true, Ordering::Release);
    assert!(
        matches!(s.read(&mut[0;1]),SourceRead::Failure(e) if e.kind==liteplayer_ffmpeg::SourceErrorKind::Superseded)
    );
    assert!(s.failure().is_none());
    flag.store(false, Ordering::Release);
    s.seek(SourceSeek::Start(11000)).unwrap();
    assert!(drain(&mut s).is_ok());
    assert_eq!(s.monitor().snapshot().transport_epoch, 2);
}

#[test]
fn backoff_is_cancelled_without_waiting_for_its_deadline() {
    let server = Server::new(100, "ETag: \"fixed\"\r\n", false);
    let request = HttpSourceRequest::new(&server.url).unwrap();
    let observer = request.observer();
    let seen = observer.clone();
    let cancelled = Arc::new(AtomicBool::new(false));
    let flag = cancelled.clone();
    let trigger = thread::spawn(move || {
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        while seen.snapshot().is_none_or(|s| s.recovery_attempts < 2) {
            assert!(std::time::Instant::now() < deadline);
            thread::sleep(Duration::from_millis(1));
        }
        flag.store(true, Ordering::Release);
    });
    let start = std::time::Instant::now();
    if let Ok(mut source) =
        HttpByteSource::open_cancellable(request, move || cancelled.load(Ordering::Acquire))
    {
        while let SourceRead::Data(_) = source.read(&mut [0; 4096]) {}
    }
    trigger.join().unwrap();
    assert!(start.elapsed() < Duration::from_secs(1));
    let facts = observer.snapshot().unwrap();
    assert_eq!(facts.workers_joined, 1);
    assert!(facts.recovery_attempts <= 3);
}

#[test]
fn unavailable_identity_after_seek_zero_never_retries_old_entity() {
    let server = Server::new(0, "", false);
    let mut source = HttpByteSource::open(HttpSourceRequest::new(&server.url).unwrap()).unwrap();
    assert!(matches!(source.read(&mut [0; 31]), SourceRead::Data(_)));
    assert!(source.monitor().snapshot().delivered_bytes > 0);
    drop(server); // next connection fails after explicit Seek to byte zero
    let error = source.seek(SourceSeek::Start(0)).unwrap_err();
    assert_eq!(
        error.kind,
        liteplayer_ffmpeg::SourceErrorKind::External(
            HttpFailureKind::RecoveryIdentityUnavailable as u32
        )
    );
    let facts = source.monitor().snapshot();
    assert_eq!(facts.consumer_position, 0);
    assert!(facts.delivered_bytes > 0);
    assert_eq!(facts.recovery_attempts, 0);
    assert_eq!(facts.transport_epoch, 2);
}
