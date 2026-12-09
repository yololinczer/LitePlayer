//! Bounded, off-RT library inspection and immutable local authorization data.
use crate::*;
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    os::unix::{
        ffi::OsStrExt,
        fs::{FileExt, MetadataExt},
    },
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};
#[derive(Clone, Debug)]
pub struct LibraryFileInfo {
    pub title: String,
    pub artists: Vec<String>,
    pub album: String,
    pub album_artist: String,
    pub disc: i64,
    pub track: i64,
    pub duration_ms: i64,
    pub year: String,
    pub isrc: String,
    pub genre: String,
    pub codec: String,
    pub container: String,
    pub sample_rate: u32,
    pub channels: u32,
    pub artwork: bool,
    pub audio_fingerprint: [u8; 32],
}
#[derive(Clone, Debug)]
pub struct LibraryTagSnapshot {
    pub tags: Vec<(String, String)>,
    pub sample_rate: u32,
    pub channels: u32,
    pub extra_data: Vec<u8>,
}
fn signature(m: &std::fs::Metadata) -> [u64; 7] {
    [
        m.dev(),
        m.ino(),
        m.len(),
        m.mtime() as u64,
        m.mtime_nsec() as u64,
        m.ctime() as u64,
        m.ctime_nsec() as u64,
    ]
}
#[derive(Clone, Debug)]
pub struct PinnedLocalFile {
    file: Arc<File>,
    path: PathBuf,
    digest: [u8; 32],
    stamp: [u64; 7],
}
impl PinnedLocalFile {
    /// The caller provides a descriptor opened beneath its authorized root. Full
    /// encoded SHA-256 is verified here; paths alone never authorize library playback.
    pub fn verify(
        file: File,
        path: PathBuf,
        expected: [u8; 32],
        cancel: impl Fn() -> bool,
    ) -> Result<Self, FfmpegError> {
        if !path.is_absolute()
            || path.as_os_str().as_bytes().len() > 1024
            || !file
                .metadata()
                .map_err(|_| FfmpegError::InvalidMetadata)?
                .is_file()
        {
            return Err(FfmpegError::InvalidMetadata);
        }
        let stamp = signature(&file.metadata().map_err(|_| FfmpegError::InvalidMetadata)?);
        let mut sha = Sha256::new();
        let mut buf = [0; 65536];
        let mut at = 0;
        loop {
            if cancel() {
                return Err(FfmpegError::InvalidMetadata);
            }
            let n = file
                .read_at(&mut buf, at)
                .map_err(|_| FfmpegError::InvalidMetadata)?;
            if n == 0 {
                break;
            }
            sha.update(&buf[..n]);
            at += n as u64;
        }
        let actual: [u8; 32] = sha.finalize().into();
        if actual != expected {
            return Err(FfmpegError::InvalidMetadata);
        }
        let value = Self {
            file: Arc::new(file),
            path,
            digest: expected,
            stamp,
        };
        value.check()?;
        Ok(value)
    }
    pub fn check(&self) -> Result<(), FfmpegError> {
        let path =
            std::fs::symlink_metadata(&self.path).map_err(|_| FfmpegError::InvalidMetadata)?;
        let fd = self
            .file
            .metadata()
            .map_err(|_| FfmpegError::InvalidMetadata)?;
        if !path.is_file() || signature(&path) != self.stamp || signature(&fd) != self.stamp {
            return Err(FfmpegError::InvalidMetadata);
        }
        Ok(())
    }
    pub fn equivalent(&self, other: &Self) -> bool {
        self.path == other.path && self.digest == other.digest && self.stamp == other.stamp
    }
    pub fn path(&self) -> &Path {
        &self.path
    }
    pub fn digest(&self) -> [u8; 32] {
        self.digest
    }
    /// Independent pread windows are created immediately by the runtime; the
    /// duplicated descriptor is never used as a shared seek/read cursor there.
    pub fn descriptor(&self) -> Result<File, FfmpegError> {
        self.check()?;
        self.file
            .try_clone()
            .map_err(|_| FfmpegError::InvalidMetadata)
    }
}
const TAG_BUDGET: u64 = 1024 * 1024;
fn metadata_bounds(file: &File) -> Result<(), FfmpegError> {
    let size = file
        .metadata()
        .map_err(|_| FfmpegError::InvalidMetadata)?
        .len();
    let mut h = [0; 32];
    let n = file
        .read_at(&mut h, 0)
        .map_err(|_| FfmpegError::InvalidMetadata)?;
    if n >= 10 && &h[..3] == b"ID3" {
        if h[6..10].iter().any(|b| b & 128 != 0) {
            return Err(FfmpegError::InvalidMetadata);
        }
        let len = h[6..10].iter().fold(0u64, |a, b| (a << 7) | u64::from(*b));
        if len > TAG_BUDGET || h[5] != 0 {
            return Err(FfmpegError::InvalidMetadata);
        }
        // Refuse compressed/encrypted ID3 frames before FFmpeg can allocate
        // their declared expanded payload. Unknown versions stay conservative.
        if !matches!(h[3], 3 | 4) {
            return Err(FfmpegError::InvalidMetadata);
        }
        let mut at = 10u64;
        while at + 10 <= 10 + len {
            let mut frame = [0; 10];
            if file
                .read_at(&mut frame, at)
                .map_err(|_| FfmpegError::InvalidMetadata)?
                != 10
            {
                return Err(FfmpegError::InvalidMetadata);
            }
            if frame[..4] == [0; 4] {
                break;
            }
            if (h[3] == 3 && frame[9] & 0xc0 != 0) || (h[3] == 4 && frame[9] & 0x0c != 0) {
                return Err(FfmpegError::InvalidMetadata);
            }
            let size = if h[3] == 4 {
                if frame[4..8].iter().any(|b| b & 128 != 0) {
                    return Err(FfmpegError::InvalidMetadata);
                }
                frame[4..8]
                    .iter()
                    .fold(0u64, |a, b| (a << 7) | u64::from(*b))
            } else {
                u64::from(u32::from_be_bytes(frame[4..8].try_into().unwrap()))
            };
            at = at
                .checked_add(10 + size)
                .ok_or(FfmpegError::InvalidMetadata)?;
            if at > 10 + len {
                return Err(FfmpegError::InvalidMetadata);
            }
        }
    }
    if n >= 4 && &h[..4] == b"fLaC" {
        let mut at = 4;
        loop {
            let mut b = [0; 4];
            if file
                .read_at(&mut b, at)
                .map_err(|_| FfmpegError::InvalidMetadata)?
                != 4
            {
                return Err(FfmpegError::InvalidMetadata);
            }
            let len = u64::from(u32::from_be_bytes([0, b[1], b[2], b[3]]));
            at += 4 + len;
            if at > TAG_BUDGET || at > size {
                return Err(FfmpegError::InvalidMetadata);
            }
            if b[0] & 128 != 0 {
                break;
            }
        }
    }
    if n >= 8 && &h[4..8] == b"ftyp" {
        let mut at = 0u64;
        let mut metadata = 0;
        while at + 8 <= size {
            let mut b = [0; 16];
            let n = file
                .read_at(&mut b, at)
                .map_err(|_| FfmpegError::InvalidMetadata)?;
            if n < 8 {
                return Err(FfmpegError::InvalidMetadata);
            }
            let mut len = u64::from(u32::from_be_bytes(b[..4].try_into().unwrap()));
            if len == 1 {
                if n < 16 {
                    return Err(FfmpegError::InvalidMetadata);
                }
                len = u64::from_be_bytes(b[8..16].try_into().unwrap())
            }
            if len == 0 {
                len = size - at
            }
            if len < 8 || at.checked_add(len).is_none_or(|e| e > size) {
                return Err(FfmpegError::InvalidMetadata);
            }
            if &b[4..8] == b"moov" {
                if len > TAG_BUDGET {
                    return Err(FfmpegError::InvalidMetadata);
                }
                let mut atom = vec![0u8; len as usize];
                file.read_exact_at(&mut atom, at)
                    .map_err(|_| FfmpegError::InvalidMetadata)?;
                if atom.windows(4).any(|w| w == b"cmov") {
                    return Err(FfmpegError::InvalidMetadata);
                }
            }
            if &b[4..8] != b"mdat" {
                metadata += len;
                if metadata > TAG_BUDGET {
                    return Err(FfmpegError::InvalidMetadata);
                }
            }
            at += len;
        }
    }
    if size >= 32 {
        let mut b = [0; 32];
        file.read_at(&mut b, size - 32)
            .map_err(|_| FfmpegError::InvalidMetadata)?;
        if &b[..8] == b"APETAGEX"
            && u32::from_le_bytes(b[12..16].try_into().unwrap()) as u64 > TAG_BUDGET
        {
            return Err(FfmpegError::InvalidMetadata);
        }
    }
    Ok(())
}
struct InspectionSource {
    file: File,
    position: u64,
    stamp: [u64; 7],
    cancel: Arc<dyn Fn() -> bool + Send + Sync>,
    opened: Arc<AtomicBool>,
    read: u64,
}
impl MediaByteSource for InspectionSource {
    fn capabilities(&self) -> SourceCapabilities {
        SourceCapabilities {
            seekable: true,
            known_length: true,
        }
    }
    fn position(&self) -> u64 {
        self.position
    }
    fn cancelled(&self) -> bool {
        (self.cancel)()
    }
    fn failure(&self) -> Option<SourceError> {
        if self
            .file
            .metadata()
            .ok()
            .is_none_or(|m| signature(&m) != self.stamp)
        {
            Some(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::InvalidRead,
            ))
        } else {
            None
        }
    }
    fn read(&mut self, b: &mut [u8]) -> SourceRead {
        if self.cancelled() {
            return SourceRead::Cancelled;
        }
        if !self.opened.load(Ordering::Acquire) && self.read >= 4 * 1024 * 1024 {
            return SourceRead::Failure(SourceError::new(
                SourceOperation::Read,
                SourceErrorKind::Overflow,
            ));
        }
        match self.file.read_at(b, self.position) {
            Ok(0) => SourceRead::Eof,
            Ok(n) => {
                self.position += n as u64;
                self.read += n as u64;
                SourceRead::Data(n)
            }
            Err(e) => SourceRead::Failure(SourceError::io(SourceOperation::Read, e)),
        }
    }
    fn seek(&mut self, t: SourceSeek) -> Result<u64, SourceError> {
        let n = match t {
            SourceSeek::Start(n) => i128::from(n),
            SourceSeek::Current(n) => i128::from(self.position) + i128::from(n),
            SourceSeek::End(n) => i128::from(self.stamp[2]) + i128::from(n),
        };
        if n < 0 || n > i64::MAX as i128 {
            return Err(SourceError::new(
                SourceOperation::Seek,
                SourceErrorKind::InvalidSeek,
            ));
        }
        self.position = n as u64;
        Ok(self.position)
    }
    fn length(&mut self) -> Result<Option<u64>, SourceError> {
        Ok(Some(self.stamp[2]))
    }
}
fn library_source(
    file: File,
    cancel: impl Fn() -> bool + Send + Sync + 'static,
) -> Result<InspectionSource, FfmpegError> {
    metadata_bounds(&file)?;
    let stamp = signature(&file.metadata().map_err(|_| FfmpegError::InvalidMetadata)?);
    Ok(InspectionSource {
        file,
        position: 0,
        stamp,
        cancel: Arc::new(cancel),
        opened: Arc::new(AtomicBool::new(false)),
        read: 0,
    })
}

