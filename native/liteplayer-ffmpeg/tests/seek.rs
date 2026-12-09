#![forbid(unsafe_code)]
use liteplayer_core::{
    DurationKnowledge, MediaDuration, MediaPosition, PcmBlock, SourceTimeBase, SourceTimestamp,
};
use liteplayer_ffmpeg::*;
use std::{path::PathBuf, time::Instant};

fn fixture() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/ae2.11/seek45.m4a")
}
fn mapping() -> SeekMapping {
    SeekMapping::certified(
        SourceTimestamp::new(0, SourceTimeBase::new(1, 48000).unwrap()),
        -1024,
        48000,
        2048,
        DurationKnowledge::Exact(MediaDuration::from_millis(45000)),
    )
    .unwrap()
}
fn receive(
    decoder: &mut AudioDecoder,
    frame: &mut DecodedAudioFrame,
    visit: &mut impl FnMut(&mut DecodedAudioFrame),
) -> ReceiveFrameResult {
    loop {
        let r = decoder.receive_frame(frame).unwrap();
        if r != ReceiveFrameResult::FrameReady {
            return r;
        }
        visit(frame);
    }
}

#[test]
fn seek_mapping_checks_signed_origin_overflow_exact_end_and_missing_timestamps() {
    let m = mapping();
    assert_eq!(
        m.plan(MediaPosition::from_millis(45000)),
        Err(SeekError::TargetOutOfRange)
    );
    assert_eq!(
        m.plan(MediaPosition::from_millis(46000)),
        Err(SeekError::TargetOutOfRange)
    );
    let base = SourceTimeBase::new(1, 48000).unwrap();
    let negative = SeekMapping::certified(
        SourceTimestamp::new(-48000, base),
        -49024,
        48000,
        2048,
        DurationKnowledge::Unknown,
    )
    .unwrap();
    assert_eq!(
        negative
            .plan(MediaPosition::from_millis(500))
            .unwrap()
            .source_target,
        -24000
    );
    assert_eq!(
        negative.plan(MediaPosition::from_millis(u64::MAX)),
        Err(SeekError::ArithmeticOverflow)
    );
    assert!(
        SeekMapping::certified(
            SourceTimestamp::new(0, SourceTimeBase::new(1, 1000).unwrap()),
            0,
            48000,
            2048,
            DurationKnowledge::Unknown
        )
        .is_err()
    );
    let estimated = SeekMapping::certified(
        SourceTimestamp::new(0, base),
        -1024,
        48000,
        2048,
        DurationKnowledge::Estimated(MediaDuration::from_millis(1)),
    )
    .unwrap();
    assert!(estimated.plan(MediaPosition::from_millis(1000)).is_ok());
}

#[test]
fn certified_fixture_skip_samples_padding_crop_and_unknown_pts_are_explicit() {
    let mut input = InputContext::open_local(&fixture()).unwrap();
    let index = input.select_audio().unwrap();
    let mut packet = Packet::new().unwrap();
    assert_eq!(
        input.read_packet(&mut packet).unwrap(),
        ReadPacket::Available
    );
    assert_eq!(packet.metadata().unwrap().pts, Some(-1024));
    assert_eq!(
        packet.metadata().unwrap().sample_skip,
        Some(SampleSkip {
            leading: 1024,
            trailing: 0
        })
    );
    let mut decoder = AudioDecoder::from_stream(&input, index).unwrap();
    let mut frame = DecodedAudioFrame::new().unwrap();
    let m = mapping();
    let plan = m.plan(MediaPosition::from_millis(44999)).unwrap();
    input.seek(index, m, plan).unwrap();
    decoder.flush_after_seek();
    packet.clear();
    let mut samples = 0;
    let mut consume = |frame: &mut DecodedAudioFrame| {
        let meta = frame.metadata().unwrap().clone();
        let mut absent = meta.clone();
        absent.pts = None;
        assert_eq!(m.landing(plan, &absent), Err(SeekError::LandingUnavailable));
        let keep = m.playable_prefix(&meta).unwrap();
        if keep == 0 {
            return;
        }
        frame.retain_prefix(keep).unwrap();
        if let SeekLanding::Playable {
            discard_samples, ..
        } = m.landing(plan, frame.metadata().unwrap()).unwrap()
        {
            frame.discard_prefix(discard_samples).unwrap();
            samples += frame.metadata().unwrap().nb_samples;
        }
    };
    while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
        assert_eq!(
            decoder.send_packet(&packet).unwrap(),
            SendPacketResult::Accepted
        );
        receive(&mut decoder, &mut frame, &mut consume);
    }
    decoder.flush().unwrap();
    receive(&mut decoder, &mut frame, &mut consume);
    assert_eq!(samples, 48); // final 1ms only; 640 AAC padding samples excluded
    assert_eq!(
        m.plan(MediaPosition::from_nanos(44_999_999_999).unwrap()),
        Err(SeekError::TargetOutOfRange)
    );
}

