// Diagnostic example is auto-discovered only when its source is present.
// Production sdist deliberately excludes examples; no explicit manifest target.
#[cfg(feature = "diagnostics")]
mod diagnostic {
    //! Constant-space same-build sequential PCM reference, independent of runtime/ring/output.
    use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
    use liteplayer_ffmpeg::*;
    use liteplayer_http::{HttpByteSource, HttpSourceRequest};
    fn hash(mut h: u64, b: &PcmBlock) -> u64 {
        for s in b.samples() {
            for v in s.to_bits().to_le_bytes() {
                h = (h ^ u64::from(v)).wrapping_mul(1099511628211);
            }
        }
        h
    }
    pub(super) fn run() -> Result<(), Box<dyn std::error::Error>> {
        let mut args = std::env::args_os().skip(1);
        let mode = args.next().ok_or("mode")?;
        let file = args.next().ok_or("path required")?;
        let started = std::time::Instant::now();
        let mut observer = None;
        let mut input = if mode == "http" {
            let mut request = HttpSourceRequest::new(file.to_str().ok_or("URL UTF8")?)?;
            if let Some(path) = std::env::var_os("AE217_CA_PEM") {
                request = request.with_trusted_ca_pem(std::fs::read(path)?)?;
            }
            if let Ok(capacity) = std::env::var("AE217_CAPACITY") {
                request = request.diagnostic_capacity(capacity.parse()?)?;
            }
            observer = Some(request.observer());
            InputContext::open_source(HttpByteSource::open(request)?)?
        } else if mode == "direct" {
            InputContext::open_direct_reference(std::path::Path::new(&file))?
        } else {
            InputContext::open_local(std::path::Path::new(&file))?
        };
        let open_ns = started.elapsed().as_nanos();
        let info = format!("{:?}", input.media_info());
        let task = args.next().unwrap_or_default();
        let pure_decode = task == "decode";
        if task == "open" {
            let io = input.diagnostic_io();
            drop(input);
            println!(
                "AE217_OPEN {{\"open_ns\":{open_ns},\"counts\":{:?},\"io\":{:?}}}",
                source_counters(),
                [io.0 as i64, io.1]
            );
            return Ok(());
        }
        let index = input.select_audio()?;
        let timeline = std::cell::RefCell::new(LocalTimelineProbe::new(input.media_info(), index));
        let mut descriptor = None;
        let mut decoder = AudioDecoder::from_stream(&input, index)?;
        let mut packet = Packet::new()?;
        let mut frame = DecodedAudioFrame::new()?;
        let mut block = PcmBlock::new(PcmFormat::new(48000, PcmChannelLayout::Stereo)?)?;
        let mut converter = None;
        let mut frames = 0u64;
        let mut decoded = 0u64;
        let mut playable = 0u64;
        let mut digest = 14695981039346656037u64;
        let mut receive = |d: &mut AudioDecoder| -> Result<ReceiveFrameResult, FfmpegError> {
            loop {
                let status = d.receive_frame(&mut frame)?;
                if status != ReceiveFrameResult::FrameReady {
                    return Ok(status);
                }
                let m = frame.metadata().unwrap();
                descriptor = timeline.borrow_mut().observe_frame(m).or(descriptor);
                decoded += m.nb_samples as u64;
                let n = match (m.time_base, m.duration) {
                    (Some(b), Some(n))
                        if b.numerator == 1 && b.denominator == m.sample_rate as i32 && n > 0 =>
                    {
                        m.nb_samples.min(n as usize)
                    }
                    _ => m.nb_samples,
                };
                frame.retain_prefix(n)?;
                playable += n as u64;
                if pure_decode {
                    continue;
                }
                if converter.is_none() {
                    converter = Some(AudioConverter::from_frame(&frame, 48000)?);
                }
                converter
                    .as_mut()
                    .unwrap()
                    .convert_into(&frame, &mut block)?;
                frames += block.frames() as u64;
                digest = hash(digest, &block);
            }
        };
        while input.read_packet(&mut packet)? != ReadPacket::Eof {
            if packet.metadata().unwrap().stream_index != index {
                continue;
            }
            timeline
                .borrow_mut()
                .observe_packet(packet.metadata().unwrap());
            assert_eq!(decoder.send_packet(&packet)?, SendPacketResult::Accepted);
            receive(&mut decoder)?;
        }
        assert_eq!(decoder.flush()?, FlushResult::Started);
        assert_eq!(receive(&mut decoder)?, ReceiveFrameResult::Eof);
        drop(receive);
        let mut tail = 0;
        if let Some(c) = &mut converter {
            while c.flush_into(&mut block)? != ConverterFlushResult::Drained {
                tail += block.frames() as u64;
                frames += block.frames() as u64;
                digest = hash(digest, &block);
            }
        }
        descriptor = descriptor.or_else(|| timeline.borrow_mut().finish());
        let timeline_hash = format!("{descriptor:?}")
            .bytes()
            .fold(14695981039346656037u64, |h, b| {
                (h ^ u64::from(b)).wrapping_mul(1099511628211)
            });
        let info_hash = info.bytes().fold(14695981039346656037u64, |h, b| {
            (h ^ u64::from(b)).wrapping_mul(1099511628211)
        });
        let stream = index.as_usize();
        assert_eq!(input.read_packet(&mut packet)?, ReadPacket::Eof);
        let io = input.diagnostic_io();
        let nullable = |v: Option<i128>| v.map_or_else(|| "null".to_owned(), |n| n.to_string());
        let duration_ns = nullable(input.media_info().duration.map(|d| d.as_nanos() as i128));
        let selected = &input.media_info().streams[index.as_usize()];
        let stream_start = nullable(selected.start_time.map(i128::from));
        let stream_duration = nullable(selected.duration.map(i128::from));
        let origin = nullable(descriptor.map(|d| i128::from(d.origin_pts)));
        let source_rate = nullable(descriptor.map(|d| i128::from(d.source_sample_rate)));
        let timeline_samples = nullable(descriptor.map(|d| i128::from(d.playable_samples)));
        drop(input);
        let wall_ns = started.elapsed().as_nanos();
        println!(
            "AE217_REFERENCE {{\"decoded_samples\":{decoded},\"playable_samples\":{playable},\"canonical_frames\":{frames},\"resampler_tail\":{tail},\"pcm_hash\":{digest},\"info_hash\":{info_hash},\"timeline_hash\":{timeline_hash},\"stream\":{stream},\"container_duration_ns\":{duration_ns},\"stream_start_pts\":{stream_start},\"stream_duration\":{stream_duration},\"origin_pts\":{origin},\"source_rate\":{source_rate},\"timeline_playable_samples\":{timeline_samples},\"eof_stable\":true,\"open_ns\":{open_ns},\"wall_ns\":{wall_ns},\"counts\":{:?},\"io\":{:?}}}",
            source_counters(),
            [io.0 as i64, io.1]
        );
        if let Some(observer) = observer {
            println!("AE217_HTTP {:?}", observer.snapshot());
        }
        Ok(())
    }
}

#[cfg(feature = "diagnostics")]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    diagnostic::run()
}
#[cfg(not(feature = "diagnostics"))]
fn main() {}
