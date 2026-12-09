//! Bounded local timeline evidence. No duration-only seek authority, no prescan.
#![forbid(unsafe_code)]
use crate::{
    AudioFrameInfo, MediaInfo, PacketInfo, SeekMapping, StreamIndex, StreamInfo, TimeBase,
};
use liteplayer_core::{DurationKnowledge, MediaDuration, SourceTimeBase, SourceTimestamp};
#[derive(Clone, Copy, Debug)]
pub struct LocalTimelineDescriptor {
    pub mapping: SeekMapping,
    pub origin_pts: i64,
    pub decode_start: i64,
    pub leading_skip: u32,
    pub preroll_samples: u32,
    pub source_sample_rate: u32,
    pub playable_samples: u64,
}
/// At most first packet + first frame. A second contiguous frame (or verified
/// single-frame EOF) corroborates origin; subsequent decoding still validates PTS.
pub struct LocalTimelineProbe {
    stream: StreamInfo,
    container: String,
    packet: Option<PacketInfo>,
    frame: Option<AudioFrameInfo>,
    rejected: bool,
    published: bool,
}
impl LocalTimelineProbe {
    pub fn new(info: &MediaInfo, index: StreamIndex) -> Self {
        Self {
            stream: info.streams[index.as_usize()].clone(),
            container: info.container_name.clone(),
            packet: None,
            frame: None,
            rejected: !info.seekable,
            published: false,
        }
    }
    pub fn observe_packet(&mut self, p: PacketInfo) {
        if self.packet.is_none() {
            self.packet = Some(p);
        }
    }
    pub fn observe_frame(&mut self, frame: &AudioFrameInfo) -> Option<LocalTimelineDescriptor> {
        if self.rejected || self.published {
            return None;
        }
        if frame.pts.is_none() || frame.nb_samples == 0 || frame.duration.is_some_and(|d| d <= 0) {
            self.rejected = true;
            return None;
        }
        if let Some(first) = &self.frame {
            let keep = first
                .duration
                .and_then(|n| usize::try_from(n).ok())
                .map_or(first.nb_samples, |n| n.min(first.nb_samples));
            if first.pts.and_then(|n| n.checked_add(keep as i64)) != frame.pts
                || frame.sample_rate != first.sample_rate
                || frame.time_base != first.time_base
            {
                self.rejected = true;
                return None;
            }
            let result = self.descriptor();
            self.rejected = result.is_none();
            self.published = result.is_some();
            result
        } else {
            self.frame = Some(frame.clone());
            None
        }
    }
    pub fn finish(&mut self) -> Option<LocalTimelineDescriptor> {
        if self.rejected || self.published {
            return None;
        }
        let d = self.descriptor()?;
        let f = self.frame.as_ref()?;
        let keep = f.duration?.min(f.nb_samples as i64);
        if s_is_exact(&self.stream) && u64::try_from(keep).ok() != Some(d.playable_samples) {
            self.rejected = true;
            return None;
        }
        self.published = true;
        Some(d)
    }
    fn descriptor(&self) -> Option<LocalTimelineDescriptor> {
        let s = &self.stream;
        let p = self.packet?;
        let f = self.frame.as_ref()?;
        let rate = f.sample_rate;
        if matches!(
            (self.container.as_str(), s.codec_name.as_str()),
            ("mp3", "mp3") | ("flac", "flac")
        ) {
            return self.local_descriptor();
        }
        if !self.container.split(',').any(|v| v == "mov") {
            return None;
        }
        // AV_PROFILE_AAC_LOW is 1. Other AAC profiles need their own evidence.
        // Nonzero codec trailing padding is not MOV packet-duration evidence;
        // decline this ambiguous combination rather than subtract it twice.
        if s.codec_name != "aac"
            || s.codec_profile != 1
            || f.channels != 2
            || !matches!(rate, 44100 | 48000)
            || s.initial_padding < 0
            || s.trailing_padding != 0
            || s.seek_preroll < 0
        {
            return None;
        }
        let base = TimeBase {
            numerator: 1,
            denominator: i32::try_from(rate).ok()?,
        };
        if s.time_base != Some(base) || f.time_base != Some(base) {
            return None;
        }
        let packet_pts = p.pts?;
        let decode_start = p.dts?;
        let origin = f.pts?;
        if decode_start > packet_pts || p.duration? <= 0 || p.size == 0 {
            return None;
        }
        let leading = p
            .sample_skip
            .map_or(s.initial_padding as u32, |v| v.leading);
        if s.initial_padding > 0 && leading != s.initial_padding as u32 {
            return None;
        }
        if packet_pts.checked_add(i64::from(leading))? != origin || s.start_time != Some(origin) {
            return None;
        }
        let samples = u64::try_from(s.duration?).ok()?;
        if samples == 0 {
            return None;
        }
        origin.checked_add(i64::try_from(samples).ok()?)?;
        // Native codec-frame evidence supplies overlap preroll; no universal AAC
        // sample constant. Two observed frame spans cover overlap warmup.
        let frame_span =
            u32::try_from(f.nb_samples.max(usize::try_from(p.duration?).ok()?)).ok()?;
        let preroll = frame_span
            .checked_mul(2)?
            .max(leading)
            .max(s.seek_preroll as u32);
        let duration = MediaDuration::from_nanos(
            u128::from(samples).checked_mul(1_000_000_000)? / u128::from(rate),
        )
        .ok()?;
        let mapping = SeekMapping::certified(
            SourceTimestamp::new(origin, SourceTimeBase::new(1, rate).ok()?),
            decode_start,
            rate,
            preroll,
            DurationKnowledge::Exact(duration),
        )
        .ok()?;
        Some(LocalTimelineDescriptor {
            mapping,
            origin_pts: origin,
            decode_start,
            leading_skip: leading,
            preroll_samples: preroll,
            source_sample_rate: rate,
            playable_samples: samples,
        })
    }
    fn local_descriptor(&self) -> Option<LocalTimelineDescriptor> {
        let s = &self.stream;
        let f = self.frame.as_ref()?;
        let p = self.packet?;
        let rate = f.sample_rate;
        if !matches!(rate, 44100 | 48000) || !matches!(f.channels, 1 | 2) {
            return None;
        }
        let base = TimeBase {
            numerator: 1,
            denominator: rate as i32,
        };
        if f.time_base != Some(base) {
            return None;
        }
        let origin = f.pts?;
        let raw_base = s.time_base?;
        let to_samples = |ticks: i64| -> Option<i64> {
            let n = i128::from(ticks) * i128::from(raw_base.numerator) * i128::from(rate);
            if raw_base.denominator <= 0 || n % i128::from(raw_base.denominator) != 0 {
                return None;
            }
            i64::try_from(n / i128::from(raw_base.denominator)).ok()
        };
        let leading = p.sample_skip.map_or(0, |v| v.leading);
        if to_samples(p.pts?)?.checked_add(i64::from(leading))? != origin {
            return None;
        }
        let mp3 = s.codec_name == "mp3";
        if !mp3 && (origin != 0 || leading != 0 || raw_base != base) {
            return None;
        }
        let samples = s
            .duration
            .and_then(to_samples)
            .and_then(|v| u64::try_from(v).ok())
            .unwrap_or(0);
        if !mp3 && samples == 0 {
            return None;
        }
        let duration = if samples == 0 {
            DurationKnowledge::Unknown
        } else {
            let d =
                MediaDuration::from_nanos(u128::from(samples) * 1_000_000_000 / u128::from(rate))
                    .ok()?;
            if mp3 && leading == 0 {
                DurationKnowledge::Estimated(d)
            } else {
                DurationKnowledge::Exact(d)
            }
        };
        // MP3 seeks replay from the bounded file start in InputContext::seek.
        // This restores the bit reservoir and synthesis state without guessing a
        // fixed preroll or bitrate-derived position. No track-sized PCM cache.
        let preroll = if rate == 44100 {
            crate::RESAMPLER_PREROLL_FRAMES
        } else {
            0
        };
        let decode_start = to_samples(p.dts?)?;
        let mapping = SeekMapping::certified(
            SourceTimestamp::new(origin, SourceTimeBase::new(1, rate).ok()?),
            decode_start,
            rate,
            preroll,
            duration,
        )
        .ok()?;
        Some(LocalTimelineDescriptor {
            mapping,
            origin_pts: origin,
            decode_start,
            leading_skip: leading,
            preroll_samples: preroll,
            source_sample_rate: rate,
            playable_samples: if mp3 {
                samples.max(f.nb_samples as u64)
            } else {
                samples
            },
        })
    }
}

