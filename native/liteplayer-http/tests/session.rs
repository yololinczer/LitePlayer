use liteplayer_ffmpeg::{MediaByteSource, SourceRead, SourceSeek};
use liteplayer_http::*;
use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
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
    requests: Arc<Mutex<Vec<String>>>,
}
impl Server {
    fn new(validator: &'static str) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        listener.set_nonblocking(true).unwrap();
        let stop = Arc::new(AtomicBool::new(false));
        let requests = Arc::new(Mutex::new(Vec::new()));
        let stopped = stop.clone();
        let traces = requests.clone();
        let join = thread::spawn(move || {
            while !stopped.load(Ordering::Acquire) {
                match listener.accept() {
                    Ok((mut stream, _)) => {
                        stream
                            .set_read_timeout(Some(Duration::from_secs(2)))
                            .unwrap();
                        stream
                            .set_write_timeout(Some(Duration::from_secs(2)))
                            .unwrap();
                        let mut raw = Vec::new();
                        let mut b = [0; 1];
                        while !raw.ends_with(b"\r\n\r\n") && raw.len() < 16384 {
                            if stream.read(&mut b).unwrap_or(0) == 0 {
                                break;
                            }
                            raw.push(b[0]);
                        }
                        let text = String::from_utf8(raw).unwrap();
                        traces.lock().unwrap().push(text.clone());
                        let offset = text
                            .lines()
                            .find_map(|s| {
                                s.to_ascii_lowercase()
                                    .strip_prefix("range: bytes=")
                                    .and_then(|s| s.split('-').next())
                                    .and_then(|s| s.parse::<usize>().ok())
                            })
                            .unwrap_or(0);
                        let data: Vec<_> = (offset..262144).map(|n| (n % 251) as u8).collect();
                        let header = format!(
                            "HTTP/1.1 206 Partial Content\r\nContent-Length: {}\r\nContent-Range: bytes {offset}-262143/262144\r\n{validator}Connection: close\r\n\r\n",
                            data.len()
                        );
                        let _ = stream.write_all(header.as_bytes());
                        let _ = stream.write_all(&data);
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        thread::sleep(Duration::from_millis(1))
                    }
                    Err(_) => break,
                }
            }
        });
        Self {
            url: format!("http://{addr}/audio"),
            stop,
            join: Some(join),
            requests,
        }
    }
    fn request(&self) -> HttpSourceRequest {
        AuthorizedRemoteRequest::new(
            HttpSourceRequest::new(&self.url).unwrap(),
            RemoteAccessPolicy::OwnedLoopback,
        )
        .unwrap()
        .transport()
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        let _ = TcpStream::connect(
            self.url
                .trim_start_matches("http://")
                .split('/')
                .next()
                .unwrap(),
        );
        self.join.take().unwrap().join().unwrap();
    }
}
#[test]
fn weak_date_and_absent_validators_allow_one_response_but_no_range_seek() {
    for header in [
        "",
        "ETag: W/\"weak\"\r\n",
        "Last-Modified: Wed, 21 Oct 2015 07:28:00 GMT\r\n",
    ] {
        let server = Server::new(header);
        let mut s = HttpByteSource::open(server.request()).unwrap();
        assert!(!s.capabilities().seekable);
        let mut b = [0; 128];
        assert_eq!(s.read(&mut b), SourceRead::Data(128));
        assert!(s.seek(SourceSeek::Start(1)).is_err());
        assert_eq!(server.requests.lock().unwrap().len(), 1);
        drop(s);
    }
}
#[test]
fn exact_resource_etag_is_required_and_if_range_is_sent() {
    let server = Server::new("ETag: \"same\"\r\n");
    let mut s = HttpByteSource::open(server.request()).unwrap();
    let mut b = [0; 128];
    assert_eq!(s.read(&mut b), SourceRead::Data(128));
    s.seek(SourceSeek::Start(117000)).unwrap();
    assert_eq!(s.read(&mut b), SourceRead::Data(128));
    for (i, n) in b.iter().enumerate() {
        assert_eq!(*n, ((117000 + i) % 251) as u8);
    }
    assert!(
        server
            .requests
            .lock()
            .unwrap()
            .iter()
            .any(|s| s.to_ascii_lowercase().contains("if-range: \"same\""))
    );
    drop(s);
}
#[test]
fn renewed_url_even_with_identical_etag_is_not_an_equivalence_proof() {
    let original = HttpSourceRequest::new("https://example.com/audio?token=original").unwrap();
    let source = AuthorizedRemoteRequest::new(original, RemoteAccessPolicy::TrustedHttpsOrigin)
        .unwrap()
        .with_entity(RemoteEntityEvidence {
            strong_etag: "\"same\"".into(),
            length: 500,
        })
        .unwrap();
    let next = HttpSourceRequest::new("https://example.com/audio?token=renewed").unwrap();
    assert_eq!(
        source.with_refresh(next).err().unwrap().kind,
        HttpFailureKind::ResourceChanged
    );
}
#[test]
fn admission_rejects_weak_proofs_private_destinations_and_redacts_credentials() {
    for url in [
        "https://127.0.0.1/private",
        "https://[::1]/private",
        "https://[::ffff:127.0.0.1]/private",
        "https://[::ffff:192.168.1.1]/private",
    ] {
        assert!(
            AuthorizedRemoteRequest::new(
                HttpSourceRequest::new(url).unwrap(),
                RemoteAccessPolicy::TrustedHttpsOrigin
            )
            .is_err(),
            "private/mapped literal accepted: {url}"
        );
    }
    let source = AuthorizedRemoteRequest::new(
        HttpSourceRequest::new("https://example.com/audio?secret=test-secret")
            .unwrap()
            .with_headers(&[("Authorization".into(), "Bearer test-secret".into())])
            .unwrap(),
        RemoteAccessPolicy::TrustedHttpsOrigin,
    )
    .unwrap();
    let debug = format!("{source:?}");
    assert!(!debug.contains("test-secret") && !debug.contains("example.com"));
    assert!(
        source
            .with_entity(RemoteEntityEvidence {
                strong_etag: "W/\"weak\"".into(),
                length: 10
            })
            .is_err()
    );
}

#[test]
fn remote_demux_admission_refuses_playlists_before_nested_io() {
    struct Bytes(std::io::Cursor<Vec<u8>>);
    impl MediaByteSource for Bytes {
        fn capabilities(&self) -> liteplayer_ffmpeg::SourceCapabilities {
            liteplayer_ffmpeg::SourceCapabilities {
                seekable: false,
                known_length: true,
            }
        }
        fn position(&self) -> u64 {
            self.0.position()
        }
        fn length(&mut self) -> Result<Option<u64>, liteplayer_ffmpeg::SourceError> {
            Ok(Some(self.0.get_ref().len() as u64))
        }
        fn read(&mut self, b: &mut [u8]) -> SourceRead {
            match self.0.read(b).unwrap() {
                0 => SourceRead::Eof,
                n => SourceRead::Data(n),
            }
        }
        fn seek(&mut self, _: SourceSeek) -> Result<u64, liteplayer_ffmpeg::SourceError> {
            Err(liteplayer_ffmpeg::SourceError::new(
                liteplayer_ffmpeg::SourceOperation::Seek,
                liteplayer_ffmpeg::SourceErrorKind::Unsupported,
            ))
        }
    }
    let payload=b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nfile:///rcg04-outside-source-must-not-open.ts\n#EXT-X-ENDLIST\n";
    assert!(
        liteplayer_ffmpeg::InputContext::open_audio_source(Bytes(std::io::Cursor::new(
            payload.to_vec()
        )))
        .is_err()
    );
}
