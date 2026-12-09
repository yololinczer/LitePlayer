#![forbid(unsafe_code)]

use crate::{FfmpegError, MediaInfo, Packet, PathError, StreamIndex, ffi};
use std::{ffi::CString, path::Path};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ReadPacket {
    Available,
    Eof,
}

/// A single, thread-confined input owner. No Clone or raw-pointer access exists.
///
/// ```compile_fail
/// fn require_send<T: Send>() {}
/// require_send::<liteplayer_ffmpeg::InputContext>();
/// ```
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_ffmpeg::InputContext>();
/// ```
pub struct InputContext {
    native: ffi::InputOwner,
    info: MediaInfo,
    eof: bool,
}

impl InputContext {
    pub(crate) fn decoder_owner(
        &self,
        index: StreamIndex,
    ) -> Result<ffi::DecoderOwner, FfmpegError> {
        crate::version::ensure_compatible()?;
        ffi::DecoderOwner::from_input(&self.native, index)
    }
    /// Opens a regular local file; the protocol whitelist also prevents nested
    /// demuxer inputs from opening network protocols. Non-UTF8 Unix paths work.
    pub fn open_local(path: &Path) -> Result<Self, FfmpegError> {
        Self::open_local_cancellable(path, || false)
    }

    pub fn open_local_cancellable(
        path: &Path,
        cancel: impl Fn() -> bool + 'static,
    ) -> Result<Self, FfmpegError> {
        path_cstring(path)?;
        let source =
            crate::FileByteSource::open_cancellable(path, cancel).map_err(|e| match e.kind {
                crate::SourceErrorKind::Io(kind) => FfmpegError::InvalidPath(PathError::Io(kind)),
                crate::SourceErrorKind::NotRegularFile => {
                    FfmpegError::InvalidPath(PathError::NotRegularFile)
                }
                _ => FfmpegError::Source(e),
            })?;
        Self::open_source(source)
    }

    /// Owns the source for the full input lifetime. No path hint is passed to
    /// FFmpeg; all format detection reads the source's actual bytes.
    pub fn open_source(source: impl crate::MediaByteSource + 'static) -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        Self::from_native(ffi::InputOwner::open_source(Box::new(source))?)
    }

    /// Strict ordinary remote audio input: byte-probed MOV/MP3/FLAC only,
    /// no nested URL protocols, no unrelated discovery decoders. This grants no
    /// Prepared authority and keeps the same input/packet/decoder ownership.
    pub fn open_audio_source(
        source: impl crate::MediaByteSource + 'static,
    ) -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        Self::from_native(ffi::InputOwner::open_audio_source(Box::new(source))?)
    }

    pub(crate) fn read_audio_artwork(
        source: impl crate::MediaByteSource + 'static,
        max_bytes: usize,
    ) -> Result<Option<Vec<u8>>, FfmpegError> {
        crate::version::ensure_compatible()?;
        let native = ffi::InputOwner::open_audio_headers(Box::new(source))?;
        let bytes = native.attached_picture(max_bytes);
        native.check_source()?;
        Ok(bytes)
    }
    fn from_native(native: ffi::InputOwner) -> Result<Self, FfmpegError> {
        let info = native.snapshot()?;
        Ok(Self {
            native,
            info,
            eof: false,
        })
    }

    /// Test-only original path I/O for paired performance/semantic attribution.
    #[cfg(feature = "diagnostics")]
    pub fn open_direct_reference(path: &Path) -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        path_cstring(path)?;
        let absolute = path
            .canonicalize()
            .map_err(|e| FfmpegError::InvalidPath(PathError::Io(e.kind())))?;
        if !absolute
            .metadata()
            .map_err(|e| FfmpegError::InvalidPath(PathError::Io(e.kind())))?
            .is_file()
        {
            return Err(FfmpegError::InvalidPath(PathError::NotRegularFile));
        }
        Self::from_native(ffi::InputOwner::open(&path_cstring(&absolute)?)?)
    }

    #[cfg(feature = "diagnostics")]
    pub fn diagnostic_io(&self) -> (i32, i64) {
        self.native.io_snapshot()
    }

    pub fn library_tags(
        &self,
        index: StreamIndex,
    ) -> Result<crate::LibraryTagSnapshot, FfmpegError> {
        self.native.library_tags(index)
    }
    pub fn media_info(&self) -> &MediaInfo {
        &self.info
    }


    pub fn select_audio(&self) -> Result<StreamIndex, FfmpegError> {
        self.info
            .best_audio_stream
            .ok_or(FfmpegError::NoAudioStream)
    }

    /// Destructive demux reposition only, never an assertion of playable landing.
    /// The caller must reset decoder, clear packet/frame and discard converter
    /// history before decoding/cropping against the certified mapping.
    pub fn seek(
        &mut self,
        index: StreamIndex,
        mapping: crate::SeekMapping,
        plan: crate::SeekPlan,
    ) -> Result<(), FfmpegError> {
        let mp3 = self.info.container_name == "mp3"
            && self
                .info
                .streams
                .get(index.0)
                .is_some_and(|s| s.codec_name == "mp3");
        if !self.info.seekable
            || (!mp3
                && self
                    .info
                    .streams
                    .get(index.0)
                    .is_none_or(|s| s.time_base != Some(mapping.time_base())))
            || mapping.plan(plan.requested).map_err(FfmpegError::Seek)? != plan
        {
            return Err(FfmpegError::Seek(crate::SeekError::MappingUnavailable));
        }
        // MP3 timestamps are normalized on decoded frames only. Replaying from
        // zero avoids VBR indexes and bit reservoir guesses, with bounded memory.
        // Native FLAC may lack a seek table; the same conservative replay also
        // avoids demux binary-search reads through the bounded byte window.
        self.native.seek(
            index,
            if mp3 || self.info.container_name == "flac" {
                0
            } else {
                plan.demux_target
            },
        )?;
        self.eof = false;
        Ok(())
    }

    /// Clears/reuses the supplied packet. EOF is stable and clears stale metadata.
    pub fn read_packet(&mut self, packet: &mut Packet) -> Result<ReadPacket, FfmpegError> {
        if self.eof {
            packet.clear();
            self.native.check_source()?;
            return Ok(ReadPacket::Eof);
        }
        if self.native.read(&mut packet.native)? {
            // Reject late-discovered streams absent from the owned snapshot.
            if packet
                .metadata()
                .is_none_or(|p| p.stream_index.as_usize() >= self.info.streams.len())
            {
                packet.clear();
                return Err(FfmpegError::InvalidMetadata);
            }
            Ok(ReadPacket::Available)
        } else {
            self.eof = true;
            Ok(ReadPacket::Eof)
        }
    }
}

impl std::fmt::Debug for InputContext {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("InputContext")
            .field("media_info", &self.info)
            .field("eof", &self.eof)
            .finish()
    }
}

fn path_cstring(path: &Path) -> Result<CString, FfmpegError> {
    #[cfg(unix)]
    let bytes = {
        use std::os::unix::ffi::OsStrExt;
        path.as_os_str().as_bytes()
    };
    #[cfg(not(unix))]
    let bytes = path
        .to_str()
        .ok_or(FfmpegError::InvalidPath(PathError::UnsupportedEncoding))?
        .as_bytes();
    CString::new(bytes).map_err(|_| FfmpegError::InvalidPath(PathError::InteriorNul))
}
