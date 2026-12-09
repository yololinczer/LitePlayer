use super::*;
use liteplayer_core::{MediaTimelineEpoch, PlaybackGeneration};
use liteplayer_engine::prepared::*;
use liteplayer_ffmpeg::{FileByteSource, MediaByteSource, SourceRead, SourceSeek};
use std::{
    fs,
    io::{Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    time::{Duration, Instant},
};
fn authority() -> PreparationAuthority {
    let identity = SourceIdentity {
        canonical: [1; 16],
        queue_entry: [2; 16],
        selected: [3; 32],
        representation: [4; 32],
    };
    PreparedLifecycle::default()
        .begin(PreparationSpec {
            expected: ActiveAuthority {
                generation: PlaybackGeneration::FIRST,
                media_epoch: MediaTimelineEpoch::FIRST,
                source_revision: 1,
                identity,
            },
            target: identity,
            semantics: PreparationTarget::Successor,
            alignment: AlignmentConfidence::ExactTimeline,
            prefill_frames: 2048,
        })
        .unwrap()
}
fn deadline() -> Instant {
    Instant::now() + Duration::from_secs(15)
}
fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/artifacts/audio_engine_v3")
}
#[test]
fn real_owned_fixture_metadata_is_validated_and_replayed() {
    let path = fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a");
    let a = authority();
    let mut s = inspect(FileByteSource::open(&path).unwrap(), a, 1, deadline()).unwrap();
    let cert = s.certificate();
    assert_eq!(cert.layout().samples, 217);
    assert_eq!(cert.atoms(), 32);
    assert!(cert.bytes_read() <= IMAGE_LIMIT as u64 + 128);
    s.verify(a, 1, deadline()).unwrap();
    let mut replay = s.into_replay();
    let original = fs::read(path).unwrap();
    let mut read = vec![];
    loop {
        let mut buffer = [0; 137];
        match replay.read(&mut buffer) {
            SourceRead::Data(n) => read.extend_from_slice(&buffer[..n]),
            SourceRead::Eof => break,
            other => panic!("{other:?}"),
        }
    }
    assert_eq!(original, read);
}
#[test]
fn metadata_mutation_rejects_and_overlay_never_reads_changed_metadata() {
    let base = fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a");
    let path = std::env::temp_dir().join(format!(
        "liteplayer-cre-mutation-{}.m4a",
        std::process::id()
    ));
    fs::copy(base, &path).unwrap();
    let original = fs::read(&path).unwrap();
    let a = authority();
    let mut inspected = inspect(FileByteSource::open(&path).unwrap(), a, 1, deadline()).unwrap();
    let mut writer = fs::OpenOptions::new().write(true).open(&path).unwrap();
    writer.seek(SeekFrom::Start(24)).unwrap();
    writer.write_all(b"FAIL").unwrap();
    writer.flush().unwrap();
    assert_eq!(
        inspected.verify(a, 1, deadline()),
        Err(Error::PreparedMetadataChanged)
    );
    let mut replay = inspected.into_replay();
    replay.seek(SourceSeek::Start(24)).unwrap();
    let mut buffer = [0; 4];
    assert_eq!(replay.read(&mut buffer), SourceRead::Data(4));
    assert_eq!(&buffer, &original[24..28]);
    fs::remove_file(path).unwrap();
}
#[test]
fn cancelled_source_is_not_inspected() {
    let path = fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a");
    // FileByteSource observes cancellation after construction as well.
    let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let c = cancel.clone();
    let source = FileByteSource::open_cancellable(&path, move || {
        c.load(std::sync::atomic::Ordering::Acquire)
    })
    .unwrap();
    cancel.store(true, std::sync::atomic::Ordering::Release);
    assert!(matches!(
        inspect(source, authority(), 1, deadline()),
        Err(Error::PreparedAdmissionCancelled)
    ));
}

