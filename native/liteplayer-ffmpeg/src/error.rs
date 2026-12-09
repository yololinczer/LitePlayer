#![forbid(unsafe_code)]

use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Operation {
    OpenInput,
    FindStreamInfo,
    SelectAudio,
    ConfigureInput,
    ReadPacket,
    CodecParameters,
    DecoderOpen,
    SendPacket,
    ReceiveFrame,
    ChannelLayout,
    ResamplerConfigure,
    ResamplerInit,
    Convert,
    Flush,
    OutputCapacity,
    Seek,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PathError {
    InteriorNul,
    UnsupportedEncoding,
    NotRegularFile,
    Io(std::io::ErrorKind),
}

/// Descriptions come only from av_strerror, never from an input path or metadata.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NativeError {
    pub operation: Operation,
    pub code: i32,
    pub description: String,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FfmpegError {
    InvalidPath(PathError),
    Source(crate::SourceError),
    AvioAllocation,
    Native(NativeError),
    WouldBlock(NativeError),
    NoAudioStream,
    PacketAllocation,
    InvalidMetadata,
    Seek(crate::SeekError),
    HeaderRuntimeMismatch,
    UnsupportedCodec,
    DecoderNotFound,
    DecoderAllocation,
    FrameAllocation,
    InvalidDecoderState,
    InvalidPacket,
    InvalidFrameMetadata,
    UnsupportedInputFormat,
    UnsupportedChannelLayout,
    ResamplerAllocation,
    InputFormatChanged,
    OutputFormatMismatch,
    InvalidConverterState,
    OutputCapacityOverflow,
}

impl fmt::Display for FfmpegError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Source(error) => write!(f, "byte source: {error:?}"),
            Self::AvioAllocation => f.write_str("custom AVIO allocation failed"),
            Self::InvalidPath(reason) => write!(f, "invalid local input: {reason:?}"),
            Self::Native(e) | Self::WouldBlock(e) => {
                write!(f, "{:?}: {} (code {})", e.operation, e.description, e.code)
            }
            Self::NoAudioStream => f.write_str("container has no audio stream"),
            Self::PacketAllocation => f.write_str("packet allocation failed"),
            Self::Seek(e) => write!(f, "seek: {e:?}"),
            Self::InvalidMetadata => f.write_str("invalid or unsupported container metadata"),
            Self::HeaderRuntimeMismatch => f.write_str(
                "FFmpeg runtime libraries are not ABI-compatible with the build headers",
            ),
            Self::UnsupportedCodec => f.write_str("unsupported local audio codec"),
            Self::DecoderNotFound => f.write_str("audio decoder unavailable"),
            Self::DecoderAllocation => f.write_str("decoder allocation failed"),
            Self::FrameAllocation => f.write_str("frame allocation failed"),
            Self::InvalidDecoderState => f.write_str("operation invalid in current decoder state"),
            Self::InvalidPacket => {
                f.write_str("packet is empty or belongs to another input/stream")
            }
            Self::InvalidFrameMetadata => {
                f.write_str("invalid decoded audio frame metadata/buffers")
            }
            Self::UnsupportedInputFormat => f.write_str("unsupported converter input format/rate"),
            Self::UnsupportedChannelLayout => {
                f.write_str("converter preserves only mono/stereo layouts")
            }
            Self::ResamplerAllocation => f.write_str("resampler allocation failed"),
            Self::InputFormatChanged => f.write_str("decoded frame format changed"),
            Self::OutputFormatMismatch => {
                f.write_str("PCM block format differs from converter output")
            }
            Self::InvalidConverterState => {
                f.write_str("operation invalid in current converter state")
            }
            Self::OutputCapacityOverflow => f.write_str("conversion exceeds bounded PCM capacity"),
        }
    }
}

impl std::error::Error for FfmpegError {}
