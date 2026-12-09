#![forbid(unsafe_code)]

use crate::{FfmpegError, StreamIndex, ffi};
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SampleSkip {
    pub leading: u32,
    pub trailing: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PacketInfo {
    pub sample_skip: Option<SampleSkip>,
    pub stream_index: StreamIndex,
    /// Timestamp in the stream's time base; absent when FFmpeg reports NOPTS.
    pub pts: Option<i64>,
    pub dts: Option<i64>,
    /// Duration in stream ticks; absent for zero/unknown duration.
    pub duration: Option<i64>,
    pub size: usize,
    pub flags: u32,
    pub keyframe: bool,
}

/// Reusable AVPacket owner. Payload and native pointers are deliberately private.
///
/// ```compile_fail
/// fn require_send<T: Send>() {}
/// require_send::<liteplayer_ffmpeg::Packet>();
/// ```
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_ffmpeg::Packet>();
/// ```
pub struct Packet {
    pub(crate) native: ffi::PacketOwner,
}

impl Packet {
    pub fn new() -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        Ok(Self {
            native: ffi::PacketOwner::new()?,
        })
    }

    pub fn clear(&mut self) {
        self.native.clear();
    }

    /// Immutable encoded bytes, borrowed only until this packet is mutably reused.
    pub fn encoded_payload(&self) -> Option<&[u8]> {
        self.native.encoded_payload()
    }
    pub fn metadata(&self) -> Option<PacketInfo> {
        self.native.metadata()
    }
}

impl std::fmt::Debug for Packet {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Packet")
            .field("metadata", &self.metadata())
            .finish()
    }
}
