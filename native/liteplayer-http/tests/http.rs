use liteplayer_ffmpeg::{MediaByteSource, SourceErrorKind, SourceRead, SourceSeek};
use liteplayer_http::*;
use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

struct Server {
    url: String,
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
    requests: Arc<Mutex<Vec<String>>>,
}
impl Server {
    fn new(mode: &'static str) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://{}/media", listener.local_addr().unwrap());
        let redirect_target = format!("http://{}/target", listener.local_addr().unwrap());
        let stop = Arc::new(AtomicBool::new(false));
        let quit = stop.clone();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let recorded = requests.clone();
        let thread = thread::spawn(move || {
            while !quit.load(Ordering::Relaxed) {
                match listener.accept() {
                    Ok((mut socket, _)) => {
                        socket
                            .set_read_timeout(Some(Duration::from_secs(1)))
                            .unwrap();
                        socket
                            .set_write_timeout(Some(Duration::from_millis(100)))
                            .unwrap();
                        let mut header = Vec::new();
                        let mut byte = [0];
                        while header.len() < 16384 && !header.ends_with(b"\r\n\r\n") {
                            if socket.read(&mut byte).unwrap_or(0) != 1 {
                                break;
                            }
                            header.push(byte[0]);
                        }
                        if header.is_empty() {
                            continue;
                        }
                        let header = String::from_utf8_lossy(&header).to_string();
                        recorded.lock().unwrap().push(header.clone());
                        if mode == "redirect" && header.starts_with("GET /media ") {
                            let _ = write!(
                                socket,
                                "HTTP/1.1 302 Found\r\nLocation: {redirect_target}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                            );
                            continue;
                        }
                        let offset = header
                            .lines()
                            .find_map(|s| {
                                s.to_ascii_lowercase()
                                    .strip_prefix("range: bytes=")
                                    .and_then(|s| s.split('-').next())
                                    .and_then(|s| s.parse::<usize>().ok())
                            })
                            .unwrap_or(0);
                        let hang = || {
                            while !quit.load(Ordering::Relaxed) {
                                thread::sleep(Duration::from_millis(2));
                            }
                        };
                        if mode == "headers" {
                            hang();
                            continue;
                        }
                        let length = if mode == "large" {
                            2_usize * 1024 * 1024 * 1024
                        } else {
                            512 * 1024
                        };
                        let range = mode != "200"
                            && mode != "chunked"
                            && !(mode == "ignored" && offset > 0);
                        let status = match mode {
                            "401" => 401,
                            "403" => 403,
                            "404" => 404,
                            "408" => 408,
                            "429" => 429,
                            "500" => 500,
                            "416" if offset > 0 => 416,
                            _ if range => 206,
                            _ => 200,
                        };
                        let mut response = format!(
                            "HTTP/1.1 {status} Test\r\nConnection: close\r\nETag: {}\r\n",
                            if mode == "changed-weak" && offset > 0 {
                                "W/\"two\""
                            } else if mode == "changed-weak" {
                                "W/\"one\""
                            } else if mode == "changed" && offset > 0 {
                                "\"two\""
                            } else {
                                "\"one\""
                            }
                        );
                        if mode == "chunked" {
                            response.push_str("Transfer-Encoding: chunked\r\n\r\n");
                        } else {
                            let start = if range { offset } else { 0 };
                            response += &format!("Content-Length: {}\r\n", length - start);
                            if status == 206 {
                                response += &format!(
                                    "Content-Range: bytes {}-{}/{}\r\n",
                                    if mode == "bad" { offset + 1 } else { offset },
                                    length - 1,
                                    length
                                );
                            }
                            response += "\r\n";
                        }
                        if socket.write_all(response.as_bytes()).is_err() {
                            continue;
                        }
                        if mode == "body" {
                            hang();
                            continue;
                        }
                        let end = if mode == "truncated" { 128 } else { length };
                        let mut pos = if range { offset } else { 0 };
                        while pos < end && !quit.load(Ordering::Relaxed) {
                            let n = if mode == "fragment" { 7 } else { 4096 };
                            let data = (pos..(pos + n).min(end))
                                .map(|n| (n % 251) as u8)
                                .collect::<Vec<_>>();
                            let result = if mode == "chunked" {
                                write!(socket, "{:x}\r\n", data.len())
                                    .and_then(|_| socket.write_all(&data))
                                    .and_then(|_| socket.write_all(b"\r\n"))
                            } else {
                                socket.write_all(&data)
                            };
                            if result.is_err() {
                                break;
                            }
                            pos += data.len();
                        }
                        if mode == "chunked" {
                            let _ = socket.write_all(b"0\r\n\r\n");
                        }
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        thread::sleep(Duration::from_millis(1))
                    }
                    Err(e) => panic!("{e}"),
                }
            }
        });
        Self {
            url,
            stop,
            thread: Some(thread),
            requests,
        }
    }
    fn request(&self) -> HttpSourceRequest {
        HttpSourceRequest::new(&self.url).unwrap()
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        let _ = TcpStream::connect(
            self.url
                .trim_start_matches("http://")
                .trim_end_matches("/media"),
        );
        self.thread.take().unwrap().join().unwrap();
    }
}
fn bytes(source: &mut HttpByteSource, n: usize) -> Vec<u8> {
    let mut v = vec![0; n];
    let mut pos = 0;
    while pos < n {
        match source.read(&mut v[pos..]) {
            SourceRead::Data(n) => pos += n,
            other => panic!("unexpected {other:?}"),
        }
    }
    v
}
fn check(data: &[u8], offset: usize) {
    assert!(
        data.iter()
            .enumerate()
            .all(|(i, v)| *v == ((i + offset) % 251) as u8)
    );
}
#[test]
fn full_200_and_chunked_unknown_length_keep_empty_distinct_from_eof() {
    for mode in ["200", "chunked"] {
        let server = Server::new(mode);
        let mut source = HttpByteSource::open(server.request()).unwrap();
        assert!(!source.capabilities().seekable);
        assert_eq!(
            source.length().unwrap(),
            if mode == "200" {
                Some(512 * 1024)
            } else {
                None
            }
        );
        assert!(matches!(source.read(&mut []), SourceRead::Failure(_)));
        check(&bytes(&mut source, 512 * 1024), 0);
        assert_eq!(source.read(&mut [0]), SourceRead::Eof);
        assert_eq!(source.read(&mut [0]), SourceRead::Eof);
        assert_eq!(server.requests.lock().unwrap().len(), 1);
    }
}
#[test]
fn range_offsets_fragmentation_and_same_worker_are_exact() {
    let server = Server::new("fragment");
    let mut source = HttpByteSource::open(server.request()).unwrap();
    let monitor = source.monitor();
    assert!(source.capabilities().seekable);
    check(&bytes(&mut source, 31), 0);
    for n in [50000, 123456, 7, 400000, 32] {
        assert_eq!(source.seek(SourceSeek::Start(n)).unwrap(), n);
        check(&bytes(&mut source, 31), n as usize);
    }
    let epoch = monitor.snapshot().transport_epoch;
    assert!(source.seek(SourceSeek::Current(i64::MIN)).is_err());
    assert!(source.seek(SourceSeek::Start(u64::MAX)).is_err());
    assert_eq!(monitor.snapshot().transport_epoch, epoch);
    assert_eq!(source.seek(SourceSeek::End(100)).unwrap(), 512 * 1024 + 100);
    assert_eq!(source.read(&mut [0]), SourceRead::Eof);
    assert_eq!(source.seek(SourceSeek::Start(500)).unwrap(), 500);
    check(&bytes(&mut source, 100), 500);
    drop(source);
    let s = monitor.snapshot();
    assert_eq!(s.workers_created, 1);
    assert_eq!(s.workers_joined, 1);
    assert_eq!(s.workers_exited, 1);
    assert_eq!(s.buffer_releases, 1);
    assert_eq!(s.buffered_bytes, 0);
    assert_eq!(s.stale_publications, 0);
}
#[test]
fn ignored_range_416_and_changed_entity_are_typed_and_never_retried() {
    for (mode, expected) in [
        ("ignored", HttpFailureKind::RangeNotHonored),
        ("416", HttpFailureKind::RangeUnsatisfiable),
        ("changed", HttpFailureKind::ResourceChanged),
    ] {
        let server = Server::new(mode);
        let mut source = HttpByteSource::open(server.request()).unwrap();
        let observer = source.monitor();
        assert!(source.seek(SourceSeek::Start(100000)).is_err());
        assert_eq!(observer.snapshot().failure.unwrap().kind, expected);
        assert_eq!(observer.snapshot().requests, 2);
        assert!(matches!(source.read(&mut [0; 4]), SourceRead::Failure(_)));
    }
}
#[test]
fn advisory_range_support_does_not_fabricate_seekability() {
    let server = Server::new("200");
    let mut source = HttpByteSource::open(server.request()).unwrap();
    assert_eq!(
        source.seek(SourceSeek::Start(123)).unwrap_err().kind,
        SourceErrorKind::Unsupported
    );
    assert_eq!(source.monitor().snapshot().requests, 1);
}
#[test]
fn bad_content_range_and_http_statuses_fail_without_secret_diagnostics_or_retry() {
    for (mode, kind) in [
        ("bad", HttpFailureKind::InvalidRange),
        ("401", HttpFailureKind::Authorization),
        ("403", HttpFailureKind::Authorization),
        ("404", HttpFailureKind::NotFound),
        ("408", HttpFailureKind::Timeout),
        ("429", HttpFailureKind::RateLimited),
        ("500", HttpFailureKind::Server),
    ] {
        let server = Server::new(mode);
        let request = server.request();
        let observer = request.observer();
        let error = match HttpByteSource::open(request) {
            Err(e) => e,
            Ok(_) => panic!("must fail"),
        };
        assert_eq!(error.kind, kind);
        let s = observer.snapshot().unwrap();
        assert_eq!(s.requests, 1);
        assert_eq!(s.workers_joined, 1);
        assert_eq!(s.buffer_releases, 1);
    }
}
#[test]
fn truncated_content_length_is_failure_never_clean_eof() {
    let server = Server::new("truncated");
    let request = server.request();
    let observer = request.observer();
    if let Ok(mut source) = HttpByteSource::open(request) {
        loop {
            match source.read(&mut [0; 4096]) {
                SourceRead::Data(_) => {}
                SourceRead::Failure(_) => break,
                other => panic!("{other:?}"),
            }
        }
    }
    assert_eq!(
        observer.snapshot().unwrap().failure.unwrap().kind,
        HttpFailureKind::RecoveryExhausted
    );
}
#[test]
fn full_buffer_backpressure_bounds_a_two_gib_logical_response_and_drop_joins() {
    let server = Server::new("large");
    let source = HttpByteSource::open(server.request()).unwrap();
    let monitor = source.monitor();
    let start = Instant::now();
    while monitor.snapshot().max_occupancy < BUFFER_CAPACITY {
        assert!(start.elapsed() < Duration::from_secs(3));
        thread::sleep(Duration::from_millis(2));
    }
    let first = monitor.snapshot();
    thread::sleep(Duration::from_millis(100));
    let last = monitor.snapshot();
    assert_eq!(last.buffered_bytes, BUFFER_CAPACITY);
    assert_eq!(first.bytes_received, last.bytes_received);
    assert!(last.bytes_received <= BUFFER_CAPACITY as u64 + 1024 * 1024);
    assert!(last.producer_waits > 0);
    let start = Instant::now();
    drop(source);
    assert!(start.elapsed() < Duration::from_millis(500));
    assert_eq!(monitor.snapshot().workers_joined, 1);
}
#[test]
fn stalled_headers_and_body_cancel_and_join_without_waiting_for_server() {
    for mode in ["headers", "body"] {
        let server = Server::new(mode);
        let cancelled = Arc::new(AtomicBool::new(false));
        let flag = cancelled.clone();
        let request = server.request();
        let observer = request.observer();
        let trigger = thread::spawn(move || {
            thread::sleep(Duration::from_millis(60));
            flag.store(true, Ordering::Release);
        });
        let start = Instant::now();
        if let Ok(mut source) =
            HttpByteSource::open_cancellable(request, move || cancelled.load(Ordering::Acquire))
        {
            assert_eq!(source.read(&mut [0; 7]), SourceRead::Cancelled);
        }
        trigger.join().unwrap();
        assert!(start.elapsed() < Duration::from_millis(500));
        let s = observer.snapshot().unwrap();
        assert_eq!(s.workers_exited, 1);
        assert_eq!(s.workers_joined, 1);
        assert_eq!(s.buffer_releases, 1);
    }
}
#[test]
fn request_validation_rejects_non_http_credentials_and_framing_injection() {
    for url in [
        "file:///tmp/media",
        "ftp://host/x",
        "data:text/plain,x",
        "javascript:x",
        "https://user:secret@host/x",
    ] {
        assert!(HttpSourceRequest::new(url).is_err());
    }
    let request = HttpSourceRequest::new("https://example.test/x?token=SECRET#private")
        .unwrap()
        .with_headers(&[
            ("Authorization".into(), "SECRET".into()),
            ("X-Token".into(), "SECRET".into()),
        ])
        .unwrap();
    assert!(!format!("{request:?}").contains("SECRET"));
    assert!(
        request
            .clone()
            .with_headers(&[("Range".into(), "bytes=12-".into())])
            .is_err()
    );
    assert!(
        request
            .with_headers(&[("x-test".into(), "ok\r\nInjected: bad".into())])
            .is_err()
    );
}

#[test]
fn redirects_preserve_same_origin_headers_and_strip_every_custom_header_cross_origin() {
    for cross_origin in [false, true] {
        let server = Server::new("redirect");
        let url = if cross_origin {
            server.url.replace("127.0.0.1", "localhost")
        } else {
            server.url.clone()
        };
        let request = HttpSourceRequest::new(&url)
            .unwrap()
            .with_headers(&[
                ("Authorization".into(), "private-marker".into()),
                ("Cookie".into(), "private-marker".into()),
                ("X-Unknown-Secret".into(), "private-marker".into()),
            ])
            .unwrap();
        let mut source = HttpByteSource::open(request).unwrap();
        check(&bytes(&mut source, 7), 0);
        drop(source);
        let records = server.requests.lock().unwrap();
        assert_eq!(records.len(), 2);
        assert!(records[0].to_ascii_lowercase().contains("private-marker"));
        assert_eq!(
            records[1].to_ascii_lowercase().contains("private-marker"),
            !cross_origin
        );
        assert!(
            records[1]
                .to_ascii_lowercase()
                .contains("accept-encoding: identity")
        );
    }
}

#[test]
fn weak_etag_changes_are_rejected_without_sending_illegal_weak_if_range() {
    let server = Server::new("changed-weak");
    let mut source = HttpByteSource::open(server.request()).unwrap();
    let observer = source.monitor();
    assert!(source.seek(SourceSeek::Start(10000)).is_err());
    assert_eq!(
        observer.snapshot().failure.unwrap().kind,
        HttpFailureKind::ResourceChanged
    );
    let records = server.requests.lock().unwrap();
    assert_eq!(records.len(), 2);
    assert!(!records[1].to_ascii_lowercase().contains("if-range:"));
}

#[test]
fn startup_recovery_still_obeys_total_deadline_and_joins_worker() {
    let server = Server::new("body");
    let request = server.request();
    let observer = request.observer();
    let start = Instant::now();
    let error = match HttpByteSource::open(request) {
        Err(e) => e,
        Ok(_) => panic!("stalled body unexpectedly ready"),
    };
    assert_eq!(error.kind, HttpFailureKind::Timeout);
    assert!(start.elapsed() >= Duration::from_secs(9));
    assert!(start.elapsed() < Duration::from_secs(16));
    let s = observer.snapshot().unwrap();
    assert_eq!(s.requests, 2);
    assert_eq!(s.recovery_attempts, 1);
    assert_eq!(s.workers_joined, 1);
    assert_eq!(s.workers_exited, 1);
    assert_eq!(s.buffer_releases, 1);
}
