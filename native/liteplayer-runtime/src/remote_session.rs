//! Ordinary remote session DTOs; resolution supplies data, never playback authority.
use crate::application::QueueEntry;
use crate::{RuntimeError, SourceSpec};
pub use liteplayer_http::{AuthorizedRemoteRequest, RemoteAccessPolicy, RemoteEntityEvidence};
#[derive(Clone, Debug)]
pub struct ResolvedRemoteSource {
    pub(crate) entry: QueueEntry,
    pub(crate) request: AuthorizedRemoteRequest,
}
impl ResolvedRemoteSource {
    pub fn new(entry: QueueEntry, request: AuthorizedRemoteRequest) -> Result<Self, RuntimeError> {
        if entry.remote_revision().is_none() {
            return Err(RuntimeError::InvalidSource);
        }
        Ok(Self { entry, request })
    }
    pub fn entry(&self) -> &QueueEntry {
        &self.entry
    }
    pub fn bookmark(&self) -> Option<(&str, &liteplayer_http::NetworkSlot)> {
        self.request.bookmark()
    }
    pub(crate) fn source(&self) -> SourceSpec {
        SourceSpec::Http(Box::new(self.request.transport()))
    }
}
#[derive(Clone, Debug)]
pub struct ResolvedLocalSource {
    pub(crate) entry: QueueEntry,
    pub(crate) file: liteplayer_ffmpeg::PinnedLocalFile,
}
impl ResolvedLocalSource {
    pub fn new(
        entry: QueueEntry,
        file: liteplayer_ffmpeg::PinnedLocalFile,
    ) -> Result<Self, RuntimeError> {
        if entry.local_path_if_any() != Some(file.path())
            || entry.representation.bytes() != file.digest()
        {
            return Err(RuntimeError::InvalidSource);
        }
        Ok(Self { entry, file })
    }
    pub fn entry(&self) -> &QueueEntry {
        &self.entry
    }
    pub(crate) fn source(&self) -> SourceSpec {
        SourceSpec::PinnedLocal(self.file.clone())
    }
}
#[derive(Clone, Debug)]
pub enum SessionSource {
    Local(QueueEntry),
    BoundLocal(ResolvedLocalSource),
    Remote(ResolvedRemoteSource),
}
impl SessionSource {
    pub(crate) fn entry(&self) -> &QueueEntry {
        match self {
            Self::Local(e) => e,
            Self::Remote(r) => &r.entry,
            Self::BoundLocal(r) => &r.entry,
        }
    }
}
pub const MAX_REMOTE_REPLAY_BYTES: u64 = 512 * 1024;
pub const MAX_REMOTE_REPLAY_NS: u128 = 30_000_000_000;
#[derive(Clone, Copy)]
pub(crate) struct RemoteSeekLimits {
    pub replay: bool,
    pub encoded_bytes: Option<u64>,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RemotePhase {
    Connecting,
    Receiving,
    Priming,
    Playing,
    Paused,
    Buffering,
    Recovering,
    Failed,
    Retired,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RemoteTransportSnapshot {
    pub phase: RemotePhase,
    pub request_epoch: u64,
    pub request_attempt: u64,
    pub buffered_bytes: usize,
    pub rebuffer_count: u64,
    pub recovery_attempts: u64,
    pub refreshes: u64,
    pub live_workers: u64,
    pub can_seek: bool,
    pub failure: Option<liteplayer_http::HttpFailure>,
}
pub(crate) fn classify(e: liteplayer_ffmpeg::FfmpegError) -> RuntimeError {
    if let liteplayer_ffmpeg::FfmpegError::Source(s) = &e
        && let liteplayer_ffmpeg::SourceErrorKind::External(code) = s.kind
        && let Some(f) = liteplayer_http::HttpFailure::from_code(code)
    {
        return RuntimeError::RemoteSource(f);
    }
    crate::local_codec::classify(e)
}

/// Same payload envelope as the existing 256 local paths × 1024 bytes.
pub const MAX_RESOLVED_REQUEST_BYTES: usize = 256 * 1024;
