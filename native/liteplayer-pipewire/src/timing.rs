//! Owned diagnostic telemetry. None of these values certifies consumption.
//! AE2.7B found no authoritative continuous mapping; do not feed these fields
//! or their arithmetic equivalents into OutputConsumptionModel::confirm_consumed.
#![forbid(unsafe_code)]
use std::num::NonZeroU64;

/// Identifies a native output instance, independently of engine generations.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct NativeOutputEpoch(NonZeroU64);
impl NativeOutputEpoch {
    pub(crate) fn new(value: u64) -> Option<Self> {
        NonZeroU64::new(value).map(Self)
    }
    pub const fn get(self) -> u64 {
        self.0.get()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NativeTimingState {
    Error,
    Unconnected,
    Connecting,
    Paused,
    Streaming,
}

/// No pw_time, pointers or native borrows escape the private FFI boundary.
/// queued uses app-specified pw_buffer.size units (frames for this backend).
/// buffered is converter/resampler frames; it is not a coherent pending ledger.
/// ticks/rate/delay belong to the graph domain, with a separate origin.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct NativeTimingSnapshot {
    pub epoch: NativeOutputEpoch,
    pub accepted_frames: u64,
    pub process_callbacks: u64,
    pub native_now_ns: i64,
    pub ticks: u64,
    pub rate_num: u32,
    pub rate_denom: u32,
    pub delay: i64,
    pub queued: u64,
    pub buffered: u64,
    pub queued_buffers: u32,
    pub avail_buffers: u32,
    pub requested_frames: u64,
    pub state: NativeTimingState,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TimingDiagnosticError {
    InvalidRate,
    Overflow,
    StaleEpoch,
    Invalidated,
    NotStreaming,
    RateChanged,
    TicksBackwards,
    ReportTimeBackwards,
    AcceptedBackwards,
}

impl NativeTimingSnapshot {
    /// Integer unit conversion only, NOT an app-frame watermark or consumption.
    /// The graph origin remains unrelated to the accepted application origin.
    pub fn diagnostic_graph_frame_equivalent(
        self,
        stream_sample_rate: u32,
    ) -> Result<u64, TimingDiagnosticError> {
        if self.rate_num == 0 || self.rate_denom == 0 || stream_sample_rate == 0 {
            return Err(TimingDiagnosticError::InvalidRate);
        }
        let product = u128::from(self.ticks)
            .checked_mul(u128::from(self.rate_num))
            .and_then(|v| v.checked_mul(u128::from(stream_sample_rate)))
            .ok_or(TimingDiagnosticError::Overflow)?;
        u64::try_from(product / u128::from(self.rate_denom))
            .map_err(|_| TimingDiagnosticError::Overflow)
    }
    /// Keeps native signed delay signed; rational division truncates toward zero.
    /// Includes graph/hardware/user offsets, so this is not pending application PCM.
    pub fn diagnostic_delay_frame_equivalent(
        self,
        stream_sample_rate: u32,
    ) -> Result<i128, TimingDiagnosticError> {
        if self.rate_num == 0 || self.rate_denom == 0 || stream_sample_rate == 0 {
            return Err(TimingDiagnosticError::InvalidRate);
        }
        let product = i128::from(self.delay)
            .checked_mul(i128::from(self.rate_num))
            .and_then(|v| v.checked_mul(i128::from(stream_sample_rate)))
            .ok_or(TimingDiagnosticError::Overflow)?;
        Ok(product / i128::from(self.rate_denom))
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TimingObservation {
    New,
    Duplicate,
}

/// Rejects detectable diagnostic discontinuities. Passing this guard does not
/// prove consumption or detect every native XRUN/reset (public timing lacks that tag).
/// Reconnect/route/error/format/deactivate hooks must call invalidate; no recovery.
pub struct TimingObservationGuard {
    epoch: NativeOutputEpoch,
    previous: Option<NativeTimingSnapshot>,
    invalidated: bool,
}
impl TimingObservationGuard {
    pub fn new(epoch: NativeOutputEpoch) -> Self {
        Self {
            epoch,
            previous: None,
            invalidated: false,
        }
    }
    pub fn invalidate(&mut self) {
        self.invalidated = true;
    }
    pub fn observe(
        &mut self,
        snapshot: NativeTimingSnapshot,
    ) -> Result<TimingObservation, TimingDiagnosticError> {
        if snapshot.epoch != self.epoch {
            return Err(TimingDiagnosticError::StaleEpoch);
        }
        if self.invalidated {
            return Err(TimingDiagnosticError::Invalidated);
        }
        let problem = if snapshot.state != NativeTimingState::Streaming {
            Some(TimingDiagnosticError::NotStreaming)
        } else if snapshot.rate_num == 0 || snapshot.rate_denom == 0 {
            Some(TimingDiagnosticError::InvalidRate)
        } else if let Some(last) = self.previous {
            if (snapshot.rate_num, snapshot.rate_denom) != (last.rate_num, last.rate_denom) {
                Some(TimingDiagnosticError::RateChanged)
            } else if snapshot.ticks < last.ticks {
                Some(TimingDiagnosticError::TicksBackwards)
            } else if snapshot.native_now_ns < last.native_now_ns {
                Some(TimingDiagnosticError::ReportTimeBackwards)
            } else if snapshot.accepted_frames < last.accepted_frames {
                Some(TimingDiagnosticError::AcceptedBackwards)
            } else {
                None
            }
        } else {
            None
        };
        if let Some(error) = problem {
            self.invalidate();
            return Err(error);
        }
        let result = if self.previous == Some(snapshot) {
            TimingObservation::Duplicate
        } else {
            TimingObservation::New
        };
        self.previous = Some(snapshot);
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> NativeTimingSnapshot {
        NativeTimingSnapshot {
            epoch: NativeOutputEpoch::new(1).unwrap(),
            accepted_frames: 480,
            process_callbacks: 2,
            native_now_ns: 10,
            ticks: 512,
            rate_num: 1,
            rate_denom: 48000,
            delay: -1280,
            queued: 0,
            buffered: 0,
            queued_buffers: 0,
            avail_buffers: 8,
            requested_frames: 512,
            state: NativeTimingState::Streaming,
        }
    }
    #[test]
    fn rational_conversion_preserves_domain_origin_and_signed_delay() {
        let s = sample();
        assert_eq!(s.diagnostic_graph_frame_equivalent(48000), Ok(512));
        assert_eq!(s.diagnostic_delay_frame_equivalent(48000), Ok(-1280));
        assert!(s.diagnostic_graph_frame_equivalent(48000).unwrap() > s.accepted_frames);
        let third = NativeTimingSnapshot {
            rate_num: 1,
            rate_denom: 3,
            ticks: 1,
            ..s
        };
        assert_eq!(third.diagnostic_graph_frame_equivalent(48000), Ok(16000));
    }
    #[test]
    fn zero_rates_and_integer_limits_are_checked() {
        let s = sample();
        assert_eq!(
            s.diagnostic_graph_frame_equivalent(0),
            Err(TimingDiagnosticError::InvalidRate)
        );
        for s in [
            NativeTimingSnapshot { rate_num: 0, ..s },
            NativeTimingSnapshot { rate_denom: 0, ..s },
        ] {
            assert_eq!(
                s.diagnostic_graph_frame_equivalent(48000),
                Err(TimingDiagnosticError::InvalidRate)
            );
        }
        let limit = NativeTimingSnapshot {
            ticks: u64::MAX,
            rate_num: u32::MAX,
            rate_denom: 1,
            delay: i64::MIN,
            ..s
        };
        assert_eq!(
            limit.diagnostic_graph_frame_equivalent(u32::MAX),
            Err(TimingDiagnosticError::Overflow)
        );
        assert!(limit.diagnostic_delay_frame_equivalent(u32::MAX).unwrap() < 0);
        assert!(NativeOutputEpoch::new(0).is_none());
    }
    #[test]
    fn duplicate_and_stale_snapshots_never_create_progress() {
        let s = sample();
        let mut g = TimingObservationGuard::new(s.epoch);
        assert_eq!(g.observe(s), Ok(TimingObservation::New));
        assert_eq!(g.observe(s), Ok(TimingObservation::Duplicate));
        let stale = NativeTimingSnapshot {
            epoch: NativeOutputEpoch::new(2).unwrap(),
            ..s
        };
        assert_eq!(g.observe(stale), Err(TimingDiagnosticError::StaleEpoch));
        assert_eq!(g.observe(s), Ok(TimingObservation::Duplicate));
    }
    #[test]
    fn discontinuities_require_explicit_new_epoch_owner() {
        let s = sample();
        for (changed, error) in [
            (
                NativeTimingSnapshot { ticks: 511, ..s },
                TimingDiagnosticError::TicksBackwards,
            ),
            (
                NativeTimingSnapshot {
                    native_now_ns: 9,
                    ..s
                },
                TimingDiagnosticError::ReportTimeBackwards,
            ),
            (
                NativeTimingSnapshot {
                    accepted_frames: 479,
                    ..s
                },
                TimingDiagnosticError::AcceptedBackwards,
            ),
            (
                NativeTimingSnapshot {
                    rate_denom: 44100,
                    ..s
                },
                TimingDiagnosticError::RateChanged,
            ),
            (
                NativeTimingSnapshot {
                    state: NativeTimingState::Paused,
                    ..s
                },
                TimingDiagnosticError::NotStreaming,
            ),
        ] {
            let mut g = TimingObservationGuard::new(s.epoch);
            g.observe(s).unwrap();
            assert_eq!(g.observe(changed), Err(error));
            assert_eq!(g.observe(s), Err(TimingDiagnosticError::Invalidated));
        }
    }
    #[test]
    fn queue_changes_are_telemetry_not_confirmations() {
        let s = sample();
        let mut g = TimingObservationGuard::new(s.epoch);
        g.observe(s).unwrap();
        let changed = NativeTimingSnapshot {
            queued: u64::MAX,
            buffered: u64::MAX,
            ..s
        };
        assert_eq!(g.observe(changed), Ok(TimingObservation::New));
        g.invalidate();
        assert_eq!(g.observe(changed), Err(TimingDiagnosticError::Invalidated));
    }
}
