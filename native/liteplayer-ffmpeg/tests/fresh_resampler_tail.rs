//! R1 root-cause regression. Zero output is classified, never called successful
//! product Seek. No native pointers, output backend or runtime are involved.
#![forbid(unsafe_code)]
use liteplayer_core::{MediaPosition, PcmBlock};
use liteplayer_ffmpeg::*;
use std::{path::PathBuf, time::Instant};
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
        let mut converter = None;
        let mut block = None;
        let mut source = 0_u64;
        let mut actual = None;
        let mut immediate = 0;
        let mut pcm = Vec::new();
        let mut source_pcm = Vec::new();
        let remaining = u128::from(self.samples) - plan.target_sample;
        let save_source = std::env::var_os("AE214_R1_EVIDENCE").is_some()
            && [
                1, 2, 3, 4, 5, 7, 8, 15, 16, 31, 32, 63, 64, 127, 128, 146, 147, 148, 159, 160,
                255, 256, 440, 441, 442, 882, 1024, 2048, 220500,
            ]
            .contains(&remaining);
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
            if actual.is_none() {
                match self
                    .mapping
                    .landing(plan, frame.metadata().unwrap())
                    .unwrap()
                {
                    SeekLanding::Preroll => return,
                    SeekLanding::Playable {
                        discard_samples,
                        actual: position,
                    } => {
                        frame.discard_prefix(discard_samples).unwrap();
                        actual = Some(position.as_nanos());
                    }
                }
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
            source += frame.metadata().unwrap().nb_samples as u64;
            if converter.is_none() {
                let c = AudioConverter::from_frame(frame, 48000).unwrap();
                block = Some(PcmBlock::new(c.output_format()).unwrap());
                converter = Some(c);
            }
            let b = block.as_mut().unwrap();
            converter.as_mut().unwrap().convert_into(frame, b).unwrap();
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
        }
    }
    fn suffix(&mut self, n: u64) -> ResultRow {
        self.convert(u128::from(self.samples - n) * 1_000_000_000 / u128::from(self.rate))
    }
}
#[test]
fn one_source_sample_remains_zero_after_complete_fresh_resampler_drain() {
    let mut s = Source::new();
    let r = s.suffix(1);
    assert_eq!(r.source, 1);
    assert_eq!(r.immediate, 0);
    assert_eq!(r.drained, 0);
    assert_eq!(r.calls, 1);
    assert!(r.pcm.is_empty());
    assert_eq!(r.requested, 4_999_977_324);
    assert_eq!(r.actual, r.requested);
    // Regression records the real limitation. Product capability stays disabled;
    // no successful Seek/ProducerSealed/Ended may be inferred from this result.
}
#[test]
fn zero_immediate_is_not_failure_when_finite_drain_can_recover_output() {
    let mut s = Source::new();
    let r = s.suffix(31);
    assert_eq!(r.source, 31);
    assert_eq!(r.immediate, 0);
    assert_eq!(r.drained, 34);
    assert_eq!(r.calls, 2);
    let r = s.suffix(220500);
    assert_eq!(r.immediate, 239983);
    assert_eq!(r.drained, 17);
    assert_eq!(r.pcm.len() / 2, 240000);
}
#[test]
fn tiny_suffix_matrix_and_exhaustive4096_preserve_source_mapping_and_classify_zero_tails() {
    let mut s = Source::new();
    let wanted = [
        1, 2, 3, 4, 5, 7, 8, 15, 16, 31, 32, 63, 64, 127, 128, 146, 147, 148, 159, 160, 255, 256,
        440, 441, 442, 882, 1024, 2048,
    ];
    let mut csv = String::from(
        "remaining_source_frames,requested_ns,actual_source_ns,immediate_output_frames,drained_output_frames,total_canonical_frames,drain_calls,canonical_result\n",
    );
    let mut failures = Vec::new();
    let mut max_calls = 0;
    for n in 1..=4096 {
        let r = s.suffix(n);
        max_calls = max_calls.max(r.calls);
        let total = r.pcm.len() / 2;
        if total == 0 {
            failures.push(n);
        }
        csv.push_str(&format!(
            "{n},{},{},{},{},{total},{},{}\n",
            r.requested,
            r.actual,
            r.immediate,
            r.drained,
            r.calls,
            if total == 0 {
                "ZERO_OUTPUT_ROOT_CAUSE"
            } else {
                "NONEMPTY_CONVERSION_ONLY"
            }
        ));
        if wanted.contains(&n)
            && let Ok(dir) = std::env::var("AE214_R1_EVIDENCE")
        {
            let mut bytes = Vec::with_capacity(r.pcm.len() * 4);
            for sample in &r.pcm {
                bytes.extend_from_slice(&sample.to_le_bytes());
            }
            std::fs::write(
                PathBuf::from(&dir).join(format!("aac-fresh-tail-{n}.f32")),
                bytes,
            )
            .unwrap();
            let mut source_bytes = Vec::new();
            for sample in &r.source_pcm {
                source_bytes.extend_from_slice(&sample.to_le_bytes());
            }
            assert_eq!(source_bytes.len(), n as usize * 8);
            std::fs::write(
                PathBuf::from(dir).join(format!("aac-source-tail-{n}.f32")),
                source_bytes,
            )
            .unwrap();
        }
    }
    assert!(!failures.is_empty());
    assert_eq!(failures[0], 1);
    assert!(failures.iter().all(|&n| n < 32));
    assert!(max_calls <= 2);
    if let Ok(dir) = std::env::var("AE214_R1_EVIDENCE") {
        std::fs::write(PathBuf::from(&dir).join("near-eof-exhaustive.csv"), &csv).unwrap();
        std::fs::write(
            PathBuf::from(&dir).join("canonical-tail-accounting.csv"),
            csv,
        )
        .unwrap();
        std::fs::write(PathBuf::from(dir).join("near-eof-exhaustive-summary.json"),format!("{{\"scope\":\"real AAC decode,crop,fresh44100to48000,full drain; no PipeWire\",\"targets\":4096,\"nonempty\":{},\"zero_output_failures\":{:?},\"max_drain_calls\":{max_calls},\"product_seek_certified\":false}}",4096-failures.len(),failures)).unwrap();
    }
}
#[test]
fn fresh441_canonical_conversion_512_whole_track_targets_keeps_precision_bound() {
    let mut s = Source::new();
    let mut seed = 0x214_441_u64;
    let mut csv = String::from(
        "iteration,requested_ns,actual_source_ns,error_ns,source_remaining,immediate_canonical,drained_canonical,total_canonical,drain_calls\n",
    );
    let started = Instant::now();
    for n in 0..512 {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        let ns = u128::from(seed % 4_990_000_000);
        let r = s.convert(ns);
        assert!(!r.pcm.is_empty());
        csv.push_str(&format!(
            "{n},{},{},{},{},{},{},{},{}\n",
            r.requested,
            r.actual,
            r.actual - r.requested,
            r.source,
            r.immediate,
            r.drained,
            r.pcm.len() / 2,
            r.calls
        ));
    }
    if let Ok(dir) = std::env::var("AE214_R1_EVIDENCE") {
        std::fs::write(PathBuf::from(dir).join("seek-precision-441.csv"), csv).unwrap();
    }
    println!(
        "AE214_R1 canonical512 CPU/wall diagnostic {}ms",
        started.elapsed().as_millis()
    );
}