#[test]
fn completed_real_certificates_cannot_be_applied_to_stale_or_different_owners() {
    use std::sync::{Mutex, OnceLock, atomic::AtomicU8};
    let path = fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a");
    let a = authority();
    let first = inspect(FileByteSource::open(&path).unwrap(), a, 1, deadline()).unwrap();
    let second = inspect(FileByteSource::open(&path).unwrap(), a, 1, deadline()).unwrap();
    let state = super::admission::Inspection {
        completed: OnceLock::from(second.certificate()),
        result: Mutex::new(None),
        permit: AtomicU8::new(super::admission::WAITING),
        authority: a,
        revision: 1,
        token: liteplayer_engine::CancellationToken::new(),
        observer: None,
    };
    let mut stale = a;
    stale.revision += 1;
    for i in 0..10_000 {
        let (cert, current) = if i % 2 == 0 {
            (first.certificate(), a)
        } else {
            (second.certificate(), stale)
        };
        assert_eq!(state.admit(cert, current), Err(Error::StalePreparation));
    }
    state.admit(second.certificate(), a).unwrap();
    assert_eq!(
        state.admit(second.certificate(), a),
        Err(Error::StalePreparation)
    );
    state.opening().unwrap();
    assert_eq!(state.opening(), Err(Error::StalePreparation));
}
#[test]
fn replacing_local_selected_path_rejects_before_native_open() {
    let base = fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a");
    let path =
        std::env::temp_dir().join(format!("liteplayer-cre-replace-{}.m4a", std::process::id()));
    let replacement = path.with_extension("replacement");
    fs::copy(&base, &path).unwrap();
    let a = authority();
    let mut owner = LocalInspectedSource::inspect(&path, a, 1, deadline(), || false).unwrap();
    fs::copy(base, &replacement).unwrap();
    fs::rename(replacement, &path).unwrap();
    assert_eq!(
        owner.verify(a, 1, deadline()),
        Err(Error::PreparedMetadataChanged)
    );
    fs::remove_file(path).unwrap();
}

