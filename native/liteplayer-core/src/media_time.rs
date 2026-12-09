//! Source timestamps, normalized media coordinates and quantities, never output clocks.
#![forbid(unsafe_code)]

// Preserve the full legacy u64-millisecond domain, including submillisecond precision.
pub const MAX_MEDIA_TIME_NANOS: u128 = u64::MAX as u128 * 1_000_000 + 999_999;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum MediaTimeError {
    Overflow,
    InvalidTimeBase,
    BeforeOrigin,
    Backwards,
}
impl std::fmt::Display for MediaTimeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "media time: {self:?}")
    }
}
impl std::error::Error for MediaTimeError {}

/// Nonnegative normalized source/media position, stored as integer nanoseconds.
/// Existing millisecond constructors/accessors retain their numerical semantics.
/// Resolution does not promise nanosecond acoustic or source accuracy.
/// ```compile_fail
/// use liteplayer_core::MediaPosition;
/// let _ = MediaPosition::ZERO + MediaPosition::ZERO; // position + position has no meaning
/// ```
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct MediaPosition(u128);
impl MediaPosition {
    pub const ZERO: Self = Self(0);
    pub const fn from_millis(value: u64) -> Self {
        Self(value as u128 * 1_000_000)
    }
    pub const fn as_millis(self) -> u64 {
        // All constructors bound the value so the floored legacy view fits u64.
        (self.0 / 1_000_000) as u64
    }
    pub const fn from_nanos(value: u128) -> Result<Self, MediaTimeError> {
        if value > MAX_MEDIA_TIME_NANOS {
            Err(MediaTimeError::Overflow)
        } else {
            Ok(Self(value))
        }
    }
    pub const fn as_nanos(self) -> u128 {
        self.0
    }
    pub fn checked_add(self, duration: MediaDuration) -> Result<Self, MediaTimeError> {
        Self::from_nanos(
            self.0
                .checked_add(duration.0)
                .ok_or(MediaTimeError::Overflow)?,
        )
    }
    pub fn duration_since(self, earlier: Self) -> Result<MediaDuration, MediaTimeError> {
        MediaDuration::from_nanos(
            self.0
                .checked_sub(earlier.0)
                .ok_or(MediaTimeError::Backwards)?,
        )
    }
}

/// A quantity, not a point on a track timeline.
/// ```compile_fail
/// use liteplayer_core::{MediaPosition, MediaDuration};
/// let _: MediaDuration = MediaPosition::ZERO;
/// ```
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct MediaDuration(u128);
impl MediaDuration {
    pub const ZERO: Self = Self(0);
    pub const fn from_millis(value: u64) -> Self {
        Self(value as u128 * 1_000_000)
    }
    pub const fn from_nanos(value: u128) -> Result<Self, MediaTimeError> {
        if value > MAX_MEDIA_TIME_NANOS {
            Err(MediaTimeError::Overflow)
        } else {
            Ok(Self(value))
        }
    }
    pub const fn as_nanos(self) -> u128 {
        self.0
    }
    pub const fn as_millis(self) -> u64 {
        (self.0 / 1_000_000) as u64
    }
}

/// Estimates never act as an exact presentation cap.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum DurationKnowledge {
    Unknown,
    Estimated(MediaDuration),
    Exact(MediaDuration),
}

/// Identity of source coordinates after new source/seek/hard discontinuity.
/// Output recreation and pause/resume alone do not allocate this identity.
/// ```compile_fail
/// use liteplayer_core::{MediaTimelineEpoch, PlaybackGeneration};
/// let _: MediaTimelineEpoch = PlaybackGeneration::FIRST;
/// ```
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct MediaTimelineEpoch(u64);
impl MediaTimelineEpoch {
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

/// Positive rational seconds per source tick, kept separate from media coordinates.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct SourceTimeBase {
    num: u32,
    den: u32,
}
fn gcd(mut a: u128, mut b: u128) -> u128 {
    while b != 0 {
        let next = a % b;
        a = b;
        b = next;
    }
    a
}
impl SourceTimeBase {
    pub fn new(num: u32, den: u32) -> Result<Self, MediaTimeError> {
        if num == 0 || den == 0 {
            return Err(MediaTimeError::InvalidTimeBase);
        }
        let common = gcd(u128::from(num), u128::from(den)) as u32;
        Ok(Self {
            num: num / common,
            den: den / common,
        })
    }
    pub const fn numerator(self) -> u32 {
        self.num
    }
    pub const fn denominator(self) -> u32 {
        self.den
    }
}

/// Signed source PTS plus its validated time base. Missing PTS remains Option,
/// not zero or an invented sample count; FFmpeg adapters handle NOPTS separately.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct SourceTimestamp {
    pts: i64,
    base: SourceTimeBase,
}
impl SourceTimestamp {
    pub const fn new(pts: i64, base: SourceTimeBase) -> Self {
        Self { pts, base }
    }
    pub const fn pts(self) -> i64 {
        self.pts
    }
    pub const fn time_base(self) -> SourceTimeBase {
        self.base
    }
    /// Normalize against an explicit playable-media origin, subtract BEFORE rounding.
    /// Supports distinct time bases. Round the resulting nonnegative rational down
    /// once to nanoseconds; retain source rational metadata for sample-exact mapping.
    pub fn normalize_against(self, origin: Self) -> Result<MediaPosition, MediaTimeError> {
        let common = gcd(u128::from(self.base.den), u128::from(origin.base.den)) as u32;
        let left = i128::from(self.pts)
            .checked_mul(i128::from(self.base.num))
            .and_then(|v| v.checked_mul(i128::from(origin.base.den / common)))
            .ok_or(MediaTimeError::Overflow)?;
        let right = i128::from(origin.pts)
            .checked_mul(i128::from(origin.base.num))
            .and_then(|v| v.checked_mul(i128::from(self.base.den / common)))
            .ok_or(MediaTimeError::Overflow)?;
        let difference = left.checked_sub(right).ok_or(MediaTimeError::Overflow)?;
        let mut numerator = u128::try_from(difference).map_err(|_| MediaTimeError::BeforeOrigin)?;
        let mut denominator = u128::from(self.base.den / common) * u128::from(origin.base.den);
        let cancel = gcd(numerator, denominator);
        numerator /= cancel;
        denominator /= cancel;
        let scale_cancel = gcd(1_000_000_000, denominator);
        denominator /= scale_cancel;
        let scaled = numerator
            .checked_mul(1_000_000_000 / scale_cancel)
            .ok_or(MediaTimeError::Overflow)?;
        MediaPosition::from_nanos(scaled / denominator)
    }
}
