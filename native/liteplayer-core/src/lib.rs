//! Backend-independent playback and canonical PCM contracts for Audio Engine v2.
//!
//! Commands express intent, backend events report facts, and playback events
//! notify observers. No type here depends on a backend, Python, Qt or networking.

#![forbid(unsafe_code)]

mod media_time;
mod pcm;
pub use media_time::{
    DurationKnowledge, MAX_MEDIA_TIME_NANOS, MediaDuration, MediaPosition, MediaTimeError,
    MediaTimelineEpoch, SourceTimeBase, SourceTimestamp,
};
pub use pcm::{
    DEFAULT_PCM_BLOCK_FRAMES, MAX_PCM_BLOCK_FRAMES, PcmBlock, PcmChannelLayout, PcmError, PcmFormat,
};

/// Identifies the isolated engine architecture; it does not imply playback support.
pub const ENGINE_GENERATION: &str = "audio-engine-v2";

/// Nonzero identity of one logical open. Zero is never a playback generation.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct PlaybackGeneration(u64);

impl PlaybackGeneration {
    pub const FIRST: Self = Self(1);

    pub const fn new(value: u64) -> Option<Self> {
        if value == 0 { None } else { Some(Self(value)) }
    }

    pub const fn get(self) -> u64 {
        self.0
    }

    /// Returns None at exhaustion; identities must never wrap or be reused.
    pub const fn checked_next(self) -> Option<Self> {
        match self.0.checked_add(1) {
            Some(value) => Some(Self(value)),
            None => None,
        }
    }
}

/// Opaque logical handle, with no provider identity, URL or media bytes.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct SourceId(u64);

impl SourceId {
    pub const fn new(value: u64) -> Self {
        Self(value)
    }
    pub const fn get(self) -> u64 {
        self.0
    }
}

/// Correlates seek facts without changing the logical playback generation.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct SeekRequestId(u64);

impl SeekRequestId {
    pub const FIRST: Self = Self(1);

    pub const fn new(value: u64) -> Option<Self> {
        if value == 0 { None } else { Some(Self(value)) }
    }

    pub const fn get(self) -> u64 {
        self.0
    }

