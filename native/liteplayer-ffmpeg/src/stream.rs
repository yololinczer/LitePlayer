#![forbid(unsafe_code)]

use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct StreamIndex(pub(crate) usize);

impl StreamIndex {
    pub fn as_usize(self) -> usize {
        self.0
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StreamKind {
    Audio,
    Video,
    Subtitle,
    Data,
    Attachment,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TimeBase {
    pub numerator: i32,
    pub denominator: i32,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StreamInfo {
    pub index: StreamIndex,
    pub kind: StreamKind,
    pub codec_name: String,
    pub codec_profile: i32,
    pub time_base: Option<TimeBase>,
    pub start_time: Option<i64>,
    /// Selected stream duration in its own time base, not container microseconds.
    pub duration: Option<i64>,
    pub initial_padding: i32,
    pub trailing_padding: i32,
    pub seek_preroll: i32,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MediaInfo {
    pub container_name: String,
    pub seekable: bool,
    pub duration: Option<Duration>,
    pub streams: Vec<StreamInfo>,
    pub best_audio_stream: Option<StreamIndex>,
}