/// Read a cover attached to a local audio file without walking its audio packets.
pub fn extract_library_artwork(
    file: File,
    max_bytes: usize,
    cancel: impl Fn() -> bool + Send + Sync + 'static,
) -> Result<Option<Vec<u8>>, FfmpegError> {
    InputContext::read_audio_artwork(library_source(file, cancel)?, max_bytes)
}

pub fn inspect_library_file(
    file: File,
    cancel: impl Fn() -> bool + Send + Sync + 'static,
) -> Result<LibraryFileInfo, FfmpegError> {
    let source = library_source(file, cancel)?;
    let opened = source.opened.clone();
    let mut input = InputContext::open_audio_source(source)?;
    opened.store(true, Ordering::Release);
    if input
        .media_info()
        .streams
        .iter()
        .filter(|s| s.kind == StreamKind::Audio)
        .count()
        != 1
    {
        return Err(FfmpegError::InvalidMetadata);
    }
    let index = input.select_audio()?;
    let tags = input.library_tags(index)?;
    let stream = &input.media_info().streams[index.as_usize()];
    let mut hash = Sha256::new();
    hash.update(format!("{stream:?} {} {}", tags.sample_rate, tags.channels).as_bytes());
    hash.update(&tags.extra_data);
    let codec = stream.codec_name.clone();
    let container = input.media_info().container_name.clone();
    let duration_ms = input
        .media_info()
        .duration
        .map_or(0, |d| d.as_millis().min(i64::MAX as u128) as i64);
    let artwork = input
        .media_info()
        .streams
        .iter()
        .any(|s| matches!(s.kind, StreamKind::Video | StreamKind::Attachment));
    let mut packet = Packet::new()?;
    while input.read_packet(&mut packet)? == ReadPacket::Available {
        let p = packet.metadata().ok_or(FfmpegError::InvalidMetadata)?;
        if p.stream_index == index {
            hash.update(format!("{p:?}").as_bytes());
            hash.update(
                packet
                    .encoded_payload()
                    .ok_or(FfmpegError::InvalidMetadata)?,
            );
        }
    }
    let get = |key: &str| {
        tags.tags
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(key))
            .map_or_else(String::new, |(_, v)| v.clone())
    };
    let number = |v: String| {
        v.split('/')
            .next()
            .unwrap_or("")
            .parse::<i64>()
            .unwrap_or(0)
            .max(0)
    };
    let artists = tags
        .tags
        .iter()
        .filter(|(k, _)| k.eq_ignore_ascii_case("artist"))
        .map(|(_, v)| v.clone())
        .collect();
    Ok(LibraryFileInfo {
        title: get("title"),
        artists,
        album: get("album"),
        album_artist: get("album_artist"),
        disc: number(get("disc")),
        track: number(get("track")),
        duration_ms,
        year: get("date"),
        isrc: ["isrc", "tsrc"].into_iter().map(get).find(|s| !s.is_empty()).unwrap_or_default(),
        genre: get("genre"),
        codec,
        container,
        sample_rate: tags.sample_rate,
        channels: tags.channels,
        artwork,
        audio_fingerprint: hash.finalize().into(),
    })
}
