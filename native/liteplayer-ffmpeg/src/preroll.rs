//! Fresh 44.1→48 conversion preparation. Coordinates are exact source ticks;
//! the output ledger is private DSP bookkeeping, never MediaPosition authority.
#![forbid(unsafe_code)]
use crate::{
    DecodedAudioFrame, FfmpegError, LibraryVersion, LocalTimelineDescriptor, SeekError,
    SeekMapping, SeekPlan,
};
use liteplayer_core::{MediaPosition, PcmBlock};

/// Two default 32-tap filter supports. 64+1 exceeds the 33-frame startup
/// requirement without depending on EOF reflection. Certified in AE2.14-R2
/// against default SWR 6.3.103, all 147 source phases and tails 1..64.
pub const RESAMPLER_PREROLL_FRAMES: u32 = 64;

/// This is an output-realizability fence, separate from source timeline proof.
/// Tiny entire sources may have natural output yet no output at their last
/// source coordinate. At least 31 frames provide the complete 16-frame EOF
/// reflection (ceil(min(N,32)/2)); 22..30 have incomplete end coverage.
/// The version fence is additional to fixed options + behavioral tests; it is
/// deliberately conservative and does not make unknown library patches crash.
pub fn supports_bounded_seek(d: LocalTimelineDescriptor) -> bool {
    bounded_seek_certified(d, resampler_profile_certified())
}

/// Exact default-SWR builds whose fresh bounded preparation is behaviorally
/// certified: 6.3.103 in AE2.14-R2; 7.6.100 (FFmpeg 9.1) byte-identical to it
/// on all 147 phases, tails 1..64, entire-source targets and AAC windows.
/// Exact triples only: no ranges, no major/minor matching.
const CERTIFIED_SWRESAMPLE: [LibraryVersion; 2] = [
    LibraryVersion {
        major: 6,
        minor: 3,
        micro: 103,
    },
    LibraryVersion {
        major: 7,
        minor: 6,
        micro: 100,
    },
];

/// Converter-profile fence shared by every bounded 44.1 kHz seek path:
/// the loaded libswresample equals the binding's headers and is certified.
pub fn swresample_profile_certified(linked: LibraryVersion, header: LibraryVersion) -> bool {
    linked == header && CERTIFIED_SWRESAMPLE.contains(&linked)
}

/// The converter profile of this process.
pub fn resampler_profile_certified() -> bool {
    swresample_profile_certified(
        crate::linked_versions().swresample,
        crate::header_versions().swresample,
    )
}

/// Bounded-seek decision for an explicit converter-profile verdict, so the
/// automatic and caller-certified paths can be shown to agree.
pub fn bounded_seek_certified(d: LocalTimelineDescriptor, profile_certified: bool) -> bool {
    d.source_sample_rate == 44100 && d.playable_samples >= 31 && profile_certified
}