fn s_is_exact(stream: &StreamInfo) -> bool {
    stream.codec_name != "mp3"
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{SampleFormat, SampleSkip, StreamKind};
    fn evidence() -> (MediaInfo, PacketInfo, AudioFrameInfo) {
        let base = TimeBase {
            numerator: 1,
            denominator: 48000,
        };
        (
            MediaInfo {
                container_name: "mov,mp4,m4a,3gp,3g2,mj2".into(),
                seekable: true,
                duration: None,
                best_audio_stream: Some(StreamIndex(0)),
                streams: vec![StreamInfo {
                    index: StreamIndex(0),
                    kind: StreamKind::Audio,
                    codec_name: "aac".into(),
                    codec_profile: 1,
                    time_base: Some(base),
                    start_time: Some(0),
                    duration: Some(240000),
                    initial_padding: 0,
                    trailing_padding: 0,
                    seek_preroll: 0,
                }],
            },
            PacketInfo {
                sample_skip: Some(SampleSkip {
                    leading: 1024,
                    trailing: 0,
                }),
                stream_index: StreamIndex(0),
                pts: Some(-1024),
                dts: Some(-1024),
                duration: Some(1024),
                size: 100,
                flags: 1,
                keyframe: true,
            },
            AudioFrameInfo {
                sample_rate: 48000,
                sample_format: SampleFormat::F32Planar,
                channels: 2,
                channel_layout: "stereo".into(),
                nb_samples: 1024,
                pts: Some(0),
                duration: Some(1024),
                time_base: Some(base),
                data_planes: Some(2),
                line_size: 4096,
            },
        )
    }
    #[test]
    fn duration_alone_and_contradictory_initial_evidence_never_certify() {
        for case in 0..18 {
            let (mut info, mut p, mut f) = evidence();
            match case {
                0 => info.seekable = false,
                1 => info.container_name = "aac".into(),
                2 => info.streams[0].start_time = None,
                3 => info.streams[0].start_time = Some(1),
                4 => info.streams[0].duration = None,
                5 => p.pts = None,
                6 => p.dts = None,
                7 => p.sample_skip = None,
                8 => p.sample_skip.as_mut().unwrap().leading = 999,
                9 => f.pts = None,
                10 => {
                    f.time_base = Some(TimeBase {
                        numerator: 1,
                        denominator: 1000,
                    })
                }
                11 => f.sample_rate = 32000,
                12 => f.channels = 1,
                13 => f.nb_samples = 0,
                14 => info.streams[0].trailing_padding = 1,
                15 => info.streams[0].codec_profile = 4,
                16 => f.duration = Some(-1),
                17 => info.streams[0].start_time = Some(i64::MAX),
                _ => unreachable!(),
            }
            let mut probe = LocalTimelineProbe::new(&info, StreamIndex(0));
            probe.observe_packet(p);
            assert!(probe.observe_frame(&f).is_none());
            f.pts = f.pts.and_then(|n| n.checked_add(f.nb_samples as i64));
            assert!(probe.observe_frame(&f).is_none(), "case {case}");
            assert!(probe.finish().is_none(), "case {case}");
        }
    }
    #[test]
    fn short_eof_needs_exact_sample_endpoint_and_long_source_needs_continuity() {
        let (mut info, p, mut f) = evidence();
        info.streams[0].duration = Some(480);
        f.duration = Some(480);
        let mut probe = LocalTimelineProbe::new(&info, StreamIndex(0));
        probe.observe_packet(p);
        assert!(probe.observe_frame(&f).is_none());
        assert_eq!(probe.finish().unwrap().playable_samples, 480);
        let (info, p, mut f) = evidence();
        let mut probe = LocalTimelineProbe::new(&info, StreamIndex(0));
        probe.observe_packet(p);
        probe.observe_frame(&f);
        assert!(probe.finish().is_none());
        f.pts = Some(2048);
        assert!(probe.observe_frame(&f).is_none());
    }
}
