//! R2 production preparation/crop helper with real AAC and independent exported PCM.
#![forbid(unsafe_code)]
use liteplayer_core::{MediaPosition, PcmBlock};
use liteplayer_ffmpeg::*;
use std::path::PathBuf;
fn path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ae2.12/full441.m4a")
}
struct Source {
    input: InputContext,
    index: StreamIndex,
    decoder: AudioDecoder,
    packet: Packet,
    frame: DecodedAudioFrame,
    mapping: SeekMapping,
    rate: u32,
    samples: u64,
}
struct ResultRow {
    requested: u128,
    actual: u128,
    source: u64,
    immediate: usize,
    drained: usize,
    calls: usize,
    pcm: Vec<f32>,
    source_pcm: Vec<f32>,
    history: u64,
    crop: u64,
    start: i64,
}
impl Source {
    fn new() -> Self {
        Self::from_path(&path())
    }
    fn from_path(path: &std::path::Path) -> Self {
        let mut input = InputContext::open_local(path).unwrap();
        let index = input.select_audio().unwrap();
        let mut probe = LocalTimelineProbe::new(input.media_info(), index);
        let mut decoder = AudioDecoder::from_stream(&input, index).unwrap();
        let mut packet = Packet::new().unwrap();
        let mut frame = DecodedAudioFrame::new().unwrap();
        let mut descriptor = None;
        while descriptor.is_none() {
            if input.read_packet(&mut packet).unwrap() == ReadPacket::Eof {
                assert_eq!(decoder.flush().unwrap(), FlushResult::Started);
                while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                    if let Some(d) = probe.observe_frame(frame.metadata().unwrap()) {
                        descriptor = Some(d);
                    }
                }
                descriptor = descriptor.or_else(|| probe.finish());
                assert!(
                    descriptor.is_some(),
                    "unproven timeline: {}",
                    path.display()
                );
                break;
            }
            let p = packet.metadata().unwrap();
            if p.stream_index != index {
                continue;
            }
            probe.observe_packet(p);
            assert_eq!(
                decoder.send_packet(&packet).unwrap(),
                SendPacketResult::Accepted
            );
            while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                if let Some(d) = probe.observe_frame(frame.metadata().unwrap()) {
                    descriptor = Some(d);
                }
            }
        }
        let d = descriptor.unwrap();
        Self {
            input,
            index,
            decoder,
            packet,
            frame,
            mapping: d.mapping,
            rate: d.source_sample_rate,
            samples: d.playable_samples,
        }
    }
    fn convert(&mut self, requested: u128) -> ResultRow {
        let plan = self
            .mapping
            .plan(MediaPosition::from_nanos(requested).unwrap())
            .unwrap();
        self.input.seek(self.index, self.mapping, plan).unwrap();
        self.decoder.flush_after_seek();
        self.packet.clear();
        self.frame.clear();
        let mut history = BoundedPreroll::new(self.mapping, plan).unwrap();
        let start = history.source_start();
        let crop = history.crop_index();
        let mut history_frames = 0;
        let mut converter = None;
        let mut block = None;
        let mut source = 0_u64;
        let mut actual = None;
        let mut immediate = 0;
        let mut pcm = Vec::new();
        let mut source_pcm = Vec::new();
        let remaining = u128::from(self.samples) - plan.target_sample;
        let save_source = std::env::var_os("AE214_R2_EVIDENCE").is_some()
            && [1, 2, 21, 22, 31, 100000].contains(&remaining);
        let mut visit = |frame: &mut DecodedAudioFrame| {
            let f = frame.metadata().unwrap();
            let keep = self
                .mapping
                .playable_prefix(f)
                .unwrap()
                .min(f.duration.unwrap().min(f.nb_samples as i64) as usize);
            if keep == 0 {
                return;
            }
            frame.retain_prefix(keep).unwrap();
            let landing = self.mapping.landing(plan, frame.metadata().unwrap());
            let Some(span) = history.prepare(frame).unwrap() else {
                return;
            };
            history_frames += span.history_frames as u64;
            if actual.is_none() && span.playable_frames > 0 {
                let SeekLanding::Playable {
                    actual: position, ..
                } = landing.unwrap()
                else {
                    panic!("target absent")
                };
                actual = Some(position.as_nanos());
            }
            if save_source {
                let mut identity = AudioConverter::from_frame(frame, 44100).unwrap();
                let mut source_block = PcmBlock::new(identity.output_format()).unwrap();
                identity.convert_into(frame, &mut source_block).unwrap();
                source_pcm.extend_from_slice(source_block.samples());
                assert_eq!(
                    identity.flush_into(&mut source_block).unwrap(),
                    ConverterFlushResult::Drained
                );
            }
            source += span.playable_frames as u64;
            if converter.is_none() {
                let c = AudioConverter::from_frame(frame, 48000).unwrap();
                block = Some(PcmBlock::new(c.output_format()).unwrap());
                converter = Some(c);
            }
            let b = block.as_mut().unwrap();
            converter.as_mut().unwrap().convert_into(frame, b).unwrap();
            history.crop(b).unwrap();
            immediate += b.frames();
            pcm.extend_from_slice(b.samples());
        };
        while self.input.read_packet(&mut self.packet).unwrap() == ReadPacket::Available {
            if self.packet.metadata().unwrap().stream_index != self.index {
                continue;
            }
            assert_eq!(
                self.decoder.send_packet(&self.packet).unwrap(),
                SendPacketResult::Accepted
            );
            while self.decoder.receive_frame(&mut self.frame).unwrap()
                == ReceiveFrameResult::FrameReady
            {
                visit(&mut self.frame);
            }
        }
        assert_eq!(self.decoder.flush().unwrap(), FlushResult::Started);
        while self.decoder.receive_frame(&mut self.frame).unwrap() == ReceiveFrameResult::FrameReady
        {
            visit(&mut self.frame);
        }
        drop(visit);
        let mut c = converter.unwrap();
        let mut b = block.unwrap();
        let mut drained = 0;
        let mut calls = 0;
        loop {
            calls += 1;
            let r = c.flush_into(&mut b).unwrap();
            if r == ConverterFlushResult::Drained {
                assert_eq!(b.frames(), 0);
                break;
            }
            assert!(b.frames() > 0);
            history.crop(&mut b).unwrap();
            drained += b.frames();
            pcm.extend_from_slice(b.samples());
            // Finite-progress assertion for this fixed-rate input. A positive output
            // iteration consumes at least one frame of a finite conservative budget.
            assert!(drained + immediate <= (source as usize * 48000).div_ceil(44100) + 64);
        }
        assert_eq!(c.state(), ConverterState::Drained);
        assert_eq!(c.flush_into(&mut b).unwrap(), ConverterFlushResult::Drained);
        assert_eq!(
            c.convert_into(&self.frame, &mut b),
            Err(FfmpegError::InvalidConverterState)
        );
        assert_eq!(
            source,
            u64::try_from(u128::from(self.samples) - plan.target_sample).unwrap()
        );
        let actual = actual.unwrap();
        assert!(actual >= requested);
        assert!((actual - requested) * u128::from(self.rate) < 1_000_000_000);
        assert_eq!(pcm.len(), (immediate + drained) * 2);
        assert!(pcm.iter().all(|s| s.is_finite()));
        ResultRow {
            requested,
            actual,
            source,
            immediate,
            drained,
            calls,
            pcm,
            source_pcm,
            history: history_frames,
            crop,
            start,
        }
    }
    fn suffix(&mut self, n: u64) -> ResultRow {
        self.convert(u128::from(self.samples - n) * 1_000_000_000 / u128::from(self.rate))
    }
}

