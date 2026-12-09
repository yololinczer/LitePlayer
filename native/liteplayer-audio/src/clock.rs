#![forbid(unsafe_code)]
use liteplayer_core::PcmFormat;
use std::time::Duration;

/// Confirmed output/device frames, including silence; never a media position.
/// Only OutputConsumptionModel can advance this value after consumption evidence.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OutputFrameClock {
    format: PcmFormat,
    consumed_frames: u64,
}
impl OutputFrameClock {
    pub const fn new(format: PcmFormat) -> Self {
        Self {
            format,
            consumed_frames: 0,
        }
    }
    pub const fn format(self) -> PcmFormat {
        self.format
    }
    pub const fn consumed_frames(self) -> u64 {
        self.consumed_frames
    }
    /// Integer conversion rounded down to nanoseconds; no wall-clock input.
    pub fn confirmed_output_duration(self) -> Duration {
        let rate = u64::from(self.format.sample_rate().get());
        let seconds = self.consumed_frames / rate;
        let nanos =
            (u128::from(self.consumed_frames % rate) * 1_000_000_000 / u128::from(rate)) as u32;
        Duration::new(seconds, nanos)
    }
    pub(crate) fn checked_advance(self, frames: u64) -> Option<Self> {
        Some(Self {
            consumed_frames: self.consumed_frames.checked_add(frames)?,
            ..self
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_core::PcmChannelLayout;
    #[test]
    fn clock_overflow_is_checked_and_never_mutates_the_old_value() {
        let f = PcmFormat::new(1, PcmChannelLayout::Mono).unwrap();
        let clock = OutputFrameClock::new(f).checked_advance(u64::MAX).unwrap();
        assert_eq!(
            clock.confirmed_output_duration(),
            Duration::new(u64::MAX, 0)
        );
        assert!(clock.checked_advance(1).is_none());
        assert_eq!(clock.consumed_frames(), u64::MAX);
    }
}