#[test]
fn real_aac_500_in_place_seeks_crop_source_samples_and_match_reference_windows() {
    let mut input = InputContext::open_local(&fixture()).unwrap();
    let index = input.select_audio().unwrap();
    assert!(input.media_info().seekable);
    let mut decoder = AudioDecoder::from_stream(&input, index).unwrap();
    let mut frame = DecodedAudioFrame::new().unwrap();
    let mut packet = Packet::new().unwrap();
    let mut reference = Vec::new();
    let mut converter = None;
    let mut block = None;
    let mut append = |frame: &mut DecodedAudioFrame| {
        let meta = frame.metadata().unwrap();
        assert_eq!(meta.pts.unwrap() as usize * 2, reference.len());
        if converter.is_none() {
            let c = AudioConverter::from_frame(frame, 48000).unwrap();
            block = Some(PcmBlock::new(c.output_format()).unwrap());
            converter = Some(c);
        }
        converter
            .as_mut()
            .unwrap()
            .convert_into(frame, block.as_mut().unwrap())
            .unwrap();
        reference.extend_from_slice(block.as_ref().unwrap().samples());
    };
    while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
        if packet.metadata().unwrap().stream_index != index {
            continue;
        }
        while decoder.send_packet(&packet).unwrap() == SendPacketResult::NeedDrain {
            receive(&mut decoder, &mut frame, &mut append);
        }
        receive(&mut decoder, &mut frame, &mut append);
    }
    while decoder.flush().unwrap() == FlushResult::NeedDrain {
        receive(&mut decoder, &mut frame, &mut append);
    }
    assert_eq!(
        receive(&mut decoder, &mut frame, &mut append),
        ReceiveFrameResult::Eof
    );
    assert!(reference.len() >= 45 * 48000 * 2);
    drop(converter);
    drop(block);
    let m = mapping();
    let mut seed = 0x211aacc_u64;
    let fixed = [
        0, 450, 4500, 11250, 22500, 33750, 40500, 42750, 44980, 1000, 40000, 5000,
    ];
    let mut rows = String::from(
        "iteration,requested_ns,source_target,demux_target,first_packet_pts,first_decoded_pts,actual_ns,error_ns,max_sample_error,total_ns\n",
    );
    let mut max_error = 0_u128;
    let mut max_sample_error = 0.0_f32;
    for n in 0..512 {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        let ns = if n < fixed.len() {
            u128::from(fixed[n] as u64) * 1_000_000
        } else {
            u128::from(seed % 44_970_000_000)
        };
        let requested = MediaPosition::from_nanos(ns).unwrap();
        let plan = m.plan(requested).unwrap();
        let started = Instant::now();
        input.seek(index, m, plan).unwrap();
        decoder.flush_after_seek();
        packet.clear();
        frame.clear();
        let mut first_packet = None;
        let mut first_decoded = None;
        let mut landed = None;
        while landed.is_none() {
            assert_eq!(
                input.read_packet(&mut packet).unwrap(),
                ReadPacket::Available
            );
            if packet.metadata().unwrap().stream_index != index {
                continue;
            }
            first_packet.get_or_insert(packet.metadata().unwrap().pts.unwrap());
            assert_eq!(
                decoder.send_packet(&packet).unwrap(),
                SendPacketResult::Accepted
            );
            while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                first_decoded.get_or_insert(frame.metadata().unwrap().pts.unwrap());
                match m.landing(plan, frame.metadata().unwrap()).unwrap() {
                    SeekLanding::Preroll => {}
                    SeekLanding::Playable {
                        discard_samples,
                        actual,
                    } => {
                        assert!(actual >= requested);
                        let error = actual.as_nanos() - ns;
                        assert!(error * 48000 < 1_000_000_000);
                        max_error = max_error.max(error);
                        frame.discard_prefix(discard_samples).unwrap();
                        let mut c = AudioConverter::from_frame(&frame, 48000).unwrap();
                        let mut b = PcmBlock::new(c.output_format()).unwrap();
                        c.convert_into(&frame, &mut b).unwrap();
                        let start = plan.target_sample as usize * 2;
                        let count = b.samples().len().min(512).min(reference.len() - start);
                        let peak = b.samples()[..count]
                            .iter()
                            .zip(&reference[start..start + count])
                            .map(|(a, b)| (a - b).abs())
                            .fold(0_f32, f32::max);
                        max_sample_error = max_sample_error.max(peak);
                        // AAC PNS state can differ after reset; use region identification,
                        // not impossible bit identity of codec noise. Timestamp/sample
                        // precision is checked independently above.
                        let mse = |at: usize| {
                            b.samples()[..count]
                                .iter()
                                .zip(&reference[at..at + count])
                                .map(|(a, b)| f64::from(a - b).powi(2))
                                .sum::<f64>()
                        };
                        let correct = mse(start);
                        for shift in [-1024_i64, -128, -32, -8, 8, 32, 128, 1024] {
                            let at = start as i64 + shift * 2;
                            if at >= 0 && at as usize + count <= reference.len() {
                                assert!(
                                    correct < mse(at as usize),
                                    "seek {n}: wrong reference region {shift}"
                                );
                            }
                        }
                        landed = Some((actual, error, peak));
                        break;
                    }
                }
            }
        }
        let (actual, error, peak) = landed.unwrap();
        rows.push_str(&format!(
            "{n},{ns},{},{},{},{},{},{error},{peak},{}\n",
            plan.source_target,
            plan.demux_target,
            first_packet.unwrap(),
            first_decoded.unwrap(),
            actual.as_nanos(),
            started.elapsed().as_nanos()
        ));
    }
    if let Ok(dir) = std::env::var("AE211_EVIDENCE") {
        std::fs::write(PathBuf::from(&dir).join("seek-precision.csv"), rows).unwrap();
        std::fs::write(PathBuf::from(dir).join("real-aac-seek.json"),format!(
            "{{\"seeks\":512,\"input_opens\":1,\"decoder_constructions\":1,\"reference_samples\":{},\"max_error_ns\":{max_error},\"max_sample_error\":{max_sample_error},\"errors\":0}}\n",reference.len())).unwrap();
    }
}