/// No source history allocation: stream the already-decoded contiguous suffix
/// starting at P through the new converter. Only its finite native filter state
/// retains samples. A single existing bounded PcmBlock is cropped in place.
pub struct BoundedPreroll {
    start: i64,
    target: i64,
    expected: Option<i64>,
    output_cursor: u64,
    crop_index: u64,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PrerollInput {
    pub source_start: i64,
    /// Source samples at/after T; excludes all DSP preparation history.
    pub playable_frames: usize,
    pub history_frames: usize,
}
impl BoundedPreroll {
    /// Prepared continuation needs the same absolute SWR phase as a sequential
    /// source. Ordinary Seek's ceil-crop permits a sub-frame phase difference.
    /// Keep that certified Seek behavior unchanged. Here both the target and
    /// history origin must lie on the common 147-source / 160-output lattice.
    /// History remains at most 210 source frames (64 + 146), never track-sized.
    pub fn for_exact_continuation(mapping: SeekMapping, plan: SeekPlan) -> Result<Self, SeekError> {
        let mut history = Self::new(mapping, plan)?;
        if !plan.target_sample.is_multiple_of(147) {
            return Err(SeekError::LandingUnavailable);
        }
        let start_sample = plan
            .target_sample
            .saturating_sub(u128::from(RESAMPLER_PREROLL_FRAMES))
            / 147
            * 147;
        let origin = mapping.plan(MediaPosition::ZERO)?.source_target;
        history.start = i64::try_from(
            i128::from(origin)
                + i128::try_from(start_sample).map_err(|_| SeekError::ArithmeticOverflow)?,
        )
        .map_err(|_| SeekError::ArithmeticOverflow)?;
        history.crop_index = u64::try_from((plan.target_sample - start_sample) / 147 * 160)
            .map_err(|_| SeekError::ArithmeticOverflow)?;
        Ok(history)
    }
    pub fn new(mapping: SeekMapping, plan: SeekPlan) -> Result<Self, SeekError> {
        if mapping.time_base()
            != (crate::TimeBase {
                numerator: 1,
                denominator: 44100,
            })
        {
            return Err(SeekError::MappingUnavailable);
        }
        let origin = mapping.plan(MediaPosition::ZERO)?.source_target;
        let history = plan.target_sample.min(u128::from(RESAMPLER_PREROLL_FRAMES)) as i64;
        let start = plan
            .source_target
            .checked_sub(history)
            .ok_or(SeekError::ArithmeticOverflow)?;
        if start < origin {
            return Err(SeekError::LandingUnavailable);
        }
        Ok(Self {
            start,
            target: plan.source_target,
            expected: None,
            output_cursor: 0,
            crop_index: (history as u64 * 48000).div_ceil(44100),
        })
    }
    pub fn source_start(&self) -> i64 {
        self.start
    }
    pub fn crop_index(&self) -> u64 {
        self.crop_index
    }
    /// Call after codec skip and playable endpoint trimming, before conversion.
    /// PTS must describe the uncropped frame. Frame pointer offsetting erases PTS,
    /// so the original coordinate is checked and retained here first.
    pub fn prepare(
        &mut self,
        frame: &mut DecodedAudioFrame,
    ) -> Result<Option<PrerollInput>, FfmpegError> {
        let f = frame.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
        if f.sample_rate != 44100
            || f.time_base
                != Some(crate::TimeBase {
                    numerator: 1,
                    denominator: 44100,
                })
        {
            return Err(FfmpegError::Seek(SeekError::MappingUnavailable));
        }
        let pts = f
            .pts
            .ok_or(FfmpegError::Seek(SeekError::LandingUnavailable))?;
        let end = pts
            .checked_add(f.nb_samples as i64)
            .ok_or(FfmpegError::Seek(SeekError::ArithmeticOverflow))?;
        if self.expected.is_none() && end <= self.start {
            return Ok(None);
        }
        let begin = self.expected.unwrap_or(self.start);
        if (self.expected.is_some() && pts != begin) || pts > begin || end <= begin {
            return Err(FfmpegError::Seek(SeekError::LandingUnavailable));
        }
        let discard = usize::try_from(begin - pts)
            .map_err(|_| FfmpegError::Seek(SeekError::ArithmeticOverflow))?;
        let playable_frames = (end - begin.max(self.target)).max(0) as usize;
        let history_frames = (end.min(self.target) - begin).max(0) as usize;
        frame.discard_prefix(discard)?;
        self.expected = Some(end);
        Ok(Some(PrerollInput {
            source_start: begin,
            playable_frames,
            history_frames,
        }))
    }
    /// For output index k, position = P/44100 + k/48000. Drop exactly
    /// k < ceil((T-P)*48000/44100). State spans convert AND drain blocks.
    /// No pre-target output is ever passed to PcmProducer.
    pub fn crop(&mut self, block: &mut PcmBlock) -> Result<usize, FfmpegError> {
        if block.format().sample_rate().get() != 48000 {
            return Err(FfmpegError::OutputFormatMismatch);
        }
        let count = block.frames();
        let discard = self
            .crop_index
            .saturating_sub(self.output_cursor)
            .min(count as u64) as usize;
        self.output_cursor = self
            .output_cursor
            .checked_add(count as u64)
            .ok_or(FfmpegError::OutputCapacityOverflow)?;
        let channels = block.format().channels();
        block.samples_mut().copy_within(discard * channels.., 0);
        block
            .truncate_frames(count - discard)
            .map_err(|_| FfmpegError::OutputCapacityOverflow)?;
        Ok(discard)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use liteplayer_core::{
        DurationKnowledge, PcmChannelLayout, PcmFormat, SourceTimeBase, SourceTimestamp,
    };
    fn mapping(origin: i64) -> SeekMapping {
        SeekMapping::certified(
            SourceTimestamp::new(origin, SourceTimeBase::new(1, 44100).unwrap()),
            origin,
            44100,
            2048,
            DurationKnowledge::Unknown,
        )
        .unwrap()
    }
    #[test]
    fn exact_continuation_has_absolute_phase_and_bounded_history() {
        for origin in [0, 87142] {
            for sample in 0..1000_u128 {
                let m = mapping(origin);
                let p = m
                    .plan(MediaPosition::from_nanos(sample * 1_000_000_000 / 44100).unwrap())
                    .unwrap();
                let result = BoundedPreroll::for_exact_continuation(m, p);
                if sample.is_multiple_of(147) {
                    let h = result.unwrap();
                    assert_eq!((h.start - origin) % 147, 0);
                    assert!(p.source_target - h.start <= 210);
                    assert_eq!(
                        u128::from(h.crop_index) * 147,
                        (p.source_target - h.start) as u128 * 160
                    );
                } else {
                    assert!(result.is_err());
                }
            }
        }
    }
    #[test]
    fn history_is_bounded_by_valid_source_start_even_for_shifted_origins() {
        for origin in [0, 87142] {
            for t in 0..512_u128 {
                let m = mapping(origin);
                let p = m
                    .plan(MediaPosition::from_nanos(t * 1_000_000_000 / 44100).unwrap())
                    .unwrap();
                let h = BoundedPreroll::new(m, p).unwrap();
                assert!(h.start >= origin);
                assert_eq!(p.source_target - h.start, t.min(64) as i64);
            }
        }
    }
    #[test]
    fn all147_phases_and64_history_lengths_obey_strict_canonical_grid_bound() {
        let mut a = 48000;
        let mut b = 44100;
        while b != 0 {
            let r = a % b;
            a = b;
            b = r;
        }
        let period = 44100 / a;
        assert_eq!(period, 147);
        for phase in 0..period {
            for history in 0..=64_u64 {
                let target = 441 + phase;
                let p = target - history;
                let k = (history * 48000).div_ceil(44100);
                // Independent integer cross-products, not nanosecond rounding.
                assert!((p * 160 + k * 147) >= target * 160);
                assert!((p * 160 + k * 147) - target * 160 < 147);
                if k > 0 {
                    assert!(p * 160 + (k - 1) * 147 < target * 160);
                }
            }
        }
    }
    #[test]
    fn canonical_ledger_crops_across_blocks_without_duplicates_or_reordering() {
        let m = mapping(0);
        let p = m.plan(MediaPosition::from_millis(1000)).unwrap();
        let mut h = BoundedPreroll::new(m, p).unwrap();
        let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let mut b = PcmBlock::with_capacity(f, 80).unwrap();
        let mut published = Vec::new();
        let mut cursor = 0;
        for n in [1, 16, 32, 8, 21, 64] {
            b.resize_frames(n).unwrap();
            for (j, s) in b
                .samples_mut()
                .as_chunks_mut::<2>()
                .0
                .iter_mut()
                .enumerate()
            {
                s[0] = (cursor + j) as f32;
                s[1] = -s[0];
            }
            h.crop(&mut b).unwrap();
            published.extend_from_slice(b.samples());
            cursor += n;
        }
        assert_eq!(published.len() / 2, cursor - 70);
        for (i, s) in published.as_chunks::<2>().0.iter().enumerate() {
            assert_eq!(*s, [70.0 + i as f32, -70.0 - i as f32]);
        }
    }
    #[test]
    fn empty_crop_is_not_terminal_and_cursor_overflow_is_checked() {
        let m = mapping(0);
        let p = m.plan(MediaPosition::from_millis(1000)).unwrap();
        let mut h = BoundedPreroll::new(m, p).unwrap();
        let f = PcmFormat::new(48000, PcmChannelLayout::Stereo).unwrap();
        let mut b = PcmBlock::new(f).unwrap();
        b.resize_frames(64).unwrap();
        assert_eq!(h.crop(&mut b).unwrap(), 64);
        assert_eq!(b.frames(), 0);
        b.resize_frames(8).unwrap();
        assert_eq!(h.crop(&mut b).unwrap(), 6);
        assert_eq!(b.frames(), 2);
        h.output_cursor = u64::MAX;
        b.resize_frames(1).unwrap();
        assert_eq!(h.crop(&mut b), Err(FfmpegError::OutputCapacityOverflow));
    }
    #[test]
    fn capability_declines_natural_tiny_source_without_complete_canonical_coverage() {
        let m = mapping(0);
        let d = LocalTimelineDescriptor {
            mapping: m,
            origin_pts: 0,
            decode_start: 0,
            leading_skip: 0,
            preroll_samples: 2048,
            source_sample_rate: 44100,
            playable_samples: 22,
        };
        assert!(!supports_bounded_seek(d));
        // This build links a certified converter profile (FFmpeg 8.x 6.3.103 or
        // FFmpeg 9.1 7.6.100); an uncertified build must not reach this boundary.
        assert!(resampler_profile_certified());
        assert!(supports_bounded_seek(LocalTimelineDescriptor {
            playable_samples: 31,
            ..d
        }));
        for n in 1..=256 {
            let d = LocalTimelineDescriptor {
                playable_samples: n,
                ..d
            };
            assert_eq!(bounded_seek_certified(d, true), n >= 31);
            assert!(!bounded_seek_certified(d, false));
            assert_eq!(supports_bounded_seek(d), n >= 31);
            for rate in [22050, 32000, 48000, 88200, 96000] {
                let other = LocalTimelineDescriptor {
                    source_sample_rate: rate,
                    ..d
                };
                assert!(!bounded_seek_certified(other, true));
                assert!(!supports_bounded_seek(other));
            }
        }
    }
    #[test]
    fn converter_profile_admits_exactly_the_two_certified_triples() {
        let v = |major, minor, micro| LibraryVersion {
            major,
            minor,
            micro,
        };
        for ok in [v(6, 3, 103), v(7, 6, 100)] {
            assert!(swresample_profile_certified(ok, ok));
        }
        // Header/runtime equality is required even between certified triples.
        assert!(!swresample_profile_certified(v(7, 6, 100), v(6, 3, 103)));
        assert!(!swresample_profile_certified(v(6, 3, 103), v(7, 6, 100)));
        for near in [
            v(6, 3, 102),
            v(6, 3, 104),
            v(6, 4, 103),
            v(6, 2, 103),
            v(7, 6, 99),
            v(7, 6, 101),
            v(7, 5, 100),
            v(7, 7, 100),
            v(7, 0, 0),
            v(8, 6, 100),
            v(5, 3, 103),
            v(0, 0, 0),
        ] {
            assert!(!swresample_profile_certified(near, near), "{near:?}");
        }
    }
}