fn export(name: &str, data: impl AsRef<[u8]>) {
    if let Ok(d) = std::env::var("AE214_R2_EVIDENCE") {
        std::fs::write(PathBuf::from(d).join(name), data).unwrap();
    }
}
fn bytes(pcm: &[f32]) -> Vec<u8> {
    pcm.iter().flat_map(|x| x.to_le_bytes()).collect()
}
#[test]
fn all4096_final_targets_have_postcrop_pcm_and_unchanged_source_precision() {
    let mut s = Source::new();
    let mut csv = String::from(
        "tail,requested_ns,actual_ns,history,crop,canonical,source_frames,start_pts,calls\n",
    );
    for n in 1..=4096 {
        let r = s.suffix(n);
        assert!(!r.pcm.is_empty(), "tail={n}");
        assert_eq!(r.pcm.len() / 2, r.immediate + r.drained);
        assert_eq!(r.history, 64);
        assert_eq!(r.crop, 70);
        assert_eq!(r.source, n);
        assert!(r.pcm.iter().all(|x| x.is_finite()));
        csv.push_str(&format!(
            "{n},{},{},{},{},{},{},{},{}\n",
            r.requested,
            r.actual,
            r.history,
            r.crop,
            r.pcm.len() / 2,
            r.source,
            r.start,
            r.calls
        ));
        if [1, 2, 21, 22, 31].contains(&n) {
            export(&format!("aac-source-{n}.f32"), bytes(&r.source_pcm));
            export(&format!("aac-cropped-{n}.f32"), bytes(&r.pcm));
        }
    }
    export("near-eof-4096.csv", csv);
}
#[test]
fn wholetrack512_random_targets_and_source_start_use_exact_rational_crop() {
    let mut s = Source::new();
    let mut seed = 0x214_442_u64;
    let mut csv = String::from(
        "iteration,requested_ns,actual_source_ns,source_error_ns,first_canonical_numerator,denominator,canonical_excess_numerator,canonical_excess_denominator,frames\n",
    );
    for i in 0..512 {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        let requested = if i < 65 {
            i * 1_000_000_000 / 44100
        } else {
            u128::from(seed % 4_990_000_000)
        };
        let r = s.convert(requested);
        assert!(!r.pcm.is_empty());
        let target = requested.saturating_mul(44100).div_ceil(1_000_000_000);
        let excess = u128::from(r.crop) * 147 - u128::from(r.history) * 160;
        assert!(excess < 147);
        let first = target * 160 + excess;
        assert!(first * 1_000_000_000 >= r.actual * 7_056_000);
        csv.push_str(&format!(
            "{i},{requested},{},{},{first},7056000,{excess},7056000,{}\n",
            r.actual,
            r.actual - requested,
            r.pcm.len() / 2
        ));
    }
    export("seek-precision-source-441.csv", &csv);
    export("seek-precision-canonical-441.csv", csv);
}
#[test]
fn bounded_history_spans_adjacent_aac_frames_and_shifted_mixed_short_origins() {
    let mut s = Source::new();
    // T lies 16 frames after an AAC boundary: P must come from the previous frame.
    let r = s.convert((1024 + 16) * 1_000_000_000 / 44100);
    assert_eq!(r.history, 64);
    assert_eq!(r.start, 976);
    assert!(!r.pcm.is_empty());
    let r = s.suffix(100000);
    export("aac-source-100000.f32", bytes(&r.source_pcm));
    export("aac-cropped-100000.f32", bytes(&r.pcm));
    for name in [
        "shifted441.m4a",
        "mixed441.mp4",
        "short441.m4a",
        "short1ms441.m4a",
        "short5ms441.m4a",
    ] {
        let p = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/ae2.14-r1")
            .join(name);
        let mut s = Source::from_path(&p);
        let r = s.suffix(1);
        assert!(!r.pcm.is_empty(), "{name}");
        assert_eq!(r.history, 64.min(s.samples - 1));
        export(
            &format!("timeline-{name}.json"),
            format!(
                "{{\"fixture\":\"{name}\",\"source_samples\":{},\"history\":{},\"crop\":{},\"canonical\":{},\"actual_ns\":{},\"origin_pts\":{},\"selected_audio\":{}}}",
                s.samples,
                r.history,
                r.crop,
                r.pcm.len() / 2,
                r.actual,
                s.mapping.plan(MediaPosition::ZERO).unwrap().source_target,
                s.index.as_usize()
            ),
        );
        if name == "shifted441.m4a" {
            export("aac-source-shifted.f32", bytes(&r.source_pcm));
            export("aac-cropped-shifted.f32", bytes(&r.pcm));
        }
    }
}