#[test]
#[ignore = "needs the external ~620 MB AE3 corpus under tests/artifacts/audio_engine_v3; files exceed the Git host limit"]
fn all_29_owned_sources_have_exact_production_inspector_parity() {
    let cases = [
        (
            "ae3.0-r1/fixtures/silence441-96-5.m4a",
            Layout {
                samples: 217,
                timing: 2,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 340,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/silence441-96-30.m4a",
            Layout {
                samples: 1292,
                timing: 11,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/silence441-96-180.m4a",
            Layout {
                samples: 7742,
                timing: 71,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r2a/fixtures/silence441-96-300.m4a",
            Layout {
                samples: 12902,
                timing: 119,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/silence441-96-600.m4a",
            Layout {
                samples: 25802,
                timing: 239,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r2a/fixtures/silence441-96-1200.m4a",
            Layout {
                samples: 51602,
                timing: 477,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/silence441-96-1800.m4a",
            Layout {
                samples: 77402,
                timing: 717,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/silence441-96-3600.m4a",
            Layout {
                samples: 154803,
                timing: 1433,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/silence441-96-7500.m4a",
            Layout {
                samples: 322504,
                timing: 2987,
                chunks: 2,
                mapping: 2,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-5.m4a",
            Layout {
                samples: 236,
                timing: 2,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 384,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-30.m4a",
            Layout {
                samples: 1406,
                timing: 11,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-180.m4a",
            Layout {
                samples: 8426,
                timing: 71,
                chunks: 2,
                mapping: 2,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r2a/fixtures/noise48-64-300.m4a",
            Layout {
                samples: 14042,
                timing: 119,
                chunks: 3,
                mapping: 3,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-600.m4a",
            Layout {
                samples: 28082,
                timing: 239,
                chunks: 5,
                mapping: 4,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r2a/fixtures/noise48-64-1200.m4a",
            Layout {
                samples: 56162,
                timing: 477,
                chunks: 10,
                mapping: 7,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-1800.m4a",
            Layout {
                samples: 84242,
                timing: 717,
                chunks: 14,
                mapping: 9,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-3600.m4a",
            Layout {
                samples: 168483,
                timing: 1433,
                chunks: 28,
                mapping: 17,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-64-7500.m4a",
            Layout {
                samples: 351004,
                timing: 2987,
                chunks: 58,
                mapping: 33,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-5.m4a",
            Layout {
                samples: 236,
                timing: 2,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 384,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-30.m4a",
            Layout {
                samples: 1406,
                timing: 11,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-180.m4a",
            Layout {
                samples: 8426,
                timing: 71,
                chunks: 6,
                mapping: 5,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r2a/fixtures/noise48-256-300.m4a",
            Layout {
                samples: 14042,
                timing: 119,
                chunks: 10,
                mapping: 9,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-600.m4a",
            Layout {
                samples: 28082,
                timing: 239,
                chunks: 19,
                mapping: 18,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r2a/fixtures/noise48-256-1200.m4a",
            Layout {
                samples: 56162,
                timing: 477,
                chunks: 37,
                mapping: 36,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-1800.m4a",
            Layout {
                samples: 84242,
                timing: 717,
                chunks: 56,
                mapping: 55,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-3600.m4a",
            Layout {
                samples: 168483,
                timing: 1433,
                chunks: 111,
                mapping: 109,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0-r1/fixtures/noise48-256-7500.m4a",
            Layout {
                samples: 351004,
                timing: 2987,
                chunks: 231,
                mapping: 225,
                edit_time: 1024,
                min_delta: 1024,
                small: 547,
                rate: 48000,
            },
        ),
        (
            "ae3.0/corpus/aac-44100-5-96k.m4a",
            Layout {
                samples: 217,
                timing: 2,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 340,
                small: 547,
                rate: 44100,
            },
        ),
        (
            "ae3.0/corpus/aac-48000-5-192k.m4a",
            Layout {
                samples: 236,
                timing: 2,
                chunks: 1,
                mapping: 1,
                edit_time: 1024,
                min_delta: 384,
                small: 547,
                rate: 48000,
            },
        ),
    ];
    for (name, expected) in cases {
        let source = FileByteSource::open(&fixtures().join(name)).unwrap();
        let result =
            inspect(source, authority(), 1, deadline()).unwrap_or_else(|e| panic!("{name}: {e:?}"));
        assert_eq!(result.certificate().layout(), expected, "{name}");
        assert!(result.certificate().atoms() <= ATOM_LIMIT);
        assert!(result.certificate().bytes_read() <= IMAGE_LIMIT as u64 + 128);
    }
}
#[test]
fn malformed_metadata_caps_and_stale_certificates_fail_closed() {
    let base = fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a");
    let path = std::env::temp_dir().join(format!(
        "liteplayer-cre-malformed-{}.m4a",
        std::process::id()
    ));
    let bytes = fs::read(base).unwrap();
    for (at, replacement) in [
        (0usize, 0u32.to_be_bytes()),
        (28, u32::MAX.to_be_bytes()),
        (4, *b"moof"),
    ] {
        let mut modified = bytes.clone();
        modified[at..at + 4].copy_from_slice(&replacement);
        fs::write(&path, modified).unwrap();
        assert!(matches!(
            inspect(
                FileByteSource::open(&path).unwrap(),
                authority(),
                1,
                deadline()
            ),
            Err(Error::PreparedLayoutUnsupported)
        ));
    }
    fs::write(&path, &bytes).unwrap();
    let s = inspect(
        FileByteSource::open(&path).unwrap(),
        authority(),
        1,
        deadline(),
    )
    .unwrap();
    let old = s.certificate();
    let mut changed = authority();
    changed.revision += 1;
    for _ in 0..10000 {
        assert_eq!(
            old.check_authority(changed, 1),
            Err(Error::StalePreparation)
        );
        assert_eq!(
            old.check_authority(authority(), 2),
            Err(Error::StalePreparation)
        );
    }
    fs::remove_file(path).unwrap();
}

struct RemoteFixture {
    url: String,
    revision: std::sync::Arc<std::sync::atomic::AtomicU64>,
    quit: std::sync::Arc<std::sync::atomic::AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}
impl RemoteFixture {
    fn new(validator: bool) -> Self {
        use std::{
            io::{Read, Write},
            net::TcpListener,
            sync::{
                Arc,
                atomic::{AtomicBool, AtomicU64, Ordering},
            },
        };
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://{}/media", listener.local_addr().unwrap());
        let revision = Arc::new(AtomicU64::new(1));
        let observed = revision.clone();
        let quit = Arc::new(AtomicBool::new(false));
        let stop = quit.clone();
        let bytes = fs::read(fixtures().join("ae3.0-r1/fixtures/silence441-96-5.m4a")).unwrap();
        let thread = std::thread::spawn(move || {
            while !stop.load(Ordering::Acquire) {
                match listener.accept() {
                    Ok((mut socket, _)) => {
                        socket
                            .set_read_timeout(Some(Duration::from_secs(1)))
                            .unwrap();
                        socket
                            .set_write_timeout(Some(Duration::from_secs(1)))
                            .unwrap();
                        let mut request = Vec::new();
                        let mut byte = [0];
                        while request.len() < 16384 && !request.ends_with(b"\r\n\r\n") {
                            if socket.read(&mut byte).unwrap_or(0) != 1 {
                                break;
                            }
                            request.push(byte[0]);
                        }
                        let request = String::from_utf8_lossy(&request).to_ascii_lowercase();
                        let offset = request
                            .lines()
                            .find_map(|s| {
                                s.strip_prefix("range: bytes=")
                                    .and_then(|s| s.split('-').next())
                                    .and_then(|s| s.parse::<usize>().ok())
                            })
                            .unwrap_or(0);
                        if offset >= bytes.len() {
                            continue;
                        }
                        let etag = if validator {
                            format!(
                                "ETag: \"revision-{}\"\r\n",
                                observed.load(Ordering::Acquire)
                            )
                        } else {
                            String::new()
                        };
                        let _ = write!(
                            socket,
                            "HTTP/1.1 206 Partial Content\r\n{etag}Content-Length: {}\r\nContent-Range: bytes {}-{}/{}\r\nConnection: close\r\n\r\n",
                            bytes.len() - offset,
                            offset,
                            bytes.len() - 1,
                            bytes.len()
                        );
                        let _ = socket.write_all(&bytes[offset..]);
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(Duration::from_millis(1))
                    }
                    Err(e) => panic!("{e}"),
                }
            }
        });
        Self {
            url,
            revision,
            quit,
            thread: Some(thread),
        }
    }
}
impl Drop for RemoteFixture {
    fn drop(&mut self) {
        self.quit.store(true, std::sync::atomic::Ordering::Release);
        self.thread.take().unwrap().join().unwrap();
    }
}
#[test]
fn remote_entity_change_is_detected_by_retained_worker_before_native_open() {
    let server = RemoteFixture::new(true);
    let a = authority();
    let mut owner = RemoteInspectedSource::inspect(
        liteplayer_http::HttpSourceRequest::new(&server.url).unwrap(),
        a,
        1,
        deadline(),
        || false,
    )
    .unwrap();
    server
        .revision
        .store(2, std::sync::atomic::Ordering::Release);
    assert_eq!(
        owner.verify(a, 1, deadline()),
        Err(Error::PreparedMetadataChanged)
    );
}
#[test]
fn remote_without_entity_authority_is_not_certifiable() {
    let server = RemoteFixture::new(false);
    assert!(matches!(
        RemoteInspectedSource::inspect(
            liteplayer_http::HttpSourceRequest::new(&server.url).unwrap(),
            authority(),
            1,
            deadline(),
            || false
        ),
        Err(Error::PreparedMetadataIdentityUnavailable)
    ));
}
#[test]
fn remote_replay_is_consumable_by_real_ffmpeg_on_the_same_transport() {
    let server = RemoteFixture::new(true);
    let a = authority();
    let mut owner = RemoteInspectedSource::inspect(
        liteplayer_http::HttpSourceRequest::new(&server.url).unwrap(),
        a,
        1,
        deadline(),
        || false,
    )
    .unwrap();
    owner.verify(a, 1, deadline()).unwrap();
    // Component integration test, NOT the production PreparedSource admission
    // path: no runtime certificate/budget is issued by this test.
    let input = liteplayer_ffmpeg::InputContext::open_source(owner.into_replay()).unwrap();
    input.select_audio().unwrap();
}

#[test]
fn ordinary_mp3_flac_capability_never_grants_prepared_inspection() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/qualification/fixtures/local-codecs");
    for name in [
        "vbr-44100-stereo.mp3",
        "vbr-48000-stereo.mp3",
        "16-44100-stereo.flac",
        "24-48000-stereo.flac",
        "mp3-renamed.flac",
    ] {
        assert!(
            inspect(
                FileByteSource::open(&root.join(name)).unwrap(),
                authority(),
                1,
                deadline()
            )
            .is_err(),
            "{name} must remain fail-closed"
        );
    }
}
