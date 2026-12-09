#[cfg(feature = "diagnostics")]
mod diagnostic {

    use liteplayer_core::{MediaPosition, PcmBlock};
    use liteplayer_ffmpeg::*;
    use liteplayer_http::{HttpByteSource, HttpSourceRequest};
    use std::path::PathBuf;

    fn automatic_local_aac_precision_matches_decoded_reference_for_each_timeline_family() {
        for (name, filename, rate, expected_stream, expected_origin) in [
            ("48k", "full48.m4a", 48000, 0, 0),
            ("441", "full441.m4a", 44100, 0, 0),
            ("shifted", "shifted.m4a", 48000, 0, 94944),
            ("mixed", "mixed.mp4", 48000, 1, 0),
        ] {
            let url = std::env::args()
                .nth(match name {
                    "48k" => 1,
                    "441" => 2,
                    "shifted" => 3,
                    _ => 4,
                })
                .unwrap();
            let request = HttpSourceRequest::new(&url).unwrap();
            let observer = request.observer();
            let mut input =
                InputContext::open_source(HttpByteSource::open(request).unwrap()).unwrap();
            let _ = filename;
            let index = input.select_audio().unwrap();
            assert_eq!(index.as_usize(), expected_stream);
            let mut probe = LocalTimelineProbe::new(input.media_info(), index);
            let mut decoder = AudioDecoder::from_stream(&input, index).unwrap();
            let mut packet = Packet::new().unwrap();
            let mut frame = DecodedAudioFrame::new().unwrap();
            let mut descriptor = None;
            let mut reference = Vec::new();
            // Independent complete reference is test-only. The production probe uses
            // only the first selected packet and two frames, never this reference.
            while input.read_packet(&mut packet).unwrap() == ReadPacket::Available {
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
                    append_reference(&mut frame, rate, &mut reference);
                }
            }
            decoder.flush().unwrap();
            while decoder.receive_frame(&mut frame).unwrap() == ReceiveFrameResult::FrameReady {
                if let Some(d) = probe.observe_frame(frame.metadata().unwrap()) {
                    descriptor = Some(d);
                }
                append_reference(&mut frame, rate, &mut reference);
            }
            let d = descriptor.unwrap();
            assert_eq!(d.origin_pts, expected_origin);
            assert_eq!(reference.len(), d.playable_samples as usize * 2);
            let m = d.mapping;
            let mut seed = 0x214_u64;
            let mut rows = String::from(
                "iteration,requested_ns,source_target,demux_target,first_packet_pts,first_decoded_pts,actual_ns,error_ns,max_sample_error\n",
            );
            let liteplayer_core::DurationKnowledge::Exact(duration) = m.duration() else {
                panic!("missing endpoint")
            };
            let end = duration.as_nanos();
            for n in 0..512 {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
                let ns = if n == 0 {
                    0
                } else if n == 1 {
                    end - 1_000_000
                } else {
                    u128::from(seed) % (end - 2_000_000)
                };
                let requested = MediaPosition::from_nanos(ns).unwrap();
                let plan = m.plan(requested).unwrap();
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
                    let p = packet.metadata().unwrap();
                    if p.stream_index != index {
                        continue;
                    }
                    first_packet.get_or_insert(p.pts.unwrap());
                    assert_eq!(
                        decoder.send_packet(&packet).unwrap(),
                        SendPacketResult::Accepted
                    );
                    while decoder.receive_frame(&mut frame).unwrap()
                        == ReceiveFrameResult::FrameReady
                    {
                        first_decoded.get_or_insert(frame.metadata().unwrap().pts.unwrap());
                        let keep = m.playable_prefix(frame.metadata().unwrap()).unwrap();
                        if keep == 0 {
                            continue;
                        }
                        frame.retain_prefix(keep).unwrap();
                        if let SeekLanding::Playable {
                            discard_samples,
                            actual,
                        } = m.landing(plan, frame.metadata().unwrap()).unwrap()
                        {
                            assert!(actual >= requested);
                            let error = actual.as_nanos() - ns;
                            assert!(error * u128::from(rate) < 1_000_000_000);
                            frame.discard_prefix(discard_samples).unwrap();
                            let mut c = AudioConverter::from_frame(&frame, rate).unwrap();
                            let mut b = PcmBlock::new(c.output_format()).unwrap();
                            c.convert_into(&frame, &mut b).unwrap();
                            let start = plan.target_sample as usize * 2;
                            let count = b.samples().len().min(512).min(reference.len() - start);
                            let peak = b.samples()[..count]
                                .iter()
                                .zip(&reference[start..start + count])
                                .map(|(a, b)| (a - b).abs())
                                .fold(0_f32, f32::max);
                            let mse = |at: usize| {
                                b.samples()[..count]
                                    .iter()
                                    .zip(&reference[at..at + count])
                                    .map(|(a, b)| f64::from(a - b).powi(2))
                                    .sum::<f64>()
                            };
                            let correct = mse(start);
                            // Codec PNS need not be bit identical after flush, but
                            // the correct source region must beat nearby offsets.
                            if count >= 32 && ns > 100_000_000 {
                                for shift in [-128_i64, -32, -8, 8, 32, 128] {
                                    let at = start as i64 + shift * 2;
                                    if at >= 0 && at as usize + count <= reference.len() {
                                        assert!(
                                            correct < mse(at as usize),
                                            "{name} seek {n}: wrong region {shift}, mse {correct}"
                                        );
                                    }
                                }
                            }
                            landed = Some((actual, error, peak));
                            break;
                        }
                    }
                }
                let (actual, error, peak) = landed.unwrap();
                rows.push_str(&format!(
                    "{n},{ns},{},{},{},{},{},{error},{peak}\n",
                    plan.source_target,
                    plan.demux_target,
                    first_packet.unwrap(),
                    first_decoded.unwrap(),
                    actual.as_nanos()
                ));
            }
            drop(input);
            let http = observer.snapshot().unwrap();
            assert_eq!(http.workers_created, 1);
            assert_eq!(http.workers_joined, 1);
            assert_eq!(http.stale_publications, 0);
            println!("AE217_SEEK {name} {http:?}");
            for ns in [end, end + 1] {
                assert_eq!(
                    m.plan(MediaPosition::from_nanos(ns).unwrap()),
                    Err(SeekError::TargetOutOfRange)
                );
            }
            let last_sample_ns =
                (u128::from(d.playable_samples) - 1) * 1_000_000_000 / u128::from(rate);
            assert!(
                m.plan(MediaPosition::from_nanos(last_sample_ns).unwrap())
                    .is_ok()
            );
            if let Ok(dir) = std::env::var("AE217_EVIDENCE") {
                std::fs::write(
                    PathBuf::from(&dir).join(format!("http-seek-precision-{name}.csv")),
                    rows,
                )
                .unwrap();
                std::fs::write(PathBuf::from(&dir).join(format!("http-seek-{name}.json")),format!("{{\"status\":\"PASS\",\"targets\":512,\"stream\":{expected_stream},\"rate\":{rate},\"origin\":{},\"leading_skip\":{},\"preroll\":{},\"playable_samples\":{},\"duration_ns\":{end},\"reference_samples\":{},\"manual_certificate\":false}}",d.origin_pts,d.leading_skip,d.preroll_samples,d.playable_samples,reference.len())).unwrap();
            }
        }
    }
    fn append_reference(frame: &mut DecodedAudioFrame, rate: u32, reference: &mut Vec<f32>) {
        let f = frame.metadata().unwrap();
        let count = f.duration.unwrap().min(f.nb_samples as i64) as usize;
        frame.retain_prefix(count).unwrap();
        let mut c = AudioConverter::from_frame(frame, rate).unwrap();
        let mut b = PcmBlock::new(c.output_format()).unwrap();
        c.convert_into(frame, &mut b).unwrap();
        reference.extend_from_slice(b.samples());
    }

    pub(super) fn run() {
        automatic_local_aac_precision_matches_decoded_reference_for_each_timeline_family();
    }
}
#[cfg(feature = "diagnostics")]
fn main() {
    diagnostic::run();
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
