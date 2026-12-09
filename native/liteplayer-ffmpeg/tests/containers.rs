#![forbid(unsafe_code)]
use liteplayer_ffmpeg::{
    FfmpegError, InputContext, Operation, Packet, PathError, ReadPacket, StreamKind,
    header_versions, linked_versions,
};
use std::{
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}

struct TempDir(PathBuf);
impl TempDir {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!(
            "liteplayer AE2.2 проверка {} {}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir(&dir).unwrap();
        Self(dir)
    }
}
impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn linked_versions_are_abi_compatible_with_generated_headers() {
    let linked = linked_versions();
    assert!(
        linked.runtime_compatible_with(&header_versions()),
        "linked {linked:?} vs headers {:?}",
        header_versions()
    );
    // Reviewed for FFmpeg 9.1. A major change requires reviewing the bound
    // avformat/avcodec/avutil/swresample APIs before updating these values.
    assert_eq!(
        (
            linked.avformat.major,
            linked.avcodec.major,
            linked.avutil.major,
            linked.swresample.major
        ),
        (63, 63, 61, 7)
    );
}

#[test]
fn audio_open_snapshot_selection_and_full_drain() {
    let mut input = InputContext::open_local(&fixture("audio.m4a")).unwrap();
    let info = input.media_info().clone();
    assert_eq!(info.streams.len(), 1);
    let audio = input.select_audio().unwrap();
    assert_eq!(audio, info.streams[0].index);
    assert_eq!(info.streams[0].kind, StreamKind::Audio);
    assert_eq!(info.streams[0].codec_name, "aac");
    assert!(info.streams[0].time_base.is_some());
    assert!(info.duration.is_some_and(|d| !d.is_zero()));
    let mut packet = Packet::new().unwrap();
    let mut packets = 0;
    while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
        let p = packet.metadata().unwrap();
        assert_eq!(p.stream_index, audio);
        assert!(p.stream_index.as_usize() < info.streams.len());
        assert!(p.size > 0);
        packets += 1;
        assert!(packets < 100);
    }
    assert!(packets > 0);
    assert!(packet.metadata().is_none());
    assert_eq!(input.read_packet(&mut packet).unwrap(), ReadPacket::Eof);
    assert!(packet.metadata().is_none());
    drop(input);
    assert_eq!(info.streams[0].codec_name, "aac");
}

#[test]
fn video_container_opens_but_audio_selection_is_typed_absence() {
    let mut input = InputContext::open_local(&fixture("video.mkv")).unwrap();
    assert_eq!(input.select_audio(), Err(FfmpegError::NoAudioStream));
    assert_eq!(input.media_info().best_audio_stream, None);
    assert!(
        input
            .media_info()
            .streams
            .iter()
            .all(|s| s.kind == StreamKind::Video)
    );
    let mut packet = Packet::new().unwrap();
    assert_eq!(
        input.read_packet(&mut packet).unwrap(),
        ReadPacket::Available
    );
    assert!(packet.metadata().unwrap().size > 0);
}

#[test]
fn packet_payload_ownership_survives_input_drop() {
    let mut packet = Packet::new().unwrap();
    let copied = {
        let mut input = InputContext::open_local(&fixture("audio.m4a")).unwrap();
        assert_eq!(
            input.read_packet(&mut packet).unwrap(),
            ReadPacket::Available
        );
        packet.metadata().unwrap()
    };
    assert_eq!(packet.metadata(), Some(copied));
    packet.clear();
    packet.clear();
    assert_eq!(packet.metadata(), None);
}

#[test]
fn reusable_packet_can_move_between_inputs_and_drop_first() {
    let mut packet = Packet::new().unwrap();
    for _ in 0..4 {
        let mut input = InputContext::open_local(&fixture("audio.m4a")).unwrap();
        assert_eq!(
            input.read_packet(&mut packet).unwrap(),
            ReadPacket::Available
        );
        assert!(packet.metadata().unwrap().size > 0);
    }
    let mut input = InputContext::open_local(&fixture("audio.m4a")).unwrap();
    assert_eq!(
        input.read_packet(&mut packet).unwrap(),
        ReadPacket::Available
    );
    drop(packet);
    let mut replacement = Packet::new().unwrap();
    assert_eq!(
        input.read_packet(&mut replacement).unwrap(),
        ReadPacket::Available
    );
}

#[test]
fn malformed_input_matrix_is_typed_and_never_panics() {
    for name in ["empty.bin", "random.bin", "truncated.m4a"] {
        let err = InputContext::open_local(&fixture(name)).unwrap_err();
        match err {
            FfmpegError::Native(e) => {
                assert!(matches!(
                    e.operation,
                    Operation::OpenInput | Operation::FindStreamInfo
                ));
                assert!(e.code < 0);
                assert!(!e.description.is_empty());
                assert!(!e.description.contains(name));
            }
            other => panic!("expected native parser error: {other:?}"),
        }
    }
    assert!(matches!(
        InputContext::open_local(&fixture("missing.m4a")),
        Err(FfmpegError::InvalidPath(PathError::Io(
            std::io::ErrorKind::NotFound
        )))
    ));
}

#[test]
fn spaces_and_unicode_path_are_supported() {
    let dir = TempDir::new();
    let path = dir.0.join("тест әуен with spaces.m4a");
    std::fs::copy(fixture("audio.m4a"), &path).unwrap();
    assert!(
        InputContext::open_local(&path)
            .unwrap()
            .select_audio()
            .is_ok()
    );
}

#[cfg(unix)]
#[test]
fn non_utf8_unix_path_has_no_lossy_conversion() {
    use std::os::unix::ffi::OsStringExt;
    let dir = TempDir::new();
    let path = dir
        .0
        .join(std::ffi::OsString::from_vec(b"nonutf8-\xff.m4a".to_vec()));
    std::fs::copy(fixture("audio.m4a"), &path).unwrap();
    assert!(
        InputContext::open_local(&path)
            .unwrap()
            .select_audio()
            .is_ok()
    );
}

#[test]
fn nul_and_non_regular_files_are_rejected() {
    assert!(matches!(
        InputContext::open_local(std::path::Path::new("hidden\0path")),
        Err(FfmpegError::InvalidPath(PathError::InteriorNul))
    ));
    let dir = TempDir::new();
    assert!(matches!(
        InputContext::open_local(&dir.0),
        Err(FfmpegError::InvalidPath(PathError::NotRegularFile))
    ));
}

#[test]
fn network_reference_in_local_playlist_is_blocked() {
    assert!(matches!(
        InputContext::open_local(&fixture("network.m3u8")),
        Err(FfmpegError::Native(_))
    ));
}

#[test]
fn relative_filename_with_protocol_like_colon_is_still_a_file() {
    let dir = TempDir::new();
    let path = dir.0.join("https:audio.m4a");
    std::fs::copy(fixture("audio.m4a"), &path).unwrap();
    assert!(InputContext::open_local(&path).is_ok());
}

#[test]
fn errors_do_not_expose_input_path_or_credentials() {
    let path = std::path::Path::new("https://user:secret@example.invalid/?token=abc");
    let err = InputContext::open_local(path).unwrap_err();
    for text in [format!("{err}"), format!("{err:?}")] {
        for secret in ["secret", "token", "example.invalid", "abc"] {
            assert!(!text.contains(secret));
        }
    }
}