#[test]
fn missing_crossframe_history_pts_is_rejected_before_converter_input() {
    let mut s = Source::new();
    let plan = s
        .mapping
        .plan(MediaPosition::from_nanos(1040 * 1_000_000_000 / 44100).unwrap())
        .unwrap();
    s.input.seek(s.index, s.mapping, plan).unwrap();
    s.decoder.flush_after_seek();
    let mut history = BoundedPreroll::new(s.mapping, plan).unwrap();
    let mut seen = 0;
    while s.input.read_packet(&mut s.packet).unwrap() == ReadPacket::Available {
        if s.packet.metadata().unwrap().stream_index != s.index {
            continue;
        }
        assert_eq!(
            s.decoder.send_packet(&s.packet).unwrap(),
            SendPacketResult::Accepted
        );
        while s.decoder.receive_frame(&mut s.frame).unwrap() == ReceiveFrameResult::FrameReady {
            seen += 1;
            if seen == 1 {
                assert!(history.prepare(&mut s.frame).unwrap().is_some());
            }
            // Drop the middle decoded frame as an explicit discontinuity injection.
            if seen == 3 {
                assert_eq!(
                    history.prepare(&mut s.frame),
                    Err(FfmpegError::Seek(SeekError::LandingUnavailable))
                );
                return;
            }
        }
    }
    panic!("three-frame fixture required");
}
