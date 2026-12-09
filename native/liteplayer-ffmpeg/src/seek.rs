//! Explicit source certification, checked source coordinates and pre-resample crop.
#![forbid(unsafe_code)]
use crate::{AudioFrameInfo, TimeBase};
use liteplayer_core::{DurationKnowledge, MediaPosition, SourceTimestamp};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SeekError {
    MappingUnavailable,
    TargetOutOfRange,
    ArithmeticOverflow,
    LandingUnavailable,
}

/// A caller-certified playable origin, never inferred from container start_time.
/// Certification must establish the sample grid, earliest decodable packet and
/// required codec preroll (including skip-sample/edit-list semantics) for this
/// source. Metadata presence alone is insufficient. No arbitrary local file is
/// implicitly certified by this constructor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SeekMapping {
    origin: SourceTimestamp,
    decode_start: i64,
    sample_rate: u32,
    preroll: u32,
    duration: DurationKnowledge,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SeekPlan {
    pub requested: MediaPosition,
    pub source_target: i64,
    pub demux_target: i64,
    pub target_sample: u128,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SeekLanding {
    Preroll,
    Playable {
        discard_samples: usize,
        actual: MediaPosition,
    },
}
impl SeekMapping {
    pub fn certified(
        origin: SourceTimestamp,
        decode_start: i64,
        sample_rate: u32,
        preroll_samples: u32,
        duration: DurationKnowledge,
    ) -> Result<Self, SeekError> {
        let base = origin.time_base();
        // AE2.11 certification deliberately requires integral sample timestamps.
        if sample_rate == 0
            || sample_rate > i32::MAX as u32
            || decode_start > origin.pts()
            || u64::from(base.numerator()) * u64::from(sample_rate) != u64::from(base.denominator())
            || decode_start == i64::MIN
        {
            return Err(SeekError::MappingUnavailable);
        }
        Ok(Self {
            origin,
            decode_start,
            sample_rate,
            preroll: preroll_samples,
            duration,
        })
    }
    pub fn duration(self) -> DurationKnowledge {
        self.duration
    }
    pub fn time_base(self) -> TimeBase {
        TimeBase {
            numerator: self.origin.time_base().numerator() as i32,
            denominator: self.origin.time_base().denominator() as i32,
        }
    }
    /// Number of source samples in this frame before the certified exact end.
    /// Container/AAC padding beyond that endpoint must not become playable PCM.
    pub fn playable_prefix(self, frame: &AudioFrameInfo) -> Result<usize, SeekError> {
        if frame.sample_rate != self.sample_rate || frame.time_base != Some(self.time_base()) {
            return Err(SeekError::MappingUnavailable);
        }
        let DurationKnowledge::Exact(end) = self.duration else {
            return Ok(frame.nb_samples);
        };
        let end = end
            .as_nanos()
            .checked_mul(u128::from(self.sample_rate))
            .ok_or(SeekError::ArithmeticOverflow)?
            .div_ceil(1_000_000_000);
        let start = i128::from(frame.pts.ok_or(SeekError::LandingUnavailable)?)
            - i128::from(self.origin.pts());
        let remaining = i128::try_from(end).map_err(|_| SeekError::ArithmeticOverflow)? - start;
        Ok(remaining.max(0).min(frame.nb_samples as i128) as usize)
    }
    pub fn plan(self, target: MediaPosition) -> Result<SeekPlan, SeekError> {
        if let DurationKnowledge::Exact(end) = self.duration
            && target.as_nanos() >= end.as_nanos()
        {
            // Exact end has no playable sample. Estimates are never hard caps.
            return Err(SeekError::TargetOutOfRange);
        }
        let scaled = target
            .as_nanos()
            .checked_mul(u128::from(self.sample_rate))
            .ok_or(SeekError::ArithmeticOverflow)?;
        let sample = scaled.div_ceil(1_000_000_000);
        if let DurationKnowledge::Exact(end) = self.duration {
            let end_sample = end
                .as_nanos()
                .checked_mul(u128::from(self.sample_rate))
                .ok_or(SeekError::ArithmeticOverflow)?
                .div_ceil(1_000_000_000);
            if sample >= end_sample {
                return Err(SeekError::TargetOutOfRange);
            }
        }
        let offset = i128::try_from(sample).map_err(|_| SeekError::ArithmeticOverflow)?;
        let source_target = i64::try_from(i128::from(self.origin.pts()) + offset)
            .map_err(|_| SeekError::ArithmeticOverflow)?;
        let demux_target = source_target
            .checked_sub(i64::from(self.preroll))
            .ok_or(SeekError::ArithmeticOverflow)?
            .max(self.decode_start);
        Ok(SeekPlan {
            requested: target,
            source_target,
            demux_target,
            target_sample: sample,
        })
    }
    pub fn landing(self, plan: SeekPlan, frame: &AudioFrameInfo) -> Result<SeekLanding, SeekError> {
        if frame.sample_rate != self.sample_rate || frame.time_base != Some(self.time_base()) {
            return Err(SeekError::MappingUnavailable);
        }
        let pts = frame.pts.ok_or(SeekError::LandingUnavailable)?;
        let start = i128::from(pts) - i128::from(self.origin.pts());
        let target =
            i128::try_from(plan.target_sample).map_err(|_| SeekError::ArithmeticOverflow)?;
        let end = start
            .checked_add(frame.nb_samples as i128)
            .ok_or(SeekError::ArithmeticOverflow)?;
        if end <= target {
            return Ok(SeekLanding::Preroll);
        }
        if start > target {
            return Err(SeekError::LandingUnavailable);
        }
        let discard_samples =
            usize::try_from(target - start).map_err(|_| SeekError::ArithmeticOverflow)?;
        let nanos = plan
            .target_sample
            .checked_mul(1_000_000_000)
            .ok_or(SeekError::ArithmeticOverflow)?
            / u128::from(self.sample_rate);
        let actual = MediaPosition::from_nanos(nanos).map_err(|_| SeekError::ArithmeticOverflow)?;
        Ok(SeekLanding::Playable {
            discard_samples,
            actual,
        })
    }
}