#[test]
fn shifted_mixed_and_short441_sources_reproduce_fresh_tail_root_cause() {
    let base = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ae2.14-r1");
    for name in [
        "shifted441.m4a",
        "mixed441.mp4",
        "short441.m4a",
        "short1ms441.m4a",
        "short5ms441.m4a",
    ] {
        let mut s = Source::from_path(&base.join(name));
        let origin = s.mapping.plan(MediaPosition::ZERO).unwrap().source_target;
        if name.starts_with("shifted") {
            assert_ne!(origin, 0);
        }
        if name.starts_with("mixed") {
            assert_eq!(s.index.as_usize(), 1);
        }
        let r = s.suffix(1);
        assert_eq!(r.source, 1);
        assert_eq!(r.immediate + r.drained, 0);
        assert_eq!(r.calls, 1);
        let longer = s.suffix(31);
        assert!(longer.drained + longer.immediate > 0);
        if let Ok(dir) = std::env::var("AE214_R1_EVIDENCE") {
            std::fs::write(PathBuf::from(dir).join(format!("source-variant-{name}.json")),format!("{{\"fixture\":\"{name}\",\"origin_pts\":{origin},\"selected_audio\":{},\"source_samples\":{},\"one_sample_source\":1,\"one_sample_immediate\":0,\"one_sample_drained\":0,\"31_sample_canonical\":{},\"automatic_product_seek_certified\":false}}",s.index.as_usize(),s.samples,longer.immediate+longer.drained)).unwrap();
        }
    }
}
