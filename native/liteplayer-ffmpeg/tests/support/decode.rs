#![forbid(unsafe_code)]
use liteplayer_ffmpeg::{
    AudioDecoder, AudioFrameInfo, DecodedAudioFrame, FfmpegError, FlushResult, InputContext,
    Packet, ReadPacket, ReceiveFrameResult, SendPacketResult, StreamIndex,
};

#[derive(Debug, Default)]
pub struct DecodeStats {
    pub packets: usize,
    pub skipped: usize,
    pub frames: usize,
    pub samples: usize,
    pub frames_before_flush: usize,
    pub flush_frames: usize,
    pub first_frame: Option<AudioFrameInfo>,
    pub first_pts: Option<i64>,
    pub last_pts: Option<i64>,
    pub max_frame_samples: usize,
    pub eof: bool,
}

impl DecodeStats {
    fn accept(&mut self, frame: &DecodedAudioFrame) -> Result<(), FfmpegError> {
        let info = frame.metadata().ok_or(FfmpegError::InvalidFrameMetadata)?;
        if let Some(pts) = info.pts {
            if self.last_pts.is_some_and(|p| p > pts) {
                return Err(FfmpegError::InvalidFrameMetadata);
            }
            self.first_pts.get_or_insert(pts);
            self.last_pts = Some(pts);
        }
        self.frames += 1;
        self.samples += info.nb_samples;
        self.max_frame_samples = self.max_frame_samples.max(info.nb_samples);
        if self.first_frame.is_none() {
            self.first_frame = Some(info.clone());
        }
        Ok(())
    }
}

fn receive_available(
    decoder: &mut AudioDecoder,
    frame: &mut DecodedAudioFrame,
    stats: &mut DecodeStats,
) -> Result<ReceiveFrameResult, FfmpegError> {
    loop {
        match decoder.receive_frame(frame)? {
            ReceiveFrameResult::FrameReady => stats.accept(frame)?,
            other => return Ok(other),
        }
    }
}

/// Dev/test pump: reusable Packet/AVFrame owners, no sample copies, CLI or network.
pub fn decode_all(
    input: &mut InputContext,
    decoder: &mut AudioDecoder,
    audio: StreamIndex,
) -> Result<DecodeStats, FfmpegError> {
    let mut packet = Packet::new()?;
    let mut frame = DecodedAudioFrame::new()?;
    let mut stats = DecodeStats::default();
    while input.read_packet(&mut packet)? == ReadPacket::Available {
        if packet
            .metadata()
            .ok_or(FfmpegError::InvalidPacket)?
            .stream_index
            != audio
        {
            stats.skipped += 1;
            continue;
        }
        loop {
            match decoder.send_packet(&packet)? {
                SendPacketResult::Accepted => {
                    packet.clear();
                    stats.packets += 1;
                    break;
                }
                SendPacketResult::NeedDrain => {
                    let before = stats.frames;
                    if receive_available(decoder, &mut frame, &mut stats)?
                        != ReceiveFrameResult::NeedInput
                        || stats.frames == before
                    {
                        return Err(FfmpegError::InvalidDecoderState);
                    }
                }
            }
        }
        if receive_available(decoder, &mut frame, &mut stats)? != ReceiveFrameResult::NeedInput {
            return Err(FfmpegError::InvalidDecoderState);
        }
    }
    loop {
        match decoder.flush()? {
            FlushResult::Started => break,
            FlushResult::NeedDrain => {
                let before = stats.frames;
                if receive_available(decoder, &mut frame, &mut stats)?
                    != ReceiveFrameResult::NeedInput
                    || stats.frames == before
                {
                    return Err(FfmpegError::InvalidDecoderState);
                }
            }
            _ => return Err(FfmpegError::InvalidDecoderState),
        }
    }
    stats.frames_before_flush = stats.frames;
    if receive_available(decoder, &mut frame, &mut stats)? != ReceiveFrameResult::Eof {
        return Err(FfmpegError::InvalidDecoderState);
    }
    stats.flush_frames = stats.frames - stats.frames_before_flush;
    stats.eof = true;
    Ok(stats)
}
