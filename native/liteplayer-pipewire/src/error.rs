#![forbid(unsafe_code)]
use liteplayer_audio::RingError;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OutputError {
    Initialization,
    InvalidVolume,
    UnsupportedOutputFormat,
    InputFormatMismatch,
    InvalidBatch,
    InvalidDeadline,
    SdkVersionMismatch,
    LoopCreation,
    ContextCreation,
    CoreConnection,
    StreamCreation,
    ListenerRegistration,
    LoopSourceCreation,
    StreamConnect(i32),
    NegotiatedFormatMismatch,
    InvalidBufferLayout,
    InvalidBufferCapacity,
    MisalignedBuffer,
    QueueBuffer(i32),
    StreamState(i32),
    CoreError(i32),
    PipeWireServerLost {
        server_cookie: u64,
        connection_generation: u64,
    },
    NativeLoop(i32),
    Drain(i32),
    UnmatchedDrain,
    FrameOverflow,
    OutputBudgetExhausted,
    Ring(RingError),
    Handoff(liteplayer_audio::handoff::HandoffError),
    ReentrantCallback,
    CallbackPanic,
    InvalidState,
    TerminalCompletionCommitted,
    Closed,
    TestTimeout,
    NativeTimingUnavailable(i32),
}
impl std::fmt::Display for OutputError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "PipeWire output: {self:?}")
    }
}
impl std::error::Error for OutputError {}
