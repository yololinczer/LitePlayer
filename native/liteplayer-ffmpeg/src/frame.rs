#![forbid(unsafe_code)]
use crate::{FfmpegError, TimeBase, ffi};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SampleFormat {
    U8,
    S16,
    S32,
    F32,
    F64,
    U8Planar,
    S16Planar,
    S32Planar,
    F32Planar,
    F64Planar,
    S64,
    S64Planar,
    Unknown(i32),
}

impl SampleFormat {
    pub fn is_planar(self) -> Option<bool> {
        match self {
            Self::Unknown(_) => None,
            Self::U8Planar
            | Self::S16Planar
            | Self::S32Planar
            | Self::F32Planar
            | Self::F64Planar
            | Self::S64Planar => Some(true),
            _ => Some(false),
        }
    }
    pub(crate) fn bytes_per_sample(self) -> Option<usize> {
        match self {
            Self::U8 | Self::U8Planar => Some(1),
            Self::S16 | Self::S16Planar => Some(2),
            Self::S32 | Self::S32Planar | Self::F32 | Self::F32Planar => Some(4),
            Self::S64 | Self::S64Planar | Self::F64 | Self::F64Planar => Some(8),
            Self::Unknown(_) => None,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AudioFrameInfo {
    pub sample_rate: u32,
    pub sample_format: SampleFormat,
    pub channels: u32,
    pub channel_layout: String,
    pub nb_samples: usize,
    pub pts: Option<i64>,
    pub duration: Option<i64>,
    pub time_base: Option<TimeBase>,
    /// Validated native data planes. No sample pointer or sample slice is public.
    pub data_planes: Option<usize>,
    pub line_size: usize,
}

/// Owns a decoder-native reference-counted AVFrame, not LitePlayer canonical PCM.
/// It may outlive its decoder/input. Reuse via clear/receive releases old buffers.
/// ```compile_fail
/// fn require_send<T: Send>() {}
/// require_send::<liteplayer_ffmpeg::DecodedAudioFrame>();
/// ```
/// ```compile_fail
/// fn require_sync<T: Sync>() {}
/// require_sync::<liteplayer_ffmpeg::DecodedAudioFrame>();
/// ```
pub struct DecodedAudioFrame {
    pub(crate) native: ffi::FrameOwner,
}

impl DecodedAudioFrame {
    pub fn new() -> Result<Self, FfmpegError> {
        crate::version::ensure_compatible()?;
        Ok(Self {
            native: ffi::FrameOwner::new()?,
        })
    }
    pub fn clear(&mut self) {
        self.native.clear();
    }
    /// Drop a source-sample prefix before resampling. PTS becomes unavailable
    /// because a fractional source-tick offset must not be rounded implicitly.
    /// The caller retains the exact landing coordinate separately.
    pub fn discard_prefix(&mut self, samples: usize) -> Result<(), FfmpegError> {
        self.native.discard_prefix(samples)
    }
    pub fn retain_prefix(&mut self, samples: usize) -> Result<(), FfmpegError> {
        self.native.retain_prefix(samples)
    }
    /// Reuse a bounded reference view of a large decoded frame. Samples remain
    /// owned by FFmpeg; the view is released on clear/drop or next reference.
    pub fn reference_range(
        &mut self,
        source: &Self,
        start: usize,
        count: usize,
    ) -> Result<(), FfmpegError> {
        self.native.reference_range(&source.native, start, count)
    }
    pub fn metadata(&self) -> Option<&AudioFrameInfo> {
        self.native.metadata()
    }
}

impl std::fmt::Debug for DecodedAudioFrame {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DecodedAudioFrame")
            .field("metadata", &self.metadata())
            .finish()
    }
}
