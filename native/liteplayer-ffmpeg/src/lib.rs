//! Local container/packet inspection and local audio decoding into owned native frames.
//! Canonical PCM conversion is isolated from playback/output and engine integration.
//!
//! Owners are neither Send nor Sync. Native pointers never leave the private FFI
//! boundary; stream snapshots stay valid after the input has been dropped.
#![deny(unsafe_code)]
#![deny(unsafe_op_in_unsafe_fn)]
#![deny(clippy::undocumented_unsafe_blocks)]

mod byte_source;
mod local_bytes;
pub use byte_source::{
    FileByteSource, MediaByteSource, SourceCapabilities, SourceError, SourceErrorKind,
    SourceOperation, SourceRead, SourceSeek,
};
pub use local_bytes::{
    AsyncLocalByteSource, EncodedLeadModel, LOCAL_BYTE_CAPACITY, LOCAL_IO_STACK,
    LOCAL_LOW_WATERMARK, LOCAL_READ_CHUNK, LOCAL_REQUIRED_MEDIA_LEAD_NS, LocalByteMonitor,
    LocalByteStatistics, LocalIoBudget,
};

mod converter;
mod decoder;
mod error;
#[allow(unsafe_code)]
mod ffi;
mod format;
mod library;
pub use library::{LibraryFileInfo, LibraryTagSnapshot, PinnedLocalFile, extract_library_artwork, inspect_library_file};
mod frame;
mod packet;
mod seek;
mod stream;
pub use seek::{SeekError, SeekLanding, SeekMapping, SeekPlan};
mod version;

pub use converter::{
    AudioConverter, ConvertResult, ConverterFlushResult, ConverterInputFormat, ConverterState,
};
pub use decoder::{
    AudioCodec, AudioDecoder, DecoderInfo, DecoderState, FlushResult, ReceiveFrameResult,
    SendPacketResult,
};
pub use error::{FfmpegError, NativeError, Operation, PathError};
pub use format::{InputContext, ReadPacket};
pub use frame::{AudioFrameInfo, DecodedAudioFrame, SampleFormat};
pub use packet::{Packet, PacketInfo, SampleSkip};
pub use stream::{MediaInfo, StreamIndex, StreamInfo, StreamKind, TimeBase};
pub use version::{LibraryVersion, LinkedVersions, header_versions, linked_versions};

/// Identifies the isolated engine architecture; it does not imply playback support.
pub const ENGINE_GENERATION: &str = "audio-engine-v2";

mod timeline;
pub use timeline::{LocalTimelineDescriptor, LocalTimelineProbe};

mod preroll;
pub use preroll::{
    BoundedPreroll, PrerollInput, RESAMPLER_PREROLL_FRAMES, bounded_seek_certified,
    resampler_profile_certified, supports_bounded_seek, swresample_profile_certified,
};

#[cfg(feature = "diagnostics")]
mod source_diagnostics;
#[cfg(feature = "diagnostics")]
pub use source_diagnostics::{decoder_context_counters, source_counters};
#[inline]
fn source_event(index: usize, count: u64) {
    #[cfg(feature = "diagnostics")]
    source_diagnostics::add(index, count);
    #[cfg(not(feature = "diagnostics"))]
    let _ = (index, count);
}
