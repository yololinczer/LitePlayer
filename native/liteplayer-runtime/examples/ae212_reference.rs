//! Constant-space same-build sequential PCM reference, independent of runtime/ring/output.
use liteplayer_core::{PcmBlock, PcmChannelLayout, PcmFormat};
use liteplayer_ffmpeg::*;
fn hash(mut h: u64, b: &PcmBlock) -> u64 {
    for s in b.samples() {
        for v in s.to_bits().to_le_bytes() {
            h = (h ^ u64::from(v)).wrapping_mul(1099511628211);
        }
    }
    h
}
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let file = std::env::args().nth(1).ok_or("path required")?;
    let mut input = InputContext::open_local(std::path::Path::new(&file))?;
    let index = input.select_audio()?;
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
    println!(
        "AE212_REFERENCE {{\"decoded_samples\":{decoded},\"playable_samples\":{playable},\"canonical_frames\":{frames},\"resampler_tail\":{tail},\"pcm_hash\":{digest}}}"
    );
    Ok(())
}