    pub const fn checked_next(self) -> Option<Self> {
        match self.0.checked_add(1) {
            Some(value) => Some(Self(value)),
            None => None,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PlaybackState {
    Closed,
    Opening,
    Ready,
    Playing,
    Paused,
    Seeking,
    Ended,
    Failed,
    ShuttingDown,
    Shutdown,
}

/// Product/user intent. Open and Seek require separate backend completion.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PlaybackCommand {
    Open { source: SourceId },
    Play,
    Pause,
    Resume,
    Seek { position: MediaPosition },
    Stop,
    Shutdown,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum CommandKind {
    Open,
    Play,
    Pause,
    Resume,
    Seek,
    Stop,
    Shutdown,
}

impl PlaybackCommand {
    pub const fn kind(self) -> CommandKind {
        match self {
            Self::Open { .. } => CommandKind::Open,
            Self::Play => CommandKind::Play,
            Self::Pause => CommandKind::Pause,
            Self::Resume => CommandKind::Resume,
            Self::Seek { .. } => CommandKind::Seek,
            Self::Stop => CommandKind::Stop,
            Self::Shutdown => CommandKind::Shutdown,
        }
    }
}

/// Sanitized category, not a native error buffer or provider-specific message.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BackendFailure {
    Unavailable,
    Unsupported,
    OperationFailed,
}

/// Observed facts from a future backend; AE2.1 never produces these itself.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BackendEvent {
    OpenSucceeded {
        generation: PlaybackGeneration,
    },
    OpenFailed {
        generation: PlaybackGeneration,
        reason: BackendFailure,
    },
    SeekSucceeded {
        generation: PlaybackGeneration,
        request: SeekRequestId,
        position: MediaPosition,
    },
    SeekFailed {
        generation: PlaybackGeneration,
        request: SeekRequestId,
        reason: BackendFailure,
    },
    EndReached {
        generation: PlaybackGeneration,
    },
    BackendError {
        generation: PlaybackGeneration,
        reason: BackendFailure,
    },
    /// Player-wide teardown completion, including shutdown before any Open.
    ShutdownComplete,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BackendEventKind {
    OpenSucceeded,
    OpenFailed,
    SeekSucceeded,
    SeekFailed,
    EndReached,
    BackendError,
    ShutdownComplete,
}

impl BackendEvent {
    pub const fn generation(self) -> Option<PlaybackGeneration> {
        match self {
            Self::OpenSucceeded { generation }
            | Self::OpenFailed { generation, .. }
            | Self::SeekSucceeded { generation, .. }
            | Self::SeekFailed { generation, .. }
            | Self::EndReached { generation }
            | Self::BackendError { generation, .. } => Some(generation),
            Self::ShutdownComplete => None,
        }
    }

    pub const fn kind(self) -> BackendEventKind {
        match self {
            Self::OpenSucceeded { .. } => BackendEventKind::OpenSucceeded,
            Self::OpenFailed { .. } => BackendEventKind::OpenFailed,
            Self::SeekSucceeded { .. } => BackendEventKind::SeekSucceeded,
            Self::SeekFailed { .. } => BackendEventKind::SeekFailed,
            Self::EndReached { .. } => BackendEventKind::EndReached,
            Self::BackendError { .. } => BackendEventKind::BackendError,
            Self::ShutdownComplete => BackendEventKind::ShutdownComplete,
        }
    }
}

/// Outward notification. Playback-instance variants always carry a generation.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PlaybackEvent {
    Opening {
        generation: PlaybackGeneration,
        source: SourceId,
    },
    Opened {
        generation: PlaybackGeneration,
        source: SourceId,
    },
    Playing {
        generation: PlaybackGeneration,
    },
    Paused {
        generation: PlaybackGeneration,
    },
    SeekStarted {
        generation: PlaybackGeneration,
        request: SeekRequestId,
        position: MediaPosition,
    },
    SeekCompleted {
        generation: PlaybackGeneration,
        request: SeekRequestId,
        position: MediaPosition,
        state: PlaybackState,
    },
    Stopped {
        generation: PlaybackGeneration,
    },
    Ended {
        generation: PlaybackGeneration,
    },
    Failed {
        generation: PlaybackGeneration,
        reason: BackendFailure,
    },
    /// None means shutdown without an active playback instance.
    ShutdownStarted {
        generation: Option<PlaybackGeneration>,
    },
    ShutdownComplete {
        generation: Option<PlaybackGeneration>,
    },
}

impl PlaybackEvent {
    pub const fn generation(self) -> Option<PlaybackGeneration> {
        match self {
            Self::Opening { generation, .. }
            | Self::Opened { generation, .. }
            | Self::Playing { generation }
            | Self::Paused { generation }
            | Self::SeekStarted { generation, .. }
            | Self::SeekCompleted { generation, .. }
            | Self::Stopped { generation }
            | Self::Ended { generation }
            | Self::Failed { generation, .. } => Some(generation),
            Self::ShutdownStarted { generation } | Self::ShutdownComplete { generation } => {
                generation
            }
        }
    }
}

/// Rejected input never changes Player state or emits a playback notification.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PlaybackError {
    NoSource,
    Shutdown,
    InvalidCommand {
        state: PlaybackState,
        command: CommandKind,
    },
    InvalidBackendEvent {
        state: PlaybackState,
        event: BackendEventKind,
    },
    StaleGeneration {
        current: Option<PlaybackGeneration>,
        received: PlaybackGeneration,
    },
    StaleSeek {
        current: Option<SeekRequestId>,
        received: SeekRequestId,
    },
    GenerationExhausted,
    SeekRequestExhausted,
    InternalInvariant,
}

impl std::fmt::Display for PlaybackError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NoSource => formatter.write_str("no logical source is loaded"),
            Self::Shutdown => formatter.write_str("player has begun shutdown"),
            Self::InvalidCommand { state, command } => {
                write!(formatter, "command {command:?} is invalid in {state:?}")
            }
            Self::InvalidBackendEvent { state, event } => {
                write!(formatter, "backend fact {event:?} is invalid in {state:?}")
            }
            Self::StaleGeneration { .. } => {
                formatter.write_str("backend fact belongs to an inactive generation")
            }
            Self::StaleSeek { .. } => {
                formatter.write_str("backend fact does not match the pending seek")
            }
            Self::GenerationExhausted => formatter.write_str("playback generation exhausted"),
            Self::SeekRequestExhausted => formatter.write_str("seek request identity exhausted"),
            Self::InternalInvariant => formatter.write_str("player ownership invariant violated"),
        }
    }
}

impl std::error::Error for PlaybackError {}
